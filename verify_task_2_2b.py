"""Contrôles headless de la tâche 2.2b (sélection des preuves texte indépendante de la RRF). Lecture seule.

Usage : .venv\\Scripts\\python verify_task_2_2b.py
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import retrieval
from qdrant_store import IMAGE_COLLECTION, TEXT_COLLECTION, get_client
from reranker import load_reranker
from verify_task_2_1 import check, forbid, no_clip, results, snapshot

DOC = 'SAN-MAN-001'
QUESTIONS = {q['qid']: q for q in json.loads((Path(__file__).resolve().parent / 'eval' / 'questions_task_2_1.json')
                                             .read_text(encoding='utf-8'))['questions']}


def main() -> int:
    client = get_client()
    sha = retrieval.current_version(DOC)
    before = snapshot(client)
    for name in ('upsert', 'upload_points', 'delete', 'set_payload', 'overwrite_payload', 'delete_payload',
                 'create_collection', 'delete_collection', 'update_vectors'):
        setattr(client, name, forbid)
    enc, clip = retrieval.load_text_encoder(), retrieval.load_image_encoder()
    flt = retrieval.document_filter(DOC, sha)
    stored = {p.payload['chunk_id']: p.payload for p in client.scroll(TEXT_COLLECTION, scroll_filter=flt, limit=1000,
                                                                       with_payload=True)[0]}
    pages_with_images = {p.payload['page'] for p in client.scroll(IMAGE_COLLECTION, scroll_filter=flt, limit=1000,
                                                                  with_payload=True)[0]}

    def run(qid, reranker=None, **cfg):
        q = QUESTIONS[qid]
        return retrieval.retrieve(client, q['question'], q['visual_query'], DOC, sha, text_encoder=enc,
                                  image_encoder=clip, config=cfg, reranker=reranker)

    # 1. Le segment texte classé 1er survit aux bonus visuels, pour chaque question (mode par défaut).
    for qid in QUESTIONS:
        res = run(qid)
        top = res['text_hits'][0]['id']
        ev = [e['id'] for e in res['evidence']]
        check(f'{qid} : segment texte n°1 ({top}) transmis', top in ev and ev[0] == top,
              f"pages RRF {[p['page'] for p in res['pages']]} ; pages des preuves {res['evidence_pages']}")
        check(f'{qid} : preuves = segments stockés exacts, version courante, sans doublon, ordre des rangs',
              len(ev) == len(set(ev)) and all(e['document_id'] == DOC and e['document_sha256'] == sha
                                               and e['content'] == stored[e['id']]['content'][:2700]
                                               and e['element_id'] == stored[e['id']]['element_id']
                                               for e in res['evidence'] if e['type'] != 'image')
              and [e['text_rank'] for e in res['evidence'] if e['type'] != 'image']
              == sorted(e['text_rank'] for e in res['evidence'] if e['type'] != 'image'))

    # 2. Page texte seule (sans image) absente de la RRF : elle fournit quand même ses preuves (B03, défaut).
    res = run('Q7-disque')
    rrf_pages = {p['page'] for p in res['pages']}
    tab = next((e for e in res['evidence'] if e['id'] == 'P07-TAB01-C00'), None)
    check('B03 (défaut) : P07-TAB01 transmis alors que la page 7 (sans image) n’est pas dans la RRF',
          tab is not None and 7 not in rrf_pages and 7 not in pages_with_images and 7 in res['evidence_pages'],
          f"RRF {sorted(rrf_pages)} ; preuves {res['evidence_pages']}")
    check('B03 : tableau transmis entier (en-tête et lignes)', tab is not None and tab['content'] == stored['P07-TAB01-C00']['content']
          and not tab['cut'], (tab or {}).get('content', '')[:80])
    check('B03 : figure FIG-03 toujours affichée via l’association RRF',
          'FIG-03' in [d.get('figure_id') for d in res['page_images']])

    # 3. Reranker actif : le n°1 reranké (page 7) est transmis malgré les bonus visuels des autres pages.
    model, _ = load_reranker()
    res = run('Q7-disque', reranker=model, rerank=True)
    top = res['text_hits'][0]
    check('B03 (reranker) : segment reranké n°1 transmis, page hors RRF',
          res['rerank']['applied'] and res['evidence'][0]['id'] == top['id'] and top['page'] not in {p['page'] for p in res['pages']}
          and 'P07-TAB01-C00' in [e['id'] for e in res['evidence']], f"n°1 {top['id']} ; RRF {[p['page'] for p in res['pages']]}")
    del model

    # 4. Requête visuelle vide : CLIP jamais appelé ; question à figure : figure affichée.
    q = QUESTIONS['Q4-tableau']
    res = retrieval.retrieve(client, q['question'], '', DOC, sha, text_encoder=enc, image_encoder=no_clip)
    check('Requête visuelle vide : CLIP non appelé, preuves texte présentes',
          res['visual_hits'] == [] and 'ignorée' in res['visual_branch'] and 'P05-TAB01-C00' in [e['id'] for e in res['evidence']])
    res = run('Q3-workflow')
    check('Question à figure (workflow) : FIG-05 affichée', 'FIG-05' in [d.get('figure_id') for d in res['page_images']],
          str([d.get('figure_id') for d in res['page_images']]))
    res = retrieval.retrieve(client, q['question'], '', DOC, sha, text_encoder=enc, image_encoder=no_clip, max_images=1)
    check('Images transmises (max_images=1) : non décoratives, après les preuves texte',
          [e['type'] for e in res['evidence']][-1] == 'image' and all(i.get('image_role') != 'decorative' for i in res['images']))

    # 5. Filtre de version.
    q = QUESTIONS['Q7-disque']
    res = retrieval.retrieve(client, q['question'], q['visual_query'], DOC, '0' * 64, text_encoder=enc, image_encoder=clip)
    check('Autre empreinte : aucune preuve', not res['text_hits'] and not res['evidence'])

    # 6. Budget et limite (données synthétiques) : segment exclu en entier et signalé, ordre des rangs conservé.
    base = {'document_id': DOC, 'document_sha256': sha, 'modality': 'table'}
    hits = [{**base, 'id': f'X{i}', 'element_id': f'X{i}', 'page': i, 'rank': i, 'content': 'r' * n}
            for i, n in [(1, 60), (2, 80), (3, 30), (4, 10)]]
    ev, excl, used = retrieval.select_text_evidence(hits, limit=3, max_chars=100)
    check('Budget : segment trop long exclu entier, suivant admis, au-delà de la limite signalé',
          [e['id'] for e in ev] == ['X1', 'X3'] and used == 90
          and [(x['id'], x['reason'].split(' ')[0]) for x in excl] == [('X2', 'budget'), ('X4', 'au-delà')], str(excl))

    check('Qdrant inchangé (IDs, payloads, vecteurs)', snapshot(get_client()) == before, str(before))
    print(f'\n{sum(results)} réussis, {len(results) - sum(results)} échoués')
    return 0 if all(results) else 1


if __name__ == '__main__':
    sys.exit(main())
