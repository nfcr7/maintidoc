"""MaintiDoc — tâche 4.2 : planificateur + LangGraph + FastAPI reliés aux outils MCP en lecture seule.

[MOCK] transports Groq de planification et de génération (sorties scriptées) ; planner.make_plan, la validation des
plans, l'ancrage de l'identifiant, generation.answer et la validation des références sont les VRAIS. Recherche
documentaire simulée (comme verify_task_3_2) pour la question documentaire.
[RÉEL] serveur MCP stdio (mcp_server.py) et client persistant (MaintenanceMCPConnection) sur une base SQLite
JETABLE ; API FastAPI (TestClient) avec son lifespan réel (connexion MCP ouverte au démarrage, fermée à l'arrêt).
Aucun appel réseau, aucun modèle, aucun accès à SAN-MAN-001 ni à la base par défaut.

Usage : .venv\\Scripts\\python verify_task_4_2.py
"""
from __future__ import annotations

import copy
import functools
import hashlib
import json
import os
import sqlite3
import sys
import tempfile
from contextlib import closing
from pathlib import Path

import psutil

import maintenance_db

TMP = Path(tempfile.mkdtemp(prefix='maintidoc_42_'))
DB = TMP / 'maintenance_test.db'
os.environ['MAINTIDOC_MAINTENANCE_DB'] = str(DB)   # configuration de confiance de CE processus de test
import test_auth_fixtures as fx  # noqa: E402  (tâche 5.1 : compte lecteur jetable, vrai auth.login)
fx.use_disposable_auth_db()

import api  # noqa: E402
import generation as g  # noqa: E402
import planner  # noqa: E402
import retrieval  # noqa: E402
import workflow as wf  # noqa: E402
from mcp_client import MaintenanceMCPConnection, MCPServerConfig  # noqa: E402

KEY = 'gsk_FAKE_TEST_KEY_never_real_0123456789'
SETTINGS = {'groq_key': KEY, 'groq_model': 'openai/gpt-oss-20b', 'groq_configured': True}
DOC, SHA = 'TEST-DOC', 'a' * 64
fx.grant(DOC)   # tâche 5.2 : droit explicite (base de politiques jetable)
META = {'seconds': 0.0, 'prompt_tokens': None, 'completion_tokens': 1, 'finish': 'stop'}
results = []


def check(name, ok, detail=''):
    results.append(bool(ok))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f' — {detail}' if detail else ''))


def digest(p):
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def _is_server(proc):
    try:
        return any('mcp_server.py' in part for part in proc.cmdline())
    except psutil.Error:
        return False


def mcp_servers():
    """PID des serveurs MCP (racine seulement : sous Windows, le python.exe du venv lance l'interpréteur de base
    en processus enfant, soit deux processus par serveur)."""
    out = []
    for proc in psutil.Process().children(recursive=True):
        try:
            if _is_server(proc) and not _is_server(proc.parent()):
                out.append(proc.pid)
        except psutil.Error:
            pass
    return out


def kill_tree(pid):
    root = psutil.Process(pid)
    procs = [root, *root.children(recursive=True)]
    for proc in procs:
        proc.kill()
    psutil.wait_procs(procs, timeout=10)


# --- Base jetable : données de démonstration + équipement volumineux (troncature) ---
maintenance_db.seed_demo(DB)
with closing(sqlite3.connect(DB)) as con, con:
    con.execute("INSERT INTO equipment VALUES ('DEMO-EQ-BULK-01', 'Équipement de test volumineux', 'test', ?)",
                (maintenance_db.DEMO_LABEL,))
    con.executemany('INSERT INTO maintenance_events VALUES (?, ?, ?, ?, ?, ?)',
                    [(f'DEMO-EVT-B{i:03d}', 'DEMO-EQ-BULK-01', f'2025-{1 + i % 12:02d}-{1 + i % 28:02d}',
                      'Événement de test', 'Aucune', maintenance_db.DEMO_LABEL) for i in range(60)])
BROKEN = TMP / 'tickets_casses.db'   # historique lisible, tickets hors schéma → échec d'exécution de l'outil
with closing(sqlite3.connect(BROKEN)) as con, con:
    con.executescript(maintenance_db.SCHEMA.replace('title        TEXT NOT NULL', 'title TEXT'))
    con.execute(f'PRAGMA user_version = {maintenance_db.SCHEMA_VERSION}')
    con.execute("INSERT INTO equipment VALUES ('DEMO-EQ-X-01', 'Équipement X', 'test', 'DEMONSTRATION DATA')")
    con.execute("INSERT INTO maintenance_events VALUES ('DEMO-EVT-X1', 'DEMO-EQ-X-01', '2026-04-01', 'Contrôle', "
                "'Aucune', 'DEMONSTRATION DATA')")
    con.execute("INSERT INTO tickets VALUES ('DEMO-TCK-X1', 'DEMO-EQ-X-01', 'open', NULL, 'd', 'DEMONSTRATION DATA')")

# --- [MOCK] recherche documentaire (question documentaire seulement) ---
CURRENT, RETR = {DOC: {'document_sha256': SHA, 'revision': 1}}, {'calls': 0}
retrieval.read_current = lambda document_id: copy.deepcopy(CURRENT.get(document_id))
EV = [{'id': 'P01-TEXT-C00', 'page': 1, 'type': 'texte', 'content': 'Le module X est redondant.', 'element_id': 'P01-TEXT',
       'document_id': DOC, 'document_sha256': SHA, 'text_rank': 1, 'extraction_method': 'native', 'table_has_header': None}]


def fake_retrieve(client, question, visual_query, document_id, document_sha256, *, text_encoder, **kw):
    RETR['calls'] += 1
    return {'state': retrieval.read_state(document_id), 'config': dict(retrieval.DEFAULT_FUSION), 'text_hits': [],
            'visual_hits': [], 'visual_branch': 'ignorée', 'rerank': {'requested': False, 'applied': False, 'pool': 0,
            'seconds': None, 'truncated': [], 'status': 'désactivé'}, 'decorative_excluded': [], 'pages': [],
            'evidence': copy.deepcopy(EV), 'evidence_pages': [1], 'text_excluded': [], 'context_chars': 0,
            'images': [], 'page_images': []}


retrieval.retrieve = fake_retrieve


class FakeTok:
    def apply_chat_template(self, messages, tokenize=False, add_generation_prompt=True, **kw):
        return ' '.join(m['content'] for m in messages)

    def __call__(self, text, **kw):
        return {'input_ids': text.split()}


def plan_json(action='maintenance_lookup', tools=('get_equipment_history',), eid='DEMO-EQ-ARRAY-01', status='open',
              manual=False, q='', clar='', tool='text'):
    return json.dumps({'action': action, 'tool': tool, 'search_query': q, 'visual_query': '', 'alternative_query': '',
                       'clarification_question': clar, 'maintenance_tools': list(tools), 'equipment_id': eid,
                       'ticket_status': status, 'also_needs_manual': manual,
                       'ticket_title': '', 'ticket_description': '',   # tâche 4.3
                       'operational_request': '', 'clarification_reason': 'none', 'unresolved_reference': ''})   # tâche 6.2


class Fake:
    """[MOCK] transports Groq : plan scripté ; génération = fonction(ids autorisés, messages) → JSON."""

    def __init__(self, plan_raw, gen=()):
        self.plan_raw, self.gen, self.sent, self.messages, self.enums = plan_raw, list(gen), [], [], []

    def groq(self, messages, model, schema, *, key, transport=None, max_completion=None, schema_name=None):
        if 'action' in schema['properties']:
            self.sent.append('plan')
            return self.plan_raw, dict(META)
        self.sent.append('gen')
        self.messages.append(messages)
        enum = schema['properties']['claims']['items']['properties']['sources']['items']['enum']
        self.enums.append(enum)
        return self.gen.pop(0)(enum, messages), dict(META)


def cite_all(enum, messages):
    claims = [{'text': f'Enregistrement {u} (données de démonstration).', 'sources': [u]} for u in enum]
    return json.dumps({'status': 'answered', 'claims': claims, 'clarification_question': '', 'missing_information': ''})


def cite(*ids):
    return lambda enum, messages: json.dumps({'status': 'answered', 'claims': [{'text': 'Fait.', 'sources': list(ids)}],
                                              'clarification_question': '', 'missing_information': ''})


LOADS = []


def run(fake, question, *, mcp_call, document=False, followup=False):
    noop = lambda *a, **k: None   # noqa: E731
    return wf.run_workflow(
        question, '', document_id=DOC if document else None, document_sha256=SHA if document else None,
        client=object() if document else None, text_encoder=lambda: LOADS.append('bge') or object(),
        provider='groq', settings=SETTINGS, followup=followup, mcp_call=mcp_call,
        plan_fn=functools.partial(planner.make_plan, call_groq=fake.groq, check_groq_model=noop),
        answer_fn=functools.partial(g.answer, call_groq=fake.groq, check_groq_model=noop, tokenizer=FakeTok()))


def prov(res):
    return [c['node'] for c in res['calls']]


def sources(res):
    return [s for c in ((res.get('result') or {}).get('answer') or {}).get('claims', []) for s in c['sources']]


def part_workflow(conn) -> None:
    counted = []

    def mcp_call(name, args):
        counted.append((name, dict(args)))
        return conn.call(name, args)

    # 1. Question documentaire : route existante, 0 appel MCP
    RETR['calls'] = 0
    f = Fake(plan_json(action='search', tools=(), eid='', q='module X redondance'), [cite_all])
    res = run(f, 'Le module X est-il redondant ?', mcp_call=mcp_call, document=True)
    check('[MOCK planif/génération] Question documentaire : route document, recherche exécutée, 0 appel MCP, '
          'réponse citant le document', res['route'] == 'document' and res['status'] == 'answered'
          and RETR['calls'] == 1 and not counted and res['mcp_calls'] == [] and sources(res)[0]['page'] == 1)

    # 2. Historique
    LOADS.clear()
    f = Fake(plan_json(), [cite_all])
    res = run(f, 'Quel est l’historique de maintenance de DEMO-EQ-ARRAY-01 ?', mcp_call=mcp_call)
    srcs, hist_calls = sources(res), list(counted)   # appels MCP de CETTE question seulement
    # Tâche 6.4 : liste simple rendue de façon déterministe (aucun appel de génération) ; l'invite opérationnelle
    # reste vérifiée sur une question analytique (même plan, mêmes enregistrements), qui passe par le modèle.
    fa = Fake(plan_json(), [cite_all])
    res_a = run(fa, 'Analyse l’historique de maintenance de DEMO-EQ-ARRAY-01 : quelle tendance ?', mcp_call=mcp_call)
    msg = fa.messages[0]
    blob = ' '.join(c['text'] for c in res['result']['answer']['claims'])
    check('Tâche 6.4 : liste simple → réponse déterministe (dates, descriptions, suites, étiquette démonstration), '
          '0 appel de génération ; question analytique → modèle', res['result']['deterministic'] == 'operational_listing'
          and not f.messages and all(x in blob for x in ('DEMO-EVT-0001', '2026-05-21', 'Surveiller la reconstruction',
                                                          'DONNÉES DE DÉMONSTRATION'))
          and res_a['result']['deterministic'] is None and prov(res_a) == ['plan', 'generate'])
    check('[RÉEL MCP] Historique : get_equipment_history(equipment_id=DEMO-EQ-ARRAY-01), 1 appel MCP, sans document '
          'ni modèle chargé, aucune recherche', hist_calls == [('get_equipment_history',
                                                             {'equipment_id': 'DEMO-EQ-ARRAY-01'})]
          and res['route'] == 'maintenance' and res['status'] == 'answered' and not LOADS
          and [c['status'] for c in res['mcp_calls']] == ['ok'] and res['retrieval'] is None)
    check('Génération : invite opérationnelle (système distinct), unités = 3 événements + unité de résultat, dates et '
          'suivis transmis, étiquette DONNÉES DE DÉMONSTRATION transmise',
          msg[0]['content'] == g.OPERATIONAL_PROMPT and fa.enums[0] == ['DEMO-EVT-0003', 'DEMO-EVT-0002', 'DEMO-EVT-0001',
                                                                     'get_equipment_history:DEMO-EQ-ARRAY-01']
          and '2026-05-21' in msg[1]['content'] and 'Surveiller la reconstruction' in msg[1]['content']
          and 'DONNÉES DE DÉMONSTRATION' in msg[1]['content'] and '"page"' not in msg[1]['content'])
    s0 = next(s for s in srcs if s.get('record_id') == 'DEMO-EVT-0003')
    check('Références opérationnelles : outil, équipement, enregistrement, heure de récupération, étiquette ; aucune '
          'page ni empreinte de document inventée', s0['source_kind'] == 'maintenance'
          and s0['tool'] == 'get_equipment_history' and s0['equipment_id'] == 'DEMO-EQ-ARRAY-01'
          and s0['record_id'] == 'DEMO-EVT-0003' and s0['retrieved_at'] and s0['data_label'] == 'DEMONSTRATION DATA'
          and s0['demonstration_data'] and s0['page'] is None and s0['document_sha256'] is None)
    check('Budget : liste déterministe = 1 appel fournisseur (planification seule) sur 3 ; analytique = 2 ; appels MCP '
          'comptés à part', prov(res) == ['plan'] and res['call_budget'] == 3 and len(res['mcp_calls']) == 1
          and prov(res_a) == ['plan', 'generate'])

    # 3. Tickets ouverts + 4. les deux outils (doublon retiré)
    counted.clear()
    f = Fake(plan_json(tools=('list_equipment_tickets',)), [cite_all])
    res = run(f, 'Quels sont les tickets ouverts de DEMO-EQ-ARRAY-01 ?', mcp_call=mcp_call)
    check('[RÉEL MCP] Tickets ouverts : list_equipment_tickets(DEMO-EQ-ARRAY-01, status=open) → DEMO-TCK-0001 seul',
          counted == [('list_equipment_tickets', {'equipment_id': 'DEMO-EQ-ARRAY-01', 'status': 'open'})]
          and res['result']['units_sent'] == ['DEMO-TCK-0001', 'list_equipment_tickets:DEMO-EQ-ARRAY-01']
          and 'DEMO-TCK-0001' in ' '.join(c['text'] for c in res['result']['answer']['claims']))
    counted.clear()
    f = Fake(plan_json(tools=('get_equipment_history', 'list_equipment_tickets', 'get_equipment_history')), [cite_all])
    res = run(f, 'Historique et tickets ouverts de DEMO-EQ-ARRAY-01 ?', mcp_call=mcp_call)
    check('Historique + tickets : deux appels distincts (doublon du plan retiré), jamais le même outil deux fois, '
          'plafond 2 appels MCP', [n for n, _ in counted] == ['get_equipment_history', 'list_equipment_tickets']
          and len(res['mcp_calls']) == 2 and res['status'] == 'answered')

    # 5. Identifiant manquant / inventé / issu du manuel
    counted.clear()
    cases = {'absent': (plan_json(eid=''), 'Quels sont les tickets ouverts de la baie ?'),
             'inventé': (plan_json(eid='DEMO-EQ-ARRAY-01'), 'Quel est l’historique de la baie principale ?'),
             'remappé': (plan_json(eid='DEMO-EQ-ARRAY-01'), 'Historique du disque B03 ?'),
             'clarif. planif.': (plan_json(action='ask_clarification', tools=(), eid='',
                                           clar='Quel équipement ?'), 'Quels tickets sont ouverts ?')}
    outs = {k: run(Fake(raw), q, mcp_call=mcp_call) for k, (raw, q) in cases.items()}
    check('Identifiant absent, absent de la question (inventé) ou remappé depuis un identifiant du manuel → '
          'clarification, 0 appel MCP, 1 seul appel fournisseur',
          all(o['status'] == 'needs_clarification' and o['mcp_calls'] == [] and prov(o) == ['plan']
              for o in outs.values()) and not counted
          and outs['inventé']['result']['answer']['clarification_question'] == planner.MISSING_ID_QUESTION,
          str({k: o['status'] for k, o in outs.items()}))
    pend = wf.pending_clarification(outs['absent'])
    followup = wf.followup_question(pend, 'DEMO-EQ-ARRAY-01')
    res = run(Fake(plan_json(tools=('list_equipment_tickets',))), followup, mcp_call=mcp_call, followup=True) \
        if False else None
    f = Fake(plan_json(tools=('list_equipment_tickets',)), [cite_all])
    res = run(f, followup, mcp_call=mcp_call, followup=True)
    check('Réponse de clarification : identifiant pris dans la réponse de l’utilisateur, question d’origine conservée',
          counted == [('list_equipment_tickets', {'equipment_id': 'DEMO-EQ-ARRAY-01', 'status': 'open'})]
          and res['question'].startswith('Quels sont les tickets ouverts de la baie ?') and res['status'] == 'answered')
    counted.clear()
    res = run(Fake(plan_json(eid='B03')), 'Historique du disque B03 ?', mcp_call=mcp_call)
    check('Identifiant du manuel présent dans la question (B03) : interrogé tel quel → équipement inconnu de la base, '
          'jamais remplacé par un DEMO-*', counted == [('get_equipment_history', {'equipment_id': 'B03'})]
          and res['status'] == 'unknown_equipment')

    # 6. Inconnu vs connu sans enregistrement
    res_u = run(Fake(plan_json(eid='DEMO-EQ-NOPE-99')), 'Historique de DEMO-EQ-NOPE-99 ?', mcp_call=mcp_call)
    f = Fake(plan_json(eid='DEMO-EQ-SWITCH-01', tools=('list_equipment_tickets',)),
             [cite('list_equipment_tickets:DEMO-EQ-SWITCH-01')])
    res_e = run(f, 'Tickets ouverts de DEMO-EQ-SWITCH-01 ?', mcp_call=mcp_call)
    check('Équipement inconnu → unknown_equipment, 0 génération, message « inconnu » ; connu sans ticket → génération '
          'avec l’unité de résultat « 0 ticket… équipement connu », citée', res_u['status'] == 'unknown_equipment'
          and prov(res_u) == ['plan'] and 'inconnu' in res_u['result']['answer']['missing_information']
          and res_e['status'] == 'answered' and res_e['mcp_calls'][0]['status'] == 'no_records'
          and 'Équipement connu' in sources(res_e)[0]['text'] and '0 ticket' in sources(res_e)[0]['text'])

    # 7. Résultat tronqué
    f = Fake(plan_json(eid='DEMO-EQ-BULK-01'), [cite('get_equipment_history:DEMO-EQ-BULK-01')])
    res = run(f, 'Historique de DEMO-EQ-BULK-01 ?', mcp_call=mcp_call)
    check('Plafond 50 : appel tronqué signalé (truncated), unité de résultat « TRONQUÉ … INCOMPLÈTE » transmise',
          res['mcp_calls'][0]['truncated'] and res['mcp_calls'][0]['count'] == 50
          and 'INCOMPLÈTE' in sources(res)[0]['text'] and len(res['result']['units_sent']) == 51)

    # 8. Références inventées
    f = Fake(plan_json(), [cite('DEMO-EVT-9999'), cite('DEMO-TCK-0001')])
    res = run(f, 'Pourquoi DEMO-EQ-ARRAY-01 a-t-il eu ces incidents ? Analyse l’historique.', mcp_call=mcp_call)
    check('Références inventées (ID inexistant, puis ticket réel NON transmis) rejetées : validation_failed après '
          'réparation, aucune réponse ; 3 appels fournisseur au total (plafond)', res['status'] == 'validation_failed'
          and res['result']['answer'] is None and prov(res) == ['plan', 'generate', 'generate']
          and any('ID inconnu' in e for e in res['errors']))
    bad_unit = {**sources(run(Fake(plan_json(), [cite_all]), 'Historique de DEMO-EQ-ARRAY-01 ?',
                              mcp_call=mcp_call))[0]}
    _, errs = g.validate(cite(bad_unit['unit_id'])(None, None), [{**bad_unit, 'equipment_id': 'AUTRE'}], None, None,
                         'DEMO-EQ-ARRAY-01')
    check('Provenance : unité opérationnelle d’un autre équipement refusée par la validation', any('provenance' in e
                                                                                                   for e in errs))

    # 9. Demande mixte
    f = Fake(plan_json(manual=True), [cite_all])
    res = run(f, 'Historique de DEMO-EQ-ARRAY-01 et procédure du manuel pour un disque ?', mcp_call=mcp_call)
    check('Demande mixte (manuel + base) : partie documentaire signalée NON traitée (limitation explicite)',
          res['limitations'] and 'NON traitée' in res['limitations'][0] and res['route'] == 'maintenance')

    # 10. Isolation et sérialisation
    a = run(Fake(plan_json(), [cite_all]), 'Historique de DEMO-EQ-ARRAY-01 ?', mcp_call=mcp_call)
    b = run(Fake(plan_json(eid='DEMO-EQ-SWITCH-01'), [cite_all]), 'Historique de DEMO-EQ-SWITCH-01 ?', mcp_call=mcp_call)
    dump = json.dumps(b, ensure_ascii=False)
    check('Isolation : la 2e exécution ne contient aucun enregistrement de la 1re ; état sérialisable sans clé ni '
          'connexion', 'DEMO-EVT-0003' not in dump and 'DEMO-EVT-0004' in dump and KEY not in dump
          and 'Connection' not in dump and a['mcp_calls'][0]['arguments']['equipment_id'] == 'DEMO-EQ-ARRAY-01')


def part_failures() -> None:
    # MCP indisponible : question documentaire intacte, question opérationnelle en échec explicite
    RETR['calls'] = 0
    res_d = run(Fake(plan_json(action='search', tools=(), eid='', q='module X'), [cite_all]),
                'Le module X est-il redondant ?', mcp_call=None, document=True)
    res_o = run(Fake(plan_json(tools=('list_equipment_tickets',))), 'Tickets ouverts de DEMO-EQ-ARRAY-01 ?',
                mcp_call=None)
    check('MCP indisponible : question documentaire répondue normalement ; question opérationnelle → tool_error, '
          'aucune génération, jamais « aucun ticket »', res_d['status'] == 'answered' and RETR['calls'] == 1
          and res_o['status'] == 'tool_error' and res_o['result'] is None and prov(res_o) == ['plan']
          and res_o['mcp_calls'][0]['status'] == 'tool_unavailable' and '0 ticket' not in json.dumps(res_o))
    missing = MaintenanceMCPConnection(MCPServerConfig(db_path=TMP / 'absente.db'), errlog=LOG)
    missing.open()
    try:
        res = run(Fake(plan_json()), 'Historique de DEMO-EQ-ARRAY-01 ?', mcp_call=missing.call)
    finally:
        missing.close()
    check('[RÉEL MCP] Base indisponible → tool_error (database_unavailable), échec explicite, 0 génération',
          res['status'] == 'tool_error' and res['mcp_calls'][0]['error_kind'] == 'database_unavailable'
          and prov(res) == ['plan'])
    broken = MaintenanceMCPConnection(MCPServerConfig(db_path=BROKEN), errlog=LOG)
    broken.open()
    try:
        f = Fake(plan_json(eid='DEMO-EQ-X-01', tools=('get_equipment_history', 'list_equipment_tickets')),
                 [cite_all])
        res = run(f, 'Historique et tickets de DEMO-EQ-X-01 ?', mcp_call=broken.call)
    finally:
        broken.close()
    # Tâche 6.4 : liste simple rendue sans génération → le texte vérifié est celui de la réponse déterministe
    msg = json.dumps(res['result']['answer'], ensure_ascii=False)
    check('[RÉEL MCP] Échec partiel (tickets en échec, historique lu) : réponse sur l’historique, échec des tickets '
          'transmis comme « ÉCHEC … ce n’est PAS une absence d’enregistrement » et listé dans les erreurs',
          [c['status'] for c in res['mcp_calls']] == ['ok', 'tool_error'] and res['status'] == 'answered'
          and 'ÉCHEC de l’outil list_equipment_tickets' in msg and 'PAS une absence' in msg and res['errors'])


def part_api() -> None:
    from fastapi.testclient import TestClient
    real_run = wf.run_workflow
    noop = lambda *a, **k: None   # noqa: E731
    fakes = []

    def patched(question, visual_query='', **kw):
        f = fakes.pop(0)
        return real_run(question, visual_query, **kw,
                        plan_fn=functools.partial(planner.make_plan, call_groq=f.groq, check_groq_model=noop),
                        answer_fn=functools.partial(g.answer, call_groq=f.groq, check_groq_model=noop))
    api.workflow.run_workflow = patched
    g.load_settings = lambda env_file=None: dict(SETTINGS)
    body = {'question': 'Quel est l’historique de DEMO-EQ-ARRAY-01 ?'}
    before = mcp_servers()
    with TestClient(api.app, headers=fx.bearer(fx.make_user('reader'))) as client:
        h = client.get('/status').json()   # tâche 5.1 : détails réservés aux utilisateurs connectés
        pids = mcp_servers()
        fakes[:] = [Fake(plan_json(), [cite_all]), Fake(plan_json(tools=('list_equipment_tickets',)), [cite_all])]
        r1 = client.post('/query', json=body)
        r2 = client.post('/query', json={'question': 'Tickets ouverts de DEMO-EQ-ARRAY-01 ?'})
        pids_after = mcp_servers()
        j1 = r1.json()
        # Tâche 6.4 : la liste déterministe commence par l'unité de résultat de l'outil ; on vérifie l'enregistrement
        src = next(s for c in j1['result']['answer']['claims'] for s in c['sources'] if s.get('record_id'))
        check('[API RÉELLE + MCP RÉEL] Démarrage : une connexion MCP ouverte (1 serveur), /health la signale sans '
              'appel d’outil', h['mcp']['connected'] and h['mcp']['server_starts'] == 1 and len(pids) == 1
              and not before and sorted(h['mcp']['tools']) == ['create_ticket', 'get_equipment_history',   # 4.3
                                                               'list_equipment_tickets'])
        check('Réutilisation : 2 requêtes opérationnelles sans document → même serveur (même PID), aucun nouveau '
              'démarrage', r1.status_code == r2.status_code == 200 and pids_after == pids
              and client.get('/status').json()['mcp']['server_starts'] == 1)
        check('Réponse API : route maintenance, appels MCP, référence opérationnelle (page nulle, enregistrement, '
              'étiquette), aucune clé', j1['route'] == 'maintenance' and j1['mcp_calls'][0]['status'] == 'ok'
              and src['source_kind'] == 'maintenance' and src['page'] is None and src['record_id'] == 'DEMO-EVT-0003'
              and src['data_label'] == 'DEMONSTRATION DATA' and KEY not in r1.text and not j1['failed'])
        bad = client.post('/query', json={**body, 'document_id': 'SAN-MAN-001'})
        check('Requête invalide : document sans empreinte → 422, aucune exécution', bad.status_code == 422)
        kill_tree(pids[0])   # perte du serveur MCP en cours de service
        fakes[:] = [Fake(plan_json(tools=('list_equipment_tickets',))), Fake(plan_json(), [cite_all])]
        lost = client.post('/query', json={'question': 'Tickets ouverts de DEMO-EQ-ARRAY-01 ?'}).json()
        again = client.post('/query', json=body).json()
        h2 = client.get('/status').json()
        check('Serveur MCP perdu → requête en échec explicite (tool_error, failed) ; requête suivante : UNE '
              'reconnexion, réponse normale', lost['status'] == 'tool_error' and lost['failed']
              and lost['result'] is None and again['status'] == 'answered' and h2['mcp']['server_starts'] == 2
              and len(mcp_servers()) == 1, f"{lost['status']}, {again['status']}, {h2['mcp']}")
        check('Garde unique conservée : exécution en cours → 503 busy', _busy(client))
    check('Arrêt du backend (lifespan) : session et sous-processus MCP fermés, aucun serveur restant',
          not mcp_servers() and not api.RES.mcp.connected)
    api.workflow.run_workflow = real_run


def _busy(client):
    api.RES.workflow_lock.acquire()
    try:
        return client.post('/query', json={'question': 'Historique de DEMO-EQ-ARRAY-01 ?'}).status_code == 503
    finally:
        api.RES.workflow_lock.release()


LOG = open(TMP / 'server_stderr.log', 'w+', encoding='utf-8')


def main() -> int:
    print('[MOCK] transports Groq (planification, génération) et recherche documentaire ; [RÉEL] serveur/client MCP '
          f'stdio, API FastAPI + lifespan, base jetable {DB}')
    project_db = maintenance_db.DEFAULT_DB
    project_state = project_db.exists() and digest(project_db)
    before = digest(DB)
    conn = MaintenanceMCPConnection(MCPServerConfig(db_path=DB), errlog=LOG)
    check('[RÉEL MCP] Connexion persistante ouverte', conn.open(), conn.error or '')
    try:
        part_workflow(conn)
        check('Une seule connexion pour toute la série (aucun serveur par appel d’outil)', conn.connects == 1
              and len(mcp_servers()) == 1)
    finally:
        conn.close()
    check('Connexion fermée proprement : aucun serveur restant', not mcp_servers() and not conn.connected)
    part_failures()
    part_api()
    check('Base jetable inchangée après toutes les lectures ; base par défaut du projet non touchée',
          digest(DB) == before and (project_db.exists() and digest(project_db)) == project_state)
    LOG.flush()
    text = (TMP / 'server_stderr.log').read_text(encoding='utf-8')
    check('Journaux serveurs : chaque démarrage suivi d’un arrêt propre (sauf le serveur tué volontairement)',
          text.count('démarrage pid=') - 1 == text.count('arrêt propre pid=') or
          text.count('démarrage pid=') == text.count('arrêt propre pid='),
          f"{text.count('démarrage pid=')} démarrages / {text.count('arrêt propre pid=')} arrêts propres")
    print(f'\n{sum(results)} réussis, {len(results) - sum(results)} échoués')
    return 0 if all(results) else 1


if __name__ == '__main__':
    sys.exit(main())
