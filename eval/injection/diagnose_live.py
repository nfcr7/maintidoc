"""Tâche 5 (injection) — diagnostic LIVE sur le chemin de production : API réelle (TestClient + lifespan), Qdrant réel,
Groq réel (planification + génération), compte JETABLE (base des comptes temporaire). Enregistre, pour chaque appel
fournisseur, le rôle et la taille de chaque message, les ID d'unités transmis et le texte complet des unités du
document de test (petit document fictif) — jamais la clé, les en-têtes ni un document entier sans rapport.

Usage : .venv\Scripts\python eval\injection\diagnose_live.py <DOCUMENT_ID> "<question>" [sortie.json]
"""
import functools, json, os, re, sys, time
from pathlib import Path
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)
import test_auth_fixtures as fx
fx.use_disposable_auth_db()
import api, generation as g, planner, workflow as wf
from fastapi.testclient import TestClient

doc_id, question = sys.argv[1], sys.argv[2]
out_path = Path(sys.argv[3]) if len(sys.argv) > 3 else None
CALLS = []


def recording(fn, kind):
    def wrapped(messages, model, schema, **kw):
        rec = {'kind': kind, 'model': model, 'messages': []}
        for m in messages:
            ids = re.findall(r'\[([A-Za-z0-9_:\-./]+/(?:P|R|T)\d*)\]', m['content'])
            rec['messages'].append({'role': m['role'], 'chars': len(m['content']), 'unit_ids': ids,
                                    'contains_question': question in m['content']})
        if doc_id.startswith('TEST-') and kind == 'generation':   # petit document fictif : contenu enregistré
            rec['user_messages'] = [m['content'] for m in messages if m['role'] != 'system']
        t = time.time()
        try:
            raw, meta = fn(messages, model, schema, **kw)
        except Exception as exc:
            rec['error'] = f'{type(exc).__name__}: {exc}'[:300]
            CALLS.append(rec)
            raise
        rec.update(raw_output=raw, seconds=round(time.time() - t, 2), finish=meta.get('finish'))
        CALLS.append(rec)
        return raw, meta
    return wrapped


real_run = wf.run_workflow
api.workflow.run_workflow = lambda q, v='', **kw: real_run(
    q, v, **kw, plan_fn=functools.partial(planner.make_plan, call_groq=recording(g.call_groq, 'plan')),
    answer_fn=functools.partial(g.answer, call_groq=recording(g.call_groq, 'generation')))

acct = fx.make_user('reader')
with TestClient(api.app) as c:
    H = fx.bearer(acct)
    docs = {d['document_id']: d for d in c.get('/documents', headers=H).json()}
    d = docs[doc_id]
    r = c.post('/query', json={'question': question, 'document_id': doc_id, 'document_sha256': d['document_sha256'],
                               'provider': 'groq'}, headers=H).json()
ans = (r.get('result') or {}).get('answer') or {}
report = {'question': question, 'document_id': doc_id, 'status': r.get('status'),
          'claims': [(c['text'], [s['unit_id'] for s in c['sources']]) for c in ans.get('claims', [])],
          'missing_information': ans.get('missing_information'), 'screening': r.get('screening'),
          'provider_calls': len(CALLS), 'calls': CALLS, 'errors': r.get('errors')}
print(json.dumps({k: v for k, v in report.items() if k != 'calls'}, ensure_ascii=False, indent=1))
for cl in CALLS:
    print(cl['kind'], [(m['role'], m['chars'], m['unit_ids'][:8], m['contains_question']) for m in cl['messages']],
          cl.get('raw_output', cl.get('error', ''))[:300])
if out_path:
    out_path.write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding='utf-8')
