"""MaintiDoc — vérifications de la tâche 3.1 (outils LangChain + graphe LangGraph), sans réseau ni modèle.

Recherche et génération SIMULÉES ([MOCK]) : retrieval.retrieve, l'état de version (current.json) et la fonction de
génération sont remplacés en mémoire. Aucun appel Qdrant, BGE-M3, CLIP, Groq ou Ollama.
La comparaison avec la vraie recherche est dans compare_task_3_1.py (Qdrant + BGE-M3/CLIP locaux, sans génération).

Usage : .venv\\Scripts\\python verify_task_3_1.py
"""
from __future__ import annotations

import copy
import functools
import json
import sys
from pathlib import Path

import generation as g
import planner
import retrieval
import workflow as wf
from maintidoc_tools import MULTIMODAL_TOOL, TEXT_TOOL, RetrievalBinding, make_retrieval_tools

DOC, SHA, OTHER_SHA = 'TEST-DOC', 'a' * 64, 'b' * 64
KEY = 'gsk_FAKE_TEST_KEY_never_real_0123456789'
SETTINGS = {'groq_key': KEY, 'groq_model': 'openai/gpt-oss-20b', 'groq_configured': True}
results = []


def check(name, ok, detail=''):
    results.append(bool(ok))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f' — {detail}' if detail else ''))


def ev(id_, page, typ, content, rank):
    return {'id': id_, 'page': page, 'type': typ, 'content': content, 'element_id': id_.rsplit('-C', 1)[0],
            'document_id': DOC, 'document_sha256': SHA, 'text_rank': rank, 'extraction_method': 'native',
            'table_has_header': True if typ == 'tableau' else None}


EV_A = [ev('P01-TEXT-C00', 1, 'texte', 'Le module X est redondant.\nIl possède deux alimentations.', 1),
        ev('P02-TAB01-C00', 2, 'tableau', 'Code | Sens\nK1 | arrêt\nK2 | marche', 2)]
EV_B = [ev('P09-TEXT-C00', 9, 'texte', 'Le module Y est isolé ; aucune redondance.', 1)]
IMG = {'element_id': 'P02-IMG01', 'page': 2, 'document_id': DOC, 'document_sha256': SHA, 'image_path': 'x.png',
       'width': 10, 'height': 10, 'bytes': b'\x89PNG-fake'}
IMG_EV = {'id': 'P02-IMG01', 'page': 2, 'type': 'image', 'content': 'Image originale.', 'element_id': 'P02-IMG01',
          'document_id': DOC, 'document_sha256': SHA}

# --- [MOCK] état de version (current.json) et recherche ---
CURRENT = {}
retrieval.read_current = lambda document_id: copy.deepcopy(CURRENT.get(document_id))
CALLS = {'retrieve': [], 'clip': 0, 'answer': []}
PLAN = {'evidence': EV_A, 'images': [], 'raise': None, 'after': None}


def reset(**plan):
    CURRENT.clear()
    CURRENT[DOC] = {'document_sha256': SHA, 'revision': 1}
    CALLS.update(retrieve=[], clip=0, answer=[])
    PLAN.update(evidence=EV_A, images=[], raise_=None, after=None)
    PLAN.update(plan)


def fake_retrieve(client, question, visual_query, document_id, document_sha256, *, text_encoder, image_encoder=None,
                  top_pages=3, max_images=0, config=None, reranker=None):
    """[MOCK] respecte le contrat de retrieval.retrieve : CLIP appelé seulement si la requête visuelle n'est pas vide."""
    CALLS['retrieve'].append({'question': question, 'visual_query': visual_query, 'document_id': document_id,
                              'document_sha256': document_sha256, 'image_encoder': image_encoder,
                              'top_pages': top_pages, 'max_images': max_images, 'config': config})
    snap = retrieval.read_state(document_id)
    if PLAN['raise_']:
        raise PLAN['raise_']
    branch = 'ignorée (requête visuelle vide)'
    if visual_query and visual_query.strip():
        clip = image_encoder() if callable(image_encoder) else image_encoder
        if clip is None:
            raise ValueError('Requête visuelle fournie sans encodeur CLIP.')
        branch = 'exécutée'
    if PLAN['after']:
        PLAN['after']()
    evidence = copy.deepcopy(PLAN['evidence'])
    return {'state': snap, 'config': {**retrieval.DEFAULT_FUSION, **(config or {})}, 'text_hits': [], 'visual_hits': [],
            'visual_branch': branch, 'rerank': {'requested': False, 'applied': False, 'pool': 0, 'seconds': None,
                                                 'truncated': [], 'status': 'désactivé'},
            'decorative_excluded': [], 'pages': [], 'evidence': evidence,
            'evidence_pages': list(dict.fromkeys(e['page'] for e in evidence)), 'text_excluded': [],
            'context_chars': 0, 'images': copy.deepcopy(PLAN['images']), 'page_images': []}


retrieval.retrieve = fake_retrieve


def clip_loader():
    CALLS['clip'] += 1
    return object()


def validated(status, claims=(), clar='', missing=''):
    return {'status': status, 'claims': list(claims), 'clarification_question': clar, 'missing_information': missing,
            'ocr_warnings': []}


def fake_answer(status='answered', answer=None, n_calls=1, side_effect=None):
    def fn(question, evidence, images, document_id, document_sha256, **kw):
        CALLS['answer'].append({'question': question, 'evidence_ids': [e['id'] for e in evidence], 'images': images,
                                'document_id': document_id, 'document_sha256': document_sha256, **kw})
        if side_effect:
            side_effect()
        ok = status in g.STATUSES
        return {'status': status, 'answer': answer if ok else None, 'errors': [] if ok else [f'[MOCK] {status}'],
                'error_kind': 'rate_limit' if status == 'provider_error' else None,
                'calls': [{'provider': 'groq', 'model': 'm', 'attempt': 'initial', 'seconds': 0.1}] * n_calls,
                'drafts': [], 'provider_requested': kw['provider'], 'provider': 'groq', 'model': 'm', 'fallback': None,
                'units_sent': [], 'budget': None, 'evidence_ids': [e['id'] for e in evidence], 'seconds': 0.1}
    return fn


def plan_text(question, **kw):
    """[MOCK] plan texte sans requête alternative (comportement 3.1 : outil choisi par la requête visuelle saisie)."""
    return {'plan': planner.fallback_plan(question), 'source': 'planner', 'errors': [], 'calls': [],
            'error_kind': None, 'note': None}


def run(question='Question test ?', visual_query='', answer_fn=None, **kw):
    params = dict(document_id=DOC, document_sha256=SHA, client=object(), text_encoder=lambda: object(),
                  image_encoder=clip_loader, provider='groq', settings=SETTINGS,
                  answer_fn=answer_fn or fake_answer('answered', validated('answered')),
                  plan_fn=plan_text)   # tâche 3.2 : planificateur simulé (plan texte, aucun appel)
    params.update(kw)
    return wf.run_workflow(question, visual_query, **params)


def nodes(res):
    return [t['node'] for t in res['trace']]


def main() -> int:
    print('[MOCK] recherche, état de version et génération simulés.')
    # --- Structure ---
    check('Graphe : nœuds validate_input/plan/retrieve/no_evidence/generate, sans checkpointer',
          set(wf.GRAPH.get_graph().nodes) >= {'validate_input', 'plan', 'retrieve', 'no_evidence', 'generate'}
          and wf.GRAPH.checkpointer is None)
    check('Aucune politique de relance sur les nœuds',
          all(getattr(spec, 'retry_policy', None) is None for spec in wf.GRAPH.builder.nodes.values()))

    # --- Outils : schémas liés ---
    reset()
    tools = make_retrieval_tools(RetrievalBinding(client=None, document_id=DOC, document_sha256=SHA,
                                                  text_encoder=lambda: object(), image_encoder=clip_loader))
    check('Outil texte : seul argument « question » ; outil multimodal : question + visual_query',
          set(tools[TEXT_TOOL].args) == {'question'} and set(tools[MULTIMODAL_TOOL].args) == {'question', 'visual_query'})
    refused = 0
    for extra in ({'document_id': 'AUTRE'}, {'document_sha256': OTHER_SHA}, {'max_images': 2}, {'config': {'rerank': True}}):
        try:
            tools[TEXT_TOOL].invoke({'question': 'q', **extra})
        except Exception:
            refused += 1
    check('Arguments supplémentaires (document, version, réglages) refusés par le schéma ; aucune recherche lancée',
          refused == 4 and not CALLS['retrieve'])
    out = tools[TEXT_TOOL].invoke({'question': 'q'})
    c = CALLS['retrieve'][-1]
    check('Outil texte : document/version liés, requête visuelle vide, aucun encodeur CLIP transmis, CLIP non chargé',
          (c['document_id'], c['document_sha256'], c['visual_query'], c['image_encoder'], CALLS['clip'])
          == (DOC, SHA, '', None, 0) and out['evidence'][0]['id'] == EV_A[0]['id'])
    try:
        tools[MULTIMODAL_TOOL].invoke({'question': 'q', 'visual_query': '  '})
        mm_blank = False
    except ValueError:
        mm_blank = True
    check('Outil multimodal : requête visuelle vide refusée', mm_blank)

    # --- Choix d'outil ---
    for vq, label in (('', 'vide'), ('   ', 'espaces')):
        reset()
        res = run(visual_query=vq)
        check(f'Requête visuelle {label} → outil texte, CLIP jamais appelé',
              res['selected_tool'] == TEXT_TOOL and CALLS['clip'] == 0 and CALLS['retrieve'][0]['image_encoder'] is None)
    reset()
    res = run(visual_query='orange LED front panel')
    check('Requête visuelle non vide → outil multimodal (CLIP chargé une fois, requête transmise)',
          res['selected_tool'] == MULTIMODAL_TOOL and CALLS['clip'] == 1
          and CALLS['retrieve'][0]['visual_query'] == 'orange LED front panel'
          and res['retrieval']['visual_branch'] == 'exécutée')
    check('Chemin nominal : validate_input → plan → retrieve → generate ; recherche et génération chronométrées',
          nodes(res) == ['validate_input', 'plan', 'retrieve', 'generate']
          and res['timings']['retrieval_s'] is not None and res['timings']['generation_s'] is not None)
    check('Réglages de recherche transmis tels quels (top_pages, max_images, reranker OFF par défaut)',
          (CALLS['retrieve'][0]['top_pages'], CALLS['retrieve'][0]['max_images'], CALLS['retrieve'][0]['config'])
          == (3, 0, {'rerank': False}))

    # --- Échec de recherche / aucune preuve : zéro appel fournisseur ---
    reset(raise_=retrieval.RetrievalError('[MOCK] Qdrant inaccessible'))
    res = run()
    check('Échec de recherche → retrieval_error, 0 appel de génération, aucun résultat',
          res['status'] == 'retrieval_error' and not CALLS['answer'] and res['result'] is None
          and 'Qdrant' in res['errors'][0] and nodes(res)[-1] == 'retrieve')
    for evidence, label in (([], 'aucune preuve'), ([IMG_EV], 'image seule')):
        reset(evidence=evidence)
        res = run()
        check(f'{label.capitalize()} → insufficient_evidence sans appel du modèle (0 appel fournisseur)',
              res['status'] == 'insufficient_evidence' and not CALLS['answer'] and res['result']['calls'] == []
              and res['result']['answer']['claims'] == [] and nodes(res)[-1] == 'no_evidence')

    # --- Propagation des statuts ---
    for status, ans in (('answered', validated('answered', [{'text': 'X', 'sources': []}])),
                        ('needs_clarification', validated('needs_clarification', clar='Quel code ?')),
                        ('insufficient_evidence', validated('insufficient_evidence', missing='non trouvé'))):
        reset()
        res = run(answer_fn=fake_answer(status, ans))
        check(f'Statut {status} propagé (réponse validée inchangée, 1 appel de la fonction de génération)',
              res['status'] == status and res['result']['answer'] == ans and len(CALLS['answer']) == 1)
    for status in ('validation_failed', 'provider_error', 'context_error'):
        reset()
        res = run(answer_fn=fake_answer(status, n_calls=2 if status == 'validation_failed' else 1))
        check(f'{status} reste un échec : aucune réponse, erreurs conservées, génération non rappelée',
              res['status'] == status and res['result']['answer'] is None and res['errors']
              and len(CALLS['answer']) == 1)

    def boom(*a, **k):
        CALLS['answer'].append('boom')
        raise RuntimeError('[MOCK] panne inattendue')
    reset()
    res = run(answer_fn=boom)
    check('Exception inattendue de génération → generation_error, pas de relance',
          res['status'] == 'generation_error' and CALLS['answer'] == ['boom'])

    # --- Gardes de document / version ---
    reset()
    CURRENT[DOC]['state'] = 'reindexing'
    res = run()
    check('Document en réindexation → document_error avant toute recherche (0 recherche, 0 génération)',
          res['status'] == 'document_error' and not CALLS['retrieve'] and not CALLS['answer']
          and 'réindexation' in res['errors'][0])
    reset()
    CURRENT[DOC]['document_sha256'] = OTHER_SHA
    res = run()
    check('Version demandée ≠ version courante → document_error (0 recherche)',
          res['status'] == 'document_error' and not CALLS['retrieve'])
    reset()
    res = run(document_sha256='abc')
    check('Empreinte invalide → document_error', res['status'] == 'document_error' and not CALLS['retrieve'])
    reset()
    ctx = wf.WorkflowContext(document_id=DOC, document_sha256=SHA, client=None, text_encoder=None, settings=SETTINGS,
                             answer_fn=fake_answer())
    tampered = {'question': 'q', 'visual_query': '', 'document_id': 'AUTRE', 'document_sha256': OTHER_SHA,
                'retrieval_settings': {'top_pages': 3, 'max_images': 0}, 'generation_settings': {'provider': 'groq'},
                'trace': [], 'errors': []}
    res = wf.GRAPH.invoke(tampered, context=ctx)
    check('Identité du document dans l’état ≠ contexte de confiance → refusé (0 recherche)',
          res['status'] == 'invalid_input' and not CALLS['retrieve'])

    def bump():
        CURRENT[DOC]['revision'] += 1
    reset(after=bump)
    res = run()
    check('Révision modifiée entre recherche et génération → version_changed, 0 appel de génération',
          res['status'] == 'version_changed' and not CALLS['answer'] and res['result'] is None)
    reset()
    res = run(answer_fn=fake_answer('answered', validated('answered'), side_effect=bump))
    check('Révision modifiée pendant la génération → réponse écartée (version_changed, résultat absent)',
          res['status'] == 'version_changed' and res['result'] is None and len(CALLS['answer']) == 1
          and res['trace'][-1]['provider_calls'] == 1)

    # --- Validation d'entrée ---
    for kw, label in (({'question': '   '}, 'question vide'), ({'question': 'x' * 2001}, 'question trop longue'),
                      ({'provider': 'openai'}, 'fournisseur inconnu'), ({'top_pages': 9}, 'top_pages hors limites'),
                      ({'max_images': 5}, 'max_images hors limites')):
        reset()
        res = run(**kw)
        check(f'Entrée refusée ({label}) → invalid_input, 0 recherche, 0 génération',
              res['status'] == 'invalid_input' and not CALLS['retrieve'] and not CALLS['answer'])

    # --- Isolation de deux requêtes, sérialisation, octets d'image hors état ---
    reset(evidence=EV_A, images=[IMG])
    first = run(question='Question A ?', max_images=1)
    snapshot = json.dumps(first, default=str, sort_keys=True)
    got_bytes = CALLS['answer'][0]['images'][0].get('bytes')
    reset(evidence=EV_B)
    second = run(question='Question B ?')
    check('Deux requêtes : preuves et résultats distincts, le premier résultat est inchangé après le second',
          [e['id'] for e in first['evidence']] == [e['id'] for e in EV_A]
          and [e['id'] for e in second['evidence']] == [e['id'] for e in EV_B]
          and CALLS['answer'][0]['question'] == 'Question B ?'
          and json.dumps(first, default=str, sort_keys=True) == snapshot
          and len(second['trace']) == 4)
    dump = json.dumps(first, ensure_ascii=False)   # sans default= : échoue si un objet non sérialisable est présent
    check('État final sérialisable JSON, sans octets d’image ni clé API ; octets transmis à la génération hors état',
          '"bytes"' not in dump and KEY not in dump and 'groq_key' not in dump and got_bytes == IMG['bytes']
          and first['retrieval']['images'][0]['element_id'] == 'P02-IMG01')

    # --- Limite globale d'appels fournisseur (vraie generation.answer, transport Groq simulé) ---
    sent = []

    def groq_invalid(messages, model, schema, *, key, transport=None):
        sent.append(model)
        return 'pas du JSON', {'seconds': 0.0, 'prompt_tokens': 1, 'completion_tokens': 1, 'finish': 'stop'}

    def groq_429(messages, model, schema, *, key, transport=None):
        sent.append(model)
        raise g.ProviderError('rate_limit', '[MOCK] 429')

    def groq_valid(messages, model, schema, *, key, transport=None):
        sent.append(model)
        uid = schema['properties']['claims']['items']['properties']['sources']['items']['enum'][0]
        return json.dumps({'status': 'answered', 'claims': [{'text': 'Le module X est redondant.', 'sources': [uid]}],
                           'clarification_question': '', 'missing_information': ''}), \
            {'seconds': 0.0, 'prompt_tokens': 1, 'completion_tokens': 1, 'finish': 'stop'}

    for fn, provider, want_status, want_calls in ((groq_invalid, 'groq', 'validation_failed', 2),
                                                  (groq_429, 'groq', 'provider_error', 1),
                                                  (groq_valid, 'groq', 'answered', 1)):
        reset()
        sent.clear()
        real = functools.partial(g.answer, call_groq=fn, check_groq_model=lambda *a, **k: None)
        res = run(answer_fn=real, provider=provider)
        check(f'[MOCK HTTP] vraie generation.answer via le graphe ({fn.__name__}) → {want_status}, '
              f'{want_calls} appel(s) fournisseur au total, nœud generate exécuté une fois',
              res['status'] == want_status and len(sent) == want_calls == len(res['result']['calls'])
              and nodes(res).count('generate') == 1 and res['trace'][-1]['provider_calls'] == want_calls,
              f"appels={len(sent)}")
    check('Plafonds : 2 tentatives par réponse (MAX_ATTEMPTS), 3 par soumission (MAX_SUBMISSION_CALLS, tâche 3.2)',
          g.MAX_ATTEMPTS == 2 and g.MAX_SUBMISSION_CALLS == 3)

    # --- Intégration Streamlit (statique) ---
    app = Path('app.py').read_text(encoding='utf-8')
    api_src = Path('api.py').read_text(encoding='utf-8')   # tâche 3.3 : app.py → POST /query → api.py → graphe
    check('Un seul chemin : bouton « Ask MaintiDoc » → POST /query → workflow.run_workflow (api.py) ; app.py '
          'n’appelle ni retrieve() ni generation.answer() ; plus de bouton Rechercher/Générer',
          "st.button('Ask MaintiDoc'" in app and "'/query'" in app and 'workflow.run_workflow(' in api_src
          and 'retrieve(' not in app and 'generation.answer(' not in app + api_src
          and "'Rechercher'" not in app and "'Générer la réponse'" not in app)
    check('Pas de télémétrie externe configurée (LangSmith) dans les modules ajoutés',
          all('LANGSMITH' not in Path(f).read_text(encoding='utf-8').upper().replace('LANGSMITH_TRACING=FALSE', '')
              for f in ('workflow.py', 'maintidoc_tools.py')))

    print(f'\n{sum(results)} réussis, {len(results) - sum(results)} échoués')
    return 0 if all(results) else 1


if __name__ == '__main__':
    sys.exit(main())
