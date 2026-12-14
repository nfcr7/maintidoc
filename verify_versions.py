"""Vérification de la tâche 1.4 : versions, remplacement explicite, nettoyage sûr.

Usage : .venv\\Scripts\\python verify_versions.py
Utilise uniquement des PDF jetables et les document_id TEST-A, TEST-B, TEST-C,
supprimés à la fin (points filtrés par document_id exact + dossiers data/documents/TEST-*).
SAN-MAN-001 n'est jamais modifié : ses points sont seulement comparés et interrogés.
"""
from __future__ import annotations

import hashlib
import io
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pymupdf
from PIL import Image, ImageDraw
from qdrant_client.models import FieldCondition, Filter, FilterSelector, MatchValue

import ingest
import retrieval
from extraction import parse_pdf, sha256
from qdrant_store import IMAGE_COLLECTION, TEXT_COLLECTION, get_client
from versions import DOCUMENTS_DIR, VersionError, document_lock, read_current

TEST_IDS = ('TEST-A', 'TEST-B', 'TEST-C')
SAN_ID = 'SAN-MAN-001'
results = []


def check(name, ok, detail=''):
    results.append((name, ok))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f' — {detail}' if detail else ''))


def make_pdf(path: Path, pages):
    """pages : liste de (texte, couleur d'image ou None)."""
    doc = pymupdf.open()
    for n, (text, color) in enumerate(pages, 1):
        page = doc.new_page()
        page.insert_textbox(pymupdf.Rect(50, 50, 550, 300), text, fontsize=11)
        if color:
            im = Image.new('RGB', (320, 200), color)
            ImageDraw.Draw(im).rectangle([40, 40, 280, 160], outline='black', width=6)
            buf = io.BytesIO(); im.save(buf, format='PNG')
            page.insert_image(pymupdf.Rect(50, 320, 370, 520), stream=buf.getvalue())
            page.insert_text((50, 540), f'FIG-{n:02d} : schema de test {color}', fontsize=9)
    doc.save(path)
    return path


def doc_filter(document_id):
    return Filter(must=[FieldCondition(key='document_id', match=MatchValue(value=document_id))])


def snapshot(client, document_id):
    """{point_id: (sha, empreinte du payload)} pour un document, dans les deux collections."""
    out = {}
    for col in (TEXT_COLLECTION, IMAGE_COLLECTION):
        for p in client.scroll(col, scroll_filter=doc_filter(document_id), limit=100_000, with_payload=True)[0]:
            out[str(p.id)] = (p.payload['document_sha256'],
                              hashlib.sha256(json.dumps(p.payload, sort_keys=True).encode()).hexdigest()[:12])
    return out


def shas(snap):
    return {v[0] for v in snap.values()}


def expected_ids(pdf: Path):
    texts, tables, images = parse_pdf(pdf.read_bytes(), pdf.name)
    return [d['id'] for d in [*texts, *tables]], [d['id'] for d in images]


def resolve(client, pdf):
    try:
        return retrieval.resolve_document(client, sha256(pdf.read_bytes()), *expected_ids(pdf)), None
    except retrieval.RetrievalError as exc:
        return None, str(exc)


def cleanup_test_data(client):
    for doc in TEST_IDS:
        for col in (TEXT_COLLECTION, IMAGE_COLLECTION):
            client.delete(col, points_selector=FilterSelector(filter=doc_filter(doc)), wait=True)
        shutil.rmtree(DOCUMENTS_DIR / doc, ignore_errors=True)


def main() -> int:
    client = get_client()
    tmp = Path(tempfile.mkdtemp(prefix='maintidoc_t14_'))
    cleanup_test_data(client)   # restes d'une exécution interrompue (documents TEST uniquement)
    san_before = snapshot(client, SAN_ID)
    try:
        a1 = make_pdf(tmp / 'A_v1.pdf', [('Procedure ALPHA-ANCIENNE : remplacer le ventilateur bleu du tiroir 3.', 'blue'),
                                          ('Section ancienne : controle du bloc alimentation gauche.', 'green'),
                                          ('Annexe ancienne : liste des pieces obsoletes.', None)])
        a2 = make_pdf(tmp / 'A_v2.pdf', [('Procedure ALPHA-NOUVELLE : verifier la sonde de temperature rouge.', 'red'),
                                          ('Section nouvelle : journal des interventions.', None)])
        b1 = make_pdf(tmp / 'B_v1.pdf', [('Document B : inventaire des cables, sans figure.', None)])
        c1 = make_pdf(tmp / 'C_v1.pdf', [('Procedure GAMMA-V1 : nettoyage du filtre a air.', 'yellow'),
                                          ('Gamma v1 : seconde page.', None)])
        c2 = make_pdf(tmp / 'C_v2.pdf', [('Procedure GAMMA-V2 : calibrage du capteur de pression.', 'purple'),
                                          ('Gamma v2 : seconde page modifiee.', None)])
        s = {p.stem: sha256(p.read_bytes()) for p in (a1, a2, b1, c1, c2)}

        # Document B (zéro image) : témoin qui ne doit jamais changer.
        rep = ingest.ingest(b1, 'TEST-B', client)
        check('B v1 : ingestion sans image valide et activée', rep['current'] == s['B_v1']
              and rep['expected_image_vectors'] == 0 and rep['stored_text_vectors'] == rep['expected_text_vectors'])
        b_snap = snapshot(client, 'TEST-B')

        # A v1 puis répétition idempotente.
        rep = ingest.ingest(a1, 'TEST-A', client)
        check('A v1 : ingestion initiale', rep['current'] == s['A_v1'] and read_current('TEST-A')['document_sha256'] == s['A_v1'],
              f"{rep['stored_text_vectors']} texte, {rep['stored_image_vectors']} images")
        a1_snap = snapshot(client, 'TEST-A')
        rep = ingest.ingest(a1, 'TEST-A', client)
        check('A v1 répétée : IDs/payloads identiques, aucun embedding',
              snapshot(client, 'TEST-A') == a1_snap and 'ignoré' in rep['maintidoc_text_embedding']
              and 'ignoré' in rep['maintidoc_images_embedding'])

        # A v2 sans --replace : refus, rien ne change.
        try:
            ingest.ingest(a2, 'TEST-A', client)
            check('A v2 sans --replace refusée', False, 'aucune erreur')
        except VersionError as exc:
            check('A v2 sans --replace refusée', '--replace' in str(exc), str(exc).splitlines()[0][:110])
        check('A v1 intacte après refus', snapshot(client, 'TEST-A') == a1_snap
              and read_current('TEST-A')['document_sha256'] == s['A_v1']
              and not (DOCUMENTS_DIR / 'TEST-A' / s['A_v2'][:16]).exists())

        # Verrou : pas d'ingestion simultanée du même document.
        with document_lock('TEST-A'):
            try:
                ingest.ingest(a1, 'TEST-A', client)
                check('Verrou anti-chevauchement', False)
            except VersionError as exc:
                check('Verrou anti-chevauchement', 'déjà en cours' in str(exc))

        # A v2 avec --replace : moins d'éléments, contenu modifié.
        rep = ingest.ingest(a2, 'TEST-A', client, replace=True)
        a_snap = snapshot(client, 'TEST-A')
        check('A v2 --replace : v2 courante', read_current('TEST-A')['document_sha256'] == s['A_v2']
              and read_current('TEST-A')['history'][-1]['document_sha256'] == s['A_v1'],
              f"cleanup={rep['cleanup']}")
        check('A : aucun point v1 restant, seulement v2', shas(a_snap) == {s['A_v2']}
              and len(a_snap) == rep['expected_text_vectors'] + rep['expected_image_vectors'],
              f'{len(a1_snap)} points v1 → {len(a_snap)} points v2')
        old_dir = DOCUMENTS_DIR / 'TEST-A' / s['A_v1'][:16]
        check('A v1 : fichiers conservés et marqués superseded', (old_dir / 'source.pdf').is_file()
              and json.loads((old_dir / 'source.json').read_text(encoding='utf-8'))['status'] == 'superseded')
        doc, err = resolve(client, a1)
        check('A v1 sélectionnée : refusée (version remplacée)', doc is None and 'remplacée' in err, err)
        doc, err = resolve(client, a2)
        check('A v2 sélectionnée : résolue', doc == 'TEST-A', err or '')
        enc = retrieval.load_text_encoder()
        old_hits = retrieval.search_text(client, enc, 'ventilateur bleu ALPHA-ANCIENNE', 'TEST-A', s['A_v1'])
        cur_hits = retrieval.search_text(client, enc, 'ventilateur bleu ALPHA-ANCIENNE', 'TEST-A', s['A_v2'])
        check('Requêtes : v1 introuvable, résultats courants = v2 uniquement',
              old_hits == [] and cur_hits and all(h['document_sha256'] == s['A_v2'] for h in cur_hits)
              and not any('ANCIENNE' in h['content'] for h in cur_hits),
              f"top courant : {cur_hits[0]['id']} {' '.join(cur_hits[0]['content'].split())[:60]!r}")

        # C : échec provoqué avant activation, puis reprise.
        ingest.ingest(c1, 'TEST-C', client)
        c1_snap = snapshot(client, 'TEST-C')
        real_embed_images = ingest.embed_images
        ingest.embed_images = lambda records: (_ for _ in ()).throw(RuntimeError('échec provoqué (test)'))
        try:
            ingest.ingest(c2, 'TEST-C', client, replace=True)
            check('C v2 : échec provoqué avant activation', False, 'aucune erreur')
        except RuntimeError as exc:
            check('C v2 : échec provoqué avant activation', True, str(exc))
        finally:
            ingest.embed_images = real_embed_images
        doc, err = resolve(client, c1)
        hits = retrieval.search_text(client, enc, 'filtre a air GAMMA', 'TEST-C', s['C_v1'])
        check('C v1 reste courante et utilisable', read_current('TEST-C')['document_sha256'] == s['C_v1']
              and doc == 'TEST-C' and hits and all(h['document_sha256'] == s['C_v1'] for h in hits)
              and {k: v for k, v in snapshot(client, 'TEST-C').items() if v[0] == s['C_v1']} == c1_snap)
        doc, err = resolve(client, c2)
        check('C v2 partielle : non sélectionnable', doc is None, err)

        # Reprise avec échec de nettoyage provoqué, puis nouvelle reprise.
        real_delete, calls = client.delete, {'n': 0}

        def failing_delete(collection, points_selector, **kw):
            if isinstance(points_selector, FilterSelector) and calls['n'] == 0:
                calls['n'] += 1
                raise RuntimeError('panne de nettoyage provoquée (test)')
            return real_delete(collection, points_selector=points_selector, **kw)
        client.delete = failing_delete
        try:
            rep = ingest.ingest(c2, 'TEST-C', client, replace=True)
        finally:
            client.delete = real_delete
        cur = read_current('TEST-C')
        doc, err = resolve(client, c1)
        hits = retrieval.search_text(client, enc, 'filtre a air GAMMA', 'TEST-C', cur['document_sha256'])
        check('Reprise C v2 : activée malgré l’échec de nettoyage, signalé',
              cur['document_sha256'] == s['C_v2'] and cur['pending_cleanup'] == [s['C_v1']]
              and rep['cleanup']['failed'] and 'ignoré' in rep['maintidoc_text_embedding'], f"cleanup={rep['cleanup']}")
        check('Pendant le nettoyage en attente : v1 non sélectionnable, recherche = v2',
              doc is None and all(h['document_sha256'] == s['C_v2'] for h in hits), err)
        rep = ingest.ingest(c2, 'TEST-C', client)
        check('Nouvelle exécution : nettoyage terminé', read_current('TEST-C')['pending_cleanup'] == []
              and shas(snapshot(client, 'TEST-C')) == {s['C_v2']}, f"cleanup={rep['cleanup']}")
        del enc

        # Processus Python neuf.
        code = ('import json,retrieval;print(json.dumps({d: retrieval.current_version(d) '
                'for d in ["TEST-A","TEST-B","TEST-C","SAN-MAN-001"]}))')
        out = subprocess.run([sys.executable, '-c', code], capture_output=True, text=True,
                             cwd=Path(__file__).resolve().parent)
        fresh = json.loads(out.stdout.strip().splitlines()[-1]) if out.returncode == 0 else {}
        check('Processus neuf : mêmes versions courantes', fresh == {
            'TEST-A': s['A_v2'], 'TEST-B': s['B_v1'], 'TEST-C': s['C_v2'],
            'SAN-MAN-001': read_current(SAN_ID)['document_sha256']}, out.stderr[-200:])

        check('B inchangé du début à la fin', snapshot(client, 'TEST-B') == b_snap)
    finally:
        cleanup_test_data(client)
        shutil.rmtree(tmp, ignore_errors=True)

    # Manuel réel : points inchangés et recherche fonctionnelle.
    check('SAN-MAN-001 : points et payloads inchangés', snapshot(client, SAN_ID) == san_before, f'{len(san_before)} points')
    san_pdf = Path(__file__).resolve().parent / 'Manuel_Maintenance_SAN_Projet_Integrateur.pdf'
    doc, err = resolve(client, san_pdf)
    hits = retrieval.search_text(client, retrieval.load_text_encoder(), 'Que signifie le voyant orange sur le SAN-LAB 2000 ?',
                                 SAN_ID, sha256(san_pdf.read_bytes()), top_k=3) if doc else []
    check('SAN-MAN-001 : résolu et interrogeable', doc == SAN_ID and bool(hits),
          str([(h['id'], h['page']) for h in hits]) if hits else err)
    check('Documents TEST nettoyés', all(not snapshot(client, d) and not (DOCUMENTS_DIR / d).exists() for d in TEST_IDS))

    failed = [n for n, ok in results if not ok]
    print(f'\n{len(results) - len(failed)} réussis, {len(failed)} échoués')
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(main())
