"""MaintiDoc — vérifications de la tâche 6.3 (échec fournisseur du 2e tour facultatif : 1er tour conservé).

[MOCK] : recherche (preuves DIFFÉRENTES au 1er et au 2e tour), état de version, transport Groq (plans, réponses et
erreurs typées scriptés). Le VRAI planner.make_plan, la VRAIE generation.answer (validation, filtrage, budget) et le
VRAI graphe s'exécutent. Aucun appel réseau, aucun modèle chargé. Les erreurs fournisseur sont simulées : ce test
vérifie la reprise, pas le comportement réel de Groq.

Usage : .venv\\Scripts\\python verify_task_6_3.py
"""
from __future__ import annotations

import copy
import functools
import json
import sys

import generation as g
import planner
import retrieval
import workflow as wf

DOC, SHA = 'LAB-DOC-63', 'd' * 64
KEY = 'gsk_FAKE_TEST_KEY_never_real_6363636363'
SETTINGS = {'groq_key': KEY, 'groq_model': 'openai/gpt-oss-20b', 'groq_configured': True}
META = {'seconds': 0.0, 'prompt_tokens': 10, 'completion_tokens': 1, 'finish': 'stop'}
Q1, Q2 = 'procédure purge du module K7', 'vidange circuit refroidissement K7 étapes'
LIMIT_RL = 'Recherche complémentaire indisponible : limite du fournisseur. Résultat du premier tour conservé.'
LIMIT_UN = ('Recherche complémentaire indisponible : fournisseur temporairement indisponible. Résultat du premier '
            'tour conservé.')
results = []


def check(name, ok, detail=''):
    results.append(bool(ok))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f' — {detail}' if detail else ''))


def ev(id_, page, content):
    return {'id': id_, 'page': page, 'type': 'texte', 'content': content, 'element_id': id_.rsplit('-C', 1)[0],
            'document_id': DOC, 'document_sha256': SHA, 'text_rank': 1, 'extraction_method': 'native',
            'table_has_header': None}


EV1 = [ev('P03-TEXT-C00', 3, 'Le module K7 se trouve en baie 2.')]
EV2 = [ev('P08-TEXT-C00', 8, 'Vidange du circuit K7 : couper la pompe, ouvrir la vanne V2, attendre 10 minutes.')]
CURRENT, RETR, HOOK = {}, {'calls': []}, {'gen': None}
retrieval.read_current = lambda document_id: copy.deepcopy(CURRENT.get(document_id))


def fake_retrieve(client, question, visual_query, document_id, document_sha256, *, text_encoder, image_encoder=None,
                  top_pages=3, max_images=0, config=None, reranker=None):
    RETR['calls'].append(question)
    snap = retrieval.read_state(document_id)
    evidence = copy.deepcopy(RETR['by_query'].get(question, []))
    return {'state': snap, 'config': {**retrieval.DEFAULT_FUSION, **(config or {})}, 'text_hits': [],
            'visual_hits': [], 'visual_branch': 'ignorée',
            'rerank': {'requested': False, 'applied': False, 'pool': 0, 'seconds': None, 'truncated': [],
                       'status': 'désactivé'}, 'decorative_excluded': [], 'pages': [], 'evidence': evidence,
            'evidence_pages': [e['page'] for e in evidence], 'text_excluded': [], 'context_chars': 0, 'images': [],
            'page_images': []}


retrieval.retrieve = fake_retrieve


def plan_json(alt=Q2):
    return json.dumps({'action': 'search', 'tool': 'text', 'search_query': Q1, 'visual_query': '',
                       'alternative_query': alt, 'clarification_question': '', 'maintenance_tools': [],
                       'equipment_id': '', 'ticket_status': 'open', 'also_needs_manual': False, 'ticket_title': '',
                       'ticket_description': '', 'operational_request': '', 'clarification_reason': 'none',
                       'unresolved_reference': ''})


def err(kind):
    return g.ProviderError(kind, f'[MOCK] erreur {kind}')


class Fake:
    """Plan scripté ; génération : liste d'étapes ('insufficient', 'answered', 'invalid' ou ProviderError)."""

    def __init__(self, gen, plan=None):
        self.gen, self.plan, self.sent, self.enums = list(gen), plan or plan_json(), [], []

    def groq(self, messages, model, schema, *, key, transport=None, max_completion=None, schema_name=None):
        if 'action' in schema['properties']:
            self.sent.append('plan')
            return self.plan, dict(META)
        self.sent.append('gen')
        if HOOK['gen']:
            HOOK['gen'](len([s for s in self.sent if s == 'gen']))
        step = self.gen.pop(0)
        enum = schema['properties']['claims']['items']['properties']['sources']['items']['enum']
        self.enums.append(enum)
        if isinstance(step, Exception):
            raise step
        if step == 'invalid':
            return 'pas du JSON', dict(META)
        if step == 'insufficient':
            return json.dumps({'status': 'insufficient_evidence', 'claims': [], 'clarification_question': '',
                               'missing_information': 'procédure de purge absente des extraits'}), dict(META)
        return json.dumps({'status': 'answered', 'claims': [{'text': 'Couper la pompe puis ouvrir V2.',
                                                             'sources': [enum[0]]}],
                           'clarification_question': '', 'missing_information': ''}), dict(META)


class FakeTok:
    def apply_chat_template(self, messages, tokenize=False, add_generation_prompt=True, **kw):
        return ' '.join(m['content'] for m in messages)

    def __call__(self, text, add_special_tokens=False):
        return {'input_ids': text.split()}


def run(fake, *, by_query=None, access=None, gen_hook=None, check_model=None, settings=SETTINGS):
    CURRENT.clear()
    CURRENT[DOC] = {'document_sha256': SHA, 'revision': 1}
    RETR.update(calls=[], by_query=by_query if by_query is not None else {Q1: EV1, Q2: EV2})
    HOOK['gen'] = gen_hook
    noop = lambda *a, **k: None   # noqa: E731
    return wf.run_workflow(
        'Comment purger le module K7 ?', '', document_id=DOC, document_sha256=SHA, client=object(),
        text_encoder=lambda: object(), provider='groq', settings=settings, access_check=access,
        plan_fn=functools.partial(planner.make_plan, call_groq=fake.groq, check_groq_model=noop),
        answer_fn=functools.partial(g.answer, call_groq=fake.groq, check_groq_model=check_model or noop,
                                    tokenizer=FakeTok()))


def ids(res):
    return [e['id'] for e in (res.get('retrieval') or {}).get('evidence') or []]


def main() -> int:
    print('[MOCK] recherche, version et Groq simulés (erreurs typées scriptées) ; vrais planner, graphe et '
          'generation.answer.')

    # 1. 2e tour en limite de débit → 1er tour conservé
    f = Fake(['insufficient', err('rate_limit')])
    res = run(f)
    r, d = res['result'] or {}, res.get('degraded') or {}
    check('2e tour rate_limit → statut insufficient_evidence du 1er tour, limitation visible exacte',
          res['status'] == 'insufficient_evidence' and r.get('status') == 'insufficient_evidence'
          and LIMIT_RL in res['limitations'] and res['errors'] == [], res['status'])
    check('Résultat du 1er tour rendu TEL QUEL : réponse, unités transmises, filtrage, preuves et provenance du '
          '1er tour ; aucune trace des preuves du 2e tour dans le résultat ni le diagnostic de recherche',
          r['answer']['missing_information'] == 'procédure de purge absente des extraits'
          and r['evidence_ids'] == ['P03-TEXT-C00'] and r['units_sent'] == ['P03-TEXT-C00/P1']
          and r['screening']['units_checked'] == 1 and ids(res) == ['P03-TEXT-C00']
          and [e['id'] for e in res['evidence']] == ['P03-TEXT-C00'] and res['search']['query'] == Q1
          and 'P08' not in json.dumps({k: res[k] for k in ('result', 'retrieval', 'evidence', 'search')}))
    check('Mode dégradé tracé : étape, erreur typée, appels tentés, tour du résultat final, 2e tour non réussi, '
          'réponse non complète', d.get('mode') == 'degraded' and d.get('stage') == 'generate'
          and d.get('error_kind') == 'rate_limit' and d.get('attempted_provider_calls') == 1
          and d.get('final_result_round') == 1 and d.get('failed_round') == 2
          and d.get('second_round_successful') is False and d.get('answer_complete') is False, d)
    tr = [t for t in res['trace'] if t['node'] == 'generate']
    rd2 = [x for x in res['rounds'] if x.get('round') == 2 and 'generated' in x]
    check('Trace : génération du 2e tour « degraded » (erreur typée), tour 2 enregistré en provider_error avec '
          'result_kept_from_round=1 ; les deux recherches ont eu lieu',
          [t['status'] for t in tr] == ['insufficient_evidence', 'degraded'] and tr[-1]['error_kind'] == 'rate_limit'
          and rd2 and rd2[0]['status'] == 'provider_error' and rd2[0]['result_kept_from_round'] == 1
          and RETR['calls'] == [Q1, Q2], [t['status'] for t in tr])
    check('Appels exacts : 1 planification + 1 génération + 1 tentative en échec = 3 (budget 3), échec étiqueté '
          'rate_limit au tour 2, aucune relance', len(res['calls']) == 3 and f.sent == ['plan', 'gen', 'gen']
          and res['calls'][-1]['round'] == 2 and res['calls'][-1]['error_kind'] == 'rate_limit'
          and res['call_budget'] == g.MAX_SUBMISSION_CALLS == 3)
    check('Pending clarification absente, réponse non présentée comme réussie (statut ≠ answered)',
          wf.pending_clarification(res) is None and res['status'] != 'answered')

    # 2. Indisponibilité temporaire
    res = run(Fake(['insufficient', err('unavailable')]))
    check('2e tour unavailable → même repli, limitation « fournisseur temporairement indisponible »',
          res['status'] == 'insufficient_evidence' and LIMIT_UN in res['limitations']
          and res['degraded']['error_kind'] == 'unavailable' and ids(res) == ['P03-TEXT-C00'])

    # 3. Échec au 1er tour : jamais déguisé
    for kind in ('rate_limit', 'unavailable'):
        f = Fake([err(kind)])
        res = run(f)
        check(f'1er tour en échec ({kind}) → provider_error, aucun 2e tour, aucun mode dégradé',
              res['status'] == 'provider_error' and not res.get('degraded') and RETR['calls'] == [Q1]
              and (res['result'] or {}).get('error_kind') == kind)

    # 4. Erreurs non temporaires du 2e tour : jamais masquées
    for kind in ('auth', 'request', 'config'):
        res = run(Fake(['insufficient', err(kind)]))
        check(f'2e tour en erreur {kind} → provider_error visible, pas de repli',
              res['status'] == 'provider_error' and not res.get('degraded')
              and (res['result'] or {}).get('error_kind') == kind and not any('premier tour' in x for x in res['limitations']))
    n = {'k': 0}

    def config_on_second(key, model):
        n['k'] += 1
        if n['k'] == 2:
            raise err('config')
    res = run(Fake(['insufficient']), check_model=config_on_second)
    check('2e tour : modèle Groq indisponible pour le compte (config, avant appel) → provider_error, pas de repli',
          res['status'] == 'provider_error' and not res.get('degraded') and res['result']['error_kind'] == 'config')

    # 5. Sortie invalide du 2e tour : jamais présentée comme preuve valide
    res = run(Fake(['insufficient', 'invalid']))
    check('2e tour à sortie invalide → validation_failed visible, pas de repli sur le 1er tour',
          res['status'] == 'validation_failed' and not res.get('degraded'))

    # 6. Accès retiré / version changée avant le rendu
    state = {'gen2': False}
    res = run(Fake(['insufficient', err('rate_limit')]), gen_hook=lambda k: state.update(gen2=k >= 2),
              access=lambda: not state['gen2'])
    check('Accès retiré pendant le 2e tour → access_denied, aucun résultat (ni 1er ni 2e tour), aucune preuve',
          res['status'] == 'access_denied' and res['result'] is None and res['evidence'] == []
          and not res.get('degraded'))

    def bump(k):
        if k >= 2:
            CURRENT[DOC]['revision'] = 2
    res = run(Fake(['insufficient', err('rate_limit')]), gen_hook=bump)
    check('Document réindexé pendant le 2e tour → version_changed, résultat du 1er tour NON rendu',
          res['status'] == 'version_changed' and res['result'] is None and not res.get('degraded'))
    # Contrôles d'accès dans l'ordre : plan, retrieve 1, generate 1 (avant/après), retrieve 2, generate 2 (avant/
    # après), puis la revérification du repli = 8e contrôle. Seul celui-ci refuse.
    orig, seen = wf._access_lost, {'n': 0}

    def late(ctx):
        seen['n'] += 1
        return seen['n'] >= 8
    wf._access_lost = late
    try:
        f = Fake(['insufficient', err('rate_limit')])
        res = run(f, access=lambda: True)
    finally:
        wf._access_lost = orig
    check('Révocation détectée UNIQUEMENT par la revérification juste avant le rendu du 1er tour (8e contrôle, '
          'après l’échec du 2e tour) → access_denied, rien rendu',
          res['status'] == 'access_denied' and res['result'] is None and seen['n'] == 8
          and f.sent == ['plan', 'gen', 'gen'] and res['trace'][-1]['node'] == 'generate', seen)
    orig_cu = retrieval.check_unchanged
    calls_cu = {'n': 0}

    def cu(document_id, snap):
        calls_cu['n'] += 1
        if calls_cu['n'] >= 5:
            raise retrieval.RetrievalError(f'{document_id} a changé depuis le début de la demande (réindexation).')
        return orig_cu(document_id, snap)
    retrieval.check_unchanged = cu
    try:
        res = run(Fake(['insufficient', err('rate_limit')]))
    finally:
        retrieval.check_unchanged = orig_cu
    check('Version revérifiée JUSTE AVANT le rendu (5e contrôle : gen 1 avant/après, gen 2 avant/après, repli) → '
          'version_changed, rien rendu', res['status'] == 'version_changed' and res['result'] is None
          and calls_cu['n'] == 5 and len(res['calls']) == 3 and 'résultat du 1er tour écarté' in res['errors'][0].lower(),
          calls_cu)

    # 7. 2e tour réussi : ses propres preuves et citations
    f = Fake(['insufficient', 'answered'])
    res = run(f)
    srcs = [s['unit_id'] for c in res['result']['answer']['claims'] for s in c['sources']]
    check('2e tour réussi → réponse du 2e tour, citations et preuves du 2e tour uniquement, aucun mode dégradé',
          res['status'] == 'answered' and srcs == ['P08-TEXT-C00/P1'] and ids(res) == ['P08-TEXT-C00']
          and res['result']['evidence_ids'] == ['P08-TEXT-C00'] and f.enums[1] == ['P08-TEXT-C00/P1']
          and not res.get('degraded') and not any('premier tour' in x for x in res['limitations']))
    res = run(Fake(['insufficient', 'insufficient']))
    check('2e tour réussi en insufficient_evidence → résultat du 2e tour (non dégradé), 3 appels',
          res['status'] == 'insufficient_evidence' and res['result']['evidence_ids'] == ['P08-TEXT-C00']
          and not res.get('degraded') and len(res['calls']) == 3)

    # 8. 2e tour déclenché SANS génération au 1er tour (aucune preuve) : pas de résultat à conserver
    res = run(Fake([err('rate_limit')]), by_query={Q1: [], Q2: EV2})
    check('1er tour sans preuve (aucune génération) + 2e tour rate_limit → provider_error (rien à conserver)',
          res['status'] == 'provider_error' and not res.get('degraded'))

    # 9. Budgets et constantes
    check('Budgets inchangés : 3 appels par soumission, 2 tentatives par réponse, 2 tours',
          g.MAX_SUBMISSION_CALLS == 3 and g.MAX_ATTEMPTS == 2 and wf.MAX_ROUNDS == 2)
    import api
    check('API : champ « degraded » exposé dans la réponse /query (facultatif)', 'degraded' in api.QueryResponse.model_fields)

    n_ok = sum(results)
    print(f'\n{n_ok} réussis, {len(results) - n_ok} échoués')
    return 0 if n_ok == len(results) else 1


if __name__ == '__main__':
    sys.exit(main())
