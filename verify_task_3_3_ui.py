"""MaintiDoc — tâche 3.3 : Streamlit (AppTest) → HTTP réel → API (uvicorn, même processus) → workflow SIMULÉ.

[MOCK] workflow.run_workflow seulement (aucun modèle, aucun fournisseur). Le registre des documents, la garde
resolve_document et Qdrant sont RÉELS (Qdrant doit tourner). Vérifie aussi l'erreur affichée quand l'API est arrêtée.
Remplace verify_task_3_2_ui.py (l'application ne lance plus le graphe dans son propre processus).

Usage : .venv\\Scripts\\python verify_task_3_3_ui.py
"""
from __future__ import annotations

import os
import sys
import threading
import time

import httpx
import uvicorn
from streamlit.testing.v1 import AppTest

import test_auth_fixtures as fx
fx.use_disposable_auth_db()   # tâche 5.1 : compte jetable ; connexion par le VRAI formulaire de l'application
import api  # noqa: E402
import workflow  # noqa: E402

PORT = 8765
CLAR = 'De quel code parlez-vous ?'
CALLS, results = [], []


def check(name, ok, detail=''):
    results.append(bool(ok))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f' — {detail}' if detail else ''))


def fake_run(question, visual_query='', *, document_id, document_sha256, followup=False, **kw):
    """[MOCK] 1re soumission → clarification ; suivi → insuffisant (sans recherche, sans fournisseur)."""
    CALLS.append({'question': question, 'followup': followup})
    clar = not followup
    answer = {'status': 'needs_clarification' if clar else 'insufficient_evidence', 'claims': [],
              'clarification_question': CLAR if clar else '', 'missing_information': '' if clar else 'non trouvé',
              'ocr_warnings': []}
    result = {'status': answer['status'], 'answer': answer, 'errors': [], 'error_kind': None,
              'calls': [{'provider': 'groq', 'attempt': 'planification', 'seconds': 0.0}], 'drafts': [],
              'provider_requested': 'auto', 'provider': None, 'model': None, 'fallback': None, 'units_sent': [],
              'budget': None, 'seconds': 0.0}
    cur = api.read_current(document_id)
    return {'question': question, 'followup': followup, 'document_id': document_id, 'document_sha256': document_sha256,
            'doc_state': (document_sha256, cur.get('revision'), None), 'status': answer['status'], 'errors': [],
            'result': result, 'retrieval': None, 'selected_tool': None, 'round': 0,
            'calls': [{'node': 'plan', 'round': 0, 'provider': 'groq', 'model': 'm', 'attempt': 'planification',
                       'seconds': 0.0}], 'call_budget': 3, 'budget_exhausted': False, 'plan': None,
            'plan_info': {'source': 'planner', 'note': None, 'errors': []},
            'trace': [{'node': 'plan', 'status': answer['status'], 'seconds': 0.0, 'provider_calls': 1, 'calls': []}],
            'timings': {'planning_s': 0.0, 'retrieval_s': None, 'generation_s': None, 'total_s': 0.0}}


def button(at, label):
    return next(b for b in at.button if b.label == label)


def login(at, account):
    """Connexion par le formulaire Streamlit (HTTP réel → /auth/login)."""
    at.run()
    next(t for t in at.text_input if t.label == 'Identifiant').input(account['username'])
    next(t for t in at.text_input if t.label == 'Mot de passe').input(account['password'])
    button(at, 'Se connecter').click().run()
    return at


def texts(at):
    return ' '.join(str(x.value) for x in [*at.warning, *at.markdown, *at.caption, *at.error, *at.info])


def main() -> int:
    print('[MOCK] workflow.run_workflow simulé ; HTTP, API, registre, garde de document et Qdrant réels.')
    workflow.run_workflow = fake_run
    server = uvicorn.Server(uvicorn.Config(api.app, host='127.0.0.1', port=PORT, log_level='warning'))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(100):
        try:
            httpx.get(f'http://127.0.0.1:{PORT}/health', timeout=1)
            break
        except httpx.HTTPError:
            time.sleep(0.1)
    os.environ['MAINTIDOC_API_URL'] = f'http://127.0.0.1:{PORT}'
    reader = fx.make_user('reader')

    a = login(AppTest.from_file('app.py', default_timeout=180), reader)
    docs = [s for s in a.selectbox if s.label == 'Document indexé']
    check('Application rendue via l’API : liste des documents (registre réel), requête visuelle vide par défaut',
          not a.exception and docs and 'SAN-MAN-001' in docs[0].format_func(docs[0].value)
          and next(t for t in a.text_input if t.label.startswith('Requête visuelle')).value == '')
    question = a.text_area[0].value
    button(a, 'Ask MaintiDoc').click().run()
    pend = a.session_state['pending'] if 'pending' in a.session_state else None
    check('Clarification demandée via l’API : affichée, en attente dans la session (origine + question seulement)',
          pend and pend['original'] == question and pend['clarification'] == CLAR and CLAR in texts(a)
          and set(pend) == {'original', 'clarification', 'document_id', 'document_sha256', 'input'})

    b = login(AppTest.from_file('app.py', default_timeout=180), reader)
    check('Isolation : une autre session ne voit ni la clarification ni le résultat de la première',
          'pending' not in b.session_state and 'run' not in b.session_state
          and not any(t.label == 'Votre précision' for t in b.text_input))

    next(t for t in a.text_input if t.label == 'Votre précision').input('Le code AL-03.').run()
    button(a, 'Répondre et relancer').click().run()
    last = CALLS[-1]
    check('Réponse : le backend reçoit la question d’origine et combine clarification + réponse (followup=True) ; '
          'clarification effacée à la fin',
          last['followup'] and last['question'] == workflow.followup_question(pend, 'Le code AL-03.')
          and 'pending' not in a.session_state and a.session_state['run']['result']['status'] == 'insufficient_evidence'
          and not a.exception)
    button(a, 'Ask MaintiDoc').click().run()
    button(a, 'Annuler la clarification').click().run()
    check('« Annuler la clarification » → état et résultat effacés', 'pending' not in a.session_state
          and 'run' not in a.session_state)
    button(a, 'Ask MaintiDoc').click().run()
    a.text_area[0].input('Une tout autre question ?').run()
    check('Demande modifiée → clarification abandonnée et résultat périmé masqué', 'pending' not in a.session_state
          and 'relancez « Ask MaintiDoc »' in texts(a))

    api.RES.workflow_lock.acquire()
    try:
        button(a, 'Ask MaintiDoc').click().run()
    finally:
        api.RES.workflow_lock.release()
    check('API occupée → erreur claire affichée (503 busy), aucune exécution', 'busy' in texts(a)
          and 'run' not in a.session_state)

    server.should_exit = True
    thread.join(timeout=10)
    c = login(AppTest.from_file('app.py', default_timeout=60), reader)
    check('API arrêtée → message clair « injoignable » avec la commande de démarrage, application arrêtée proprement',
          not c.exception and any('injoignable' in str(e.value) and 'uvicorn api:app' in str(e.value) for e in c.error))
    print(f'\n{sum(results)} réussis, {len(results) - sum(results)} échoués')
    return 0 if all(results) else 1


if __name__ == '__main__':
    sys.exit(main())
