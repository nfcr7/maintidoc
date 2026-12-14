"""MaintiDoc — vérifications de la tâche 3.2 (planification, clarification, rattrapage, budget partagé).

[MOCK] : recherche (retrieval.retrieve), état de version (current.json) et transports Groq/Ollama simulés.
Le VRAI planner.make_plan et la VRAIE generation.answer s'exécutent dans le graphe avec ces transports, de sorte que
toutes les tentatives (planification, génération, réparation, repli) passent par un compteur unique.
Aucun appel réseau, aucun modèle chargé. Le parcours Streamlit est vérifié dans verify_task_3_2_ui.py.

Usage : .venv\\Scripts\\python verify_task_3_2.py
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

DOC, SHA = 'TEST-DOC', 'a' * 64
KEY = 'gsk_FAKE_TEST_KEY_never_real_0123456789'
SETTINGS = {'groq_key': KEY, 'groq_model': 'openai/gpt-oss-20b', 'groq_configured': True}
NO_KEY = {'groq_key': '', 'groq_model': 'openai/gpt-oss-20b', 'groq_configured': False}
META = {'seconds': 0.0, 'prompt_tokens': None, 'completion_tokens': 1, 'finish': 'stop'}
results = []


def check(name, ok, detail=''):
    results.append(bool(ok))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f' — {detail}' if detail else ''))


def ev(id_, page, content):
    return {'id': id_, 'page': page, 'type': 'texte', 'content': content, 'element_id': id_.rsplit('-C', 1)[0],
            'document_id': DOC, 'document_sha256': SHA, 'text_rank': 1, 'extraction_method': 'native',
            'table_has_header': None}


EV_A = [ev('P01-TEXT-C00', 1, 'Le module X est redondant ; il possède deux alimentations indépendantes.')]
EV_B = [ev('P09-TEXT-C00', 9, 'Le module Y est remplacé uniquement après approbation du responsable.')]

# --- [MOCK] état de version et recherche ---
CURRENT, RETR = {}, {'calls': [], 'by_query': {}, 'hook': None, 'clip': 0}
retrieval.read_current = lambda document_id: copy.deepcopy(CURRENT.get(document_id))


def reset(by_query=None, hook=None):
    CURRENT.clear()
    CURRENT[DOC] = {'document_sha256': SHA, 'revision': 1}
    RETR.update(calls=[], by_query=by_query or {}, hook=hook, clip=0)


def fake_retrieve(client, question, visual_query, document_id, document_sha256, *, text_encoder, image_encoder=None,
                  top_pages=3, max_images=0, config=None, reranker=None):
    RETR['calls'].append({'query': question, 'visual_query': visual_query, 'document_id': document_id,
                          'document_sha256': document_sha256, 'config': config})
    if RETR['hook']:
        RETR['hook'](len(RETR['calls']))
    snap = retrieval.read_state(document_id)
    if visual_query and visual_query.strip():
        image_encoder()
    evidence = copy.deepcopy(RETR['by_query'].get(question, EV_A))
    return {'state': snap, 'config': {**retrieval.DEFAULT_FUSION, **(config or {})}, 'text_hits': [],
            'visual_hits': [], 'visual_branch': 'exécutée' if visual_query else 'ignorée',
            'rerank': {'requested': False, 'applied': False, 'pool': 0, 'seconds': None, 'truncated': [],
                       'status': 'désactivé'}, 'decorative_excluded': [], 'pages': [], 'evidence': evidence,
            'evidence_pages': [e['page'] for e in evidence], 'text_excluded': [], 'context_chars': 0, 'images': [],
            'page_images': []}


retrieval.retrieve = fake_retrieve


def clip_loader():
    RETR['clip'] += 1
    return object()


def plan_json(action='search', tool='text', q='module X redondance', visual='', alt='', clar='', **extra):
    fields = {'action': action, 'tool': tool, 'search_query': q, 'visual_query': visual, 'alternative_query': alt,
              'clarification_question': clar,   # tâche 4.2 : champs de maintenance du schéma étendu (valeurs neutres)
              'maintenance_tools': [], 'equipment_id': '', 'ticket_status': 'open', 'also_needs_manual': False,
              'ticket_title': '', 'ticket_description': '',   # tâche 4.3 : brouillon de ticket
              'operational_request': '', 'clarification_reason': 'none', 'unresolved_reference': ''}   # tâche 6.2
    return json.dumps({**fields, **extra})


class FakeTok:
    def apply_chat_template(self, messages, tokenize=False, add_generation_prompt=True, **kw):
        return ' '.join(m['content'] for m in messages)

    def __call__(self, text, add_special_tokens=False):
        return {'input_ids': text.split()}


class Fake:
    """Transports Groq/Ollama simulés partagés par la planification et la génération (compteur unique)."""

    def __init__(self, plan_raw=None, gen=()):
        self.plan_raw, self.gen, self.sent, self.enums, self.questions = plan_raw, list(gen), [], [], []
        self.plan_messages, self.plan_max = None, None

    def _gen(self, provider, messages, schema):
        step = self.gen.pop(0)
        self.sent.append(f'{provider}:gen')
        self.enums.append(schema['properties']['claims']['items']['properties']['sources']['items']['enum'])
        self.questions.append(messages[-1]['content'])
        if isinstance(step, Exception):
            raise step
        uid = self.enums[-1][0]
        return {'valid': json.dumps({'status': 'answered', 'claims': [{'text': 'Fait soutenu.', 'sources': [uid]}],
                                     'clarification_question': '', 'missing_information': ''}),
                'invalid': 'pas du JSON',
                'insufficient': json.dumps({'status': 'insufficient_evidence', 'claims': [],
                                            'clarification_question': '', 'missing_information': 'non trouvé'}),
                'clarify': json.dumps({'status': 'needs_clarification',
                                       'claims': [{'text': 'Deux possibilités sont documentées.', 'sources': [uid]}],
                                       'clarification_question': 'Quel code est affiché ?',
                                       'missing_information': ''})}[step], dict(META)

    def groq(self, messages, model, schema, *, key, transport=None, max_completion=None, schema_name=None):
        if 'action' in schema['properties']:
            self.sent.append('groq:plan')
            self.plan_messages, self.plan_max = messages, max_completion
            if isinstance(self.plan_raw, Exception):
                raise self.plan_raw
            return self.plan_raw, dict(META)
        return self._gen('groq', messages, schema)

    def ollama(self, messages, model, schema, *, num_ctx, num_predict):
        if 'action' in schema['properties']:
            self.sent.append('ollama:plan')
            return self.plan_raw, dict(META)
        return self._gen('ollama', messages, schema)


def run(fake, question='Le module X est-il redondant ?', provider='groq', visual_query='', followup=False,
        settings=SETTINGS):
    noop = lambda *a, **k: None   # noqa: E731
    return wf.run_workflow(
        question, visual_query, document_id=DOC, document_sha256=SHA, client=object(), text_encoder=lambda: object(),
        image_encoder=clip_loader, provider=provider, settings=settings, followup=followup,
        plan_fn=functools.partial(planner.make_plan, call_groq=fake.groq, call_ollama=fake.ollama,
                                  check_groq_model=noop),
        answer_fn=functools.partial(g.answer, call_groq=fake.groq, call_ollama=fake.ollama, check_groq_model=noop,
                                    tokenizer=FakeTok()))


def nodes(res):
    return [t['node'] + (str(t['round']) if t.get('round') else '') for t in res['trace']]


RL = lambda: g.ProviderError('rate_limit', '[MOCK] 429')            # noqa: E731
DOWN = lambda: g.ProviderError('unavailable', '[MOCK] injoignable')  # noqa: E731
AUTH = lambda: g.ProviderError('auth', '[MOCK] 401')                 # noqa: E731


def main() -> int:
    print('[MOCK] recherche, version et transports Groq/Ollama simulés ; vrais planner.make_plan et generation.answer.')

    # --- Plan : validation et différence de requêtes ---
    ok = [planner.validate_plan(plan_json())[0] is not None,
          planner.validate_plan(plan_json(tool='multimodal', visual='storage diagram'))[0] is not None]
    bad = [plan_json(tool='multimodal'), plan_json(tool='ocr'), plan_json(action='delete'),
           plan_json(action='ask_clarification'), plan_json(document_id='AUTRE'), plan_json(q=''), 'pas du JSON',
           json.dumps(['search']), plan_json(q='x' * 301)]
    check('Plan validé : texte et multimodal acceptés ; 9 plans invalides refusés (multimodal sans requête visuelle, '
          'outil/action inventés, clarification vide, champ document ajouté, requête vide, non-JSON, liste, trop long)',
          all(ok) and all(planner.validate_plan(b)[0] is None for b in bad))
    check('Schéma du plan strict, sans champ document/version/réglage/outil libre',
          planner.PLAN_SCHEMA['additionalProperties'] is False
          and set(planner.PLAN_SCHEMA['properties']) == {'action', 'tool', 'search_query', 'visual_query',
                                                         'alternative_query', 'clarification_question',
                                                         # tâche 4.2 : consultation de maintenance (MCP)
                                                         'maintenance_tools', 'equipment_id', 'ticket_status',
                                                         'also_needs_manual',
                                                         # tâche 4.3 : brouillon de ticket (aucun champ d'approbation)
                                                         'ticket_title', 'ticket_description',
                                                         # tâche 6.2 : justification du choix de source
                                                         'operational_request', 'clarification_reason',
                                                         'unresolved_reference'}
          and planner.PLAN_SCHEMA['properties']['tool']['enum'] == ['text', 'multimodal'])
    check('Requêtes « réellement différentes » : casse/accents/ponctuation ou vide → non ; reformulation → oui',
          not planner.meaningfully_different('Pré-alerte disque B03', 'pre alerte DISQUE b03 !')
          and not planner.meaningfully_different('', 'x')
          and planner.meaningfully_different('pré-alerte disque B03', 'historique des interventions sur les disques'))

    # --- Plans texte / multimodal ---
    reset()
    f = Fake(plan_json(q='module X redondance alimentation'), ['valid'])
    res = run(f)
    check('Plan texte → outil texte, CLIP non chargé, recherche avec la requête du plan, génération avec la '
          'question d’ORIGINE ; 1 planification + 1 génération',
          res['selected_tool'] == 'text_retrieval' and RETR['clip'] == 0
          and RETR['calls'][0]['query'] == 'module X redondance alimentation'
          and 'Le module X est-il redondant ?' in f.questions[0] and 'redondance alimentation' not in f.questions[0]
          and f.sent == ['groq:plan', 'groq:gen'] and res['status'] == 'answered' and len(res['calls']) == 2
          and nodes(res) == ['validate_input', 'plan', 'retrieve1', 'generate1'])
    check('Planificateur : seulement la consigne + la question (aucun corpus), sortie courte (400 tokens)',
          len(f.plan_messages) == 2 and f.plan_messages[1]['content'] == 'QUESTION : Le module X est-il redondant ?'
          and 'module X est redondant' not in json.dumps(f.plan_messages) and f.plan_max == planner.PLAN_MAX_COMPLETION)
    check('Document/version liés par le contexte : la recherche reçoit le document de confiance, reranker OFF',
          (RETR['calls'][0]['document_id'], RETR['calls'][0]['document_sha256'], RETR['calls'][0]['config'])
          == (DOC, SHA, {'rerank': False}))
    reset()
    f = Fake(plan_json(tool='multimodal', visual='storage network diagram'), ['valid'])
    res = run(f, question='Où voit-on le schéma du réseau ?')
    check('Plan multimodal → outil multimodal avec la requête visuelle ANGLAISE du planificateur (aucune saisie)',
          res['selected_tool'] == 'multimodal_retrieval' and RETR['calls'][0]['visual_query'] == 'storage network diagram'
          and RETR['clip'] == 1)
    reset()
    f = Fake(plan_json(), ['valid'])
    res = run(f, visual_query='front panel LED')
    check('Requête visuelle saisie = remplacement facultatif : impose le multimodal avec la saisie',
          res['selected_tool'] == 'multimodal_retrieval' and RETR['calls'][0]['visual_query'] == 'front panel LED'
          and 'remplacement' in res['plan_info']['note'])

    # --- Plan invalide / indisponible : repli étiqueté ; erreurs fournisseur conservées ---
    reset()
    f = Fake('pas du JSON', ['valid'])
    res = run(f, question='Question brute ?')
    check('Plan invalide → REPLI déterministe étiqueté (source fallback), recherche texte avec la question, appel '
          'de planification compté, génération avec 2 tentatives permises',
          res['plan_info']['source'] == 'fallback' and 'plan invalide' in res['plan_info']['note']
          and res['trace'][1]['status'] == 'fallback' and RETR['calls'][0]['query'] == 'Question brute ?'
          and res['selected_tool'] == 'text_retrieval' and len(res['calls']) == 2
          and res['trace'][-1]['allowed_attempts'] == 2 and res['status'] == 'answered')
    reset()
    f = Fake(RL(), [RL(), 'valid'])
    res = run(f, provider='auto')
    check('Mode auto, planificateur limité (429) → repli déterministe étiqueté, puis génération (429 → repli '
          'Ollama étiqueté) : 3 appels au total, jamais plus',
          res['plan_info']['source'] == 'fallback' and 'rate_limit' in res['plan_info']['note']
          and f.sent == ['groq:plan', 'groq:gen', 'ollama:gen'] and len(res['calls']) == 3
          and res['result']['fallback'] and res['status'] == 'answered')
    for exc, provider, label in ((RL(), 'groq', 'groq explicite, 429'), (DOWN(), 'groq', 'groq explicite, panne'),
                                 (AUTH(), 'auto', 'auto, authentification')):
        reset()
        f = Fake(exc, ['valid'])
        res = run(f, provider=provider)
        check(f'Planificateur en erreur ({label}) → provider_error, aucune recherche, aucune génération, 1 appel',
              res['status'] == 'provider_error' and not RETR['calls'] and f.sent == ['groq:plan']
              and len(res['calls']) == 1 and res['result']['error_kind'] == exc.kind)
    reset()
    f = Fake(plan_json(), ['valid'])
    res = run(f, provider='groq', settings=NO_KEY)
    check('Groq explicite sans clé → provider_error config, 0 appel', res['status'] == 'provider_error'
          and not f.sent and res['result']['error_kind'] == 'config')
    reset()
    f = Fake(plan_json(), ['valid'])
    res = run(f, provider='ollama')
    check('[MOCK] Mode ollama : planification et génération locales, aucune requête Groq',
          f.sent == ['ollama:plan', 'ollama:gen'] and res['status'] == 'answered')

    # --- Clarification ---
    reset()
    f = Fake(plan_json(action='ask_clarification', q='', clar='De quel élément parlez-vous ?',   # tâche 6.2 :
                       clarification_reason='unresolved_reference', unresolved_reference='ceci'), ['valid'])
    res = run(f, question='Que dois-je faire pour ceci ?')
    pend = wf.pending_clarification(res)
    check('Clarification du planificateur → needs_clarification sans recherche ni génération (1 appel)',
          res['status'] == 'needs_clarification' and not RETR['calls'] and f.sent == ['groq:plan']
          and res['result']['answer']['clarification_question'] == 'De quel élément parlez-vous ?'
          and pend == {'original': 'Que dois-je faire pour ceci ?', 'clarification': 'De quel élément parlez-vous ?',
                       'document_id': DOC, 'document_sha256': SHA})
    follow = wf.followup_question(pend, 'Le module X.')
    reset()
    f = Fake(plan_json(action='ask_clarification', q='module X', clar='Encore ?',   # tâche 6.2 : clarification
                       clarification_reason='unresolved_reference', unresolved_reference='ceci'), ['valid'])   # valide
    res2 = run(f, question=follow, followup=True)
    check('Réponse à la clarification : demande d’origine + clarification + réponse → nouvelle soumission ; '
          'pas de 2e clarification du planificateur (recherche directe, étiquetée)',
          follow.startswith('Que dois-je faire pour ceci ?') and 'Le module X.' in follow
          and res2['status'] == 'answered' and RETR['calls'][0]['query'] == 'module X'
          and 'clarification déjà posée' in res2['plan_info']['note'] and 'Le module X.' in f.questions[0]
          and wf.pending_clarification(res2) is None)
    p_a = wf.pending_clarification(res)
    reset()
    other = run(Fake(plan_json(), ['valid']), question='Autre question ?')
    check('Isolation : la clarification en attente d’une soumission n’apparaît pas dans une autre exécution',
          wf.pending_clarification(other) is None and 'ceci' not in json.dumps(other, default=str)
          and p_a['original'] == 'Que dois-je faire pour ceci ?')
    reset()
    f = Fake(plan_json(alt='historique des interventions'), ['clarify'])
    res = run(f)
    check('Génération needs_clarification (plusieurs interprétations) → possibilités citées + question, '
          'PAS de rattrapage (1 tour, 2 appels)',
          res['status'] == 'needs_clarification' and res['round'] == 1 and len(RETR['calls']) == 1
          and len(res['result']['answer']['claims']) == 1 and wf.pending_clarification(res)['clarification']
          == 'Quel code est affiché ?')

    # --- Boucle de recherche contrôlée ---
    reset(by_query={'module X redondance': EV_A, 'alimentations indépendantes du module': EV_B})
    f = Fake(plan_json(alt='alimentations indépendantes du module'), ['insufficient', 'valid'])
    res = run(f)
    check('Rattrapage réussi : insufficient au tour 1 → requête alternative → réponse au tour 2 ; 3 appels',
          res['status'] == 'answered' and res['round'] == 2 and [c['query'] for c in RETR['calls']]
          == ['module X redondance', 'alimentations indépendantes du module'] and len(res['calls']) == 3
          and nodes(res) == ['validate_input', 'plan', 'retrieve1', 'generate1', 'retrieve2', 'generate2'])
    check('Tour 2 : contexte et unités reconstruits (uniquement les unités du tour 2 ; source finale du tour 2)',
          all(u.startswith('P01-') for u in f.enums[0]) and all(u.startswith('P09-') for u in f.enums[1])
          and [e['id'] for e in res['evidence']] == ['P09-TEXT-C00']
          and all(s['chunk_id'] == 'P09-TEXT-C00' for c in res['result']['answer']['claims'] for s in c['sources']))
    reset(by_query={'module X redondance': [], 'alimentations indépendantes du module': EV_B})
    f = Fake(plan_json(alt='alimentations indépendantes du module'), ['valid'])
    res = run(f)
    check('Aucune preuve au tour 1 → rattrapage sans appel du modèle → réponse au tour 2 (2 appels au total)',
          res['status'] == 'answered' and res['round'] == 2 and f.sent == ['groq:plan', 'groq:gen']
          and nodes(res) == ['validate_input', 'plan', 'retrieve1', 'retrieve2', 'generate2'])
    reset(by_query={'module X redondance': EV_A, 'alimentations indépendantes du module': EV_B})
    f = Fake(plan_json(alt='alimentations indépendantes du module'), ['insufficient', 'insufficient'])
    res = run(f)
    check('Preuves toujours insuffisantes → fin honnête après 2 tours (insufficient_evidence, pas de 3e recherche)',
          res['status'] == 'insufficient_evidence' and res['round'] == 2 and len(RETR['calls']) == 2
          and len(res['calls']) == 3)
    reset(by_query={'module X redondance': [], 'alimentations indépendantes du module': []})
    f = Fake(plan_json(alt='alimentations indépendantes du module'), [])
    res = run(f)
    check('Aucune preuve aux 2 tours → insufficient_evidence sans génération (1 appel : la planification)',
          res['status'] == 'insufficient_evidence' and res['round'] == 2 and f.sent == ['groq:plan']
          and nodes(res)[-1] == 'no_evidence')
    for alt, label in (('Module X : redondance !', 'quasi identique'), ('', 'absente')):
        reset()
        f = Fake(plan_json(alt=alt), ['insufficient'])
        res = run(f)
        check(f'Requête alternative {label} → aucun rattrapage (pas de boucle identique), 1 tour',
              res['round'] == 1 and len(RETR['calls']) == 1 and res['status'] == 'insufficient_evidence'
              and ('trop proche' in res['trace'][-1]['reason'] if alt else 'aucune requête' in res['trace'][-1]['reason']))
    reset(by_query={'module X redondance': EV_A, 'autre formulation du module': EV_A})
    f = Fake(plan_json(alt='autre formulation du module'), ['insufficient'])
    res = run(f)
    check('Tour 2 avec les MÊMES preuves → pas de nouvelle génération (same_evidence), réponse du tour 1 gardée',
          nodes(res)[-1] == 'same_evidence' and len(res['calls']) == 2 and res['status'] == 'insufficient_evidence')

    # --- Budget partagé ---
    reset(by_query={'module X redondance': EV_A, 'alimentations indépendantes du module': EV_B})
    f = Fake(plan_json(alt='alimentations indépendantes du module'), ['invalid', 'insufficient'])
    res = run(f)
    check('Réparation consomme le dernier appel (plan + génération + réparation = 3) → pas de rattrapage, '
          'budget épuisé signalé',
          res['status'] == 'insufficient_evidence' and res['round'] == 1 and len(res['calls']) == 3
          and res['budget_exhausted'] and 'budget' in res['trace'][-1]['reason'])
    reset(by_query={'module X redondance': EV_A, 'alimentations indépendantes du module': EV_B})
    f = Fake(plan_json(alt='alimentations indépendantes du module'), [RL(), 'insufficient'])
    res = run(f, provider='auto')
    check('Repli Ollama (génération) + plan = 3 appels → pas de rattrapage malgré insufficient (budget)',
          f.sent == ['groq:plan', 'groq:gen', 'ollama:gen'] and res['round'] == 1 and res['budget_exhausted'])
    reset(by_query={'module X redondance': EV_A, 'alimentations indépendantes du module': EV_B})
    f = Fake(plan_json(alt='alimentations indépendantes du module'), ['insufficient', 'invalid', 'valid'])
    res = run(f)
    check('Tour 2 avec 1 seul appel restant : génération plafonnée à 1 tentative (pas de réparation), '
          'validation_failed, total 3',
          res['status'] == 'validation_failed' and res['trace'][-1]['allowed_attempts'] == 1
          and len(res['calls']) == 3 and len(f.gen) == 1 and res['budget_exhausted'])
    reset()
    f = Fake('pas du JSON', ['invalid', 'invalid'])
    res = run(f)
    check('Plan invalide (1 appel) + génération invalide + réparation = 3 → validation_failed, jamais 4',
          res['status'] == 'validation_failed' and len(res['calls']) == 3 and len(f.sent) == 3)
    try:
        g.answer('q', EV_A, [], DOC, SHA, provider='groq', settings=SETTINGS, max_attempts=0,
                 call_groq=Fake(None, ['valid']).groq, check_groq_model=lambda *a: None)
        zero = False
    except ValueError:
        zero = True
    check('generation.answer refuse un budget nul ; jamais plus de MAX_ATTEMPTS même si le budget restant est plus grand',
          zero and g.MAX_ATTEMPTS == 2 and g.MAX_SUBMISSION_CALLS == 3)

    # --- Aucun rattrapage sur erreur fournisseur / version ---
    reset(by_query={'module X redondance': EV_A, 'alimentations indépendantes du module': EV_B})
    f = Fake(plan_json(alt='alimentations indépendantes du module'), [RL()])
    res = run(f)
    check('Erreur fournisseur à la génération (groq, 429) → provider_error, pas de rattrapage (une panne n’est '
          'pas une absence de preuve)', res['status'] == 'provider_error' and res['round'] == 1
          and len(RETR['calls']) == 1 and len(res['calls']) == 2)

    def bump_on_round2(n):
        if n == 2:
            CURRENT[DOC]['revision'] += 1
    reset(by_query={'module X redondance': EV_A, 'alimentations indépendantes du module': EV_B}, hook=bump_on_round2)
    f = Fake(plan_json(alt='alimentations indépendantes du module'), ['insufficient', 'valid'])
    res = run(f)
    check('Révision modifiée entre les deux tours → version_changed, aucune génération au tour 2, résultat écarté',
          res['status'] == 'version_changed' and res['result'] is None and f.sent == ['groq:plan', 'groq:gen'])
    reset()
    CURRENT[DOC]['state'] = 'reindexing'
    f = Fake(plan_json(), ['valid'])
    res = run(f)
    check('Document en réindexation → refusé avant la planification (0 appel)',
          res['status'] == 'document_error' and not f.sent and not RETR['calls'])

    # --- Structure et sérialisation ---
    check('Graphe sans checkpointer ni politique de relance ; nœuds plan/retrieve/generate/no_evidence/same_evidence',
          wf.GRAPH.checkpointer is None
          and all(getattr(s, 'retry_policy', None) is None for s in wf.GRAPH.builder.nodes.values())
          and {'plan', 'retrieve', 'generate', 'no_evidence', 'same_evidence'} <= set(wf.GRAPH.builder.nodes))
    dump = json.dumps(res, ensure_ascii=False, default=str)
    reset(by_query={'module X redondance': EV_A, 'alimentations indépendantes du module': EV_B})
    res = run(Fake(plan_json(alt='alimentations indépendantes du module'), ['insufficient', 'valid']))
    dump = json.dumps(res, ensure_ascii=False)
    check('État final sérialisable sans clé ; trace : plan, tours, appels étiquetés (nœud, tour), budget',
          KEY not in dump and 'groq_key' not in dump and [c['node'] for c in res['calls']]
          == ['plan', 'generate', 'generate'] and [c['round'] for c in res['calls']] == [0, 1, 2]
          and res['call_budget'] == 3)
    gen_src = Path('generation.py').read_text(encoding='utf-8') + Path('planner.py').read_text(encoding='utf-8')
    check('Consignes générales : aucune règle propre à un code, un voyant ou une question de test',
          not any(t in gen_src for t in ('B03', 'INC-117', 'AL-0', 'orange', 'SAN-LAB', 'FIG-0')))

    print(f'\n{sum(results)} réussis, {len(results) - sum(results)} échoués')
    return 0 if all(results) else 1


if __name__ == '__main__':
    sys.exit(main())
