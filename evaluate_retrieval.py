"""Évaluation de la recherche (tâche 2.1) sur un jeu fixe de questions.

Usage :
  .venv\\Scripts\\python evaluate_retrieval.py --mode baseline          # logique d'avant la tâche 2.1
  .venv\\Scripts\\python evaluate_retrieval.py --mode compare           # configurations candidates
  .venv\Scripts\python evaluate_retrieval.py --mode rerank            # tâche 2.2 : A / B / C
  .venv\Scripts\python evaluate_retrieval.py --mode evidence          # tâche 2.2b : avant/après, reranker off/on
Résultats écrits dans eval/. Évaluation de la RECHERCHE uniquement (pas de la justesse des réponses).
Lecture seule : aucune ingestion ni écriture de vecteurs.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import retrieval
from qdrant_store import get_client

EVAL_DIR = Path(__file__).resolve().parent / 'eval'
QUESTIONS = EVAL_DIR / 'questions_task_2_1.json'
TOP_PAGES, MAX_IMAGES = 3, 0   # réglages par défaut de app.py


def summarize(q, t_hits, v_hits, merged, evidence, page_images):
    pages = [m['page'] for m in merged]
    expected = q['expected_pages']
    ev_ids = [e['id'] for e in evidence]
    figs_shown = [d.get('figure_id') for d in page_images if d.get('figure_id')]
    first = next((i + 1 for i, p in enumerate(pages) if p in expected), None)
    return {
        'qid': q['qid'], 'split': q['split'], 'kind': q['kind'],
        'selected_pages': pages,
        'contributions': [{k: m.get(k) for k in ('page', 'rrf', 'sources', 'text_rank', 'image_rank')} for m in merged],
        'text_top': [(h['id'], h['page']) for h in t_hits[:5]],
        'visual_top': [(h['id'], h.get('figure_id'), h['page']) for h in v_hits],
        'evidence': ev_ids,
        'expected_pages_found': sorted(set(pages) & set(expected)),
        'expected_pages_missing': sorted(set(expected) - set(pages)),
        'first_expected_rank': first,
        'expected_evidence_missing': [e for e in q['expected_evidence'] if e not in ev_ids],
        'expected_figures_missing': [f for f in q['expected_figures'] if f not in figs_shown],
        'figures_on_selected_pages': figs_shown,
    }


def run_baseline(client, doc, sha, q, enc, clip):
    """Logique de app.py avant la tâche 2.1 : CLIP toujours appelé, poids égaux, aucune exclusion."""
    t_hits = retrieval.search_text(client, enc, q['question'], doc, sha)
    v_hits = retrieval.search_images(client, clip, q['visual_query'], doc, sha, exclude_decorative=False) \
        if 'exclude_decorative' in retrieval.search_images.__code__.co_varnames \
        else retrieval.search_images(client, clip, q['visual_query'], doc, sha)
    merged = retrieval.fuse_rrf(t_hits, v_hits)[:TOP_PAGES]
    texts, images = retrieval.get_page_records(client, doc, sha, [m['page'] for m in merged])
    evidence, _ = retrieval.build_context(merged, texts, images, max_images=MAX_IMAGES)
    return summarize(q, t_hits, v_hits, merged, evidence, images)


def run_config(client, doc, sha, q, enc, clip, config):
    res = retrieval.retrieve(client, q['question'], q['visual_query'], doc, sha, text_encoder=enc,
                             image_encoder=clip, top_pages=TOP_PAGES, max_images=MAX_IMAGES, config=config)
    out = summarize(q, res['text_hits'], res['visual_hits'], res['pages'], res['evidence'], res['page_images'])
    out['visual_branch'] = res['visual_branch']
    out['decorative_filtered'] = [d['element_id'] for d in res['decorative_excluded']]
    return out


CONFIGS = {   # mêmes limites de candidats et même constante RRF ; seuls les poids diffèrent
    'egal_1_1': {'text_weight': 1.0, 'image_weight': 1.0},
    'texte_1_0.5': {'text_weight': 1.0, 'image_weight': 0.5},
}


# Tâche 2.2 : A = réglages 2.1 exacts ; B = même réservoir élargi que C, sans reranking ; C = B + reranking.
RERANK_CONFIGS = {
    'A_2.1': {'rank_context': False},
    'B_reservoir_20': {'text_top_k': 20},
    'C_reservoir_20_rerank': {'rerank': True, 'rerank_candidates': 20},
}


def run_rerank(client, doc, sha, q, enc, clip, reranker, name, cfg):
    import time
    t0 = time.perf_counter()
    res = retrieval.retrieve(client, q['question'], q['visual_query'], doc, sha, text_encoder=enc, image_encoder=clip,
                             top_pages=TOP_PAGES, max_images=MAX_IMAGES, config=cfg, reranker=reranker)
    out = summarize(q, res['text_hits'], res['visual_hits'], res['pages'], res['evidence'], res['page_images'])
    pos = {h['id']: h for h in res['text_hits']}
    out['config'] = name
    out['search_seconds'] = round(time.perf_counter() - t0, 2)
    out['rerank'] = {k: res['rerank'][k] for k in ('requested', 'applied', 'pool', 'seconds', 'truncated', 'status')}
    out['expected_in_pool'] = {e: e in pos for e in q['expected_evidence']}
    out['expected_rank'] = {e: {'original_rank': pos[e].get('original_rank', pos[e]['rank']), 'final_rank': pos[e]['rank'],
                                'rerank_score': pos[e].get('rerank_score')} if e in pos else None
                            for e in q['expected_evidence']}
    out['text_top'] = [(h['id'], h['page'], h.get('original_rank', h['rank']),
                        round(h['rerank_score'], 3) if 'rerank_score' in h else None) for h in res['text_hits'][:6]]
    return out


# Tâche 2.2b : sélection des preuves par pages RRF (avant) ou par classement texte (après).
EVIDENCE_CONFIGS = {
    'avant_off': {'evidence_selection': 'pages'},
    'avant_on': {'evidence_selection': 'pages', 'rerank': True},
    'apres_off': {},
    'apres_on': {'rerank': True},
}


def run_evidence(client, doc, sha, q, enc, clip, reranker, cfg):
    import time
    t0 = time.perf_counter()
    res = retrieval.retrieve(client, q['question'], q['visual_query'], doc, sha, text_encoder=enc, image_encoder=clip,
                             top_pages=TOP_PAGES, max_images=MAX_IMAGES, config=cfg, reranker=reranker)
    cand = {h['id']: h['rank'] for h in res['text_hits']}
    ctx = [e['id'] for e in res['evidence']]
    figs = [d.get('figure_id') for d in res['page_images'] if d.get('figure_id')]
    return {'qid': q['qid'], 'split': q['split'], 'search_seconds': round(time.perf_counter() - t0, 2),
            'rerank_seconds': res['rerank']['seconds'] and round(res['rerank']['seconds'], 2),
            'rerank_status': res['rerank']['status'],
            'rrf_pages': [m['page'] for m in res['pages']], 'evidence_pages': res['evidence_pages'],
            'evidence': ctx, 'context_chars': res['context_chars'],
            'text_excluded': [(x['id'], x['rank'], x['reason']) for x in res['text_excluded']],
            'expected': {e: {'candidate_rank': cand.get(e), 'in_context': e in ctx} for e in q['expected_evidence']},
            'expected_missing_from_context': [e for e in q['expected_evidence'] if e not in ctx],
            'figures_displayed': figs, 'expected_figures_missing': [f for f in q['expected_figures'] if f not in figs]}


def score(rows):
    """Questions dont une page attendue est retenue, et rang moyen de la première page attendue."""
    with_exp = [r for r in rows if r.get('first_expected_rank') is not None or r['expected_pages_missing']]
    hit = sum(1 for r in with_exp if r['expected_pages_found'])
    ranks = [r['first_expected_rank'] for r in with_exp if r['first_expected_rank']]
    full = sum(1 for r in with_exp if not r['expected_pages_missing'] and not r['expected_evidence_missing'])
    return {'questions': len(with_exp), 'page_attendue_retenue': hit, 'tout_attendu_present': full,
            'rang_moyen_premiere_page_attendue': round(sum(ranks) / len(ranks), 2) if ranks else None}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--mode', choices=['baseline', 'compare', 'rerank', 'evidence'], required=True)
    args = ap.parse_args()
    spec = json.loads(QUESTIONS.read_text(encoding='utf-8'))
    doc = spec['document_id']
    sha = retrieval.current_version(doc)
    if not sha:
        print(f'{doc} n’a pas de version courante.'); return 1
    client = get_client()
    enc, clip = retrieval.load_text_encoder(), retrieval.load_image_encoder()
    if args.mode == 'baseline':
        out = {'document_id': doc, 'document_sha256': sha,
               'rows': [run_baseline(client, doc, sha, q, enc, clip) for q in spec['questions']]}
        out['score_tune'] = score([r for r in out['rows'] if r['split'] == 'tune'])
        out['score_heldout'] = score([r for r in out['rows'] if r['split'] == 'heldout'])
        path = EVAL_DIR / 'task_2_1_baseline.json'
    elif args.mode == 'evidence':
        from reranker import load_reranker
        model, load_s = load_reranker()
        out = {'document_id': doc, 'document_sha256': sha, 'rerank_load_seconds': round(load_s, 1), 'configs': {}}
        for name, cfg in EVIDENCE_CONFIGS.items():
            rows = [run_evidence(client, doc, sha, q, enc, clip, model, cfg) for q in spec['questions']]
            out['configs'][name] = {'config': cfg, 'rows': rows,
                                    'expected_in_context': sum(r['expected'][e]['in_context'] for r in rows for e in r['expected']),
                                    'expected_total': sum(len(r['expected']) for r in rows)}
        path = EVAL_DIR / 'task_2_2b_evidence.json'
    elif args.mode == 'rerank':
        from reranker import load_reranker
        model, load_s = load_reranker()
        out = {'document_id': doc, 'document_sha256': sha, 'rerank_load_seconds': round(load_s, 1), 'configs': {}}
        for name, cfg in RERANK_CONFIGS.items():
            rows = [run_rerank(client, doc, sha, q, enc, clip, model, name, cfg) for q in spec['questions']]
            out['configs'][name] = {'config': cfg, 'rows': rows,
                                    'score_tune': score([r for r in rows if r['split'] == 'tune']),
                                    'score_heldout': score([r for r in rows if r['split'] == 'heldout'])}
        lat = [r['rerank']['seconds'] for r in out['configs']['C_reservoir_20_rerank']['rows'] if r['rerank']['applied']]
        out['rerank_warm_seconds'] = {'min': round(min(lat), 2), 'max': round(max(lat), 2),
                                      'mean': round(sum(lat) / len(lat), 2)} if lat else None
        path = EVAL_DIR / 'task_2_2_rerank.json'
    else:
        out = {'document_id': doc, 'document_sha256': sha, 'configs': {}}
        for name, cfg in CONFIGS.items():
            rows = [run_config(client, doc, sha, q, enc, clip, cfg) for q in spec['questions']]
            out['configs'][name] = {'config': cfg, 'rows': rows,
                                    'score_tune': score([r for r in rows if r['split'] == 'tune']),
                                    'score_heldout': score([r for r in rows if r['split'] == 'heldout'])}
        path = EVAL_DIR / 'task_2_1_compare.json'
    path.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding='utf-8')
    print(json.dumps(out, ensure_ascii=False, indent=1)[:200], '…')
    print('écrit :', path)
    return 0


if __name__ == '__main__':
    sys.exit(main())
