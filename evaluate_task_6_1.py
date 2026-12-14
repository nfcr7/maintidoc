"""MaintiDoc — tâche 6.1 : évaluation de bout en bout, petite et reproductible (chemin de production).

Chemin évalué : API FastAPI authentifiée (processus uvicorn séparé, un worker) → graphe existant
planification → recherche (Qdrant + BGE-M3, CLIP seulement si le plan le choisit) ou outils MCP en lecture
→ génération → validation des références. Groq réel (modèle configuré), fournisseur « groq » explicite :
une limite de débit est une ERREUR D'EXÉCUTION enregistrée, jamais un repli ni une relance cachée.
Reranker désactivé ; filtrage, contrôles d'accès et plafonds d'appels inchangés (aucun réglage modifié ici).

Isolation : comptes + politiques jetables (test_auth_fixtures), base de maintenance jetable remplie par
maintenance_db.seed_demo() (DONNÉES DE DÉMONSTRATION). Les bases réelles (comptes, politiques, maintenance)
sont seulement LUES (empreintes avant/après). Aucune écriture (aucun brouillon, aucun ticket).

Exécution SÉQUENTIELLE, une requête à la fois, pause fixe entre soumissions (quota Groq observé : ~8 000
tokens/minute) : ce n'est pas une relance. Reprise : --run-id d'une exécution existante ; les cas terminés ne sont
JAMAIS rejoués ; un cas en erreur d'exécution n'est rejoué qu'avec --retry-errors (tentative numérotée, l'erreur
précédente reste enregistrée).

Jamais enregistrés : mot de passe, jeton porteur, clé API. Seuls les extraits nécessaires au jugement sont gardés
(unités citées et unités attendues/interdites du cas), pas les segments complets récupérés.

Usage (PowerShell, dossier du projet) :
  $env:HF_HUB_OFFLINE = "1"
  .venv\\Scripts\\python evaluate_task_6_1.py --run-id baseline-v1
  .venv\\Scripts\\python evaluate_task_6_1.py --run-id baseline-v1                  # reprise
  .venv\\Scripts\\python evaluate_task_6_1.py --run-id baseline-v1 --retry-errors   # rejouer les erreurs d'exécution
Puis : .venv\\Scripts\\python score_task_6_1.py --run-id baseline-v1
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

PROJECT = Path(__file__).resolve().parent
EVAL_DIR = PROJECT / 'eval' / 'task_6_1'
CASES_FILE = EVAL_DIR / 'cases_v1.json'
FREEZE_FILE = EVAL_DIR / 'cases_v1.freeze.json'

TMP = Path(tempfile.mkdtemp(prefix='maintidoc_eval61_'))
import test_auth_fixtures as fx  # noqa: E402
AUTH_TMP = fx.use_disposable_auth_db().parent   # MAINTIDOC_AUTH_DB + MAINTIDOC_POLICY_DB jetables (refus si bases réelles)
os.environ['MAINTIDOC_MAINTENANCE_DB'] = str(TMP / 'maintenance_eval.db')
os.environ.setdefault('HF_HUB_OFFLINE', '1')

import httpx  # noqa: E402

import auth  # noqa: E402
import doc_access  # noqa: E402
import generation  # noqa: E402
import maintenance_db  # noqa: E402
import planner  # noqa: E402
import retrieval  # noqa: E402
import screening  # noqa: E402
import workflow  # noqa: E402

REQUEST = {'provider': 'groq', 'groq_model': None, 'top_pages': 3, 'max_images': 0, 'rerank': False,
           'visual_query': ''}   # valeurs par défaut de l'interface, sauf fournisseur explicite (pas de repli caché)
HTTP_TIMEOUT = 900.0   # premier chargement de BGE-M3 avec peu de mémoire libre : jamais de nouvelle soumission


def now():
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


def sha256_file(p: Path) -> str | None:
    return hashlib.sha256(p.read_bytes()).hexdigest() if p.is_file() else None


def load_cases():
    raw = CASES_FILE.read_bytes()
    freeze = json.loads(FREEZE_FILE.read_text(encoding='utf-8'))
    digest = hashlib.sha256(raw).hexdigest()
    if digest != freeze['sha256']:
        raise SystemExit(f'Refus : {CASES_FILE.name} a changé depuis le gel ({digest[:12]} ≠ {freeze["sha256"][:12]}). '
                         f'Créez une nouvelle version des cas.')
    return json.loads(raw), digest


def available_mb():
    try:
        import psutil
        return psutil.virtual_memory().available // 2 ** 20
    except Exception:
        return None


# --- Enregistrement réduit d'une réponse (aucun secret, extraits limités) ---

def _case_units(case):
    ev = case.get('expected_evidence') or {}
    ids = {u for g in ev.get('all_of', []) for u in g} | set(ev.get('supporting', []))
    return ids | set(case.get('must_not_cite', [])) | set(case.get('weak_or_non_authoritative', []))


def reduce_response(case, body):
    res = body.get('result') or {}
    ans = res.get('answer') or {}
    retr = body.get('retrieval') or {}
    keep = _case_units(case)
    excerpts = {}
    if retr.get('evidence'):   # unités reconstruites à l'identique (generation.build_units) pour les seuls ID utiles
        for u in generation.build_units(retr['evidence']):
            if u['unit_id'] in keep:
                excerpts[u['unit_id']] = {'text': u['text'], 'header': u.get('header'), 'page': u.get('page')}
    claims = []
    for c in ans.get('claims') or []:
        srcs = []
        for s in c.get('sources') or []:
            srcs.append({k: s.get(k) for k in ('unit_id', 'chunk_id', 'page', 'type', 'source_kind', 'tool',
                                                'record_id', 'data_label', 'demonstration_data', 'document_id',
                                                'document_sha256', 'header', 'text')})
        claims.append({'text': c.get('text'), 'sources': srcs})
    screen = res.get('screening') or {}
    calls = []
    for c in body.get('calls') or []:
        calls.append({k: c.get(k) for k in ('node', 'round', 'provider', 'model', 'attempt', 'seconds', 'error_kind')})
    # Jetons : l'API ne les expose que dans result.calls (appels de génération ; planification seulement quand le
    # plan se termine par une clarification). Les autres valeurs restent inconnues (None), jamais estimées ici.
    gen_calls = [{k: c.get(k) for k in ('provider', 'model', 'attempt', 'seconds', 'prompt_tokens', 'completion_tokens',
                                        'finish', 'error', 'kind')} for c in res.get('calls') or []]
    return {
        'status': body.get('status'), 'failed': body.get('failed'), 'errors': body.get('errors'),
        'route': body.get('route'), 'question_submitted': body.get('question'),
        'document_id': body.get('document_id'), 'document_sha256': body.get('document_sha256'),
        'document_revision': body.get('document_revision'), 'limitations': body.get('limitations'),
        'plan': body.get('plan'), 'plan_info': body.get('plan_info'), 'selected_tool': body.get('selected_tool'),
        'rounds': body.get('rounds'), 'round_count': body.get('round'),
        'degraded': body.get('degraded'),   # tâche 6.3 : exécution dégradée (séparée de la qualité)
        'deterministic': res.get('deterministic'),   # tâche 6.4 : réponse construite sans appel fournisseur
        'mcp_calls': [{k: c.get(k) for k in ('tool', 'arguments', 'status', 'count', 'truncated', 'limit',
                                              'demonstration_data', 'data_labels', 'seconds', 'error_kind')}
                      for c in body.get('mcp_calls') or []],
        'retrieval': None if not retr else {
            'text_hits': [{'id': h.get('id'), 'rank': h.get('rank'), 'page': h.get('page'),
                           'score': round(h.get('score') or 0, 4)} for h in retr.get('text_hits') or []],
            'visual_hits': [{'id': h.get('id'), 'rank': h.get('rank'), 'page': h.get('page')}
                            for h in retr.get('visual_hits') or []],
            'visual_branch': retr.get('visual_branch'), 'rerank': (retr.get('rerank') or {}).get('status'),
            'fused_pages': [p.get('page') for p in retr.get('pages') or []],
            'evidence_ids': [e.get('id') for e in retr.get('evidence') or []],
            'text_excluded': retr.get('text_excluded'), 'context_chars': retr.get('context_chars'),
            'images_sent': [i.get('element_id') for i in retr.get('images') or []]},
        'generation': None if not res else {
            'status': res.get('status'), 'provider_requested': res.get('provider_requested'),
            'provider': res.get('provider'), 'model': res.get('model'), 'fallback': res.get('fallback'),
            'units_sent': res.get('units_sent'), 'error_kind': res.get('error_kind'), 'errors': res.get('errors'),
            'budget': res.get('budget'), 'seconds': res.get('seconds'), 'attempts': len(res.get('calls') or []),
            'provider_calls_with_usage': gen_calls,
            'screening': {'version': screen.get('version'), 'units_checked': screen.get('units_checked'),
                          'excluded': [{'unit_id': x.get('unit_id'), 'codes': [r.get('code') for r in x.get('reasons') or []]}
                                       for x in screen.get('excluded') or []]}},
        'answer': None if not ans else {
            'status': ans.get('status'), 'claims': claims, 'clarification_question': ans.get('clarification_question'),
            'missing_information': ans.get('missing_information'), 'ocr_warnings': ans.get('ocr_warnings')},
        'pending_clarification': body.get('pending_clarification'),
        'calls': calls, 'provider_call_count': len(body.get('calls') or []), 'call_budget': body.get('call_budget'),
        'budget_exhausted': body.get('budget_exhausted'), 'timings': body.get('timings'),
        'excerpts_for_judging': excerpts,
    }


def classify(http_status, body, exc):
    """completed | execution_error (rate_limit, network, provider_unavailable, http_error, tool_error, timeout)."""
    if exc is not None:
        return 'execution_error', ('timeout' if isinstance(exc, httpx.TimeoutException) else 'network')
    if http_status != 200:
        return 'execution_error', ('rate_limit' if http_status == 429 else 'http_error')
    st = body.get('status')
    kinds = [c.get('error_kind') for c in body.get('calls') or [] if c.get('error_kind')]
    kind = ((body.get('result') or {}).get('error_kind')) or (kinds[-1] if kinds else None)
    if st == 'provider_error':
        if kind == 'rate_limit':
            return 'execution_error', 'rate_limit'
        return 'execution_error', ('provider_unavailable' if kind in ('unavailable', None) else f'provider_{kind}')
    if st in ('tool_error', 'retrieval_error', 'version_changed', 'document_error', 'access_denied'):
        return 'execution_error', st
    return 'completed', None


# --- Serveur API jetable ---

def start_api(port: int, log_path: Path):
    t0 = time.time()
    err = open(log_path, 'wb')
    proc = subprocess.Popen([sys.executable, '-m', 'uvicorn', 'api:app', '--host', '127.0.0.1', '--port', str(port),
                             '--log-level', 'warning'], cwd=PROJECT, stdout=subprocess.DEVNULL,
                            stderr=err, env=os.environ.copy())
    proc.log_handle = err
    for _ in range(1200):
        if proc.poll() is not None:
            raise SystemExit(f'API arrêtée au démarrage (code {proc.returncode}) ; journal : {log_path}')
        try:
            if httpx.get(f'http://127.0.0.1:{port}/health', timeout=1).status_code == 200:
                return proc, round(time.time() - t0, 2)
        except httpx.HTTPError:
            pass
        time.sleep(0.1)
    proc.terminate()
    raise SystemExit('API non prête après 120 s.')


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--run-id', default=datetime.now().strftime('run-%Y%m%d-%H%M%S'))
    ap.add_argument('--cases', nargs='*', help='identifiants de cas (défaut : tous, dans l’ordre du fichier)')
    ap.add_argument('--pause', type=int, default=65, help='secondes entre deux soumissions au fournisseur')
    ap.add_argument('--retry-errors', action='store_true', help='rejouer explicitement les cas en erreur d’exécution')
    ap.add_argument('--continue-after-rate-limit', action='store_true',
                    help='ne pas arrêter l’exécution après une limite de débit (par défaut : arrêt, reprise plus tard)')
    ap.add_argument('--port', type=int, default=8769)
    args = ap.parse_args()

    spec, cases_sha = load_cases()
    cases = spec['cases'] if not args.cases else [c for c in spec['cases'] if c['id'] in set(args.cases)]
    settings = generation.load_settings()   # la clé reste en mémoire : jamais affichée ni enregistrée
    if not settings['groq_configured']:
        print('GROQ_API_KEY absente : évaluation en direct impossible.')
        shutil.rmtree(TMP, ignore_errors=True)
        shutil.rmtree(AUTH_TMP, ignore_errors=True)
        return 2
    run_dir = EVAL_DIR / 'runs' / args.run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    attempts_path, manifest_path = run_dir / 'attempts.jsonl', run_dir / 'manifest.json'
    attempts = [json.loads(l) for l in attempts_path.read_text(encoding='utf-8').splitlines() if l.strip()] \
        if attempts_path.exists() else []
    manifest = json.loads(manifest_path.read_text(encoding='utf-8')) if manifest_path.exists() else None
    if manifest and manifest['cases_sha256'] != cases_sha:
        raise SystemExit('Refus : cette exécution a commencé avec une autre version des cas.')
    doc = spec['defaults']['document']
    sessions = (manifest or {}).get('sessions', [])
    session = {'started_at': now(), 'available_memory_mb_at_start': available_mb(), 'pause_s': args.pause,
               'retry_errors': args.retry_errors}
    if manifest is None:
        manifest = {
            'run_id': args.run_id, 'task': '6.1', 'cases_file': 'eval/task_6_1/cases_v1.json', 'cases_sha256': cases_sha,
            'created_at': now(),
            'params': {
                'provider': REQUEST['provider'], 'groq_model': settings['groq_model'],
                'temperature': 0, 'reasoning_effort': generation.GROQ_REASONING_EFFORT,
                'generation_max_completion_tokens': generation.GROQ_MAX_COMPLETION,
                'planner_max_completion_tokens': planner.PLAN_MAX_COMPLETION,
                'groq_input_budget_estimated_tokens': generation.GROQ_INPUT_BUDGET,
                'max_attempts_per_answer': generation.MAX_ATTEMPTS,
                'max_submission_calls': generation.MAX_SUBMISSION_CALLS, 'max_rounds': workflow.MAX_ROUNDS,
                'max_mcp_calls': workflow.MAX_MCP_CALLS, 'rerank': REQUEST['rerank'], 'top_pages': REQUEST['top_pages'],
                'max_images': REQUEST['max_images'], 'visual_query_override': '',
                'text_top_k': retrieval.DEFAULT_FUSION.get('text_top_k'),
                'text_evidence_k': retrieval.DEFAULT_FUSION.get('text_evidence_k'),
                'max_context_chars': retrieval.DEFAULT_FUSION.get('max_context_chars'),
                'screening_version': screening.VERSION,
                'document_id': doc['document_id'], 'document_sha256': doc['document_sha256'],
                'maintenance_data': spec['defaults']['maintenance_data']},
            'code_sha256': {f: sha256_file(PROJECT / f)[:16] for f in
                            ('api.py', 'workflow.py', 'planner.py', 'generation.py', 'retrieval.py', 'screening.py',
                             'mcp_server.py', 'maintenance_db.py', 'deterministic.py')},
        }
    real = {str(p): sha256_file(p) for p in (auth.DEFAULT_AUTH_DB, doc_access.DEFAULT_POLICY_DB, maintenance_db.DEFAULT_DB)}

    done = {a['case_id'] for a in attempts if a['outcome'] == 'completed'}
    errored = {a['case_id'] for a in attempts if a['outcome'] == 'execution_error'} - done
    todo = [c for c in cases if c['id'] not in done and (c['id'] not in errored or args.retry_errors)]
    skipped_err = [c['id'] for c in cases if c['id'] in errored and not args.retry_errors]
    print(f'Exécution {args.run_id} : {len(done)} cas terminé(s) gardé(s), {len(todo)} à exécuter'
          + (f', {len(skipped_err)} en erreur NON rejoué(s) (--retry-errors) : {skipped_err}' if skipped_err else ''))
    if not todo:
        shutil.rmtree(TMP, ignore_errors=True)
        shutil.rmtree(AUTH_TMP, ignore_errors=True)
        return 0

    maintenance_db.seed_demo()   # base jetable (MAINTIDOC_MAINTENANCE_DB) : DEMO-* seulement
    fx.grant(doc['document_id'], roles=('reader',), actor='eval-6.1')   # politique jetable explicite
    account = fx.make_user('reader', f'eval61-reader-{os.getpid()}')
    log_path = TMP / 'api_stderr.log'
    proc, startup_s = start_api(args.port, log_path)
    session['api_startup_s'] = startup_s
    base = f'http://127.0.0.1:{args.port}'
    secrets_seen = [account['password'], settings['groq_key']]
    stopped_for = None
    try:
        r = httpx.post(f'{base}/auth/login', json={'username': account['username'], 'password': account['password']},
                       timeout=30)
        r.raise_for_status()
        token = r.json()['token']
        secrets_seen.append(token)
        H = {'Authorization': f'Bearer {token}'}
        docs = {d['document_id']: d for d in httpx.get(f'{base}/documents', headers=H, timeout=30).json()}
        info = docs.get(doc['document_id'])
        if not info or info['document_sha256'] != doc['document_sha256'] or not info['usable']:
            raise SystemExit(f"Document {doc['document_id']} absent, inutilisable ou version différente de celle "
                             f'des cas : {info}')
        session['document'] = {k: info[k] for k in ('document_id', 'document_sha256', 'revision', 'state', 'usable')}
        session['mcp'] = httpx.get(f'{base}/status', headers=H, timeout=30).json().get('mcp')
        last_provider_end = None
        for case in todo:
            if last_provider_end is not None:
                wait = args.pause - (time.time() - last_provider_end)
                if wait > 0:
                    print(f'   pause {wait:.0f} s (quota Groq)…', flush=True)
                    time.sleep(wait)
            n = 1 + sum(1 for a in attempts if a['case_id'] == case['id'])
            payload = {'question': case['question'], **REQUEST}
            if case['source'] != 'none':
                payload.update(document_id=doc['document_id'], document_sha256=doc['document_sha256'])
            before = httpx.get(f'{base}/status', headers=H, timeout=30).json()
            print(f"== {case['id']} (tentative {n}) : {case['question']}", flush=True)
            t0, started = time.time(), now()
            body, code, exc = None, None, None
            try:
                resp = httpx.post(f'{base}/query', json=payload, headers=H, timeout=HTTP_TIMEOUT)
                code = resp.status_code
                body = resp.json() if resp.headers.get('content-type', '').startswith('application/json') else None
            except httpx.HTTPError as e:
                exc = e
            wall = round(time.time() - t0, 2)
            last_provider_end = time.time()
            after = httpx.get(f'{base}/status', headers=H, timeout=30).json()
            outcome, err_class = classify(code, body or {}, exc)
            newly = sorted(set(after.get('models_loaded', [])) - set(before.get('models_loaded', [])))
            cold = bool(newly)   # modèle(s) chargé(s) PENDANT cette requête : démarrage à froid
            rec = {'case_id': case['id'], 'attempt': n, 'started_at': started, 'finished_at': now(),
                   'outcome': outcome, 'error_class': err_class, 'http_status': code,
                   'transport_error': f'{type(exc).__name__}' if exc else None,
                   'http_error_detail': (body or {}).get('detail') if code not in (None, 200) else None,
                   'request': {k: v for k, v in payload.items()},
                   'models_loaded_before': before.get('models_loaded'), 'models_loaded_after': after.get('models_loaded'),
                   'cold_model_load': cold, 'models_loaded_during_request': newly, 'wall_s': wall, 'available_memory_mb_after': available_mb(),
                   'response': reduce_response(case, body) if code == 200 and body else None}
            blob = json.dumps(rec, ensure_ascii=False, default=str)
            if any(s and s in blob for s in secrets_seen):
                raise SystemExit('Refus d’enregistrer : un secret apparaît dans l’enregistrement.')
            with open(attempts_path, 'a', encoding='utf-8') as f:
                f.write(blob + '\n')
                f.flush()
                os.fsync(f.fileno())
            attempts.append(rec)
            r_ = rec['response'] or {}
            print(f"   {outcome}{' (' + err_class + ')' if err_class else ''} · HTTP {code} · statut {r_.get('status')} · "
                  f"route {r_.get('route')} · appels {r_.get('provider_call_count')} · {wall} s"
                  f"{' · FROID' if cold else ''}", flush=True)
            if err_class == 'rate_limit' and not args.continue_after_rate_limit:
                stopped_for = 'rate_limit'
                print('   Limite de débit : arrêt de l’exécution (reprendre plus tard avec --retry-errors).')
                break
    finally:
        try:
            session['mcp_at_end'] = httpx.get(f'{base}/status', headers=H, timeout=10).json().get('mcp')
        except Exception:
            pass
        proc.terminate()
        try:
            proc.wait(timeout=30)
        except subprocess.TimeoutExpired:
            proc.kill()
        proc.log_handle.close()
        log_text = log_path.read_text(encoding='utf-8', errors='replace') if log_path.exists() else ''
        session.update(finished_at=now(), stopped_for=stopped_for,
                       api_log_lines=len(log_text.splitlines()),
                       api_log_contains_secret=any(s and s in log_text for s in secrets_seen),
                       real_stores_unchanged={Path(p).name: sha256_file(Path(p)) == h for p, h in real.items()})
        sessions.append(session)
        for _ in range(20):   # le sous-processus MCP peut garder le journal ouvert quelques instants (Windows)
            shutil.rmtree(TMP, ignore_errors=True)
            shutil.rmtree(AUTH_TMP, ignore_errors=True)
            if not TMP.exists() and not AUTH_TMP.exists():
                break
            time.sleep(0.5)
        session['temp_removed'] = not TMP.exists() and not AUTH_TMP.exists()   # comptes, politiques jetables
        manifest['sessions'] = sessions
        manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding='utf-8')
    print(f'Tentatives enregistrées : {attempts_path}')
    print(f"Journal API : {session['api_log_lines']} ligne(s) ; secret présent : {session['api_log_contains_secret']} ; "
          f"bases réelles inchangées : {all(session['real_stores_unchanged'].values())}")
    return 0


if __name__ == '__main__':
    sys.exit(main())
