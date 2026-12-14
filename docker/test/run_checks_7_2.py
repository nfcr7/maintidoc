"""[TEST UNIQUEMENT — tâche 7.2] Vérifications du suivi MLflow et de la supervision sur un projet ISOLÉ (maintidoc_t72).

Aucune donnée de travail : bases vides initialisées explicitement, données de maintenance de DÉMONSTRATION, un PDF
jetable, comptes de test à mots de passe aléatoires (mémoire + fichier temporaire supprimé). Génération SIMULÉE et
encodeurs SIMULÉS (docker/test/mock_launch_72.py) : seules les métriques opérationnelles sont vérifiées, jamais la
qualité des réponses. Évaluations : COPIE des exécutions enregistrées + une exécution « canari » modifiée.

Usage : .venv\\Scripts\\python docker\\test\\run_checks_7_2.py <étape>
        étapes : init, runtime, logfail, restart, mlflow, ui, teardown (dans cet ordre, séparément)
"""
from __future__ import annotations

import json
import secrets
import shutil
import subprocess
import sys
import time
from pathlib import Path

import fitz
import httpx

ROOT = Path(__file__).resolve().parents[2]
TEST_DIR = ROOT / 'docker-backups-test'
SCRATCH = TEST_DIR / '_t72'
EVAL = TEST_DIR / 'eval72'
RESULTS = ROOT / 'docker' / 'test' / 'results_7_2.json'
PROJECT = 'maintidoc_t72'
COMPOSE = ['docker', 'compose', '-p', PROJECT, '-f', str(ROOT / 'docker-compose.yml'), '-f',
           str(ROOT / 'docker-compose.test72.yml')]
API, MLF = 'http://127.0.0.1:28000', 'http://127.0.0.1:25000'
USERS = {'t72-admin': 'admin', 't72-tech': 'technician', 't72-reader': 'reader'}
DOC = 'TEST-T72-001'
CANARY = 'CANARY-T72-9d1e-SECRET'
results = json.loads(RESULTS.read_text(encoding='utf-8')) if RESULTS.exists() else {}


def check(step, name, ok, detail=''):
    results.setdefault(step, []).append({'check': name, 'ok': bool(ok), 'detail': str(detail)[:400]})
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f' — {detail}' if detail else ''), flush=True)
    RESULTS.write_text(json.dumps(results, ensure_ascii=False, indent=1), encoding='utf-8')


def dc(*args, stdin=None, check_rc=True, timeout=1800, profile=False):
    cmd = COMPOSE[:2] + (['--profile', 'tracking'] if profile else []) + COMPOSE[2:] + list(args)
    r = subprocess.run(cmd, input=stdin, capture_output=True, text=True, timeout=timeout, encoding='utf-8',
                       errors='replace')
    if check_rc and r.returncode != 0:
        raise RuntimeError(f"{' '.join(args[:3])} → {r.returncode}: {r.stderr[-800:]}")
    return r


def wait_http(url, seconds=240):
    t = time.time()
    while time.time() - t < seconds:
        try:
            if httpx.get(url, timeout=3).status_code == 200:
                return round(time.time() - t, 1)
        except httpx.HTTPError:
            pass
        time.sleep(2)
    raise TimeoutError(url)


def state():
    p = SCRATCH / 'state.json'
    return json.loads(p.read_text(encoding='utf-8')) if p.exists() else {}


def save_state(**kw):
    (SCRATCH / 'state.json').write_text(json.dumps({**state(), **kw}, indent=1), encoding='utf-8')


def pw():
    return json.loads((SCRATCH / '.pw').read_text(encoding='utf-8'))


def login(c, user):
    r = c.post('/auth/login', json={'username': user, 'password': pw()[user]})
    r.raise_for_status()
    return {'Authorization': f"Bearer {r.json()['token']}"}


def ops_files():
    r = dc('exec', '-T', 'backend', 'sh', '-c', 'cd /app/ops && for f in requests.jsonl*; do echo "== $f $(wc -c < $f)"; '
                                                'cat $f; done')
    return r.stdout


def summary(c, H):
    return c.get('/admin/monitoring', headers=H).json()


# --- init : projet vide, initialisation explicite, comptes et PDF de test ---

CREATE = '''
import sys, auth
for line in sys.stdin.read().splitlines():
    name, role, p = line.split("\\t")
    auth.create_user(name, p, role)
print("ok")
'''


def init():
    SCRATCH.mkdir(parents=True, exist_ok=True)
    dc('up', '-d', 'qdrant', 'backend')
    wait_http(f'{API}/health')
    r1 = dc('exec', '-T', 'backend', 'python', 'maintenance_db.py', 'init', '--seed-demo')
    r2 = dc('exec', '-T', 'backend', 'python', 'doc_access.py', 'init')
    check('init', 'Bases de test initialisées explicitement (maintenance DÉMO, politiques)',
          'DEMO' in r1.stdout and r2.returncode == 0, r1.stdout.strip().splitlines()[-1:])
    passwords = {u: secrets.token_urlsafe(18) for u in USERS}
    (SCRATCH / '.pw').write_text(json.dumps(passwords), encoding='utf-8')
    r = dc('exec', '-T', 'backend', 'python', '-c', CREATE,
           stdin=''.join(f'{u}\t{role}\t{passwords[u]}\n' for u, role in USERS.items()))
    check('init', 'Comptes de test (admin, technicien, lecteur) dans le projet isolé', r.stdout.strip() == 'ok')
    pdf = SCRATCH / f'{DOC}.pdf'
    doc = fitz.open()
    fillers = ['ventilation', 'alimentation', 'firmware', 'journalisation', 'zoning', 'quota', 'cache', 'licence']
    pages = (['Procédure secours : vérifier le voyant puis remplacer le module défectueux.']
             + [f'Contrôleur redondant {i} : basculement automatique en cas de panne.' for i in range(3)]
             + [f'Procédure {w} : réglage courant du tableau {w}.' for w in fillers])
    for text in pages:   # 12 unités : les deux tours retiennent des ensembles de preuves DIFFÉRENTS
        page = doc.new_page(width=595, height=842)
        page.insert_text((60, 90), text, fontsize=11)
    doc.save(pdf)
    with httpx.Client(base_url=API, timeout=600) as c:
        H = login(c, 't72-admin')
        up = c.post('/admin/documents/upload', headers={**H, 'Content-Type': 'application/pdf'},
                    params={'mode': 'new', 'document_id': DOC, 'filename': pdf.name}, content=pdf.read_bytes())
        body = up.json()
        c.put(f'/admin/document-policies/{DOC}', headers=H, json={'allowed_roles': ['reader', 'technician']})
    check('init', 'PDF jetable ingéré (encodeur SIMULÉ) et ouvert au lecteur/technicien',
          up.status_code == 200 and body.get('outcome') == 'created', {'status': up.status_code,
                                                                       'text_points': body.get('text_points')})
    save_state(sha=body.get('document_sha256'))


# --- runtime : chaque type de requête → métriques exactes ---

def runtime():
    sha = state()['sha']
    with httpx.Client(base_url=API, timeout=600) as c:
        H = {u: login(c, u) for u in USERS}
        codes = {who: c.get('/admin/monitoring', headers=h).status_code for who, h in
                 (('anonyme', {}), ('lecteur', H['t72-reader']), ('technicien', H['t72-tech']),
                  ('admin', H['t72-admin']))}
        check('runtime', 'Supervision admin seulement : anonyme 401, lecteur 403, technicien 403, admin 200',
              codes == {'anonyme': 401, 'lecteur': 403, 'technicien': 403, 'admin': 200}, codes)
        before = summary(c, H['t72-admin'])
        n0 = before['window']['requests']
        doc = {'document_id': DOC, 'document_sha256': sha, 'provider': 'groq'}
        sent = []   # (nom, réponse, issue attendue, statut attendu ou code d'échec)

        def q(name, headers, body, outcome, expect):
            r = c.post('/query', headers=headers, json=body)
            sent.append((name, r, outcome, expect))
            return r
        q('normale-document', H['t72-tech'], {**doc, 'question': f'[T72-TOKENS] Que fait le contrôleur redondant ? '
                                                                 f'{CANARY}'}, 'ok', 'answered')
        q('normale-maintenance', H['t72-reader'], {'question': 'Historique de maintenance de DEMO-EQ-ARRAY-01',
                                                   'provider': 'groq'}, 'ok', 'answered')
        q('refus-sans-jeton', {}, {'question': f'Question {CANARY}'}, 'refused', 'unauthenticated')
        q('refus-jeton-invalide', {'Authorization': f'Bearer {CANARY}'}, {'question': 'x'}, 'refused',
          'unauthenticated')
        q('refus-document-inconnu', H['t72-reader'], {'question': f'Doc ? {CANARY}', 'document_id': 'NOPE-T72',
                                                      'document_sha256': '0' * 64}, 'refused', 'unknown_document')
        q('refus-role-brouillon', H['t72-reader'], {'question': 'Crée un ticket pour DEMO-EQ-ARRAY-01 : bruit',
                                                    'provider': 'groq'}, 'refused', 'permission_denied')
        q('echec-fournisseur', H['t72-tech'], {**doc, 'question': '[T72-PLAN-UNAVAILABLE] Basculement ?'}, 'failed',
          'provider_error')
        q('degradee', H['t72-tech'], {**doc, 'top_pages': 1, 'question': '[T72-DEGRADE] Quelle procédure de secours ?'}, 'ok',
          'insufficient_evidence')
        q('rejet-invalide', H['t72-tech'], {'question': ''}, 'rejected', 'request_validation')
        c.post('/auth/login', json={'username': 't72-reader', 'password': CANARY})   # canari mot de passe
        after = summary(c, H['t72-admin'])
    log = ops_files()
    recs = [json.loads(line) for line in log.splitlines() if line.startswith('{')]
    by_id = {r['request_id']: r for r in recs}
    rows, ok_all = [], True
    for name, r, outcome, expect in sent:
        rid = r.headers.get('x-request-id')
        rec = by_id.get(rid) or {}
        body = r.json() if r.headers.get('content-type', '').startswith('application/json') else {}
        status_ok = (rec.get('status') == expect) if r.status_code == 200 else (rec.get('failure') == expect)
        if name == 'refus-role-brouillon':
            status_ok = rec.get('status') == 'permission_denied'
        calls_ok = rec.get('provider_calls') == (len(body.get('calls') or []) if r.status_code == 200 else 0)
        good = bool(rid) and rec.get('outcome') == outcome and status_ok and calls_ok
        ok_all &= good
        rows.append({'case': name, 'http': r.status_code, 'outcome': rec.get('outcome'), 'status': rec.get('status'),
                     'failure': rec.get('failure'), 'provider_calls': rec.get('provider_calls'),
                     'degraded': rec.get('degraded'), 'prompt_tokens': rec.get('prompt_tokens'), 'ok': good})
    for row in rows:
        print('   ', row)
    check('runtime', 'Chaque requête (normale, refusée, échouée, dégradée, rejetée) : identifiant serveur renvoyé '
                     '(X-Request-ID) et enregistrement exact (issue, statut/raison typée, appels fournisseur)', ok_all,
          [r_ for r_ in rows if not r_['ok']])
    deg = next(by_id[r.headers['x-request-id']] for n, r, *_ in sent if n == 'degradee')
    check('runtime', 'Réponse dégradée : drapeau, type rate_limit, limite de débit comptée, appel en erreur compté',
          deg['degraded'] and deg['degraded_error_kind'] == 'rate_limit' and deg['rate_limited']
          and deg['provider_call_errors'] == 1, {k: deg[k] for k in ('provider_calls', 'provider_call_errors')})
    fail = next(by_id[r.headers['x-request-id']] for n, r, *_ in sent if n == 'echec-fournisseur')
    check('runtime', 'Échec fournisseur : statut provider_error, raison typée « unavailable »',
          fail['status'] == 'provider_error' and fail['failure'] == 'unavailable', fail['failure'])
    norm = next(by_id[r.headers['x-request-id']] for n, r, *_ in sent if n == 'normale-document')
    maint = next(by_id[r.headers['x-request-id']] for n, r, *_ in sent if n == 'normale-maintenance')
    check('runtime', 'Jetons : rapportés → 1234/56 ; NON rapportés → null (jamais 0)',
          (norm['prompt_tokens'], norm['completion_tokens']) == (1234, 56)
          and maint['prompt_tokens'] is None and maint['completion_tokens'] is None
          and deg['prompt_tokens'] is None, {'norm': norm['prompt_tokens'], 'maint': maint['prompt_tokens']})
    d = {k: after[k] for k in ('by_outcome', 'provider_errors', 'degraded')}
    exp_outcome = {'ok': 3, 'refused': 4, 'failed': 1, 'rejected': 1}
    got_outcome = {k: after['by_outcome'].get(k, 0) - before['by_outcome'].get(k, 0) for k in exp_outcome}
    check('runtime', 'Agrégats : +9 requêtes ; issues ok 3 / refused 4 / failed 1 / rejected 1 ; 1 échec '
                     'fournisseur ; 1 limite de débit ; 1 dégradée',
          after['window']['requests'] - n0 == 9 and got_outcome == exp_outcome
          and after['provider_errors']['requests_failed_by_provider'] - before['provider_errors'][
              'requests_failed_by_provider'] == 1
          and after['provider_errors']['requests_rate_limited'] - before['provider_errors']['requests_rate_limited'] == 1
          and after['degraded']['requests'] - before['degraded']['requests'] == 1, {'outcome': got_outcome, **d})
    tok = after['tokens']['prompt']
    check('runtime', 'Agrégat jetons : n = requêtes avec usage rapporté, manquantes comptées à part, total sans 0 ajouté',
          tok['n'] == 1 and tok['total'] == 1234 and tok['n_missing'] == after['window']['requests'] - 1, tok)
    lat = after['latency_s']
    ran = sum(1 for r_ in recs if r_['workflow_ran'])
    check('runtime', 'Latence : mesurée seulement pour les requêtes ayant exécuté le graphe, les autres « sans mesure »',
          lat['total']['n'] == ran and lat['total']['n_missing'] == len(recs) - ran, lat['total'])
    logs = dc('logs', 'backend').stdout + dc('logs', 'backend').stderr
    check('runtime', 'Canaris (question, jeton porteur, mot de passe) absents du journal opérationnel et des journaux '
                     'du conteneur', CANARY not in log and CANARY not in logs,
          {'ops_log': CANARY in log, 'container_logs': CANARY in logs})
    fields = set().union(*(r_.keys() for r_ in recs))
    check('runtime', 'Journal opérationnel : aucun champ de contenu (question, réponse, document, utilisateur)',
          not fields & {'question', 'answer', 'document_id', 'user_id', 'username', 'filename', 'claims'},
          sorted(fields))
    audit = [line for line in logs.splitlines() if 'maintidoc.api' in line]
    check('runtime', 'Journal d’audit de sécurité séparé (stderr maintidoc.api) ; aucun enregistrement JSON '
                     'opérationnel dedans', audit and not any('"request_id"' in line for line in audit), len(audit))
    # rotation : requêtes refusées peu coûteuses jusqu'à plusieurs rotations
    with httpx.Client(base_url=API, timeout=60) as c:
        for _ in range(40):
            c.post('/query', json={'question': 'x'})
    log = ops_files()
    sizes = {line.split()[1]: int(line.split()[2]) for line in log.splitlines() if line.startswith('== ')}
    check('runtime', 'Rotation : requests.jsonl + .1 + .2 au plus (4 Ko chacun), pas de .3',
          set(sizes) == {'requests.jsonl', 'requests.jsonl.1', 'requests.jsonl.2'} and max(sizes.values()) <= 4096,
          sizes)
    r = dc('exec', '-T', 'backend', 'python', 'docker/backup.py')
    info = json.loads(r.stdout)
    man = json.loads(dc('exec', '-T', 'backend', 'cat', f"{info['backup']}/manifest.json").stdout)
    check('runtime', 'Sauvegarde backend : journal opérationnel inclus (ops_logs.tar.gz) avec les données',
          man.get('ops_logs') == 'ok' and 'ops_logs.tar.gz' in man['files'], list(man['files'])[:6])


# --- logfail : échec d'écriture → question non interrompue, avertissement ---

def logfail():
    with httpx.Client(base_url=API, timeout=120) as c:
        H = {u: login(c, u) for u in ('t72-admin', 't72-reader')}
        dc('exec', '-T', '-u', 'root', 'backend', 'chmod', '0555', '/app/ops')
        try:
            answers = [c.post('/query', headers=H['t72-reader'], json={
                'question': 'Historique de maintenance de DEMO-EQ-ARRAY-01', 'provider': 'groq'}) for _ in range(12)]
            st = c.get('/status', headers=H['t72-reader']).json()
            mon = summary(c, H['t72-admin'])
        finally:
            dc('exec', '-T', '-u', 'root', 'backend', 'chmod', '0755', '/app/ops')
    check('logfail', 'Écriture du journal impossible (dossier en lecture seule, rotation) : toutes les questions '
                     'répondent 200', all(a.status_code == 200 and a.json()['status'] == 'answered' for a in answers),
          [a.status_code for a in answers])
    check('logfail', 'Avertissement opérationnel : /status ops_logging=degraded, erreurs comptées dans la supervision',
          st.get('ops_logging') == 'degraded' and mon['logging']['write_errors'] > 0 and mon['warnings'],
          {'status': st.get('ops_logging'), 'errors': mon['logging']['write_errors'], 'warn': mon['warnings'][:1]})
    logs = dc('logs', 'backend').stdout
    check('logfail', 'Une seule ligne d’avertissement dans les journaux du conteneur (type d’erreur seulement)',
          logs.count('journal opérationnel inutilisable') == 1, logs.count('journal opérationnel inutilisable'))


# --- restart : recréation du backend → fenêtre rechargée ---

def restart():
    with httpx.Client(base_url=API, timeout=120) as c:
        before = summary(c, login(c, 't72-admin'))
    dc('up', '-d', '--force-recreate', 'backend')
    wait_http(f'{API}/health')
    with httpx.Client(base_url=API, timeout=120) as c:
        after = summary(c, login(c, 't72-admin'))
    check('restart', 'Recréation du conteneur backend : fenêtre rechargée depuis le volume du journal '
                     '(records_reloaded_at_start > 0, persisted, survives_restart)',
          after['storage']['records_reloaded_at_start'] > 0 and after['storage']['survives_restart']
          and after['logging']['state'] == 'ok',
          {'avant': before['window']['requests'], 'rechargées': after['storage']['records_reloaded_at_start']})
    check('restart', 'Après redémarrage, l’état du journal repart à « ok » (droits rétablis)',
          after['logging']['write_errors'] == 0)


# --- mlflow : import, idempotence, étiquettes, artefacts, canaris, arrêt, recréation, sauvegarde ---

def mlf(route, **params):
    return httpx.get(f'{MLF}{route}', params=params, timeout=60).raise_for_status()


def all_runs():
    exps = httpx.post(f'{MLF}/api/2.0/mlflow/experiments/search', json={'max_results': 100}, timeout=60).json()
    ids = [e['experiment_id'] for e in exps.get('experiments', []) if e['name'].startswith('maintidoc-eval')]
    runs = httpx.post(f'{MLF}/api/2.0/mlflow/runs/search', json={'experiment_ids': ids, 'max_results': 500},
                      timeout=60).json().get('runs', [])
    names = {e['experiment_id']: e['name'] for e in exps.get('experiments', [])}
    return runs, names


def tags(run):
    return {t['key']: t['value'] for t in run['data'].get('tags', [])}


def make_eval_copy():
    if EVAL.exists():
        shutil.rmtree(EVAL)
    (EVAL / 'runs').mkdir(parents=True)
    src = ROOT / 'eval' / 'task_6_1'
    for f in ('cases_v1.json', 'cases_v1.freeze.json'):
        shutil.copy2(src / f, EVAL / f)
    for d in (src / 'runs').iterdir():
        shutil.copytree(d, EVAL / 'runs' / d.name)
    can = EVAL / 'runs' / 'zz-canary-run'
    shutil.copytree(src / 'runs' / 'after-6-4-targeted', can)
    res = json.loads((can / 'results.json').read_text(encoding='utf-8'))
    res['run_id'] = can.name
    res['cases'][0]['auto']['search_query'] = CANARY
    res['cases'][0]['review']['explanation'] = CANARY
    (can / 'results.json').write_text(json.dumps(res), encoding='utf-8')
    man = json.loads((can / 'manifest.json').read_text(encoding='utf-8'))
    man['run_id'] = can.name
    man['params']['groq_api_key'] = CANARY
    man['environment'] = {'GROQ_API_KEY': CANARY, 'MAINTIDOC_AUTH_DB': CANARY}
    (can / 'manifest.json').write_text(json.dumps(man), encoding='utf-8')
    lines = (can / 'attempts.jsonl').read_text(encoding='utf-8').splitlines()
    a0 = json.loads(lines[0])
    a0['request']['question'] = CANARY
    a0['http_error_detail'] = CANARY
    a0['response']['excerpts_for_judging'] = [CANARY]
    (can / 'attempts.jsonl').write_text('\n'.join([json.dumps(a0)] + lines[1:]) + '\n', encoding='utf-8')


def run_import(*args):
    return dc('run', '--rm', 'mlflow-import', *args, profile=True, check_rc=False)


def mlflow_step():
    make_eval_copy()
    t = time.time()
    dc('up', '-d', 'mlflow', profile=True)
    ready = wait_http(f'{MLF}/health', 180)
    check('mlflow', 'MLflow démarre (profil tracking, 127.0.0.1:25000 en test)', True, f'{ready} s')
    ui = httpx.get(f'{MLF}/', timeout=30)
    check('mlflow', 'Interface MLflow servie (HTML)', ui.status_code == 200 and '<html' in ui.text.lower()[:500],
          ui.status_code)
    r1 = run_import()
    print(r1.stdout, r1.stderr[-500:])
    runs, names = all_runs()
    n1 = len(runs)
    check('mlflow', 'Import : 5 exécutions notées + canari importées, sondes sans résultats ignorées',
          r1.returncode == 0 and n1 == 6 and r1.stdout.count('ignoré') == 2, {'runs': n1, 'rc': r1.returncode})
    r2 = run_import()
    runs2, _ = all_runs()
    check('mlflow', 'Import relancé : aucun doublon (« déjà importé » × 6, même nombre d’exécutions)',
          len(runs2) == n1 and r2.stdout.count('déjà importé') == 6, {'runs': len(runs2)})
    scope = {tags(r)['source.run_id']: (names[r['info']['experiment_id']], tags(r)['eval.scope'],
                                         r['info']['run_name']) for r in runs2}
    targeted = {k for k, v in scope.items() if v[1] == 'targeted_subset'}
    full = {k for k, v in scope.items() if v[1] == 'full_benchmark'}
    check('mlflow', 'Portée : baseline-v1 et after-6-2 en « full benchmark » ; les autres dans l’expérience '
                    '« targeted subsets (NOT comparable) », nom [TARGETED n/16]',
          full == {'baseline-v1', 'after-6-2'} and all('TARGETED' in scope[k][2] and 'NOT comparable' in scope[k][0]
                                                       for k in targeted), scope)
    target = next(r for r in runs2 if tags(r)['source.run_id'] == 'after-6-4-targeted')
    met = {m['key']: m['value'] for m in target['data'].get('metrics', [])}
    check('mlflow', 'after-6-4-targeted : 6 cas tentés, 4 exécutés, erreurs d’exécution 2 et relances 2 visibles, '
                    '14 appels fournisseur sur toutes les tentatives, dénominateurs présents',
          met.get('cases_attempted') == 6 and met.get('cases_executed') == 4 and met.get('grade_execution_error') == 2
          and met.get('explicit_retries') == 2 and met.get('provider_calls_all_attempts') == 14
          and 'citations.supported_of_judged.denominator' in met, {k: met.get(k) for k in (
              'cases_attempted', 'cases_executed', 'grade_execution_error', 'provider_calls_all_attempts')})
    base = next(r for r in runs2 if tags(r)['source.run_id'] == 'baseline-v1')
    bmet = {m['key'] for m in base['data'].get('metrics', [])}
    check('mlflow', 'baseline-v1 : valeurs non mesurées absentes (degraded_cases), listées dans metrics.unavailable',
          'degraded_cases' not in bmet and 'degraded_cases' in tags(base)['metrics.unavailable'])
    can = next(r for r in runs2 if tags(r)['source.run_id'] == 'zz-canary-run')
    arts = mlf('/api/2.0/mlflow/artifacts/list', run_id=can['info']['run_id'], path='evaluation').json()
    files = [f['path'] for f in arts.get('files', [])]
    blob = json.dumps(can)
    for f in files:
        blob += httpx.get(f"{MLF}/get-artifact", params={'path': f, 'run_uuid': can['info']['run_id']},
                          timeout=60).raise_for_status().text
    check('mlflow', 'Artefacts consultables (manifeste, cas, tentatives, import_info) via le serveur MLflow',
          {'evaluation/evaluation_manifest.json', 'evaluation/cases.json', 'evaluation/attempts.json',
           'evaluation/import_info.json'} <= set(files), files)
    check('mlflow', 'Canaris (requête de recherche, relecture libre, clé, environnement, question, détail d’erreur, '
                    'extraits) absents des paramètres, étiquettes et artefacts', CANARY not in blob)
    # source modifiée → nouvelle révision distincte
    cr = EVAL / 'runs' / 'zz-canary-run' / 'results.json'
    res = json.loads(cr.read_text(encoding='utf-8'))
    res['cases'][4]['grade'] = 'partial'
    cr.write_text(json.dumps(res), encoding='utf-8')
    r3 = run_import('--run-id', 'zz-canary-run')
    runs3, _ = all_runs()
    revs = sorted((tags(r).get('source.revision'), tags(r).get('source.superseded_by_fingerprint', '')[:12])
                  for r in runs3 if tags(r)['source.run_id'] == 'zz-canary-run')
    check('mlflow', 'Source modifiée : nouvelle exécution « rev 2 », l’ancienne conservée et marquée superseded',
          len(runs3) == n1 + 1 and [r_[0] for r_ in revs] == ['1', '2'] and revs[0][1] and not revs[1][1],
          {'revisions': revs, 'out': r3.stdout.strip()[-150:]})
    stats = subprocess.run(['docker', 'stats', '--no-stream', '--format', '{{.Name}} {{.MemUsage}}'],
                           capture_output=True, text=True).stdout
    save_state(mlflow_memory=[line for line in stats.splitlines() if 'mlflow' in line],
               mlflow_start_s=round(time.time() - t, 1))
    # arrêt de MLflow : l'application continue
    dc('stop', 'mlflow', profile=True)
    env = dc('exec', '-T', 'backend', 'sh', '-c', 'env | cut -d= -f1').stdout.split()
    with httpx.Client(base_url=API, timeout=120) as c:
        H = login(c, 't72-reader')
        a = c.post('/query', headers=H, json={'question': 'Historique de maintenance de DEMO-EQ-ARRAY-01',
                                              'provider': 'groq'})
    check('mlflow', 'MLflow arrêté : le backend répond normalement (aucune variable ni dépendance MLflow)',
          a.status_code == 200 and a.json()['status'] == 'answered' and not any('MLFLOW' in e for e in env),
          a.status_code)
    # recréation : données de suivi conservées
    dc('up', '-d', '--force-recreate', 'mlflow', profile=True)
    wait_http(f'{MLF}/health', 180)
    runs4, _ = all_runs()
    again = httpx.get(f"{MLF}/get-artifact", params={'path': 'evaluation/cases.json',
                                                     'run_uuid': target['info']['run_id']}, timeout=60)
    check('mlflow', 'Recréation forcée du conteneur MLflow : exécutions et artefacts conservés (volume)',
          len(runs4) == len(runs3) and again.status_code == 200, len(runs4))
    out = dc('run', '--rm', '--no-deps', '--entrypoint', 'python', 'mlflow', 'docker/backup_tracking.py', 'backup',
             profile=True)
    info = json.loads(out.stdout.strip().splitlines()[-1])
    ver = dc('run', '--rm', '--no-deps', '--entrypoint', 'python', 'mlflow', 'docker/backup_tracking.py', 'restore',
             info['backup'], profile=True)
    check('mlflow', 'Sauvegarde du suivi (SQLite cohérente + artefacts + manifeste) et vérification des empreintes',
          info['runs'] == len(runs4) and 'Vérification OK' in ver.stdout, info)
    # restauration RÉELLE dans un stockage jetable (volume séparé), servie par un MLflow temporaire
    disk = dc('exec', '-T', 'mlflow', 'sh', '-c', f'grep -rl {CANARY} /mlflow | wc -l', profile=True).stdout.strip()
    check('mlflow', 'Canari absent des fichiers réellement stockés (mlflow.db + /mlflow/artifacts, sur le volume)',
          disk == '0', f'fichiers contenant le canari : {disk}')
    dc('stop', 'mlflow', profile=True)
    vol, name = f'{PROJECT}_mlflow_restore_scratch', f'{PROJECT}-mlflow-restore'
    bk = str(TEST_DIR.resolve())
    sh = lambda *a: subprocess.run(['docker', *a], capture_output=True, text=True, encoding='utf-8', errors='replace')
    sh('rm', '-f', name); sh('volume', 'rm', vol)
    rs = sh('run', '--rm', '--network', 'none', '-v', f'{vol}:/mlflow', '-v', f'{bk}:/backups', '--entrypoint', 'python',
            'maintidoc-mlflow:7.2', 'docker/backup_tracking.py', 'restore', info['backup'], '--confirm')
    sv = sh('run', '-d', '--name', name, '-p', '127.0.0.1:25001:5000', '-v', f'{vol}:/mlflow', '--memory', '768m',
            'maintidoc-mlflow:7.2', 'mlflow', 'server', '--host', '0.0.0.0', '--port', '5000', '--workers', '1',
            '--backend-store-uri', 'sqlite:////mlflow/mlflow.db', '--artifacts-destination', '/mlflow/artifacts',
            '--serve-artifacts', '--allowed-hosts', 'localhost:25001,127.0.0.1:25001')
    try:
        wait_http('http://127.0.0.1:25001/health', 180)
        exps = httpx.post('http://127.0.0.1:25001/api/2.0/mlflow/experiments/search', json={'max_results': 100},
                          timeout=60).json()
        ids = [e['experiment_id'] for e in exps.get('experiments', []) if e['name'].startswith('maintidoc-eval')]
        rr = httpx.post('http://127.0.0.1:25001/api/2.0/mlflow/runs/search',
                        json={'experiment_ids': ids, 'max_results': 500}, timeout=60).json().get('runs', [])
        art = httpx.get('http://127.0.0.1:25001/get-artifact', params={'path': 'evaluation/cases.json',
                        'run_uuid': target['info']['run_id']}, timeout=60)
        ok = rs.returncode == 0 and len(rr) == len(runs4) and art.status_code == 200 and art.text == again.text
        check('mlflow', 'Restauration effective dans un volume jetable + serveur MLflow temporaire : mêmes exécutions, '
                        'artefact identique octet pour octet', ok,
              {'restore_rc': rs.returncode, 'runs': len(rr), 'artifact_identical': art.text == again.text,
               'out': rs.stdout.strip()[-120:]})
    finally:
        sh('rm', '-f', name); sh('volume', 'rm', vol)
        left = sh('volume', 'ls', '-q', '--filter', f'name={vol}').stdout.strip()
        print('stockage de restauration jetable supprimé :', not left, '| serveur temporaire', sv.returncode)


def ui():
    dc('up', '-d', 'frontend')
    wait_http('http://127.0.0.1:28501/_stcore/health')
    print('Frontend de test : http://127.0.0.1:28501 (vérification visuelle du panneau de supervision)')


def teardown():
    dc('down', profile=True)   # SANS -v
    vols = subprocess.run(['docker', 'volume', 'ls', '-q', '--filter', f'name={PROJECT}_'], capture_output=True,
                          text=True).stdout.split()
    for v in vols:
        if v.startswith(f'{PROJECT}_'):
            subprocess.run(['docker', 'volume', 'rm', v], capture_output=True)
    left = subprocess.run(['docker', 'volume', 'ls', '-q', '--filter', f'name={PROJECT}_'], capture_output=True,
                          text=True).stdout.split()
    shutil.rmtree(TEST_DIR, ignore_errors=True)
    print('volumes de test supprimés :', vols, '— restants :', left)


if __name__ == '__main__':
    step = sys.argv[1]
    {'init': init, 'runtime': runtime, 'logfail': logfail, 'restart': restart, 'mlflow': mlflow_step, 'ui': ui,
     'teardown': teardown}[step]()
