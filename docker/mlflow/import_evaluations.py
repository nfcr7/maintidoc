"""MaintiDoc — tâche 7.2 : import EXPLICITE des évaluations enregistrées (eval/task_6_1/runs/<run_id>) dans MLflow.

Aucun appel Groq, aucune réévaluation : seuls les fichiers déjà enregistrés sont lus (montés en lecture seule).
Exécuté dans l'image MLflow (pas dans le backend) :
    docker compose --profile tracking run --rm mlflow-import                 # toutes les exécutions notées
    docker compose --profile tracking run --rm mlflow-import --run-id after-6-4-targeted
    docker compose --profile tracking run --rm mlflow-import --dry-run       # rien n'est écrit

Ce qui est enregistré (liste BLANCHE de champs, voir ALLOW_*) :
- paramètres : modèle, fournisseur et réglages pertinents ; empreintes du code ; empreinte du jeu de cas figé ;
- étiquettes : identité de la source, empreinte d'import, portée (full_benchmark / targeted_subset), cas évalués ;
- métriques : comptes pass/partial/fail/erreur, cas dégradés, couverture des preuves et appui des citations AVEC
  leurs dénominateurs, appels fournisseur sur toutes les tentatives, latences et jetons disponibles.
  Une valeur indisponible est ABSENTE (listée dans l'étiquette metrics.unavailable), jamais convertie en 0.
- artefacts : manifeste d'évaluation assaini, résultats par cas assainis, tentatives (erreurs et relances visibles).
Jamais : questions, prompts, extraits PDF, commentaires libres de relecture, requêtes de recherche, détails d'erreur
HTTP bruts, identifiants, jetons, comptes, environnement ou configuration complète.

Idempotence : identité = run_id source ; empreinte = SHA-256 du contenu assaini importé. Même identité + même
empreinte → rien n'est créé. Même identité + empreinte différente (résultats modifiés, relecture changée) → NOUVELLE
exécution MLflow « révision n » ; l'ancienne est conservée et marquée superseded_by_fingerprint (jamais écrasée).
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import os
import re
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

IMPORTER_VERSION = '1'
EXPERIMENTS = {'full_benchmark': 'maintidoc-eval · full benchmark (16 cases)',
               'targeted_subset': 'maintidoc-eval · targeted subsets (NOT comparable to full)'}

ALLOW_PARAMS = ('provider', 'groq_model', 'temperature', 'reasoning_effort', 'generation_max_completion_tokens',
                'planner_max_completion_tokens', 'groq_input_budget_estimated_tokens', 'max_attempts_per_answer',
                'max_submission_calls', 'max_rounds', 'max_mcp_calls', 'rerank', 'top_pages', 'max_images',
                'text_top_k', 'text_evidence_k', 'max_context_chars', 'screening_version', 'document_id',
                'document_sha256')
ALLOW_MANIFEST = ('run_id', 'task', 'cases_file', 'cases_sha256', 'created_at')
ALLOW_SESSION = ('started_at', 'finished_at', 'stopped_for', 'retry_errors', 'pause_s', 'api_startup_s',
                 'available_memory_mb_at_start', 'api_log_contains_secret', 'real_stores_unchanged', 'temp_removed')
ALLOW_CASE = ('case_id', 'origin', 'category', 'expected_behaviour', 'grade', 'earlier_execution_errors')
ALLOW_AUTO = ('execution_outcome', 'error_class', 'attempt', 'status', 'expected_status', 'status_matches_expected',
              'status_matches_alternative', 'route', 'route_ok', 'plan_action', 'plan_source', 'selected_tool',
              'rounds', 'mcp_calls', 'provider_calls', 'call_budget', 'within_call_limits', 'budget_exhausted',
              'expected_groups', 'groups_retrieved', 'groups_sent', 'expected_evidence_retrieved_all',
              'expected_evidence_sent_all', 'units_sent', 'units_omitted_budget', 'units_screened_out', 'claims',
              'cited_units', 'distinct_cited', 'citations_valid_ids', 'citations_provenance_ok', 'must_not_cite_hits',
              'claims_citing_only_weak_sources', 'weak_units_cited', 'degraded', 'degraded_error_kind', 'images_sent',
              'planning_s', 'retrieval_s', 'maintenance_s', 'generation_s', 'total_s', 'wall_s', 'cold_model_load',
              'models_loaded_during_request', 'generation_prompt_tokens', 'generation_completion_tokens',
              'prompt_tokens_estimate', 'provider_model', 'provider', 'fallback')
ALLOW_REVIEW = ('grade', 'execution_mode', 'cited_supported', 'cited_judged')
ALLOW_ATTEMPT = ('case_id', 'attempt', 'started_at', 'finished_at', 'outcome', 'error_class', 'http_status',
                 'wall_s', 'cold_model_load')
ALLOW_RESPONSE = ('status', 'failed', 'route', 'round_count', 'provider_call_count', 'deterministic')
EXCLUDED = ['questions and request bodies', 'prompts and generation inputs', 'PDF excerpts (excerpts_for_judging, '
            'claims, answers, retrieval texts)', 'search queries', 'free-text review comments', 'raw HTTP/transport '
            'error details', 'environment, credentials, tokens, account data', 'full configuration dumps']
# Défense en profondeur : refus d'importer si le contenu assaini ressemble encore à un secret.
SECRET_RE = re.compile(r'gsk_[A-Za-z0-9]{8,}|Bearer\s+\S{8,}|(?i:api[_-]?key|password|passwd|secret|token)"\s*:\s*"[^"]',
                       re.I)

SCALAR_METRICS = ('cases_total', 'cases_executed', 'grade_pass', 'grade_partial', 'grade_fail',
                  'grade_execution_error', 'grade_unreviewed', 'grade_not_run', 'pass_rate_of_executed',
                  'execution_errors_rate_limit', 'execution_errors_other', 'degraded_cases', 'attempts_total',
                  'explicit_retries', 'provider_calls_total', 'provider_calls_all_attempts',
                  'provider_calls_latest_attempts_incl_errors', 'provider_calls_max', 'must_not_cite_violations',
                  'route_ok_cases', 'within_call_limits_cases', 'status_matches_expected_cases', 'weak_units_cited')
# (numérateur, dénominateur) : toujours enregistrés ensemble, ratio seulement si le dénominateur est > 0.
RATIOS = {'evidence.cases_all_expected_sent': ('expected_evidence_sent_all', 'cases_with_expected_evidence'),
          'evidence.cases_all_expected_retrieved': ('expected_evidence_retrieved_all', 'cases_with_expected_evidence'),
          'evidence.groups_sent': ('expected_groups_sent', 'expected_groups_total'),
          'evidence.cases_all_expected_sent_incl_errors': ('expected_evidence_sent_all_incl_errors',
                                                           'cases_with_expected_evidence_incl_errors'),
          'evidence.groups_sent_incl_errors': ('expected_groups_sent_incl_errors', 'expected_groups_total_incl_errors'),
          'citations.supported_of_judged': ('cited_units_supported_review', 'cited_units_judged_review'),
          'citations.valid_ids_cases': ('citations_valid_ids_cases', 'cases_executed'),
          'citations.provenance_ok_cases': ('citations_provenance_ok_cases', 'cases_executed')}
DISTRIBUTIONS = ('total_s_warm', 'total_s_cold', 'planning_s', 'retrieval_s_warm', 'generation_s', 'maintenance_s',
                 'generation_prompt_tokens', 'generation_completion_tokens')


def pick(d, keys):
    return {k: d[k] for k in keys if isinstance(d, dict) and k in d}


def sha256_bytes(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def canonical(obj) -> bytes:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode('utf-8')


# --- Lecture et assainissement d'une exécution source ---

def load_run(run_dir: Path, cases_dir: Path) -> dict:
    results = json.loads((run_dir / 'results.json').read_text(encoding='utf-8'))
    manifest = json.loads((run_dir / 'manifest.json').read_text(encoding='utf-8'))
    attempts = []
    if (run_dir / 'attempts.jsonl').is_file():
        attempts = [json.loads(line) for line in (run_dir / 'attempts.jsonl').read_text(encoding='utf-8').splitlines()
                    if line.strip()]
    run_id = results['run_id']
    if run_id != manifest.get('run_id') or run_id != run_dir.name:
        raise ValueError(f'{run_dir.name} : run_id incohérent (dossier / results / manifest).')
    m = results['metrics']
    cases = [{**pick(c, ALLOW_CASE), 'auto': pick(c.get('auto') or {}, ALLOW_AUTO),
              'review': pick(c.get('review') or {}, ALLOW_REVIEW)} for c in results['cases']]
    att = [{**pick(a, ALLOW_ATTEMPT), 'transport_error': a.get('transport_error') is not None,
            'response': pick(a.get('response') or {}, ALLOW_RESPONSE) if isinstance(a.get('response'), dict) else None}
           for a in attempts]
    attempted = sorted({a['case_id'] for a in attempts}) or sorted(c['case_id'] for c in cases
                                                                   if c['grade'] != 'not_run')
    total = m.get('cases_total') or len(cases)
    scope = 'full_benchmark' if len(attempted) == total else 'targeted_subset'
    freeze_file = cases_dir / 'cases_v1.freeze.json'
    frozen = json.loads(freeze_file.read_text(encoding='utf-8')) if freeze_file.is_file() else {}
    cases_file = cases_dir / Path(manifest.get('cases_file') or 'cases_v1.json').name
    cases_file_sha = sha256_bytes(cases_file.read_bytes()) if cases_file.is_file() else None
    # Appels fournisseur sur TOUTES les tentatives : valeur du score si présente, sinon somme des tentatives
    # (seulement si chaque tentative a un compte ; sinon indisponible).
    derived = {}
    if m.get('provider_calls_all_attempts') is None and att:
        counts = [(a['response'] or {}).get('provider_call_count') for a in att]
        if all(isinstance(x, int) for x in counts):
            derived['provider_calls_all_attempts'] = sum(counts)
    if m.get('attempts_total') is None and att:
        derived['attempts_total'] = len(att)
        derived['explicit_retries'] = len(att) - len({a['case_id'] for a in att})
    sanitized = {
        'importer_version': IMPORTER_VERSION,
        'manifest': {**pick(manifest, ALLOW_MANIFEST), 'params': pick(manifest.get('params') or {}, ALLOW_PARAMS),
                     'code_sha256': dict(manifest.get('code_sha256') or {}),
                     'sessions': [pick(s, ALLOW_SESSION) | {'mcp_connected': (s.get('mcp') or {}).get('connected'),
                                                            'document': pick(s.get('document') or {},
                                                                             ('document_id', 'document_sha256', 'state',
                                                                              'usable'))}
                                  for s in manifest.get('sessions') or []]},
        'review_method': pick(results.get('review') or {}, ('reviewed_at', 'method')),
        'metrics': m, 'derived_metrics': derived,
        'scope': scope, 'cases_attempted': attempted, 'cases_total': total,
        'case_set': {'sha256': manifest.get('cases_sha256'), 'frozen_sha256': frozen.get('sha256'),
                     'frozen_at': frozen.get('frozen_at'), 'file_sha256_now': cases_file_sha},
        'cases': cases, 'attempts': att,
    }
    blob = canonical(sanitized)
    hits = SECRET_RE.findall(blob.decode('utf-8'))
    if hits:
        raise ValueError(f'{run_id} : contenu assaini refusé, motif de secret détecté ({len(hits)} occurrence(s)).')
    return {'run_id': run_id, 'sanitized': sanitized, 'fingerprint': sha256_bytes(blob),
            'source_files': {p.name: sha256_bytes(p.read_bytes()) for p in sorted(run_dir.iterdir())
                             if p.name in ('results.json', 'manifest.json', 'attempts.jsonl', 'review.json')}}


def mlflow_metrics(s: dict) -> tuple[dict, list]:
    m, derived = s['metrics'], s['derived_metrics']
    out, unavailable = {}, []

    def put(name, value):
        if isinstance(value, bool):
            value = int(value)
        if isinstance(value, (int, float)):
            out[name] = float(value)
        else:
            unavailable.append(name)
    for k in SCALAR_METRICS:
        put(k, m.get(k) if m.get(k) is not None else derived.get(k))
    out['cases_attempted'] = float(len(s['cases_attempted']))
    for name, (num, den) in RATIOS.items():
        n, d = m.get(num), m.get(den)
        put(f'{name}.numerator', n)
        put(f'{name}.denominator', d)
        if isinstance(n, (int, float)) and isinstance(d, (int, float)) and d > 0:
            out[f'{name}.rate'] = n / d
        else:
            unavailable.append(f'{name}.rate')
    for k in DISTRIBUTIONS:
        dist = m.get(k)
        if isinstance(dist, dict) and dist.get('n'):
            for stat in ('n', 'median', 'min', 'max'):
                put(f'{k}.{stat}', dist.get(stat))
        else:
            unavailable.append(k)
    return out, sorted(set(unavailable))


def artifacts(s: dict, extra: dict) -> dict[str, bytes]:
    flat = io.StringIO()
    cols = ['case_id', 'origin', 'grade', 'earlier_execution_errors', 'execution_outcome', 'error_class', 'attempt',
            'status', 'expected_status', 'route', 'provider_calls', 'mcp_calls', 'rounds', 'degraded',
            'degraded_error_kind', 'expected_evidence_sent_all', 'groups_sent', 'expected_groups', 'cited_units',
            'citations_valid_ids', 'citations_provenance_ok', 'review_cited_supported', 'review_cited_judged',
            'total_s', 'generation_prompt_tokens', 'generation_completion_tokens']
    w = csv.DictWriter(flat, fieldnames=cols, extrasaction='ignore')
    w.writeheader()
    for c in s['cases']:
        w.writerow({**c, **c['auto'], 'earlier_execution_errors': ';'.join(c.get('earlier_execution_errors') or []),
                    'review_cited_supported': c['review'].get('cited_supported'),
                    'review_cited_judged': c['review'].get('cited_judged')})
    return {
        'evaluation_manifest.json': json.dumps(s['manifest'], ensure_ascii=False, indent=1).encode('utf-8'),
        'cases.json': json.dumps(s['cases'], ensure_ascii=False, indent=1).encode('utf-8'),
        'cases.csv': flat.getvalue().encode('utf-8'),
        'attempts.json': json.dumps(s['attempts'], ensure_ascii=False, indent=1).encode('utf-8'),
        'import_info.json': json.dumps(extra, ensure_ascii=False, indent=1).encode('utf-8'),
    }


# --- Écriture MLflow (idempotente) ---

def existing_runs(client, run_id):
    exps = [e.experiment_id for e in client.search_experiments() if e.name in EXPERIMENTS.values()]
    if not exps:
        return []
    return client.search_runs(exps, filter_string=f"tags.`source.run_id` = '{run_id}' "
                                                   f"and tags.`import.complete` = 'true'", max_results=100)


def import_one(client, run: dict, dry_run: bool) -> str:
    s, fp = run['sanitized'], run['fingerprint']
    prior = existing_runs(client, run['run_id']) if client is not None else []
    if any(r.data.tags.get('source.fingerprint') == fp for r in prior):
        return f"{run['run_id']} : déjà importé (même empreinte {fp[:12]}) — rien créé"
    revision = 1 + max([int(r.data.tags.get('source.revision', '1')) for r in prior] or [0])
    metrics, unavailable = mlflow_metrics(s)
    n_att, total = len(s['cases_attempted']), s['cases_total']
    label = 'FULL' if s['scope'] == 'full_benchmark' else 'TARGETED'
    name = f"{run['run_id']} [{label} {n_att}/{total}]" + (f' rev {revision}' if revision > 1 else '')
    if dry_run:
        return f'{name} : serait importé (empreinte {fp[:12]}, {len(metrics)} métriques, indisponibles : {unavailable})'
    exp_name = EXPERIMENTS[s['scope']]
    exp = client.get_experiment_by_name(exp_name)
    exp_id = exp.experiment_id if exp else client.create_experiment(exp_name, tags={
        'scope': s['scope'], 'note': 'Pass rates are over executed cases of THIS scope only.'})
    p = s['manifest'].get('params') or {}
    params = {**{f'cfg.{k}': v for k, v in p.items()},
              **{f'code_sha256.{k}': v for k, v in (s['manifest'].get('code_sha256') or {}).items()},
              'case_set.sha256': s['case_set']['sha256'], 'importer_version': IMPORTER_VERSION}
    ok_frozen = s['case_set']['sha256'] is not None and s['case_set']['sha256'] == s['case_set']['frozen_sha256']
    tags = {'source.run_id': run['run_id'], 'source.fingerprint': fp, 'source.revision': str(revision),
            'source.created_at': s['manifest'].get('created_at') or '', 'eval.scope': s['scope'],
            'eval.cases_attempted': f'{n_att}/{total}', 'eval.case_ids': ','.join(s['cases_attempted']),
            'eval.case_set_frozen_match': str(ok_frozen).lower(),
            'eval.model': p.get('groq_model') or '', 'eval.provider': p.get('provider') or '',
            'metrics.unavailable': ','.join(unavailable) or 'none',
            'metrics.derived_from_attempts': ','.join(sorted(s['derived_metrics'])) or 'none',
            'imported_at': datetime.now(timezone.utc).isoformat(timespec='seconds'),
            'mlflow.note.content': (f"Imported from saved files, no provider call. Scope: {s['scope']} ({n_att}/{total} "
                                    f"cases attempted). Pass rate is over executed cases of this run only: do not "
                                    f"compare a targeted subset with the full benchmark."
                                    + (f' Revision {revision}: source results changed since an earlier import.'
                                       if revision > 1 else ''))}
    extra = {'source_run_id': run['run_id'], 'fingerprint': fp, 'revision': revision,
             'source_files_sha256': run['source_files'], 'importer_version': IMPORTER_VERSION,
             'field_allowlists': {'params': ALLOW_PARAMS, 'case': ALLOW_CASE, 'auto': ALLOW_AUTO,
                                  'review': ALLOW_REVIEW, 'attempt': ALLOW_ATTEMPT, 'response': ALLOW_RESPONSE},
             'excluded': EXCLUDED, 'metrics_unavailable': unavailable,
             'metrics_derived_from_attempts': s['derived_metrics'], 'case_set': s['case_set'],
             'review_method': s['review_method']}
    mrun = client.create_run(exp_id, run_name=name, tags=tags)
    rid = mrun.info.run_id
    try:
        for k, v in params.items():
            client.log_param(rid, k, '' if v is None else str(v)[:500])
        for k, v in metrics.items():
            client.log_metric(rid, k, v)
        with tempfile.TemporaryDirectory() as tmp:
            for fname, data in artifacts(s, extra).items():
                (Path(tmp) / fname).write_bytes(data)
            client.log_artifacts(rid, tmp, artifact_path='evaluation')
        for r in prior:
            client.set_tag(r.info.run_id, 'source.superseded_by_fingerprint', fp)
        client.set_tag(rid, 'import.complete', 'true')   # dernier : un import interrompu n'est jamais « présent »
        client.set_terminated(rid, 'FINISHED')
    except Exception:
        client.set_terminated(rid, 'FAILED')
        raise
    return f'{name} : importé (empreinte {fp[:12]}, révision {revision}, MLflow {rid[:8]})'


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--runs-dir', default=os.environ.get('MAINTIDOC_EVAL_RUNS', '/eval/runs'))
    ap.add_argument('--cases-dir', default=os.environ.get('MAINTIDOC_EVAL_CASES', '/eval'))
    ap.add_argument('--run-id', action='append', help='Exécution à importer (répétable) ; défaut : toutes les notées.')
    ap.add_argument('--dry-run', action='store_true')
    a = ap.parse_args(argv)
    runs_dir = Path(a.runs_dir)
    names = a.run_id or sorted(p.name for p in runs_dir.iterdir() if p.is_dir())
    client = None
    if not a.dry_run:
        from mlflow.tracking import MlflowClient
        client = MlflowClient(tracking_uri=os.environ.get('MLFLOW_TRACKING_URI', 'http://mlflow:5000'))
    rc = 0
    for name in names:
        d = runs_dir / name
        if not (d / 'results.json').is_file() or not (d / 'manifest.json').is_file():
            print(f'{name} : ignoré (pas de results.json noté ni de manifest.json)')
            continue
        try:
            print(import_one(client, load_run(d, Path(a.cases_dir)), a.dry_run), flush=True)
        except Exception as exc:   # une exécution en erreur n'empêche pas les autres ; code de sortie ≠ 0
            rc = 2
            print(f'{name} : ÉCHEC de l’import — {type(exc).__name__}: {str(exc)[:300]}', file=sys.stderr, flush=True)
    return rc


if __name__ == '__main__':
    sys.exit(main())
