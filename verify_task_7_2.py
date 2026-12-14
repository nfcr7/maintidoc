"""Tâche 7.2 — tests unitaires du journal opérationnel (ops_metrics) et de l'import d'évaluations (sans MLflow).

Aucun réseau, aucun modèle, aucun fournisseur ; uniquement des dossiers temporaires (jamais data/).
Usage : .venv\\Scripts\\python verify_task_7_2.py
"""
from __future__ import annotations

import json
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / 'docker' / 'mlflow'))
import ops_metrics as ops  # noqa: E402
import import_evaluations as ie  # noqa: E402

RESULTS = []
CANARY = 'CANARY-7f3a9c-SECRET'


def check(name, ok, detail=''):
    RESULTS.append(bool(ok))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f' — {detail}' if detail and not ok else ''))


def final(status='answered', *, calls=(), gen_calls=(), degraded=None, route='document', mcp=0, deterministic=None,
          error_kind=None):
    return {'status': status, 'route': route, 'question': CANARY, 'calls': list(calls), 'mcp_calls': [{}] * mcp,
            'degraded': degraded, 'timings': {'planning_s': 0.5, 'retrieval_s': 1.0, 'maintenance_s': None,
                                              'generation_s': 0.7, 'total_s': 2.3},
            'result': {'status': status, 'provider': 'groq', 'model': 'm', 'calls': list(gen_calls),
                       'deterministic': deterministic, 'error_kind': error_kind, 'answer': {'claims': [CANARY]}}}


def main():
    tmp = Path(tempfile.mkdtemp(prefix='t72-'))
    try:
        # --- dérivation depuis l'état final ---
        d = ops.from_final(final(calls=[{'node': 'plan'}, {'node': 'generate', 'provider': 'groq'}],
                                 gen_calls=[{'provider': 'groq', 'prompt_tokens': None, 'completion_tokens': None}]))
        check('Jetons non rapportés → null (jamais 0)', d['prompt_tokens'] is None and d['completion_tokens'] is None
              and d['tokens_scope'] is None, d)
        d = ops.from_final(final(gen_calls=[{'prompt_tokens': 1200, 'completion_tokens': 80}]))
        check('Jetons rapportés → sommés, portée indiquée', d['prompt_tokens'] == 1200 and d['completion_tokens'] == 80
              and d['tokens_scope'] == 'final_generation_round')
        d = ops.from_final(final(gen_calls=[{'prompt_tokens': 1200, 'completion_tokens': 80},
                                            {'prompt_tokens': None, 'completion_tokens': None}]))
        check('Jetons partiels → null (pas de somme partielle trompeuse)', d['prompt_tokens'] is None)
        d = ops.from_final(final('insufficient_evidence', calls=[{'node': 'plan'}, {'node': 'generate'},
                                                                 {'node': 'generate', 'error_kind': 'rate_limit'}],
                                 degraded={'error_kind': 'rate_limit'}))
        check('Mode dégradé : drapeau, type, appel en erreur compté, limite de débit',
              d['degraded'] and d['degraded_error_kind'] == 'rate_limit' and d['provider_call_errors'] == 1
              and d['rate_limited'] and d['provider_calls'] == 3 and d['failure'] is None)
        d = ops.from_final(final('provider_error', calls=[{'node': 'plan', 'error_kind': 'unavailable'}],
                                 error_kind=None))
        check('Échec fournisseur : raison typée', d['failure'] == 'provider_error' and d['provider_call_errors'] == 1)
        check('Issue : ok / refused / rejected / failed',
              (ops.outcome_of(200, 'answered'), ops.outcome_of(401, None), ops.outcome_of(404, None),
               ops.outcome_of(200, 'permission_denied'), ops.outcome_of(503, None, 'busy'),
               ops.outcome_of(503, None, 'policy_unavailable'), ops.outcome_of(200, 'provider_error'),
               ops.outcome_of(422, None)) ==
              ('ok', 'refused', 'refused', 'refused', 'rejected', 'failed', 'failed', 'rejected'))

        # --- liste blanche : aucun champ de contenu ---
        mon = ops.OpsMonitor(str(tmp / 'ops'), max_bytes=4096, backups=2, window=50)
        mon.record({**ops.from_final(final()), 'question': CANARY, 'answer': CANARY, 'token': CANARY,
                    'http_status': 200, 'outcome': 'ok', 'request_id': 'r1', 'ts': ops.now()})
        text = (tmp / 'ops' / 'requests.jsonl').read_text(encoding='utf-8')
        check('Liste blanche : question/réponse/jeton absents du journal', CANARY not in text
              and set(json.loads(text.splitlines()[0])) == set(ops.FIELDS))

        # --- rotation bornée ---
        for i in range(200):
            mon.record({'request_id': f'r{i}', 'http_status': 200, 'outcome': 'ok', 'status': 'answered',
                        'total_s': 1.0, 'workflow_ran': True})
        files = sorted(p.name for p in (tmp / 'ops').iterdir())
        sizes = [p.stat().st_size for p in (tmp / 'ops').iterdir()]
        check('Rotation : 1 fichier courant + 2 sauvegardes au plus, chacun ≤ max_bytes',
              files == ['requests.jsonl', 'requests.jsonl.1', 'requests.jsonl.2'] and max(sizes) <= 4096, files)
        check('Fenêtre bornée en mémoire (50)', len(mon.records) == 50)
        for h in mon.logger.handlers:
            h.close()

        # --- redémarrage : fenêtre rechargée depuis le journal ---
        kept = sum(len(p.read_text(encoding='utf-8').splitlines()) for p in (tmp / 'ops').iterdir())
        mon2 = ops.OpsMonitor(str(tmp / 'ops'), max_bytes=4096, backups=2, window=50)
        s = mon2.summary()
        check('Redémarrage : fenêtre rechargée depuis les fichiers conservés (min(fenêtre, lignes conservées))',
              0 < mon2.loaded_from_log == min(50, kept) and s['storage']['survives_restart']
              and s['window']['requests'] == mon2.loaded_from_log, (kept, mon2.loaded_from_log))
        for h in mon2.logger.handlers:
            h.close()

        # --- agrégats : manquant ≠ 0 ---
        recs = [{k: None for k in ops.FIELDS} | r for r in (
            {'outcome': 'ok', 'status': 'answered', 'total_s': 2.0, 'provider_calls': 2, 'workflow_ran': True,
             'http_status': 200, 'ts': 'a'},
            {'outcome': 'refused', 'http_status': 401, 'provider_calls': 0, 'failure': 'unauthenticated', 'ts': 'b'},
            {'outcome': 'failed', 'status': 'provider_error', 'provider_calls': 1, 'provider_call_errors': 1,
             'rate_limited': True, 'total_s': 1.0, 'workflow_ran': True, 'http_status': 200, 'failure': 'rate_limit',
             'ts': 'c'})]
        s = ops.summarize(recs, 500)
        check('Latence : n mesurées et n manquantes séparées', s['latency_s']['total']['n'] == 2
              and s['latency_s']['total']['n_missing'] == 1)
        check('Jetons absents → n=0, valeurs null (pas 0)', s['tokens']['prompt']['n'] == 0
              and s['tokens']['prompt']['total'] is None and s['tokens']['prompt']['n_missing'] == 3)
        check('Erreurs fournisseur / limites de débit comptées',
              s['provider_errors']['requests_failed_by_provider'] == 1 and s['provider_errors']['requests_rate_limited']
              == 1 and s['by_outcome'] == {'ok': 1, 'refused': 1, 'failed': 1})
        check('Fenêtre explicite (taille et bornes)', s['window'] == {'max_requests': 500, 'requests': 3,
                                                                    'from': 'a', 'to': 'c'})

        # --- échec d'écriture : jamais d'exception, avertissement ---
        blocker = tmp / 'not-a-dir'
        blocker.write_text('x')
        mon3 = ops.OpsMonitor(str(blocker / 'sub'))
        mon3.record({'http_status': 200, 'outcome': 'ok'})
        h = mon3.health()
        check('Dossier de journal inutilisable : pas d’exception, mémoire seulement, état degraded',
              h['state'] == 'degraded' and h['write_errors'] >= 1 and len(mon3.records) == 1
              and mon3.summary()['warnings'])
        mon4 = ops.OpsMonitor(str(tmp / 'ops4'))
        handler = mon4.logger.handlers[0]
        handler.emit = lambda record: handler.handleError(record)   # simule une écriture qui échoue
        try:
            raise OSError('disk full')
        except OSError:
            mon4.record({'http_status': 200, 'outcome': 'ok'})
        check('Écriture en échec : requête non interrompue, erreur comptée et signalée',
              mon4.health()['write_errors'] == 1 and len(mon4.records) == 1 and mon4.summary()['warnings'])
        handler.close()

        # --- import : assainissement, canaris, empreinte, portée ---
        src = tmp / 'runs' / 'canary-run'
        shutil.copytree(ROOT / 'eval' / 'task_6_1' / 'runs' / 'after-6-4-targeted', src)
        res = json.loads((src / 'results.json').read_text(encoding='utf-8'))
        res['run_id'] = 'canary-run'
        res['cases'][0]['auto']['search_query'] = CANARY
        res['cases'][0]['review']['explanation'] = CANARY
        res['cases'][0]['question'] = CANARY
        (src / 'results.json').write_text(json.dumps(res), encoding='utf-8')
        man = json.loads((src / 'manifest.json').read_text(encoding='utf-8'))
        man['run_id'] = 'canary-run'
        man['params']['groq_api_key'] = CANARY
        man['env'] = {'GROQ_API_KEY': CANARY}
        man['sessions'][0]['password'] = CANARY
        (src / 'manifest.json').write_text(json.dumps(man), encoding='utf-8')
        lines = (src / 'attempts.jsonl').read_text(encoding='utf-8').splitlines()
        a0 = json.loads(lines[0])
        a0['request']['question'] = CANARY
        a0['http_error_detail'] = CANARY
        a0['transport_error'] = CANARY
        a0['response']['excerpts_for_judging'] = [CANARY]
        (src / 'attempts.jsonl').write_text('\n'.join([json.dumps(a0)] + lines[1:]) + '\n', encoding='utf-8')
        run = ie.load_run(src, ROOT / 'eval' / 'task_6_1')
        arts = ie.artifacts(run['sanitized'], {'fingerprint': run['fingerprint']})
        blob = b''.join(arts.values()).decode('utf-8') + json.dumps(ie.mlflow_metrics(run['sanitized']))
        check('Import : canaris (question, requête, relecture libre, clé, env, mot de passe, erreurs) absents',
              CANARY not in blob)
        check('Import : portée targeted_subset (6/16) étiquetée', run['sanitized']['scope'] == 'targeted_subset'
              and len(run['sanitized']['cases_attempted']) == 6)
        again = ie.load_run(src, ROOT / 'eval' / 'task_6_1')
        check('Import : empreinte stable pour une source identique', again['fingerprint'] == run['fingerprint'])
        res['cases'][4]['grade'] = 'partial'
        (src / 'results.json').write_text(json.dumps(res), encoding='utf-8')
        check('Import : source modifiée → empreinte différente',
              ie.load_run(src, ROOT / 'eval' / 'task_6_1')['fingerprint'] != run['fingerprint'])
        bad = json.loads((src / 'results.json').read_text(encoding='utf-8'))
        bad['review']['method'] = 'used key gsk_ABCDEFGHIJKLMNOP'
        (src / 'results.json').write_text(json.dumps(bad), encoding='utf-8')
        try:
            ie.load_run(src, ROOT / 'eval' / 'task_6_1')
            refused = False
        except ValueError:
            refused = True
        check('Import : motif de clé dans un champ autorisé → import refusé', refused)
        full = ie.load_run(ROOT / 'eval' / 'task_6_1' / 'runs' / 'baseline-v1', ROOT / 'eval' / 'task_6_1')
        mets, unavailable = ie.mlflow_metrics(full['sanitized'])
        check('Import : baseline-v1 full_benchmark ; degraded_cases absent (non mesuré), pas 0',
              full['sanitized']['scope'] == 'full_benchmark' and 'degraded_cases' not in mets
              and 'degraded_cases' in unavailable)
        check('Import : dénominateurs enregistrés avec chaque taux',
              all(f'{k}.denominator' in mets for k in ('evidence.groups_sent', 'citations.supported_of_judged')))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print(f'{sum(RESULTS)}/{len(RESULTS)} PASS')
    return 0 if all(RESULTS) else 1


if __name__ == '__main__':
    sys.exit(main())
