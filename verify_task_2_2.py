"""Contrôles headless de la tâche 2.2 (reranking texte/tableau). Lecture seule sur Qdrant.

Usage : .venv\\Scripts\\python verify_task_2_2.py
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import psutil

import retrieval
from qdrant_store import TEXT_COLLECTION, get_client
from reranker import load_reranker
from verify_task_2_1 import check, forbid, results, snapshot

DOC = 'SAN-MAN-001'
QUESTIONS = {q['qid']: q for q in json.loads((Path(__file__).resolve().parent / 'eval' / 'questions_task_2_1.json')
                                             .read_text(encoding='utf-8'))['questions']}


def never():
    raise AssertionError('reranker chargé alors qu’il est désactivé')


def broken():
    raise RuntimeError('panne simulée du chargement')


def main() -> int:
    proc = psutil.Process()
    client = get_client()
    sha = retrieval.current_version(DOC)
    before = snapshot(client)
    for name in ('upsert', 'upload_points', 'delete', 'set_payload', 'overwrite_payload', 'delete_payload',
                 'create_collection', 'delete_collection', 'update_vectors'):
        setattr(client, name, forbid)
    enc, clip = retrieval.load_text_encoder(), retrieval.load_image_encoder()
    rss_two = proc.memory_info().rss
    model, load_s = load_reranker()
    rss_three = proc.memory_info().rss
    print(f'Chargement reranker : {load_s:.1f} s ; RSS {rss_two / 2**30:.2f} → {rss_three / 2**30:.2f} Gio')
    q = QUESTIONS['Q7-disque']
    args = (client, q['question'], q['visual_query'], DOC, sha)

    # 1. Désactivé : ordre BGE-M3 de la tâche 2.1, reranker jamais chargé.
    off = retrieval.retrieve(*args, text_encoder=enc, image_encoder=clip, reranker=never)
    check('Désactivé : 8 candidats, ordre BGE-M3, reranker non chargé',
          not off['rerank']['applied'] and len(off['text_hits']) == 8
          and all('rerank_score' not in h for h in off['text_hits']), off['rerank']['status'])

    # 2. Activé : réservoir 20 (ici tout le document), rangs initial et final, scores présents.
    t0 = time.perf_counter()
    on = retrieval.retrieve(*args, text_encoder=enc, image_encoder=clip, config={'rerank': True}, reranker=model)
    total = time.perf_counter() - t0
    hits = on['text_hits']
    check('Activé : reranking appliqué, rangs 1..n, rang initial et score conservés',
          on['rerank']['applied'] and [h['rank'] for h in hits] == list(range(1, len(hits) + 1))
          and sorted(h['original_rank'] for h in hits) == list(range(1, len(hits) + 1))
          and all(isinstance(h['rerank_score'], float) for h in hits),
          f"{on['rerank']['status']} ; recherche complète {total:.1f} s")
    scores = [h['rerank_score'] for h in hits]
    check('Activé : ordre final = scores décroissants', scores == sorted(scores, reverse=True))

    # 3. Contenu évalué = contenu Qdrant réel ; tableaux avec en-tête et lignes ; troncature signalée.
    stored = {p.payload['chunk_id']: p.payload['content'] for p in client.scroll(
        TEXT_COLLECTION, scroll_filter=retrieval.document_filter(DOC, sha), limit=1000, with_payload=True)[0]}
    tables = [h for h in hits if h['modality'] == 'table']
    check('Paires (question, contenu stocké complet) ; tableaux multi-lignes avec séparateurs',
          all(h['content'] == stored[h['id']] for h in hits)
          and all(h['content'].count('\n') >= 1 and ' | ' in h['content'] for h in tables),
          f"{len(tables)} tableaux ; jetons max {max(h['tokens'] for h in hits)} ; tronqués {on['rerank']['truncated']}")

    # 4. Échec : repli étiqueté, identique au mode désactivé, jamais présenté comme réussi.
    fail = retrieval.retrieve(*args, text_encoder=enc, image_encoder=clip, config={'rerank': True}, reranker=broken)
    check('Échec du chargement : repli étiqueté sur l’ordre 2.1, non signalé comme réussi',
          not fail['rerank']['applied'] and fail['rerank']['status'].startswith('ÉCHEC')
          and [h['id'] for h in fail['text_hits']] == [h['id'] for h in off['text_hits']]
          and [p['page'] for p in fail['pages']] == [p['page'] for p in off['pages']], fail['rerank']['status'])

    # 5. Provenance et filtre de version.
    check('Preuves uniques, document et version courante',
          all(len({e['id'] for e in r['evidence']}) == len(r['evidence'])
              and all(e['document_id'] == DOC and e['document_sha256'] == sha for e in r['evidence']) for r in (on, off)))
    other = retrieval.retrieve(client, q['question'], q['visual_query'], DOC, '0' * 64, text_encoder=enc,
                               image_encoder=clip, config={'rerank': True}, reranker=model)
    check('Autre empreinte, reranker actif : aucun résultat', not other['text_hits'] and not other['evidence'])

    # 6. Contexte : un segment bien classé n'est pas évincé par l'ordre de stockage.
    base = {'document_id': DOC, 'document_sha256': sha}
    pages = [{**base, 'page': 1}, {**base, 'page': 2}]
    recs = [{**base, 'page': 1, 'chunk_id': 'P01-A', 'element_id': 'P01-A', 'modality': 'text', 'content': 'a' * 60},
            {**base, 'page': 1, 'chunk_id': 'P01-B', 'element_id': 'P01-B', 'modality': 'table', 'content': 'b' * 60},
            {**base, 'page': 2, 'chunk_id': 'P02-C', 'element_id': 'P02-C', 'modality': 'table', 'content': 'c' * 60}]
    ev, _ = retrieval.build_context(pages, recs, [], max_images=0, max_chars=100, text_ranks={'P02-C': 1, 'P01-B': 2})
    old, _ = retrieval.build_context(pages, recs, [], max_images=0, max_chars=100)
    check('Budget de contexte : passage classé 1 conservé, ordre de stockage seulement après',
          [e['id'] for e in ev] == ['P02-C', 'P01-B'] and [e['id'] for e in old] == ['P01-A', 'P01-B'],
          f"classé {[e['id'] for e in ev]} / stockage {[e['id'] for e in old]}")

    # 7. Aucune écriture.
    check('Qdrant inchangé (IDs, payloads, vecteurs)', snapshot(get_client()) == before, str(before))
    print(f'RSS pic de processus (Windows) : {proc.memory_info().peak_wset / 2**30:.2f} Gio')
    print(f'\n{sum(results)} réussis, {len(results) - sum(results)} échoués')
    return 0 if all(results) else 1


if __name__ == '__main__':
    sys.exit(main())
