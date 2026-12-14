"""MaintiDoc — vérifications de la tâche 6.2 (choix de source et clarification prématurée).

[MOCK] : recherche (retrieval.retrieve), état de version, transport Groq (plans et réponses scriptés), outils MCP
(résultats au format de maintenance_db). Le VRAI planner.make_plan (validation, garde de source, ancrage de
l'identifiant) et la VRAIE generation.answer s'exécutent dans le VRAI graphe ; tous les appels fournisseur passent
par un compteur unique. Aucun appel réseau, aucun modèle chargé.

Ce n'est PAS un test de qualité du modèle : les plans scriptés représentent (a) des décisions correctes du
planificateur et (b) des décisions fausses ou mal formées que les gardes de l'application doivent corriger.
Identifiants volontairement fictifs et différents de l'évaluation (Z12, K7, LAB-NODE-42, LAB-XX-99…) pour
détecter tout code propre aux cas d'évaluation.

Usage : .venv\\Scripts\\python verify_task_6_2.py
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

DOC, SHA = 'LAB-DOC-77', 'c' * 64
KEY = 'gsk_FAKE_TEST_KEY_never_real_6262626262'
SETTINGS = {'groq_key': KEY, 'groq_model': 'openai/gpt-oss-20b', 'groq_configured': True}
META = {'seconds': 0.0, 'prompt_tokens': 10, 'completion_tokens': 1, 'finish': 'stop'}
NODE, UNKNOWN = 'LAB-NODE-42', 'LAB-XX-99'
results = []


def check(name, ok, detail=''):
    results.append(bool(ok))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f' — {detail}' if detail else ''))


def ev(id_, page, content):
    return {'id': id_, 'page': page, 'type': 'texte', 'content': content, 'element_id': id_.rsplit('-C', 1)[0],
            'document_id': DOC, 'document_sha256': SHA, 'text_rank': 1, 'extraction_method': 'native',
            'table_has_header': None}


EVIDENCE = [ev('P04-TEXT-C00', 4, 'Historique : la cartouche Z12 a signalé une surchauffe le 2025-03-14 ; suivi : '
                                  'contrôle de la ventilation. La validation finale d’une demande d’intervention '
                                  'revient à un opérateur humain.')]

# --- [MOCK] état de version et recherche ---
CURRENT, RETR = {}, {'calls': []}
retrieval.read_current = lambda document_id: copy.deepcopy(CURRENT.get(document_id))


def fake_retrieve(client, question, visual_query, document_id, document_sha256, *, text_encoder, image_encoder=None,
                  top_pages=3, max_images=0, config=None, reranker=None):
    RETR['calls'].append({'query': question, 'document_id': document_id})
    snap = retrieval.read_state(document_id)
    evidence = copy.deepcopy(EVIDENCE)
    return {'state': snap, 'config': {**retrieval.DEFAULT_FUSION, **(config or {})}, 'text_hits': [],
            'visual_hits': [], 'visual_branch': 'ignorée',
            'rerank': {'requested': False, 'applied': False, 'pool': 0, 'seconds': None, 'truncated': [],
                       'status': 'désactivé'}, 'decorative_excluded': [], 'pages': [], 'evidence': evidence,
            'evidence_pages': [4], 'text_excluded': [], 'context_chars': 0, 'images': [], 'page_images': []}


retrieval.retrieve = fake_retrieve

# --- [MOCK] outils MCP (format de maintenance_db._query) ---
MCP = {'calls': []}
LABEL = 'DEMONSTRATION DATA'


def fake_mcp(tool, args):
    MCP['calls'].append((tool, dict(args)))
    eid = args['equipment_id']
    src = {'database': 'test', 'labels': [LABEL], 'demonstration_data': True, 'note': ''}
    if eid != NODE:
        return {'status': 'unknown_equipment', 'equipment_id': eid, 'equipment': None, 'records': [], 'count': 0,
                'truncated': False, 'limit': 50, 'data_source': {**src, 'labels': [], 'demonstration_data': False}}
    eq = {'equipment_id': NODE, 'name': 'Nœud de test', 'equipment_type': 'node', 'data_label': LABEL}
    rec = ({'event_id': 'LAB-EVT-1', 'equipment_id': NODE, 'event_date': '2025-01-02', 'description': 'Test',
            'follow_up_action': 'Aucun', 'data_label': LABEL} if tool == 'get_equipment_history' else
           {'ticket_id': 'LAB-TCK-1', 'equipment_id': NODE, 'status': 'open', 'title': 'Titre',
            'description': 'Desc', 'data_label': LABEL})
    return {'status': 'ok', 'equipment_id': NODE, 'equipment': eq, 'records': [rec], 'count': 1, 'truncated': False,
            'limit': 50, 'data_source': src}


# --- [MOCK] transport Groq ---
def plan_json(action='search', q='', clar='', tools=(), eid='', op='', reason='none', ref='', tool='text',
              visual='', alt='', drop=None, **extra):
    d = {'action': action, 'tool': tool, 'search_query': q, 'visual_query': visual, 'alternative_query': alt,
         'clarification_question': clar, 'maintenance_tools': list(tools), 'equipment_id': eid,
         'ticket_status': 'open', 'also_needs_manual': False, 'ticket_title': '', 'ticket_description': '',
         'operational_request': op, 'clarification_reason': reason, 'unresolved_reference': ref, **extra}
    if drop:
        d.pop(drop)
    return json.dumps(d)


class Fake:
    def __init__(self, plan_raw, gen=('answered',)):
        self.plan_raw, self.gen, self.sent, self.plan_messages = plan_raw, list(gen), [], None

    def groq(self, messages, model, schema, *, key, transport=None, max_completion=None, schema_name=None):
        if 'action' in schema['properties']:
            self.sent.append('plan')
            self.plan_messages = messages
            return self.plan_raw, dict(META)
        self.sent.append('gen')
        step = self.gen.pop(0) if self.gen else 'answered'
        enum = schema['properties']['claims']['items']['properties']['sources']['items']['enum']
        if step == 'insufficient':
            return json.dumps({'status': 'insufficient_evidence', 'claims': [], 'clarification_question': '',
                               'missing_information': 'non trouvé'}), dict(META)
        return json.dumps({'status': 'answered', 'claims': [{'text': 'Fait soutenu.', 'sources': [enum[0]]}],
                           'clarification_question': '', 'missing_information': ''}), dict(META)


class FakeTok:
    def apply_chat_template(self, messages, tokenize=False, add_generation_prompt=True, **kw):
        return ' '.join(m['content'] for m in messages)

    def __call__(self, text, add_special_tokens=False):
        return {'input_ids': text.split()}


def run(fake, question, *, document=True, mcp=True, access=None, followup=False):
    CURRENT.clear()
    CURRENT[DOC] = {'document_sha256': SHA, 'revision': 1}
    RETR['calls'].clear()
    MCP['calls'].clear()
    noop = lambda *a, **k: None   # noqa: E731
    return wf.run_workflow(
        question, '', document_id=DOC if document else None, document_sha256=SHA if document else None,
        client=object() if document else None, text_encoder=lambda: object(), provider='groq', settings=SETTINGS,
        followup=followup, mcp_call=fake_mcp if mcp else None, access_check=access,
        plan_fn=functools.partial(planner.make_plan, call_groq=fake.groq, check_groq_model=noop),
        answer_fn=functools.partial(g.answer, call_groq=fake.groq, check_groq_model=noop, tokenizer=FakeTok()))


def summary(res):
    return {'status': res['status'], 'route': res.get('route'), 'retrievals': len(RETR['calls']),
            'mcp': len(MCP['calls']), 'provider_calls': len(res.get('calls') or []),
            'guard': (res.get('plan_info') or {}).get('source_guard')}


def main() -> int:
    print('[MOCK] recherche, version, Groq et MCP simulés ; vrais planner.make_plan, garde de source, graphe et '
          'generation.answer. Identifiants fictifs.')

    # 1. Contexte des sources transmis au planificateur
    f = Fake(plan_json(q='cartouche Z12 incident'))
    run(f, 'La cartouche Z12 a-t-elle déjà eu un incident ?')
    sys_msg, user_msg = f.plan_messages[0]['content'], f.plan_messages[1]['content']
    ctx_block = sys_msg.split('CONTEXTE DES SOURCES', 1)[1] if 'CONTEXTE DES SOURCES' in sys_msg else ''
    check('Contexte des sources : document sélectionné « oui », base opérationnelle « disponible », sans identifiant '
          'ni empreinte de document, sans contenu, sans clé ; message utilisateur inchangé',
          'Document sélectionné : oui' in ctx_block and 'Base de maintenance opérationnelle : disponible' in ctx_block
          and DOC not in sys_msg and SHA[:12] not in sys_msg and 'surchauffe' not in json.dumps(f.plan_messages)
          and KEY not in json.dumps(f.plan_messages)
          and user_msg == 'QUESTION : La cartouche Z12 a-t-elle déjà eu un incident ?')
    f = Fake(plan_json(q='x'))
    run(f, 'Question sans document ?', document=False, mcp=False)
    ctx_block = f.plan_messages[0]['content'].split('CONTEXTE DES SOURCES', 1)[1]
    check('Contexte des sources sans document ni droit maintenance : « non » / « indisponible »',
          'Document sélectionné : non' in ctx_block and 'opérationnelle : indisponible' in ctx_block)

    # 2. Historique documentaire avec un identifiant de matériel
    f = Fake(plan_json(q='cartouche Z12 incident historique'))
    res = run(f, 'La cartouche Z12 a-t-elle déjà eu un incident ?')
    s = summary(res)
    check('[plan correct] Historique décrit dans le document + identifiant → recherche documentaire, 0 MCP, réponse',
          s['status'] == 'answered' and s['route'] == 'document' and s['retrievals'] == 1 and s['mcp'] == 0
          and s['guard'] is None and s['provider_calls'] == 2, s)
    f = Fake(plan_json('maintenance_lookup', q='Z12', tools=['get_equipment_history'], eid='Z12'))
    res = run(f, 'La cartouche Z12 a-t-elle déjà eu un incident ?')
    s = summary(res)
    check('[plan FAUX] Même question routée vers la base sans demande explicite (identifiant écrit par l’utilisateur) '
          '→ 1 consultation MCP, équipement inconnu → recherche ÉTIQUETÉE dans le document (plan_info + limitation), '
          'réponse, 2 appels fournisseur', s['status'] == 'answered' and s['route'] == 'document'
          and s['retrievals'] == 1 and s['mcp'] == 1 and s['guard']['decision'] == 'document_search_after_unknown_equipment'
          and s['provider_calls'] == 2 and res['limitations'] == [planner.SOURCE_NOTE_UNKNOWN.format(eid='Z12')]
          and [t['node'] for t in res['trace']] == ['validate_input', 'plan', 'maintenance', 'retrieve', 'generate'], s)
    check('[plan FAUX] Recherche rerouteée avec la question d’origine (la requête du plan visait la base), sans '
          'identifiant ni outil de maintenance résiduels',
          res['search']['query'] == 'La cartouche Z12 a-t-elle déjà eu un incident ?'
          and res['plan']['equipment_id'] == '' and res['plan']['maintenance_tools'] == [])
    # Défauts observés en direct (tâche 6.2, sondes) : le planificateur cite TOUTE la question, ou un mot absent de
    # la question, comme « demande opérationnelle ». La garde décide sur la question de l'utilisateur seulement.
    for label, op, q in (('toute la question citée', 'La cartouche Z12 a-t-elle déjà eu un incident ?',
                          'La cartouche Z12 a-t-elle déjà eu un incident ?'),
                         ('« historique » seul', 'historique', 'Quel est l’historique du module K7 ?'),
                         ('« ticket » + verbe', 'ouvrir un ticket', 'Quand faut-il ouvrir un ticket pour le module K7 ?'),
                         ('identifiant seul', 'K7', 'Le module K7 a-t-il déjà été remplacé ?')):
        f = Fake(plan_json('maintenance_lookup', q='K7', tools=['get_equipment_history'], eid='K7', op=op))
        s = summary(run(f, q))
        check(f'[plan FAUX] Demande « opérationnelle » sans désignation de la base ({label}) → document (après au '
              f'plus 1 consultation de l’identifiant écrit, inconnu), jamais unknown_equipment',
              s['route'] == 'document' and s['mcp'] <= 1 and s['status'] == 'answered'
              and s['guard']['from'] == 'maintenance_lookup', s)
    for op, q in (('dans la base', f'Historique de {NODE} dans la base ?'),
                  ('interventions enregistrées', f'Quelles sont les interventions enregistrées pour {NODE} ?'),
                  ('tickets en cours', f'Y a-t-il des tickets en cours pour {NODE} ?'),
                  ('tickets fermés', f'Liste les tickets fermés de {NODE}.')):
        f = Fake(plan_json('maintenance_lookup', tools=['get_equipment_history'], eid=NODE, op='tickets'))
        s = summary(run(f, q))   # citation du modèle volontairement incomplète (observée en direct) : sans effet
        check(f'[plan correct] Formulation opérationnelle explicite « {op} » (document sélectionné) → MCP, 0 recherche',
              s['route'] == 'maintenance' and s['mcp'] == 1 and s['retrievals'] == 0, s)
    f = Fake(plan_json('maintenance_lookup', q='K7', tools=['get_equipment_history'], eid='K7',
                       op='historique enregistré dans la base de maintenance'))
    res = run(f, 'Quel est l’historique du module K7 ?')
    s = summary(res)
    check('[plan FAUX] Demande opérationnelle « citée » mais absente de la question → non explicite : document '
          '(identifiant inconnu de la base), jamais unknown_equipment', s['route'] == 'document'
          and s['status'] == 'answered' and s['guard'] is not None, s)
    f = Fake(plan_json('maintenance_lookup', q='module', tools=['get_equipment_history'], eid='K9'))
    s = summary(run(f, 'Quel est l’historique du module ?'))
    check('[plan FAUX] Identifiant du plan absent de la question, sans demande explicite → recherche directe dans le '
          'document, 0 MCP (aucune découverte d’équipement)', s['route'] == 'document' and s['mcp'] == 0
          and s['guard']['decision'] == 'document_search', s)
    f = Fake(plan_json('maintenance_lookup', q='Z12', tools=['get_equipment_history'], eid='Z12'))
    s = summary(run(f, 'La cartouche Z12 a-t-elle déjà eu un incident ?', mcp=False))
    check('Sans droit/outil maintenance : même plan → recherche directe dans le document, 0 MCP',
          s['route'] == 'document' and s['mcp'] == 0 and s['guard']['decision'] == 'document_search', s)
    f = Fake(plan_json('maintenance_lookup', q='Z12', tools=['get_equipment_history'], eid='Z12'))
    s = summary(run(f, 'La cartouche Z12 a-t-elle déjà eu un incident ?', access=lambda: len(MCP['calls']) == 0))
    check('Accès retiré pendant la consultation MCP → repli documentaire refusé (access_denied), 0 recherche, '
          'aucun résultat', s['status'] == 'access_denied' and s['retrievals'] == 0, s)

    # 3. Procédure documentaire d'approbation de ticket
    q = 'Qui valide l’ouverture définitive d’une demande d’intervention ?'
    f = Fake(plan_json(q='validation ouverture demande intervention'))
    s = summary(run(f, q))
    check('[plan correct] Procédure d’approbation (règle générale) → recherche, réponse, 0 MCP, 0 brouillon',
          s['status'] == 'answered' and s['route'] == 'document' and s['mcp'] == 0, s)
    for reason in ('other', 'missing_identifier', 'ambiguous_source', 'none'):
        f = Fake(plan_json('ask_clarification', clar='Quel équipement ou quel contexte ?', reason=reason))
        res = run(f, q)
        s = summary(res)
        check(f'[plan FAUX] Clarification prématurée ({reason}) sur une procédure générale, document sélectionné → '
              f'recherche d’abord (question d’origine), réponse, 2 appels',
              s['status'] == 'answered' and s['retrievals'] == 1 and s['provider_calls'] == 2
              and RETR['calls'][0]['query'] == q and s['guard']['from'] == f'ask_clarification:{reason}', s)

    # 4. Demande opérationnelle explicite avec un document sélectionné
    q = f'Quels tickets sont actuellement ouverts dans la base de maintenance pour {NODE} ?'
    f = Fake(plan_json('maintenance_lookup', tools=['list_equipment_tickets'], eid=NODE,
                       op='tickets sont actuellement ouverts dans la base de maintenance'))
    res = run(f, q)
    s = summary(res)
    check('[plan correct] Tickets ouverts explicitement demandés, document sélectionné → MCP list_equipment_tickets '
          '(1 appel), aucune recherche documentaire, réponse, aucune garde',
          s['route'] == 'maintenance' and s['mcp'] == 1 and MCP['calls'][0][0] == 'list_equipment_tickets'
          and s['retrievals'] == 0 and s['status'] == 'answered' and s['guard'] is None, s)
    q = f'Donne l’historique des interventions enregistrées et les tickets ouverts de {NODE} dans la base.'
    f = Fake(plan_json('maintenance_lookup', tools=['get_equipment_history', 'list_equipment_tickets',
                                                    'get_equipment_history'],
                       eid=NODE, op='historique des interventions enregistrées et les tickets ouverts'))
    res = run(f, q)
    s = summary(res)
    check('[plan correct] Historique + tickets explicitement demandés → 2 appels MCP distincts (doublon du plan '
          'retiré), 0 recherche', s['route'] == 'maintenance' and s['mcp'] == 2
          and sorted(c[0] for c in MCP['calls']) == ['get_equipment_history', 'list_equipment_tickets']
          and s['retrievals'] == 0, s)

    # 5. Demande explicite pour un équipement inconnu
    q = f'Quel est l’historique enregistré dans la base de maintenance pour {UNKNOWN} ?'
    f = Fake(plan_json('maintenance_lookup', tools=['get_equipment_history'], eid=UNKNOWN,
                       op='historique enregistré dans la base de maintenance'))
    res = run(f, q)
    s = summary(res)
    check('Équipement inconnu, demande explicite, document sélectionné → unknown_equipment, 1 appel MCP, AUCUNE '
          'recherche dans le manuel, 1 seul appel fournisseur',
          s['status'] == 'unknown_equipment' and s['mcp'] == 1 and s['retrievals'] == 0 and s['provider_calls'] == 1
          and res['result']['answer']['status'] == 'insufficient_evidence', s)
    res = run(Fake(plan_json('maintenance_lookup', tools=['get_equipment_history'], eid=UNKNOWN,
                             op='historique enregistré dans la base de maintenance')), q, document=False)
    s = summary(res)
    check('Équipement inconnu sans document → unknown_equipment, 0 recherche',
          s['status'] == 'unknown_equipment' and s['retrievals'] == 0, s)

    # 6. Identifiant opérationnel manquant
    q = 'Quels sont les tickets ouverts dans la base de maintenance ?'
    for document in (True, False):
        f = Fake(plan_json('maintenance_lookup', tools=['list_equipment_tickets'], eid='',
                           op='tickets ouverts dans la base de maintenance'))
        res = run(f, q, document=document)
        s = summary(res)
        check(f'Demande opérationnelle explicite sans identifiant ({"avec" if document else "sans"} document) → '
              f'clarification déterministe de l’identifiant, 0 MCP, 0 recherche',
              s['status'] == 'needs_clarification' and s['mcp'] == 0 and s['retrievals'] == 0
              and res['result']['answer']['clarification_question'] == planner.MISSING_ID_QUESTION, s)
    f = Fake(plan_json('ask_clarification', clar='Quel équipement ?', reason='missing_identifier',
                       op='tickets ouverts dans la base de maintenance'))
    s = summary(run(f, q))
    check('Clarification « identifiant manquant » d’une demande opérationnelle explicite → conservée',
          s['status'] == 'needs_clarification' and s['retrievals'] == 0 and s['guard'] is None, s)
    f = Fake(plan_json('maintenance_lookup', tools=['list_equipment_tickets'], eid='LAB-NODE-43',
                       op='tickets ouverts dans la base de maintenance'))
    res = run(f, f'Quels sont les tickets ouverts dans la base de maintenance pour {NODE} ?')
    check('Identifiant différent de la question (pas d’appariement deviné) → clarification, 0 MCP',
          res['status'] == 'needs_clarification' and not MCP['calls'])
    res = run(Fake(plan_json('maintenance_lookup', tools=['get_equipment_history'], eid='')),
              'Montre l’historique de cet équipement.', document=False)
    check('Sans document : consultation opérationnelle sans identifiant → clarification (contrôle d’identifiant '
          'conservé), 0 MCP', res['status'] == 'needs_clarification' and not MCP['calls'])
    res = run(Fake(plan_json('maintenance_lookup', tools=['get_equipment_history'], eid=NODE)),
              f'Historique de {NODE} ?', document=False)
    check('Sans document : consultation opérationnelle conservée telle quelle (aucune exigence de formulation)',
          res['route'] == 'maintenance' and len(MCP['calls']) == 1 and res['status'] == 'answered')

    # 7. Question documentaire sans document
    f = Fake(plan_json(q='procédure remplacement ventilateur'))
    res = run(f, 'Quelle est la procédure de remplacement du ventilateur ?', document=False)
    s = summary(res)
    check('Question documentaire sans document → document_required, 0 recherche, 0 MCP, 1 appel',
          s['status'] == 'document_required' and s['retrievals'] == 0 and s['mcp'] == 0 and s['provider_calls'] == 1, s)
    f = Fake(plan_json('ask_clarification', clar='Quel document ?', reason='other'))
    res = run(f, 'Quelle est la procédure de remplacement du ventilateur ?', document=False)
    check('Sans document : clarification du planificateur inchangée (aucune garde sans document)',
          res['status'] == 'needs_clarification' and summary(res)['guard'] is None)

    # 8. Document refusé
    f = Fake(plan_json(q='cartouche Z12'))
    res = run(f, 'La cartouche Z12 a-t-elle déjà eu un incident ?', access=lambda: False)
    check('Accès au document retiré → access_denied AVANT le planificateur : 0 appel fournisseur, 0 recherche, '
          '0 MCP, aucun résultat', res['status'] == 'access_denied' and f.sent == [] and not RETR['calls']
          and not MCP['calls'] and res['result'] is None)
    def boom():
        raise RuntimeError('politique illisible')
    f = Fake(plan_json(q='cartouche Z12'))
    res = run(f, 'La cartouche Z12 a-t-elle déjà eu un incident ?', access=boom)
    check('Contrôle d’accès en erreur → refus (access_denied), planificateur non appelé',
          res['status'] == 'access_denied' and f.sent == [])
    f = Fake(plan_json(q='cartouche Z12'))
    res = run(f, 'La cartouche Z12 a-t-elle déjà eu un incident ?', access=lambda: True)
    check('Accès valide → exécution normale', res['status'] == 'answered' and f.sent == ['plan', 'gen'])

    # 9. Choix de source réellement ambigu
    q = f'Que s’est-il passé sur {NODE} ?'
    f = Fake(plan_json('ask_clarification', clar='Le manuel ou la base de maintenance ?', reason='ambiguous_source'))
    res = run(f, q)
    s = summary(res)
    check('Source ambiguë, document sélectionné → document préféré (recherche étiquetée), 0 MCP, aucune '
          'correspondance d’équipement devinée', s['route'] == 'document' and s['mcp'] == 0 and s['retrievals'] == 1
          and s['guard']['from'] == 'ask_clarification:ambiguous_source' and res['plan']['equipment_id'] == '', s)
    f = Fake(plan_json('maintenance_lookup', tools=['get_equipment_history'], eid=NODE))
    res = run(f, q)
    s = summary(res)
    check('Source ambiguë routée vers la base avec un identifiant CONNU de la base → consultation (1 appel MCP), '
          'réponse opérationnelle, décision étiquetée « maintenance_then_document », aucune recherche',
          s['route'] == 'maintenance' and s['mcp'] == 1 and s['retrievals'] == 0 and s['status'] == 'answered'
          and s['guard']['decision'] == 'maintenance_then_document', s)
    f = Fake(plan_json('ask_clarification', clar='Le manuel ou la base de maintenance ?', reason='ambiguous_source'))
    res = run(f, q, document=False)
    check('Source ambiguë sans document → clarification conservée (aucune garde)',
          res['status'] == 'needs_clarification' and summary(res)['guard'] is None)

    # 10. Clarifications utiles conservées
    f = Fake(plan_json('ask_clarification', clar='Quel code est affiché ?', reason='unresolved_reference',
                       ref='ce code'))
    res = run(f, 'Que veut dire ce code ?')
    check('Référence non résolue recopiée (« ce code ») → clarification conservée, 1 appel, 0 recherche',
          res['status'] == 'needs_clarification' and len(res['calls']) == 1 and not RETR['calls'])
    f = Fake(plan_json('ask_clarification', clar='Quelle alerte ?', reason='unresolved_reference', ref='cette alerte'))
    res = run(f, 'Que veut dire ce code ?')
    check('[plan FAUX] Référence « citée » absente de la question → recherche',
          res['route'] == 'document' and len(RETR['calls']) == 1)
    f = Fake(plan_json('ask_clarification', clar='Quel module ?', reason='unresolved_reference', ref='le module K7'))
    res = run(f, 'Comment redémarrer le module K7 ?')
    check('[plan FAUX] « Référence non résolue » sans démonstratif (le module K7 est identifié) → recherche',
          res['route'] == 'document' and len(RETR['calls']) == 1)
    f = Fake(plan_json('ask_clarification', clar='Quel module ?', reason='unresolved_reference', ref='ce code'))
    pend = {'original': 'Que veut dire ce code ?', 'clarification': 'Quel code est affiché ?'}
    res = run(f, wf.followup_question(pend, 'E-404'), followup=True)
    check('Après une clarification déjà posée : pas de 2e clarification (recherche directe)',
          res['status'] == 'answered' and len(RETR['calls']) == 1
          and 'clarification déjà posée' in res['plan_info']['note'])

    # 11. Plans mal formés
    for label, raw in (('champ operational_request manquant', plan_json(q='x', drop='operational_request')),
                       ('raison de clarification inventée', plan_json('ask_clarification', clar='?', reason='guess')),
                       ('champ document ajouté', plan_json(q='x', document_id='AUTRE')),
                       ('justification trop longue', plan_json('maintenance_lookup', tools=['get_equipment_history'],
                                                               eid=NODE, op='x' * 301))):
        f = Fake(raw)
        res = run(f, f'Historique de {NODE} dans la base ?')
        check(f'Plan mal formé ({label}) → plan déterministe étiqueté (recherche texte), 0 MCP',
              res['plan_info']['source'] == 'fallback' and res['route'] == 'document' and not MCP['calls'])

    # 12. Limites d'appels préservées
    f = Fake(plan_json('maintenance_lookup', q='Z12', alt='incident surchauffe ventilation cartouche',
                       tools=['get_equipment_history'], eid='Z12'), gen=['insufficient', 'insufficient'])
    res = run(f, 'La cartouche Z12 a-t-elle déjà eu un incident ?')
    s = summary(res)
    check('Repli après équipement inconnu + rattrapage : ≤ 3 appels fournisseur, ≤ 2 tours, ≤ 2 appels MCP, '
          '1 planification', s['provider_calls'] <= g.MAX_SUBMISSION_CALLS and len(RETR['calls']) <= wf.MAX_ROUNDS
          and s['mcp'] <= wf.MAX_MCP_CALLS and f.sent.count('plan') == 1 and len(RETR['calls']) == 2, s)
    f = Fake(plan_json('maintenance_lookup', tools=['get_equipment_history', 'list_equipment_tickets'], eid='Z12'))
    s = summary(run(f, 'La cartouche Z12 a-t-elle déjà eu un incident ou un ticket ?'))
    check('Repli avec deux outils prévus : au plus 2 appels MCP, puis document ; ≤ 3 appels fournisseur',
          s['mcp'] <= 2 and s['route'] == 'document' and s['provider_calls'] <= 3, s)
    check('Budgets inchangés : 3 appels fournisseur, 2 tours, 2 appels MCP',
          g.MAX_SUBMISSION_CALLS == 3 and wf.MAX_ROUNDS == 2 and wf.MAX_MCP_CALLS == 2
          and planner.MAX_MAINTENANCE_CALLS == 2)
    f = Fake(plan_json(q='x'))
    run(f, 'Q ?')
    check('Un seul appel de planification par soumission (aucun appel ajouté par la garde)', f.sent.count('plan') == 1)

    # 13. Aucun code propre aux cas d'évaluation
    src = Path('planner.py').read_text(encoding='utf-8') + Path('workflow.py').read_text(encoding='utf-8')
    banned = ['B03', 'SAN-MAN-001', 'INC-117', 'KR-0', 'DEMO-EQ', 'antécédent', 'approuver la création']
    hits = [b for b in banned if b in src]
    check('Aucun identifiant, document, cas ou formulation de l’évaluation dans planner.py / workflow.py',
          not hits, hits)

    n_ok = sum(results)
    print(f'\n{n_ok} réussis, {len(results) - n_ok} échoués')
    return 0 if n_ok == len(results) else 1


if __name__ == '__main__':
    sys.exit(main())
