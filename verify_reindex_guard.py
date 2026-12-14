"""Garde de réindexation sur place (tâche 2.3) : un lecteur n'obtient jamais de preuves mélangées.

Document jetable TEST-REINDEX uniquement (nettoyé à la fin). Vecteurs et encodeur de requête factices et
déterministes : aucun modèle chargé. La réindexation « même PDF, autre réglage OCR » réécrit chaque payload
sur place, ce qui produit un vrai état mixte dans Qdrant pendant l'écriture.

Usage : .venv\\Scripts\\python verify_reindex_guard.py
"""
from __future__ import annotations

import hashlib
import shutil
import sys
import tempfile
import threading
from pathlib import Path

import numpy as np
import pymupdf
from qdrant_client.models import FieldCondition, Filter, FilterSelector, MatchValue

import extraction
import ingest
import retrieval
from qdrant_store import IMAGE_COLLECTION, TEXT_COLLECTION, TEXT_DIM, get_client
from versions import DOCUMENTS_DIR, read_current

DOC = 'TEST-REINDEX'
results = []


def check(name, ok, detail=''):
    results.append(bool(ok))
    print(f"[{'OK' if ok else 'ÉCHEC'}] {name}" + (f' — {detail}' if detail else ''))


def fake_vec(text: str) -> np.ndarray:
    v = np.random.default_rng(int(hashlib.sha256(text.encode()).hexdigest()[:8], 16)).standard_normal(TEXT_DIM)
    return (v / np.linalg.norm(v)).astype(np.float32)


class FakeEncoder:
    def get_query_embedding(self, q):
        return fake_vec(q).tolist()


def flt():
    return Filter(must=[FieldCondition(key='document_id', match=MatchValue(value=DOC))])


def configs(client):
    pts = client.scroll(TEXT_COLLECTION, scroll_filter=flt(), limit=1000, with_payload=['ingest_config'])[0]
    return [p.payload['ingest_config'] for p in pts]


def cleanup(client):
    for col in (TEXT_COLLECTION, IMAGE_COLLECTION):
        client.delete(col, points_selector=FilterSelector(filter=flt()), wait=True)
    shutil.rmtree(DOCUMENTS_DIR / DOC, ignore_errors=True)


def refused(fn, *a, **kw):
    try:
        fn(*a, **kw)
        return ''
    except retrieval.RetrievalError as exc:
        return str(exc)


def main() -> int:
    ingest.embed_texts = lambda records: np.stack([fake_vec(r['embed_text']) for r in records])
    client = get_client()
    cleanup(client)
    tmp = Path(tempfile.mkdtemp(prefix='maintidoc_reindex_'))
    pdf = tmp / 'reindex.pdf'
    doc = pymupdf.open()
    for n in range(1, 4):
        doc.new_page().insert_textbox(pymupdf.Rect(50, 50, 550, 400), f'Page {n} : procedure de test {n}, '
                                      f'code TST-{n:03d}, verifier le module {n}.', fontsize=11)
    doc.save(pdf)
    data = pdf.read_bytes()
    sha = hashlib.sha256(data).hexdigest()
    texts, tables, images = extraction.parse_pdf(data, pdf.name)
    exp_t, exp_i = [d['id'] for d in [*texts, *tables]], [d['id'] for d in images]
    enc = FakeEncoder()

    def search(c=client):
        return retrieval.retrieve(c, 'procedure de test', '', DOC, sha, text_encoder=enc)

    try:
        ingest.ingest(pdf, DOC, ocr_mode='auto')
        base = search()
        check('Version initiale : résolue et interrogeable',
              retrieval.resolve_document(client, sha, exp_t, exp_i) == DOC and len(base['evidence']) == 3)

        # 1. Pendant la réindexation (après la 1re réécriture : Qdrant réellement mixte), tout lecteur refuse.
        seen = {}
        writer = get_client()
        real_overwrite = writer.overwrite_payload

        def overwrite_then_read(*a, **kw):
            real_overwrite(*a, **kw)
            if not seen:
                seen['configs'] = set(configs(client))
                seen['retrieve'] = refused(search)
                seen['resolve'] = refused(retrieval.resolve_document, client, sha, exp_t, exp_i)
                seen['generation'] = refused(retrieval.check_unchanged, DOC, base['state'])
        writer.overwrite_payload = overwrite_then_read
        ingest.ingest(pdf, DOC, client=writer, ocr_mode='off')
        check('Pendant la réindexation : Qdrant réellement mixte (2 réglages)', len(seen['configs']) == 2,
              str(seen['configs']))
        check('Pendant la réindexation : recherche refusée', 'réindexation' in seen['retrieve'], seen['retrieve'][:90])
        check('Pendant la réindexation : resolve_document refusé', 'réindexation' in seen['resolve'])
        check('Pendant la réindexation : génération d’une session déjà ouverte refusée',
              'réindexation' in seen['generation'])
        after = search()
        cur = read_current(DOC)
        check('Après succès : lisible, un seul réglage, révision incrémentée, sans état de réindexation',
              'state' not in cur and cur['revision'] > base['state'][1] and len(set(configs(client))) == 1
              and retrieval.resolve_document(client, sha, exp_t, exp_i) == DOC, f"révision {cur['revision']}")
        check('Après succès : ancienne session ouverte (révision précédente) refusée à la génération',
              'modifié pendant' in refused(retrieval.check_unchanged, DOC, base['state']))

        # 2. Course vérification/écriture : le lecteur passe la vérification initiale, puis l'écrivain démarre et
        #    réécrit une partie des points pendant que le lecteur lit Qdrant.
        mixed, release, box = threading.Event(), threading.Event(), {}
        writer = get_client()
        real_overwrite = writer.overwrite_payload

        def overwrite_and_pause(*a, **kw):
            real_overwrite(*a, **kw)
            if not mixed.is_set():
                mixed.set()
                release.wait(60)
        writer.overwrite_payload = overwrite_and_pause

        def run_writer():
            try:
                box['report'] = ingest.ingest(pdf, DOC, client=writer, ocr_mode='auto')
            except Exception as exc:
                box['error'] = exc
        real_search_text = retrieval.search_text

        def search_text_during_write(*a, **kw):
            t = threading.Thread(target=run_writer)
            box['thread'] = t
            t.start()
            mixed.wait(60)
            box['configs_at_read'] = set(configs(client))
            return real_search_text(*a, **kw)
        retrieval.search_text = search_text_during_write
        try:
            msg = refused(search)
        finally:
            retrieval.search_text = real_search_text
            release.set()
            box['thread'].join(120)
        check('Course : le lecteur a lu Qdrant pendant un état mixte', len(box['configs_at_read']) == 2,
              str(box['configs_at_read']))
        check('Course : résultats écartés après lecture (aucune preuve mélangée renvoyée)', bool(msg), msg[:90])
        check('Course : la réindexation se termine ensuite normalement', 'error' not in box and 'report' in box,
              str(box.get('error', '')))
        check('Course : lecture suivante cohérente', len(set(configs(client))) == 1 and bool(search()['evidence']))

        # 3. Réindexation interrompue après une écriture partielle : refus jusqu'à une reprise réussie.
        writer = get_client()
        real_overwrite = writer.overwrite_payload
        calls = []

        def overwrite_then_crash(*a, **kw):
            if calls:
                raise RuntimeError('interruption simulée')
            calls.append(1)
            real_overwrite(*a, **kw)
        writer.overwrite_payload = overwrite_then_crash
        try:
            ingest.ingest(pdf, DOC, client=writer, ocr_mode='off')
            crashed = ''
        except RuntimeError as exc:
            crashed = str(exc)
        cur = read_current(DOC)
        check('Interruption : état mixte laissé dans Qdrant, current.json marqué reindexing, verrou libéré',
              crashed and len(set(configs(client))) == 2 and cur.get('state') == 'reindexing'
              and not (DOCUMENTS_DIR / DOC / '.ingest.lock').exists(), crashed)
        check('Interruption : recherche et résolution refusées',
              'interrompue' in refused(search) and 'réindexation' in refused(retrieval.resolve_document, client, sha,
                                                                               exp_t, exp_i))
        ingest.ingest(pdf, DOC, ocr_mode='off')
        cur = read_current(DOC)
        check('Reprise réussie : état validé restauré, lecture autorisée',
              'state' not in cur and len(set(configs(client))) == 1 and bool(search()['evidence'])
              and retrieval.resolve_document(client, sha, exp_t, exp_i) == DOC)
    finally:
        cleanup(client)
        shutil.rmtree(tmp, ignore_errors=True)
    check('Document TEST-REINDEX nettoyé', not configs(client) and not (DOCUMENTS_DIR / DOC).exists())
    print(f'\n{sum(results)} réussis, {len(results) - sum(results)} échoués')
    return 0 if all(results) else 1


if __name__ == '__main__':
    sys.exit(main())
