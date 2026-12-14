"""Vérification de la tâche 2.3 : tableaux (zéros, cellules vides, grands tableaux) et OCR des pages scannées.

Usage : .venv\\Scripts\\python verify_task_2_3.py
Documents jetables TEST-OCR-* uniquement (supprimés à la fin : points filtrés par document_id exact + dossiers).
Le « scan » est SYNTHÉTIQUE : texte connu rendu en image puis inséré seul dans une page PDF.
SAN-MAN-001 est seulement interrogé (B03) et comparé (identifiants et vecteurs).
"""
from __future__ import annotations

import difflib
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pymupdf
from qdrant_client.models import FieldCondition, Filter, FilterSelector, MatchValue

import extraction
import ingest
import retrieval
from qdrant_store import IMAGE_COLLECTION, TEXT_COLLECTION, get_client
from versions import DOCUMENTS_DIR, read_current

TEST_IDS = ('TEST-OCR-TABLE', 'TEST-OCR-SCAN', 'TEST-OCR-NOTESS')
SAN = 'SAN-MAN-001'
results = []
SCAN_PAGES = [   # texte source connu des pages scannées synthétiques (FR puis EN)
    "Rapport d'intervention INC-542\nDate : 2026-11-14\nLe disque C07 présente une pré-alerte.\n"
    "Technicien : équipe stockage, baie SAN-LAB 2000.",
    "Maintenance note MNT-0081\nDate: 2026-12-02\nReplace fan module FAN-3 on controller B after approval.\n"
    "Firmware version 7.2.1, ticket status: pending.",
]


def check(name, ok, detail=''):
    results.append(ok)
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f' — {detail}' if detail else ''))


def doc_filter(document_id):
    return Filter(must=[FieldCondition(key='document_id', match=MatchValue(value=document_id))])


def points(client, document_id, collection=TEXT_COLLECTION):
    return [p.payload for p in client.scroll(collection, scroll_filter=doc_filter(document_id), limit=10_000,
                                             with_payload=True)[0]]


def cleanup(client):
    for doc in TEST_IDS:
        for col in (TEXT_COLLECTION, IMAGE_COLLECTION):
            client.delete(col, points_selector=FilterSelector(filter=doc_filter(doc)), wait=True)
        shutil.rmtree(DOCUMENTS_DIR / doc, ignore_errors=True)


def fingerprint(client, document_id):
    out = {}
    for col in (TEXT_COLLECTION, IMAGE_COLLECTION):
        pts = sorted(client.scroll(col, scroll_filter=doc_filter(document_id), limit=10_000, with_vectors=True)[0],
                     key=lambda p: str(p.id))
        out[col] = hashlib.sha256(json.dumps([[str(p.id), [round(x, 7) for x in p.vector]] for p in pts])
                                  .encode()).hexdigest()[:16]
    return out


def table_page(doc, header, rows, height, fontsize=7.5, row_h=12, col_w=(40, 70, 70, 70, 40, 230)):
    """Tableau à grille (lignes vectorielles) ; une cellule '' est laissée vide."""
    page = doc.new_page(width=595, height=height)
    xs = [30]
    for w in col_w[:len(header)]:
        xs.append(xs[-1] + w)
    y0 = 40
    for r, row in enumerate([header, *rows]):
        y = y0 + r * row_h
        for c, val in enumerate(row):
            if val != '':
                page.insert_text((xs[c] + 2, y + row_h - 3), val, fontsize=fontsize)
    y_end = y0 + (len(rows) + 1) * row_h
    for r in range(len(rows) + 2):
        page.draw_line((xs[0], y0 + r * row_h), (xs[-1], y0 + r * row_h))
    for x in xs:
        page.draw_line((x, y0), (x, y_end))
    return page


def make_table_pdf(path):
    doc = pymupdf.open()
    page = table_page(doc, ['Code', 'Compteur', 'Seuil', 'Note'],
                      [['AL-01', '0', '0.0', ''], ['AL-02', '12', '', 'N/A'], ['AL-03', '0', '5', '']], 300,
                      fontsize=9, row_h=16, col_w=(80, 80, 80, 120))
    page.insert_text((30, 140), 'Compteurs d alarmes du simulateur : une valeur 0 signifie aucune occurrence.', fontsize=10)
    big = [[f'R{n:03d}', f'INC-{1000 + n}', f'2026-{n % 12 + 1:02d}-{n % 28 + 1:02d}', f'Disque B{n % 24:02d}',
            str(n % 3), f'pre-alerte {n}; examen du groupe de protection'] for n in range(1, 111)]
    table_page(doc, ['Ligne', 'Ticket', 'Date', 'Actif', 'Niveau', 'Observation'], big, 40 + 112 * 12 + 40)
    doc.save(path)
    return big


def make_scan_pdf(path):
    """Pages 1-2 : scans synthétiques (image seule) ; page 3 : vide ; page 4 : texte natif."""
    doc = pymupdf.open()
    for text in SCAN_PAGES:
        src = pymupdf.open()
        sp = src.new_page()
        sp.insert_textbox(pymupdf.Rect(50, 60, 550, 400), text, fontsize=13)
        png = sp.get_pixmap(dpi=150).tobytes('png')
        page = doc.new_page()
        page.insert_image(page.rect, stream=png)
    doc.new_page()
    doc.new_page().insert_text((50, 80), 'Page de texte natif : procedure PROC-SAN-01, aucune image.', fontsize=11)
    doc.save(path)


def words(text):
    return re.findall(r"[\w'-]+|[:;,.]", text.lower())


def main() -> int:
    client = get_client()
    cleanup(client)
    san_before = fingerprint(client, SAN)
    tmp = Path(tempfile.mkdtemp(prefix='maintidoc23_'))
    calls = {'ocr': 0}
    real_ocr = extraction._ocr_page

    def counting_ocr(page, status):
        calls['ocr'] += 1
        return real_ocr(page, status)
    extraction._ocr_page = counting_ocr
    try:
        # --- Unités ---
        check('Cellule 0 conservée, cellule None → vide', extraction._clean_cell(0) == '0'
              and extraction._clean_cell('0') == '0' and extraction._clean_cell(None) == ''
              and extraction._clean_cell('a\nb') == 'a b')

        # --- 1. PDF natif + tableaux : pas d'OCR, zéros et cellules vides, grand tableau ---
        table_pdf = tmp / 'tables.pdf'
        big = make_table_pdf(table_pdf)
        rep = ingest.ingest(table_pdf, 'TEST-OCR-TABLE', client=client)
        pts = points(client, 'TEST-OCR-TABLE')
        check('PDF natif, mode auto : OCR jamais appelé, pages « native »', calls['ocr'] == 0
              and rep['page_extraction'] == {'native': [1, 2]}
              and all(p['extraction_method'] == 'native' for p in pts), str(rep['page_extraction']))
        small = [p for p in pts if p.get('table_id') == 'P01-TAB01']
        expected_small = 'Code | Compteur | Seuil | Note\nAL-01 | 0 | 0.0 | \nAL-02 | 12 |  | N/A\nAL-03 | 0 | 5 | '
        check('Petit tableau : intact, zéros et cellules vides conservés',
              len(small) == 1 and small[0]['content'] == expected_small and small[0]['row_start'] == 1
              and small[0]['row_end'] == 3, repr(small[0]['content'] if small else None))
        bigc = sorted([p for p in pts if p.get('table_id') == 'P02-TAB01'], key=lambda p: p['chunk_index'])
        header = 'Ligne | Ticket | Date | Actif | Niveau | Observation'
        rows_back = [line for p in bigc for line in p['content'].split('\n')[1:]]
        ranges_ok = all(b['row_start'] == a['row_end'] + 1 for a, b in zip(bigc, bigc[1:])) and bigc \
            and bigc[0]['row_start'] == 1 and bigc[-1]['row_end'] == len(big)
        check('Grand tableau : plusieurs segments, en-tête répété, lignes complètes, ordre et plages exacts',
              len(bigc) > 1 and all(p['content'].split('\n')[0] == header and p['header_repeated'] for p in bigc)
              and rows_back == [' | '.join(r) for r in big] and ranges_ok
              and all(p['table_data_rows'] == len(big) and p['chunk_count'] == len(bigc) for p in bigc),
              f"{len(bigc)} segments, plages {[(p['row_start'], p['row_end']) for p in bigc]}")
        n_before = client.count(TEXT_COLLECTION, count_filter=doc_filter('TEST-OCR-TABLE'), exact=True).count
        rep2 = ingest.ingest(table_pdf, 'TEST-OCR-TABLE', client=client)
        n_after = client.count(TEXT_COLLECTION, count_filter=doc_filter('TEST-OCR-TABLE'), exact=True).count
        check('Réingestion identique : aucun doublon, aucun recalcul', n_before == n_after
              and rep2['maintidoc_text_embedding'].startswith('ignoré'), f'{n_before} → {n_after} points')

        # --- 2. Changement de configuration sur le même PDF : non ignoré, vecteurs réutilisés ---
        cfg_auto, cfg_off = ingest.config_id('auto'), ingest.config_id('off')
        rep3 = ingest.ingest(table_pdf, 'TEST-OCR-TABLE', client=client, ocr_mode='off')
        pts = points(client, 'TEST-OCR-TABLE')
        check('Même PDF, --ocr off : retraité (pas ignoré), 0 embedding, configuration mise à jour partout',
              rep3['maintidoc_text_embedding'].startswith('calculé 0') and {p['ingest_config'] for p in pts} == {cfg_off}
              and read_current('TEST-OCR-TABLE')['ingest_config'] == cfg_off, rep3['maintidoc_text_embedding'])
        t, tb, im = extraction.parse_pdf(table_pdf.read_bytes(), table_pdf.name)
        exp = ([d['id'] for d in t + tb], [d['id'] for d in im])
        sha = extraction.sha256(table_pdf.read_bytes())
        ok_resolve = retrieval.resolve_document(client, sha, *exp) == 'TEST-OCR-TABLE'
        one = next(p for p in client.scroll(TEXT_COLLECTION, scroll_filter=doc_filter('TEST-OCR-TABLE'), limit=1)[0])
        client.set_payload(TEXT_COLLECTION, payload={'ingest_config': cfg_auto}, points=[one.id], wait=True)
        try:
            retrieval.resolve_document(client, sha, *exp)
            mixed = 'accepté'
        except retrieval.RetrievalError as exc:
            mixed = str(exc)
        ingest.ingest(table_pdf, 'TEST-OCR-TABLE', client=client, ocr_mode='off')
        check('Configurations mélangées (réindexation interrompue simulée) : recherche refusée, réparée en relançant',
              ok_resolve and 'mélangée' in mixed and retrieval.resolve_document(client, sha, *exp) == 'TEST-OCR-TABLE',
              mixed[:90])

        # --- 3. Scan synthétique : OCR, page vide, page native ; provenance de page ---
        scan_pdf = tmp / 'scan.pdf'
        make_scan_pdf(scan_pdf)
        calls['ocr'] = 0
        rep = ingest.ingest(scan_pdf, 'TEST-OCR-SCAN', client=client)
        check('Scan synthétique : OCR sur les 2 pages scannées seulement ; page 3 « blank », page 4 native',
              calls['ocr'] == 2 and rep['page_extraction'] == {'ocr': [1, 2], 'blank': [3], 'native': [4]},
              str(rep['page_extraction']))
        pts = {p['element_id']: p for p in points(client, 'TEST-OCR-SCAN')}
        ocr_ok = all(pts[f'P0{n}-TEXT']['extraction_method'] == 'ocr' and pts[f'P0{n}-TEXT']['ocr_language'] == 'fra+eng'
                     and pts[f'P0{n}-TEXT']['ocr_dpi'] == 300 and pts[f'P0{n}-TEXT']['page'] == n
                     and pts[f'P0{n}-TEXT']['ocr_traineddata_sha256'] and 'confidence' not in str(pts[f'P0{n}-TEXT'])
                     for n in (1, 2))
        check('Provenance OCR : méthode, langue, dpi, moteur, empreintes tessdata ; aucun score de confiance',
              ocr_ok and pts['P04-TEXT']['extraction_method'] == 'native' and 'P03-TEXT' not in pts)
        for n, source in enumerate(SCAN_PAGES, 1):
            got = pts[f'P0{n}-TEXT']['content']
            sm = difflib.SequenceMatcher(a=words(source), b=words(got))
            errs = [(' '.join(sm.a[i1:i2]), ' '.join(sm.b[j1:j2])) for op, i1, i2, j1, j2 in sm.get_opcodes() if op != 'equal']
            print(f'    OCR page {n} : {round(sm.ratio() * 100, 1)} % de mots identiques ; écarts (source → OCR) : {errs}')
        enc = retrieval.load_text_encoder()
        sha_scan = extraction.sha256(scan_pdf.read_bytes())
        hit_fr = retrieval.search_text(client, enc, 'Quel disque présente une pré-alerte ?', 'TEST-OCR-SCAN', sha_scan, top_k=1)
        hit_en = retrieval.search_text(client, enc, 'Which fan module must be replaced on controller B?',
                                       'TEST-OCR-SCAN', sha_scan, top_k=1)
        check('Recherche dans le texte OCR : bonne page (FR → page 1, EN → page 2), méthode ocr',
              hit_fr[0]['page'] == 1 and hit_en[0]['page'] == 2
              and hit_fr[0]['extraction_method'] == hit_en[0]['extraction_method'] == 'ocr',
              f"{hit_fr[0]['id']} / {hit_en[0]['id']}")

        # --- 4. Recherche et application : aucun OCR, aucune écriture, aucune ingestion ---
        def no_ocr(*_a, **_k):
            raise AssertionError('OCR appelé pendant la recherche')

        def forbid(*_a, **_k):
            raise AssertionError('écriture Qdrant pendant la recherche')
        saved = (pymupdf.Page.get_textpage_ocr, pymupdf.Pixmap.pdfocr_tobytes)
        pymupdf.Page.get_textpage_ocr, pymupdf.Pixmap.pdfocr_tobytes = no_ocr, no_ocr
        ro = get_client()
        for name in ('upsert', 'upload_points', 'delete', 'set_payload', 'overwrite_payload', 'delete_payload',
                     'create_collection', 'delete_collection', 'update_vectors'):
            setattr(ro, name, forbid)
        before = fingerprint(ro, 'TEST-OCR-SCAN'), fingerprint(ro, SAN)
        try:
            t, tb, im = extraction.parse_pdf(scan_pdf.read_bytes(), scan_pdf.name)   # chemin de l'application
            resolved = retrieval.resolve_document(ro, sha_scan, [d['id'] for d in t + tb], [d['id'] for d in im])
            san_sha = retrieval.current_version(SAN)
            q7 = retrieval.retrieve(ro, 'Le disque B03 a-t-il un antécédent ?', '', SAN, san_sha, text_encoder=enc)
            scan_res = retrieval.retrieve(ro, 'Quel disque présente une pré-alerte ?', '', 'TEST-OCR-SCAN', sha_scan,
                                          text_encoder=enc)
            err = None
        except Exception as exc:
            err, resolved, q7, scan_res = f'{type(exc).__name__}: {exc}', None, None, None
        finally:
            pymupdf.Page.get_textpage_ocr, pymupdf.Pixmap.pdfocr_tobytes = saved
        check('Application : document OCR résolu sans OCR à l’exécution (extraction native seulement)',
              err is None and resolved == 'TEST-OCR-SCAN', err or '')
        check('SAN B03 : P07-TAB01 dans le contexte transmis', q7 is not None
              and 'P07-TAB01-C00' in [e['id'] for e in q7['evidence']])
        check('Recherches : aucune écriture ni OCR, points inchangés',
              err is None and scan_res['evidence'] and (fingerprint(ro, 'TEST-OCR-SCAN'), fingerprint(ro, SAN)) == before)

        # --- 5. OCR indisponible / désactivé : échec explicite, rien d'indexé ---
        old_env = os.environ.get('MAINTIDOC_TESSDATA')
        empty = tmp / 'tessdata_vide'
        empty.mkdir()
        os.environ['MAINTIDOC_TESSDATA'] = str(empty)
        try:
            try:
                ingest.ingest(scan_pdf, 'TEST-OCR-NOTESS', client=client)
                msg = 'aucune erreur'
            except extraction.ExtractionError as exc:
                msg = str(exc)
            cli = subprocess.run([sys.executable, 'ingest.py', '--pdf', str(scan_pdf), '--document-id', 'TEST-OCR-NOTESS'],
                                 capture_output=True, text=True, encoding='utf-8', errors='replace',
                                 env={**os.environ, 'PYTHONIOENCODING': 'utf-8'}, cwd=Path(__file__).resolve().parent)
        finally:
            if old_env is None:
                os.environ.pop('MAINTIDOC_TESSDATA', None)
            else:
                os.environ['MAINTIDOC_TESSDATA'] = old_env
        none_indexed = client.count(TEXT_COLLECTION, count_filter=doc_filter('TEST-OCR-NOTESS'), exact=True).count == 0 \
            and read_current('TEST-OCR-NOTESS') is None
        check('OCR indisponible : échec explicite (pages 1 et 2, fichiers requis), rien d’indexé ni activé',
              '1: ' in msg and '2: ' in msg and 'fra.traineddata' in msg and 'eng.traineddata' in msg and none_indexed,
              msg[:160])
        check('CLI OCR indisponible : code 3 et message « ÉCHEC D’EXTRACTION »',
              cli.returncode == 3 and 'ÉCHEC D’EXTRACTION' in cli.stderr, f'code {cli.returncode}')
        try:
            ingest.ingest(scan_pdf, 'TEST-OCR-NOTESS', client=client, ocr_mode='off')
            msg = 'aucune erreur'
        except extraction.ExtractionError as exc:
            msg = str(exc)
        check('--ocr off sur un scan : refusé (pas de faux succès)', 'OCR désactivé' in msg
              and client.count(TEXT_COLLECTION, count_filter=doc_filter('TEST-OCR-NOTESS'), exact=True).count == 0, msg[:120])

        # --- 6. Page blanche ≠ échec d'extraction ---
        doc = pymupdf.open()
        doc.new_page()                                              # page réellement vide
        white = pymupdf.Pixmap(pymupdf.csGRAY, pymupdf.IRect(0, 0, 400, 560), 0)
        white.clear_with(255)
        pg = doc.new_page()
        pg.insert_image(pg.rect, pixmap=white)                      # « scan » d'une feuille blanche
        shapes = pymupdf.Pixmap(pymupdf.csGRAY, pymupdf.IRect(0, 0, 400, 560), 0)
        shapes.clear_with(255)
        shapes.set_rect(pymupdf.IRect(40, 40, 360, 300), (60,))
        shapes.set_rect(pymupdf.IRect(100, 350, 300, 500), (150,))
        pg3 = doc.new_page()
        pg3.insert_image(pg3.rect, pixmap=shapes)                   # image non vide, sans texte
        out = extraction.extract_pdf(doc.tobytes(), 'blank.pdf', ocr_mode='auto')
        methods = [p['extraction_method'] for p in out['pages']]
        check('Page vide et scan blanc → « blank » ; image sans texte → « ocr_no_text » (échec signalé)',
              methods == ['blank', 'blank', 'ocr_no_text'], str(methods))

        check('SAN : identifiants et vecteurs inchangés pendant les tests', fingerprint(client, SAN) == san_before)
    finally:
        extraction._ocr_page = real_ocr
        cleanup(client)
        shutil.rmtree(tmp, ignore_errors=True)
    left = sum(client.count(c, count_filter=doc_filter(d), exact=True).count
               for d in TEST_IDS for c in (TEXT_COLLECTION, IMAGE_COLLECTION))
    check('Documents TEST-OCR-* nettoyés (points et dossiers)', left == 0
          and not any((DOCUMENTS_DIR / d).exists() for d in TEST_IDS))
    print(f'\n{sum(results)} réussis, {len(results) - sum(results)} échoués')
    return 0 if all(results) else 1


if __name__ == '__main__':
    sys.exit(main())
