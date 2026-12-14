"""Vérification de la tâche 1.3 (recherche Qdrant, sans Streamlit).

Usage : .venv\\Scripts\\python verify_retrieval.py --document-id SAN-MAN-001 --sha256 <empreinte complète>
"""
from __future__ import annotations

import argparse
import hashlib
import sys

import ingest
import retrieval
from qdrant_store import IMAGE_COLLECTION, TEXT_COLLECTION, get_client

QUESTIONS = ['Que signifie le voyant orange sur le SAN-LAB 2000 ?',
             'Comment les serveurs sont-ils raccordés aux deux fabrics ?']
VISUAL_QUERY = 'orange warning LED storage array front panel'
results = []


def check(name, ok, detail=''):
    results.append(ok)
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f' — {detail}' if detail else ''))


def snapshot(client):
    out = {}
    for col in (TEXT_COLLECTION, IMAGE_COLLECTION):
        ids = sorted(str(p.id) for p in client.scroll(col, limit=10_000, with_payload=False)[0])
        out[col] = (len(ids), hashlib.sha256('\n'.join(ids).encode()).hexdigest()[:16])
    return out


def forbid(*_args, **_kwargs):
    raise AssertionError('Appel interdit pendant la recherche (ingestion / embedding de document / écriture).')


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--document-id', required=True)
    ap.add_argument('--sha256', required=True)
    args = ap.parse_args()
    doc, sha = args.document_id, args.sha256
    client = get_client()
    before = snapshot(client)

    # Toute ingestion, tout embedding de document et toute écriture Qdrant lèvent une erreur.
    for name in ('ingest', 'embed_texts', 'embed_images', 'upsert', 'store_source'):
        setattr(ingest, name, forbid)
    for name in ('upsert', 'upload_points', 'delete', 'delete_collection', 'create_collection', 'set_payload'):
        setattr(client, name, forbid)

    text_enc, clip = retrieval.load_text_encoder(), retrieval.load_image_encoder()

    # 1. Comparaison avec la requête de verify_ingest.py (mêmes requête, filtre, top-k = 3).
    q = QUESTIONS[0]
    ref_t = client.query_points(TEXT_COLLECTION, query=text_enc.get_query_embedding(q),
                                query_filter=ingest.document_filter(doc, sha), limit=3, with_payload=True).points
    ref_i = client.query_points(IMAGE_COLLECTION, query=retrieval.embed_visual_query(clip, VISUAL_QUERY),
                                query_filter=ingest.document_filter(doc, sha), limit=3, with_payload=True).points
    new_t = retrieval.search_text(client, text_enc, q, doc, sha, top_k=3)
    new_i = retrieval.search_images(client, clip, VISUAL_QUERY, doc, sha, top_k=3)
    check('Texte : mêmes IDs et rangs que verify_ingest.py',
          [p.payload['chunk_id'] for p in ref_t] == [h['id'] for h in new_t], str([h['id'] for h in new_t]))
    check('Images : mêmes IDs et rangs que verify_ingest.py',
          [p.payload['element_id'] for p in ref_i] == [h['id'] for h in new_i], str([h['id'] for h in new_i]))

    # 2. Questions d'exemple (top-k de app.py : 8 texte, 6 images), répétées 3 fois.
    for question in QUESTIONS:
        for _ in range(3):
            hits = retrieval.search_text(client, text_enc, question, doc, sha)
        print(f'\nQuestion : {question}')
        for h in hits[:4]:
            print(f"  #{h['rank']} {h['score']:.3f} {h['id']} p.{h['page']} {h['modality']} "
                  f"{' '.join(h['content'].split())[:90]!r}")
    for h in retrieval.search_images(client, clip, VISUAL_QUERY, doc, sha)[:3]:
        print(f"  image #{h['rank']} {h['score']:.3f} {h['id']} {h.get('figure_id')} p.{h['page']} {h['image_path']}")
    texts, imgs = retrieval.get_page_records(client, doc, sha, [2, 5])
    check('Lecture des pages retenues depuis Qdrant',
          len({t['chunk_id'] for t in texts}) == len(texts) and {t['page'] for t in texts} == {2, 5}
          and all(t['document_sha256'] == sha for t in texts + imgs),
          f"{[t['chunk_id'] for t in texts]} + {[i['element_id'] for i in imgs]}")
    check('Fichiers image lisibles', all(retrieval.read_image(i) for i in imgs))

    # 3. Isolation par version et filtres obligatoires.
    other = '0' * 64
    check('Autre empreinte : aucun résultat', retrieval.search_text(client, text_enc, q, doc, other) == []
          and retrieval.search_images(client, clip, VISUAL_QUERY, doc, other) == [])
    try:
        retrieval.resolve_document(client, other, [], [])
        check('Autre empreinte : version non résolue', False)
    except retrieval.RetrievalError as exc:
        check('Autre empreinte : version non résolue', True, str(exc))
    for bad_doc, bad_sha in [('', sha), (doc, sha[:16])]:
        try:
            retrieval.document_filter(bad_doc, bad_sha)
            check('Filtre incomplet refusé', False)
        except ValueError:
            check('Filtre incomplet refusé', True, f'document_id={bad_doc!r}, sha256={bad_sha[:16]!r}')
    try:
        retrieval.read_image({'element_id': 'X', 'image_path': 'data/documents/absent.png'})
        check('Image manquante signalée', False)
    except retrieval.RetrievalError as exc:
        check('Image manquante signalée', True, str(exc))

    # 4. Qdrant indisponible : erreur explicite, pas de repli.
    try:
        retrieval.search_text(get_client('http://localhost:6399', timeout=2), text_enc, q, doc, sha)
        check('Qdrant indisponible : erreur explicite', False, 'aucune erreur')
    except retrieval.RetrievalError as exc:
        check('Qdrant indisponible : erreur explicite', True, str(exc)[:140])

    after = snapshot(get_client())
    check('Points inchangés après les recherches', before == after, str(after))
    print(f'\n{sum(results)} réussis, {len(results) - sum(results)} échoués')
    return 0 if all(results) else 1


if __name__ == '__main__':
    sys.exit(main())
