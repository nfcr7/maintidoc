"""MaintiDoc — tâche 3.3 : tests de l'API FastAPI (TestClient), workflow et accès Qdrant SIMULÉS.

[MOCK] : workflow.run_workflow, la résolution du document (resolve_document), le client Qdrant et la configuration
fournisseur (clé factice) sont remplacés. Le registre est un dossier temporaire. Aucun modèle, aucun réseau.

Usage : .venv\\Scripts\\python verify_task_3_3_api.py
"""
from __future__ import annotations

import copy
import json
import sys
import tempfile
from pathlib import Path

from fastapi.testclient import TestClient

import test_auth_fixtures as fx
fx.use_disposable_auth_db()   # tâche 5.1 : compte jetable, vrai auth.login ; l'authentification reste active
import api  # noqa: E402
import generation
import retrieval
import versions
import workflow

KEY = 'gsk_FAKE_TEST_KEY_never_real_0123456789'
SHA, OLD_SHA, SHA_B = 'a' * 64, 'b' * 64, 'c' * 64
results = []


def check(name, ok, detail=''):
    results.append(bool(ok))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f' — {detail}' if detail else ''))


# --- [MOCK] configuration, registre temporaire, Qdrant ---
generation.load_settings = lambda env_file=None: {'groq_key': KEY, 'groq_model': 'openai/gpt-oss-20b',
                                                  'groq_configured': True}
TMP = Path(tempfile.mkdtemp(prefix='maintidoc_api_'))
versions.DOCUMENTS_DIR = api.DOCUMENTS_DIR = TMP


def register(doc, sha, **extra):
    (TMP / doc).mkdir(parents=True, exist_ok=True)
    (TMP / doc / 'current.json').write_text(json.dumps({'document_id': doc, 'document_sha256': sha,
                                                        'source_filename': f'{doc}.pdf', 'revision': 3, **extra}),
                                            encoding='utf-8')


register('DOC-A', SHA)
register('DOC-R', SHA_B, state='reindexing')
fx.grant('DOC-A', ('reader',)); fx.grant('DOC-R', ('reader',))   # tâche 5.2 : droit explicite (base de politiques jetable)
QDRANT = {'down': False}
LOADS = []


def fake_resolve(client, sha, text_ids, image_ids):
    if QDRANT['down']:
        raise retrieval.RetrievalError('Qdrant inaccessible ou en erreur : ConnectError')
    doc = next(p.parent.name for p in TMP.glob('*/current.json')
               if json.loads(p.read_text(encoding='utf-8'))['document_sha256'] == sha)
    retrieval.read_state(doc)   # garde existante : refuse une réindexation
    return doc


retrieval.resolve_document = fake_resolve
api.RES.client = lambda: 'fake-client'
api.RES.expected_ids = lambda document_id, sha: ([], [])
for name in ('text_encoder', 'image_encoder', 'reranker'):
    setattr(api.RES, name, (lambda n: (lambda: LOADS.append(n)))(name))

# --- [MOCK] workflow ---
CALLS = []
NEXT = {}
UNIT = {'unit_id': 'P05-TAB01-C00/R3', 'chunk_id': 'P05-TAB01-C00', 'element_id': 'P05-TAB01', 'page': 5,
        'type': 'tableau', 'document_id': 'DOC-A', 'document_sha256': SHA, 'extraction_method': 'native',
        'text_rank': 2, 'text': 'AL-03 | Rouge | Volume indisponible', 'header': 'Code | Etat | Signification'}


def final_state(question, status='answered', followup=False, answer=None, gen_status=None, retrieval_ok=True,
                error_kind=None, errors=()):
    ans = answer
    if ans is None and status in workflow.generation.STATUSES:
        ans = {'status': status, 'claims': [{'text': 'Le code AL-03 signale un volume indisponible.',
                                             'sources': [UNIT]}] if status == 'answered' else [],
               'clarification_question': 'Quel code ?' if status == 'needs_clarification' else '',
               'missing_information': 'non trouvé' if status == 'insufficient_evidence' else '', 'ocr_warnings': []}
    result = {'status': gen_status or status, 'answer': ans, 'errors': list(errors), 'error_kind': error_kind,
              'calls': [{'provider': 'groq', 'model': 'm', 'attempt': 'initial', 'seconds': 0.1}], 'drafts': [],
              'provider_requested': 'auto', 'provider': 'groq', 'model': 'm', 'fallback': None, 'units_sent': ['x'],
              'budget': {'prompt_tokens': 10, 'limit': 12000, 'counter': 'estimation', 'omitted': []}, 'seconds': 0.1,
              'evidence_ids': ['P05-TAB01-C00']}
    retr = {'state': (SHA, 3, None), 'evidence': [{'id': 'P05-TAB01-C00', 'page': 5, 'type': 'tableau', 'content': 'x'}],
            'images': [{'element_id': 'P05-IMG01', 'page': 5, 'id': 'P05-IMG01', 'image_path': 'data/x.png'}],
            'page_images': [{'element_id': 'P05-IMG01', 'page': 5, 'figure_id': 'FIG-04', 'image_path': 'data/x.png'},
                            {'element_id': 'P02-IMG01', 'page': 2, 'figure_id': 'FIG-01', 'image_path': 'C:/secret.png'}],
            'text_hits': [{'id': 'P05-TAB01-C00', 'image_path': None}], 'visual_hits': [], 'pages': []} \
        if retrieval_ok else None
    return {'question': question, 'followup': followup, 'document_id': 'DOC-A', 'document_sha256': SHA,
            'doc_state': (SHA, 3, None), 'status': status, 'errors': list(errors),
            'result': result if status not in ('retrieval_error',) else None, 'retrieval': retr,
            'plan': {'action': 'search'}, 'plan_info': {'source': 'planner', 'note': None, 'errors': []},
            'selected_tool': 'text_retrieval', 'round': 1, 'rounds': [], 'calls': [{'node': 'plan'}, {'node': 'generate'}],
            'call_budget': 3, 'budget_exhausted': False, 'trace': [{'node': 'plan', 'status': 'ok', 'seconds': 0.1}],
            'timings': {'planning_s': 0.1, 'retrieval_s': 0.2, 'generation_s': 0.1, 'total_s': 0.4}}


def fake_run(question, visual_query='', **kw):
    CALLS.append({'question': question, 'visual_query': visual_query, **kw})
    if NEXT.get('raise'):
        raise NEXT['raise']
    return final_state(question, followup=kw.get('followup', False), **NEXT.get('kw', {}))


workflow.run_workflow = fake_run
client = TestClient(api.app, headers=fx.bearer(fx.make_user('reader')))
BODY = {'question': 'Ce code est-il grave ?', 'document_id': 'DOC-A', 'document_sha256': SHA}


def post(body=None, **over):
    return client.post('/query', json={**(body or BODY), **over})


def main() -> int:
    print('[MOCK] workflow, résolution du document, Qdrant et clé fournisseur simulés ; registre temporaire.')
    r = client.get('/status')   # tâche 5.1 : /health public minimal ; détails sous /status (authentifié)
    check('GET /status : 200, léger (aucun modèle chargé), sans clé', r.status_code == 200 and r.json()['status'] == 'ok'
          and not LOADS and r.json()['models_loaded'] == [] and KEY not in r.text and r.json()['groq_configured'])

    r = client.get('/documents')
    docs = {d['document_id']: d for d in r.json()}
    check('GET /documents : registre lu, document courant utilisable ; document en réindexation listé NON utilisable',
          r.status_code == 200 and docs['DOC-A']['usable'] and docs['DOC-A']['revision'] == 3
          and not docs['DOC-R']['usable'] and 'réindexation' in docs['DOC-R']['reason'])
    QDRANT['down'] = True
    r = client.get('/documents')
    QDRANT['down'] = False
    check('GET /documents : Qdrant indisponible → 503 explicite (pas une liste vide)',
          r.status_code == 503 and r.json()['detail']['code'] == 'qdrant_unavailable')

    # --- requêtes valides ---
    CALLS.clear()
    NEXT.clear()
    r = post()
    c = CALLS[-1] if CALLS else {}
    body = r.json()
    check('POST /query valide : 200 answered, failed=false, affirmation + référence résolue (extrait, en-tête, page)',
          r.status_code == 200 and body['status'] == 'answered' and not body['failed']
          and body['result']['answer']['claims'][0]['sources'][0]['unit_id'] == 'P05-TAB01-C00/R3'
          and body['result']['answer']['claims'][0]['sources'][0]['header'] == 'Code | Etat | Signification')
    check('Le serveur lie document, version, clé et modèles : workflow appelé avec les chargeurs du backend et la '
          'configuration serveur ; reranker OFF par défaut ; aucun modèle chargé par l’API elle-même',
          c.get('document_id') == 'DOC-A' and c.get('document_sha256') == SHA and c['settings']['groq_key'] == KEY
          and c['text_encoder'] == api.RES.text_encoder and c['rerank'] is False and c['followup'] is False
          and c['provider'] == 'auto' and not LOADS)
    check('Réponse : figures via URL d’identifiant enregistré (envoyée au modèle ou non), aucun chemin ni clé',
          [f['url'] for f in body['figures']] == [f'/documents/DOC-A/{SHA}/figures/P05-IMG01',
                                                   f'/documents/DOC-A/{SHA}/figures/P02-IMG01']
          and body['figures'][0]['sent_to_model'] and not body['figures'][1]['sent_to_model']
          and 'image_path' not in r.text and 'secret' not in r.text and KEY not in r.text and 'groq_key' not in r.text)
    check('Diagnostics conservés : trace, plan, appels/budget, temps, révision du document',
          body['trace'] and body['plan'] == {'action': 'search'} and body['call_budget'] == 3
          and len(body['calls']) == 2 and body['timings']['total_s'] == 0.4 and body['document_revision'] == 3)

    # --- requêtes mal formées ---
    bad = [({k: v for k, v in BODY.items() if k != 'question'}, 'question absente'), ({**BODY, 'question': ''}, 'vide'),
           ({**BODY, 'question': 'x' * 2001}, 'trop longue'), ({**BODY, 'document_sha256': 'abc'}, 'empreinte invalide'),
           ({**BODY, 'document_id': '../etc'}, 'identifiant invalide'), ({**BODY, 'evidence': [{'id': 'X'}]}, 'preuves'),
           ({**BODY, 'image_path': 'C:/x.png'}, 'chemin'), ({**BODY, 'sources': []}, 'sources'),
           ({**BODY, 'provider': 'openai'}, 'fournisseur'), ({**BODY, 'top_pages': 9}, 'top_pages'),
           ({**BODY, 'num_ctx': 999}, 'num_ctx'), ({**BODY, 'followup': {'reply': 'x'}}, 'suivi incomplet'),
           ({**BODY, 'settings': {'groq_key': 'x'}}, 'clé client')]
    CALLS.clear()
    codes = [post(b).status_code for b, _ in bad]
    check(f'{len(bad)} requêtes mal formées → 422 (preuves, chemins, sources, clé, réglages hors liste refusés), '
          f'0 exécution', all(code == 422 for code in codes) and not CALLS, str(codes))

    # --- documents inconnus / périmés ---
    cases = [(post(document_id='DOC-X'), 404, 'unknown_document'), (post(document_sha256=OLD_SHA), 409, 'stale_version'),
             (post(document_id='DOC-R', document_sha256=SHA_B), 409, 'document_unusable')]
    check('Document inconnu → 404 ; version périmée → 409 stale_version ; document en réindexation → 409 ; '
          '0 exécution', all(r.status_code == code and r.json()['detail']['code'] == kind for r, code, kind in cases)
          and not CALLS)

    # --- issues du workflow ---
    for status, failed in (('needs_clarification', False), ('insufficient_evidence', False)):
        NEXT.update(kw={'status': status})
        body = post().json()
        check(f'{status} → 200, failed={failed}, statut et réponse conservés',
              body['status'] == status and body['failed'] is failed and body['result']['answer']['status'] == status)
    NEXT.update(kw={'status': 'needs_clarification'})
    body = post().json()
    check('Clarification : pending_clarification = question d’origine + question de clarification',
          body['pending_clarification'] == {'original_question': 'Ce code est-il grave ?', 'clarification_question': 'Quel code ?'})
    NEXT.update(kw={'status': 'answered'})
    CALLS.clear()
    body = post(followup={'clarification_question': 'Quel code ?', 'reply': 'AL-03'}).json()
    check('Réponse de clarification : le serveur combine question d’origine + clarification + réponse, followup=True',
          CALLS[-1]['question'] == workflow.followup_question({'original': 'Ce code est-il grave ?',
                                                               'clarification': 'Quel code ?'}, 'AL-03')
          and CALLS[-1]['question'].startswith('Ce code est-il grave ?') and CALLS[-1]['followup'] is True
          and body['followup'] and body['pending_clarification'] is None)
    CALLS.clear()
    a = post(question='Question A ?').json()
    b = post(question='Question B ?').json()
    check('Sessions séparées : aucune clarification ni état serveur partagé entre deux requêtes indépendantes',
          a['question'] == 'Question A ?' and b['question'] == 'Question B ?' and not CALLS[1]['followup']
          and 'Quel code' not in CALLS[1]['question'])

    NEXT.update(kw={'status': 'provider_error', 'gen_status': 'provider_error', 'answer': None, 'error_kind': 'rate_limit',
                    'errors': ['Groq : limite de débit atteinte (429)']})
    body = post().json()
    check('provider_error → failed=true, error_kind conservé, aucune réponse : distinct de insufficient_evidence',
          body['status'] == 'provider_error' and body['failed'] and body['result']['error_kind'] == 'rate_limit'
          and body['result']['answer'] is None and body['errors'])
    NEXT.update(kw={'status': 'retrieval_error', 'retrieval_ok': False, 'errors': ['Qdrant inaccessible']})
    body = post().json()
    check('retrieval_error → failed=true, erreur conservée, pas de réponse', body['status'] == 'retrieval_error'
          and body['failed'] and body['result'] is None and body['errors'] == ['Qdrant inaccessible'])
    NEXT.clear()
    NEXT['raise'] = RuntimeError('panne simulée')
    r = post()
    NEXT.clear()
    check('Exception du workflow → 500 internal_error (jamais une réponse vide réussie)',
          r.status_code == 500 and r.json()['detail']['code'] == 'internal_error')

    # --- occupation ---
    CALLS.clear()
    api.RES.workflow_lock.acquire()
    try:
        r = post()
        h = client.get('/status').json()
    finally:
        api.RES.workflow_lock.release()
    check('Exécution déjà en cours → 503 busy immédiat, aucun nouveau chargement ni exécution ; /status le signale',
          r.status_code == 503 and r.json()['detail']['code'] == 'busy' and not CALLS and h['busy'])
    check('Verrou libéré après une requête (y compris après une erreur 500)', not api.RES.workflow_lock.locked()
          and post().status_code == 200)

    # --- figures : seulement un fichier enregistré de la version courante ---
    vdir = TMP / 'DOC-A' / SHA[:16] / 'images'
    vdir.mkdir(parents=True, exist_ok=True)
    (vdir / 'P05-IMG01.png').write_bytes(b'\x89PNG-fake')
    outside = TMP / 'outside.png'
    outside.write_bytes(b'secret')
    rel = lambda p: str(p)   # noqa: E731  (chemin absolu : PROJECT_DIR / absolu = absolu)
    payloads = {'P05-IMG01': rel(vdir / 'P05-IMG01.png'), 'EVIL01': rel(outside), 'GONE01': rel(vdir / 'absent.png')}

    class FakeQdrant:
        def scroll(self, collection, scroll_filter, limit, with_payload):
            eid = next(c.match.value for c in scroll_filter.must if c.key == 'element_id')
            return ([type('P', (), {'payload': {'image_path': payloads[eid]}})()] if eid in payloads else []), None
    api.RES.client = lambda: FakeQdrant()
    ok = client.get(f'/documents/DOC-A/{SHA}/figures/P05-IMG01')
    evil = client.get(f'/documents/DOC-A/{SHA}/figures/EVIL01')
    gone = client.get(f'/documents/DOC-A/{SHA}/figures/GONE01')
    unknown = client.get(f'/documents/DOC-A/{SHA}/figures/NOPE01')
    stale = client.get(f'/documents/DOC-A/{OLD_SHA}/figures/P05-IMG01')
    trav = [client.get(u).status_code for u in (f'/documents/DOC-A/{SHA}/figures/..%2F..%2F.env',
                                                 f'/documents/DOC-A/{SHA}/figures/%2E%2E',
                                                 f'/documents/..%2FDOC-A/{SHA}/figures/P05-IMG01')]
    check('Figure enregistrée de la version courante → 200 (octets du fichier) ; Cache-Control no-store',
          ok.status_code == 200 and ok.content == b'\x89PNG-fake' and ok.headers['cache-control'] == 'no-store')
    check('Fichier hors du dossier de la version (payload manipulé) → 404, jamais servi ; fichier absent → 404 ; '
          'figure inconnue → 404 ; version périmée → 409 ; identifiants de traversée → refusés',
          evil.status_code == 404 and b'secret' not in evil.content and gone.status_code == 404
          and unknown.status_code == 404 and stale.status_code == 409 and all(code in (404, 422) for code in trav),
          str(trav))

    src = Path('api.py').read_text(encoding='utf-8') + Path('app.py').read_text(encoding='utf-8')
    app_src = Path('app.py').read_text(encoding='utf-8')
    check('Streamlit ne charge aucun modèle ni Qdrant ni clé : app.py n’importe ni retrieval, ni workflow, ni '
          'generation, ni qdrant_store, ni reranker', not any(f'import {m}' in app_src or f'from {m}' in app_src
                                                            for m in ('retrieval', 'workflow', 'generation',
                                                                      'qdrant_store', 'reranker', 'extraction')))
    check('Aucune télémétrie configurée (LangSmith) dans api.py / app.py', 'LANGSMITH' not in src.upper()
          and 'LANGCHAIN_TRACING' not in src.upper())
    print(f'\n{sum(results)} réussis, {len(results) - sum(results)} échoués')
    return 0 if all(results) else 1


if __name__ == '__main__':
    sys.exit(main())
