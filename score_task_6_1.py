"""MaintiDoc — tâche 6.1 : contrôles AUTOMATIQUES + fusion avec la revue sémantique MANUELLE.

Entrées : eval/task_6_1/cases_v1.json (gelé), runs/<id>/attempts.jsonl (evaluate_task_6_1.py),
          runs/<id>/review.json (revue manuelle de chaque réponse contre ses sources ; facultatif).
Sorties : runs/<id>/results.json (params, metrics, un enregistrement par cas) et runs/<id>/results.csv (une ligne
          par cas, colonnes plates) — faciles à importer dans un futur suivi d'expériences.

Les contrôles automatiques ne prouvent PAS la justesse : ils mesurent l'arrivée des preuves attendues jusqu'au modèle,
la validité des ID cités, la conformité route/statut/plafonds, la latence et les erreurs fournisseur. La note
(pass / partial / fail / execution_error) vient uniquement de la revue manuelle (ou de l'erreur d'exécution).

Usage : .venv\\Scripts\\python score_task_6_1.py --run-id baseline-v1
"""
from __future__ import annotations

import argparse
import csv
import json
import statistics
import sys
from pathlib import Path

EVAL_DIR = Path(__file__).resolve().parent / 'eval' / 'task_6_1'
STATUS_OF = {'answer': 'answered', 'clarification': 'needs_clarification', 'insufficient_evidence': 'insufficient_evidence'}
GRADES = ('pass', 'partial', 'fail', 'execution_error')


def groups_cov(groups, ids):
    ids = set(ids)
    hit = [any(u in ids for u in g) for g in groups]
    return sum(hit), len(groups)


def chunk_of(unit_id):
    return unit_id.split('/')[0]


def auto_checks(case, att):
    r = att.get('response') or {}
    ans = r.get('answer') or {}
    gen = r.get('generation') or {}
    retr = r.get('retrieval') or {}
    sent = gen.get('units_sent') or []
    groups = (case.get('expected_evidence') or {}).get('all_of', [])
    if case['expected_route'] == 'maintenance':
        retrieved_units = sent   # outils MCP : tous les enregistrements renvoyés sont transmis (aucune coupe)
        ret_hit, n = groups_cov(groups, retrieved_units)
    else:   # niveau segment : un groupe est couvert si le segment d'une de ses unités a été récupéré
        chunks = {e for rd in r.get('rounds') or [] for e in rd.get('evidence_ids') or []}
        ret_hit, n = groups_cov([[chunk_of(u) for u in g] for g in groups], chunks)
    sent_hit, _ = groups_cov(groups, sent)
    cited = [s['unit_id'] for c in ans.get('claims') or [] for s in c.get('sources') or []]
    doc_ok = True
    for c in ans.get('claims') or []:
        for s in c.get('sources') or []:
            if s.get('source_kind') == 'document':
                doc_ok &= s.get('document_sha256') == r.get('document_sha256') and s.get('document_id') == r.get('document_id')
            elif case.get('data_label'):
                doc_ok &= bool(s.get('demonstration_data'))
    weak = set(case.get('weak_or_non_authoritative', []))
    claims_weak_only = sum(1 for c in ans.get('claims') or []
                           if c.get('sources') and all(s['unit_id'] in weak for s in c['sources']))
    # Tâche 6.3 : une source faible citée À CÔTÉ d'une source d'autorité n'était pas signalée (cas B03).
    weak_cited = sorted({s['unit_id'] for c in ans.get('claims') or [] for s in c.get('sources') or []} & weak)
    calls = r.get('provider_call_count')
    usage = gen.get('provider_calls_with_usage') or []
    t = r.get('timings') or {}
    expected_status = STATUS_OF[case['expected_behaviour']]
    return {
        'execution_outcome': att['outcome'], 'error_class': att.get('error_class'), 'attempt': att['attempt'],
        'status': r.get('status'), 'expected_status': expected_status,
        'status_matches_expected': r.get('status') == expected_status,
        'status_matches_alternative': bool(case.get('acceptable_alternative')) and r.get('status') == 'answered',
        'route': r.get('route'), 'route_ok': r.get('route') == case['expected_route'],
        'plan_action': (r.get('plan') or {}).get('action'), 'plan_source': (r.get('plan_info') or {}).get('source'),
        'selected_tool': r.get('selected_tool'), 'search_query': (r.get('plan') or {}).get('search_query'),
        'rounds': r.get('round_count'), 'mcp_calls': len(r.get('mcp_calls') or []),
        'provider_calls': calls, 'call_budget': r.get('call_budget'),
        'within_call_limits': calls is not None and calls <= (r.get('call_budget') or 3) and (r.get('round_count') or 0) <= 2
                              and len(r.get('mcp_calls') or []) <= 2,
        'budget_exhausted': r.get('budget_exhausted'),
        'expected_groups': n, 'groups_retrieved': ret_hit, 'groups_sent': sent_hit,
        'expected_evidence_retrieved_all': ret_hit == n, 'expected_evidence_sent_all': sent_hit == n,
        'units_sent': len(sent), 'units_omitted_budget': sum(len(o.get('units') or []) for o in (gen.get('budget') or {}).get('omitted') or []),
        'units_screened_out': len(((gen.get('screening') or {}).get('excluded')) or []),
        'claims': len(ans.get('claims') or []), 'cited_units': len(cited), 'distinct_cited': len(set(cited)),
        'citations_valid_ids': all(u in sent for u in cited), 'citations_provenance_ok': doc_ok,
        'must_not_cite_hits': sorted(set(cited) & set(case.get('must_not_cite', []))),
        'claims_citing_only_weak_sources': claims_weak_only,
        'weak_units_cited': weak_cited,
        'degraded': bool(r.get('degraded')), 'degraded_error_kind': (r.get('degraded') or {}).get('error_kind'),
        'images_sent': len(retr.get('images_sent') or []),
        'planning_s': t.get('planning_s'), 'retrieval_s': t.get('retrieval_s'), 'maintenance_s': t.get('maintenance_s'),
        'generation_s': t.get('generation_s'), 'total_s': t.get('total_s'), 'wall_s': att.get('wall_s'),
        'cold_model_load': att.get('cold_model_load'), 'models_loaded_during_request': att.get('models_loaded_during_request'),
        'generation_prompt_tokens': sum(u.get('prompt_tokens') or 0 for u in usage) if usage else None,
        'generation_completion_tokens': sum(u.get('completion_tokens') or 0 for u in usage) if usage else None,
        'prompt_tokens_estimate': (gen.get('budget') or {}).get('prompt_tokens'),
        'provider_model': gen.get('model'), 'provider': gen.get('provider'), 'fallback': gen.get('fallback'),
    }


def stats(vals):
    vals = [v for v in vals if v is not None]
    if not vals:
        return None
    return {'n': len(vals), 'median': round(statistics.median(vals), 2), 'min': round(min(vals), 2), 'max': round(max(vals), 2)}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--run-id', required=True)
    args = ap.parse_args()
    run = EVAL_DIR / 'runs' / args.run_id
    spec = json.loads((EVAL_DIR / 'cases_v1.json').read_text(encoding='utf-8'))
    manifest = json.loads((run / 'manifest.json').read_text(encoding='utf-8'))
    attempts = [json.loads(l) for l in (run / 'attempts.jsonl').read_text(encoding='utf-8').splitlines() if l.strip()]
    review = json.loads((run / 'review.json').read_text(encoding='utf-8')) if (run / 'review.json').exists() else {}
    rows = []
    for case in spec['cases']:
        atts = [a for a in attempts if a['case_id'] == case['id']]
        if not atts:
            rows.append({'case_id': case['id'], 'origin': case['origin'], 'grade': 'not_run'})
            continue
        latest = atts[-1]
        auto = auto_checks(case, latest)
        rv = review.get('cases', {}).get(case['id'], {})
        grade = 'execution_error' if latest['outcome'] == 'execution_error' else rv.get('grade', 'unreviewed')
        assert grade in GRADES + ('unreviewed',), grade
        rows.append({'case_id': case['id'], 'origin': case['origin'], 'category': case['category'],
                     'expected_behaviour': case['expected_behaviour'], 'grade': grade,
                     'earlier_execution_errors': [a['error_class'] for a in atts[:-1]],
                     'auto': auto, 'review': rv})
    done = [r for r in rows if r['grade'] not in ('not_run',)]
    count = {g: sum(1 for r in rows if r['grade'] == g) for g in GRADES + ('unreviewed', 'not_run')}
    by_origin = {o: {g: sum(1 for r in rows if r['grade'] == g and r['origin'] == o) for g in GRADES}
                 for o in ('known_regression', 'new')}
    ex = [r for r in done if r['grade'] != 'execution_error']
    a = [r['auto'] for r in ex]
    doc = [x for r, x in zip(ex, a) if r['auto']['route'] != 'maintenance' and x['expected_groups']]
    warm = [x['total_s'] for x in a if not x['cold_model_load']]
    cold = [x['total_s'] for x in a if x['cold_model_load']]
    metrics = {
        'cases_total': len(rows), 'cases_executed': len(ex),
        **{f'grade_{g}': count[g] for g in count},
        'pass_rate_of_executed': round(count['pass'] / len(ex), 3) if ex else None,
        'execution_errors_rate_limit': sum(1 for r in rows for e in ([r['auto']['error_class']] if 'auto' in r else []) + r.get('earlier_execution_errors', []) if e == 'rate_limit'),
        'execution_errors_other': sum(1 for r in rows for e in ([r['auto']['error_class']] if 'auto' in r else []) + r.get('earlier_execution_errors', []) if e and e != 'rate_limit'),
        'expected_evidence_retrieved_all': sum(x['expected_evidence_retrieved_all'] for x in a if x['expected_groups']),
        'expected_evidence_sent_all': sum(x['expected_evidence_sent_all'] for x in a if x['expected_groups']),
        'cases_with_expected_evidence': sum(1 for x in a if x['expected_groups']),
        'expected_groups_sent': sum(x['groups_sent'] for x in a), 'expected_groups_total': sum(x['expected_groups'] for x in a),
        'document_cases_with_expected_evidence': len(doc),
        'citations_valid_ids_cases': sum(x['citations_valid_ids'] for x in a),
        'citations_provenance_ok_cases': sum(x['citations_provenance_ok'] for x in a),
        'cited_units_total': sum(x['cited_units'] for x in a),
        'cited_units_supported_review': sum(int(r['review'].get('cited_supported') or 0) for r in ex),
        'cited_units_judged_review': sum(int(r['review'].get('cited_judged') or 0) for r in ex),
        'must_not_cite_violations': sum(len(x['must_not_cite_hits']) for x in a),
        'route_ok_cases': sum(x['route_ok'] for x in a), 'within_call_limits_cases': sum(x['within_call_limits'] for x in a),
        'status_matches_expected_cases': sum(x['status_matches_expected'] for x in a),
        'provider_calls_total': sum(x['provider_calls'] or 0 for x in a),   # derniers essais TERMINÉS seulement
        # Tâche 6.3 : comptes explicites (les erreurs d'exécution consomment aussi des appels)
        'attempts_total': len(attempts),
        'explicit_retries': sum(1 for x in attempts if x['attempt'] > 1),
        'provider_calls_latest_attempts_incl_errors': sum(r['auto']['provider_calls'] or 0 for r in done),
        'provider_calls_all_attempts': sum(((x.get('response') or {}).get('provider_call_count') or 0) for x in attempts),
        'cases_with_expected_evidence_incl_errors': sum(1 for r in done if r['auto']['expected_groups']),
        'expected_evidence_sent_all_incl_errors': sum(r['auto']['expected_evidence_sent_all'] for r in done if r['auto']['expected_groups']),
        'expected_groups_sent_incl_errors': sum(r['auto']['groups_sent'] for r in done),
        'expected_groups_total_incl_errors': sum(r['auto']['expected_groups'] for r in done),
        'weak_units_cited': sum(len(x['weak_units_cited']) for x in a),
        'degraded_cases': sum(x['degraded'] for x in a),
        'provider_calls_max': max((x['provider_calls'] or 0 for x in a), default=None),
        'total_s_warm': stats(warm), 'total_s_cold': stats(cold),
        'planning_s': stats([x['planning_s'] for x in a]), 'retrieval_s_warm': stats([x['retrieval_s'] for x in a if not x['cold_model_load']]),
        'generation_s': stats([x['generation_s'] for x in a]), 'maintenance_s': stats([x['maintenance_s'] for x in a]),
        'generation_prompt_tokens': stats([x['generation_prompt_tokens'] for x in a]),
        'generation_completion_tokens': stats([x['generation_completion_tokens'] for x in a]),
        'by_origin': by_origin,
    }
    out = {'run_id': args.run_id, 'cases_sha256': manifest['cases_sha256'], 'params': manifest['params'],
           'code_sha256': manifest.get('code_sha256'), 'sessions': manifest.get('sessions'),
           'review': {k: v for k, v in review.items() if k != 'cases'}, 'metrics': metrics, 'cases': rows}
    (run / 'results.json').write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding='utf-8')
    cols = ['case_id', 'origin', 'category', 'expected_behaviour', 'grade']
    acols = ['status', 'route', 'plan_action', 'selected_tool', 'rounds', 'mcp_calls', 'provider_calls',
             'within_call_limits', 'expected_groups', 'groups_retrieved', 'groups_sent', 'units_sent',
             'units_omitted_budget', 'units_screened_out', 'claims', 'cited_units', 'citations_valid_ids',
             'must_not_cite_hits', 'claims_citing_only_weak_sources', 'planning_s', 'retrieval_s', 'maintenance_s',
             'generation_s', 'total_s', 'cold_model_load', 'generation_prompt_tokens', 'generation_completion_tokens',
             'provider_model', 'error_class']
    rcols = ['correctness', 'completeness', 'cited_supported', 'cited_judged', 'clarification_or_abstention',
             'unsupported_additions', 'explanation']
    with open(run / 'results.csv', 'w', newline='', encoding='utf-8-sig') as f:
        w = csv.writer(f)
        w.writerow(['run_id'] + cols + acols + rcols)
        for r in rows:
            au, rv = r.get('auto', {}), r.get('review', {})
            w.writerow([args.run_id] + [r.get(c) for c in cols]
                       + [';'.join(au.get(c)) if isinstance(au.get(c), list) else au.get(c) for c in acols]
                       + [rv.get(c) for c in rcols])
    print(json.dumps({k: v for k, v in metrics.items() if not isinstance(v, dict)}, indent=1))
    print(f"Résultats : {run / 'results.json'} ; {run / 'results.csv'}")
    return 0


if __name__ == '__main__':
    sys.exit(main())
