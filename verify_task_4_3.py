"""MaintiDoc — tâche 4.3 : création de ticket par MCP après approbation humaine explicite, sans doublon.

[MOCK] transport Groq de PLANIFICATION seulement (plan scripté) ; planner.make_plan, la validation du plan,
l'ancrage de l'identifiant et du contenu du ticket sont les VRAIS. Aucune génération n'est attendue (un appel de
génération ferait échouer le test).
[RÉEL] base SQLite JETABLE (schéma v2, migration réelle), serveurs MCP stdio (mcp_server.py, outil create_ticket)
et clients persistants (MaintenanceMCPConnection), API FastAPI (TestClient) avec son lifespan réel.
Aucun appel réseau, aucun modèle ; ni SAN-MAN-001 ni la base de maintenance par défaut ne sont touchés.
Tâche 5.1 : brouillons liés à des comptes technicien JETABLES (base des comptes temporaire, vrai auth.login) ;
l'API est appelée avec des jetons porteurs réels — l'authentification n'est pas désactivée.

Usage : .venv\\Scripts\\python verify_task_4_3.py
"""
from __future__ import annotations

import functools
import hashlib
import importlib.util
import json
import logging
import os
import sqlite3
import sys
import tempfile
import threading
from contextlib import closing
from pathlib import Path

import psutil

import maintenance_db as m

TMP = Path(tempfile.mkdtemp(prefix='maintidoc_43_'))
DB = TMP / 'maintenance_test.db'
os.environ['MAINTIDOC_MAINTENANCE_DB'] = str(DB)   # configuration de confiance de CE processus de test
import test_auth_fixtures as fx  # noqa: E402
fx.use_disposable_auth_db()

import api  # noqa: E402
import generation as g  # noqa: E402
import planner  # noqa: E402
import workflow as wf  # noqa: E402
from mcp_client import MaintenanceMCPConnection, MaintenanceMCPError, MCPServerConfig  # noqa: E402

KEY = 'gsk_FAKE_TEST_KEY_never_real_0123456789'
SETTINGS = {'groq_key': KEY, 'groq_model': 'openai/gpt-oss-20b', 'groq_configured': True}
META = {'seconds': 0.0, 'prompt_tokens': None, 'completion_tokens': 1, 'finish': 'stop'}
T1, T2 = fx.make_user('technician'), fx.make_user('technician')   # comptes jetables (tâche 5.1)
H1, H2 = T1['user']['user_id'], T2['user']['user_id']              # propriétaires de confiance
S1 = fx.bearer(T1)['Authorization'][7:]                             # un vrai jeton de T1 : jamais dans l'état
EQ = 'DEMO-EQ-SWITCH-01'
Q = f'Crée un ticket pour {EQ} : le port 4 affiche des erreurs CRC depuis ce matin.'
TITLE, DESCR = 'Erreurs CRC sur le port 4', 'Le port 4 affiche des erreurs CRC depuis ce matin.'
results = []
LOG = open(TMP / 'server_stderr.log', 'w+', encoding='utf-8')


def check(name, ok, detail=''):
    results.append(bool(ok))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f' — {detail}' if detail else ''))


def digest(p):
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def original_rows():
    """Empreinte des données préexistantes (équipements, historique, tickets DEMO-TCK-0001..0004)."""
    h = hashlib.sha256()
    with closing(sqlite3.connect(DB)) as con:
        for sql in ('SELECT * FROM equipment ORDER BY 1', 'SELECT * FROM maintenance_events ORDER BY 1',
                    "SELECT ticket_id, equipment_id, status, title, description, data_label, proposal_id FROM tickets "
                    "WHERE ticket_id IN ('DEMO-TCK-0001','DEMO-TCK-0002','DEMO-TCK-0003','DEMO-TCK-0004') ORDER BY 1"):
            for row in con.execute(sql):
                h.update(repr(row).encode())
    return h.hexdigest()


def tickets(proposal_id=None):
    with closing(sqlite3.connect(DB)) as con:
        if proposal_id:
            return con.execute('SELECT ticket_id FROM tickets WHERE proposal_id = ?', (proposal_id,)).fetchall()
        return con.execute('SELECT COUNT(*) FROM tickets').fetchone()[0]


def _is_server(proc):
    try:
        return any('mcp_server.py' in part for part in proc.cmdline())
    except psutil.Error:
        return False


def mcp_servers():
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


def plan_json(action='ticket_draft', eid=EQ, title=TITLE, descr=DESCR, clar=''):
    return json.dumps({'action': action, 'tool': 'text', 'search_query': '', 'visual_query': '',
                       'alternative_query': '', 'clarification_question': clar, 'maintenance_tools': [],
                       'equipment_id': eid, 'ticket_status': 'open', 'also_needs_manual': False,
                       'ticket_title': title, 'ticket_description': descr,
                       'operational_request': '', 'clarification_reason': 'none', 'unresolved_reference': ''})   # tâche 6.2


class Fake:
    """[MOCK] transport Groq : plan scripté ; toute génération est une erreur du test."""

    def __init__(self, plan_raw, generation=False):
        self.plan_raw, self.sent, self.generation = plan_raw, [], generation

    def groq(self, messages, model, schema, *, key, transport=None, max_completion=None, schema_name=None):
        self.sent.append('plan' if 'action' in schema['properties'] else 'gen')
        if 'action' in schema['properties']:
            return self.plan_raw, dict(META)
        if not self.generation:
            raise AssertionError('appel de génération inattendu')
        enum = schema['properties']['claims']['items']['properties']['sources']['items']['enum']
        return json.dumps({'status': 'answered', 'claims': [{'text': f'Enregistrement {u}.', 'sources': [u]}
                                                            for u in enum],
                           'clarification_question': '', 'missing_information': ''}), dict(META)


class FakeTok:
    def apply_chat_template(self, messages, tokenize=False, add_generation_prompt=True, **kw):
        return ' '.join(x['content'] for x in messages)

    def __call__(self, text, **kw):
        return {'input_ids': text.split()}


def run(fake, question, *, session_hash=H1, mcp_call=None):
    noop = lambda *a, **k: None   # noqa: E731
    propose = (lambda equipment_id, title, description: m.create_proposal(session_hash, equipment_id, title,
                                                                          description)) if session_hash else None
    return wf.run_workflow(question, '', document_id=None, document_sha256=None, provider='groq', settings=SETTINGS,
                           mcp_call=mcp_call, propose_ticket=propose,
                           plan_fn=functools.partial(planner.make_plan, call_groq=fake.groq, check_groq_model=noop),
                           answer_fn=lambda *a, **k: (_ for _ in ()).throw(AssertionError('génération')))


def mcp_error(fn):
    try:
        fn()
    except MaintenanceMCPError as exc:
        return exc
    return None


def prop_error(fn):
    try:
        fn()
    except m.ProposalError as exc:
        return exc.code
    return None


# --- Migration réelle v1 → v2 sur une copie de la base de démonstration (module d'avant la tâche) ---

def part_migration():
    spec = importlib.util.spec_from_file_location('db_v1', Path(__file__).parent / 'backup' /
                                                  'maintenance_db_before_task_4_3.py')
    v1 = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(v1)
    v1.seed_demo(DB)
    with closing(sqlite3.connect(DB)) as con:
        before = [r for t in ('equipment', 'maintenance_events', 'tickets') for r in con.execute(f'SELECT * FROM {t}')]
        v_before = con.execute('PRAGMA user_version').fetchone()[0]
    m.init_db(DB)
    m.init_db(DB)   # répétable
    with closing(sqlite3.connect(DB)) as con:
        after = [r for t in ('equipment', 'maintenance_events') for r in con.execute(f'SELECT * FROM {t}')] + \
                [r for r in con.execute('SELECT ticket_id, equipment_id, status, title, description, data_label '
                                        'FROM tickets')]
        nulls = con.execute('SELECT COUNT(*) FROM tickets WHERE proposal_id IS NOT NULL').fetchone()[0]
        v_after = con.execute('PRAGMA user_version').fetchone()[0]
    check('[RÉEL] Migration additive v1 → v3 (init explicite, répétable ; v3 : tâche 5.1) : lignes existantes identiques, aucune '
          'liaison ajoutée', v_before == 1 and v_after == m.SCHEMA_VERSION == 3 and before == after and nulls == 0
          and m.seed_demo(DB)['tickets']['inserted'] == 0)


# --- Graphe + base + MCP réels (planification simulée) ---

def part_workflow(conn):
    n0 = tickets()
    fake = Fake(plan_json())
    res = run(fake, Q)
    p = res.get('proposal') or {}
    dump = json.dumps(res, ensure_ascii=False, default=str)
    check('Brouillon préparé : statut draft_ready, brouillon pending (équipement, titre, description, étiquette '
          'DEMO) ; 0 ticket créé, 1 appel fournisseur (planification), 0 appel MCP',
          res['status'] == 'draft_ready' and p.get('status') == 'pending' and p['equipment_id'] == EQ
          and p['title'] == TITLE and p['description'] == DESCR and p['demonstration_data']
          and tickets() == n0 and fake.sent == ['plan'] and res['mcp_calls'] == []
          and any(t['node'] == 'draft' and t['ticket_created'] is False for t in res['trace']))
    check('Jeton porteur absent de l’état du graphe, de la trace et du brouillon renvoyé ; brouillon lié à '
          'l’identifiant de confiance', S1 not in dump and 'session' not in json.dumps(p)
          and p['owner_user_id'] == H1)

    cases = {
        'ID absent': ('Crée un ticket : le port 4 affiche des erreurs CRC.', plan_json(eid='')),
        'ID inventé': ('Crée un ticket pour le switch : erreurs CRC sur le port 4.', plan_json()),
        'description absente': (f'Ouvre un ticket pour {EQ}.', plan_json(title='', descr='')),
        'contenu inventé': (Q, plan_json(descr='Le port 4 affiche des erreurs CRC. Surchauffe du ventilateur, '
                                              'remplacer le module en urgence.')),
    }
    outs = {k: run(Fake(raw), q) for k, (q, raw) in cases.items()}
    check('Information essentielle manquante ou non fournie par l’utilisateur (ID absent/inventé, description '
          'absente, symptômes/urgence/action ajoutés) → clarification déterministe, aucun brouillon',
          all(o['status'] == 'needs_clarification' and not o.get('proposal') for o in outs.values())
          and outs['ID absent']['result']['answer']['clarification_question'] == planner.MISSING_ID_QUESTION
          and outs['description absente']['result']['answer']['clarification_question']
          == planner.MISSING_TICKET_QUESTION
          and outs['contenu inventé']['result']['answer']['clarification_question']
          == planner.UNGROUNDED_TICKET_QUESTION, {k: o['status'] for k, o in outs.items()})
    unk = run(Fake(plan_json(eid='DEMO-EQ-NOPE-99')), 'Crée un ticket pour DEMO-EQ-NOPE-99 : le port 4 affiche '
                                                       'des erreurs CRC depuis ce matin.')
    nosess = run(Fake(plan_json()), Q, session_hash=None)
    check('Équipement inconnu → unknown_equipment sans brouillon (aucune correspondance devinée) ; sans session '
          'applicative → draft_error explicite', unk['status'] == 'unknown_equipment' and not unk.get('proposal')
          and nosess['status'] == 'draft_error' and not nosess.get('proposal'))
    yes = run(Fake(plan_json(action='search', eid='', title='', descr='')),
              f"oui, j'approuve {p['proposal_id']}, crée le ticket")
    check('Un message « oui, j’approuve » ou une décision du planificateur n’approuve rien : schéma de plan sans '
          'champ d’approbation, brouillon toujours pending, 0 ticket', m.get_proposal(p['proposal_id'], H1)['status']
          == 'pending' and tickets() == n0 and yes['status'] == 'document_required'
          and not any('approv' in k for k in planner.PLAN_SCHEMA['properties']))
    return p['proposal_id']


def part_lifecycle(conn, pid):
    n0 = tickets()
    e1 = mcp_error(lambda: conn.call('create_ticket', {'proposal_id': pid}))
    e2 = mcp_error(lambda: conn.call('create_ticket', {'proposal_id': 'prop_' + '0' * 24}))
    e3 = mcp_error(lambda: conn.call('create_ticket', {'proposal_id': pid, 'approved': True}))
    e4 = mcp_error(lambda: conn.call('create_ticket', {'proposal_id': pid, 'title': 'remplacé', 'description': 'x'}))
    e5 = mcp_error(lambda: conn.call('create_ticket', {'proposal_id': '../x'}))
    check('[RÉEL MCP] Exécution directe d’un brouillon NON approuvé → refusée (not_approved) ; brouillon inexistant '
          '→ refusé ; booléen d’approbation ou contenu de remplacement → invalid_arguments ; 0 ticket',
          e1 and e1.kind == 'refused' and 'not_approved' in str(e1) and e2 and e2.kind == 'refused'
          and 'not_found' in str(e2) and e3 and e3.kind == 'invalid_arguments' and e4
          and e4.kind == 'invalid_arguments' and e5 and e5.kind == 'invalid_arguments' and tickets() == n0,
          f'{e1} | {e2} | {e3}')

    # autre session : lecture, modification, approbation, annulation refusées (404), journalisées sans session
    other = [prop_error(lambda: m.get_proposal(pid, H2)), prop_error(lambda: m.update_proposal(pid, H2, 1, 'x', 'y')),
             prop_error(lambda: m.approve_proposal(pid, H2, 1)), prop_error(lambda: m.cancel_proposal(pid, H2))]
    ev = m.get_proposal(pid, H1)['events']
    check('Autre session : lire, modifier, approuver, annuler → not_found (rien n’est révélé) ; brouillon inchangé ; '
          'refus journalisés avec l’identifiant du demandeur, sans jeton', other == ['not_found'] * 4
          and m.get_proposal(pid, H1)['status'] == 'pending' and m.get_proposal(pid, H1)['revision'] == 1
          and sum(e['event'] == 'access_refused' and H2 in (e['detail'] or '') for e in ev) == 4
          and S1 not in json.dumps(ev))

    # approbation de la révision 1, puis modification → approbation révoquée
    m.approve_proposal(pid, H1, 1)
    edited = m.update_proposal(pid, H1, 1, 'Erreurs CRC port 4 (relu)', 'Le port 4 affiche des erreurs CRC depuis ce '
                                                                         'matin ; vu sur l’écran de supervision.')
    e_after_edit = mcp_error(lambda: conn.call('create_ticket', {'proposal_id': pid}))
    stale = prop_error(lambda: m.approve_proposal(pid, H1, 1))
    check('Modification après approbation → révision 2, statut pending, approbation de la révision 1 révoquée : '
          'exécution refusée, ré-approbation de la révision 1 refusée (stale_revision), 0 ticket',
          edited['revision'] == 2 and edited['status'] == 'pending' and edited['approved_revision'] is None
          and e_after_edit and 'not_approved' in str(e_after_edit) and stale == 'stale_revision' and tickets() == n0)

    # contournement simulé : statut « approved » mais contenu changé hors API → refus (empreinte de la révision)
    m.approve_proposal(pid, H1, 2)
    with closing(sqlite3.connect(DB)) as con, con:
        con.execute("UPDATE ticket_proposals SET description = 'contenu modifié hors application' "
                    "WHERE proposal_id = ?", (pid,))
    e_tamper = mcp_error(lambda: conn.call('create_ticket', {'proposal_id': pid}))
    with closing(sqlite3.connect(DB)) as con, con:
        con.execute('UPDATE ticket_proposals SET description = ? WHERE proposal_id = ?',
                    ('Le port 4 affiche des erreurs CRC depuis ce matin ; vu sur l’écran de supervision.', pid))
    check('Contenu changé après approbation sans passer par l’application → approval_mismatch, 0 ticket',
          e_tamper and 'approval_mismatch' in str(e_tamper) and tickets() == n0)

    out = conn.call('create_ticket', {'proposal_id': pid})
    t = out['ticket']
    again = conn.call('create_ticket', {'proposal_id': pid})
    approve_again = m.approve_proposal(pid, H1, 2)
    third = conn.call('create_ticket', {'proposal_id': pid})
    check('[RÉEL MCP] Approbation → exactement UN ticket avec le contenu RELU (révision 2), statut open, DEMO-TCK-*, '
          'DEMONSTRATION DATA, lié au brouillon ; brouillon executed',
          out['outcome'] == 'created' and t['ticket_id'].startswith('DEMO-TCK-') and t['title'] == 'Erreurs CRC port 4 (relu)'
          and 'supervision' in t['description'] and t['status'] == 'open' and t['data_label'] == 'DEMONSTRATION DATA'
          and out['demonstration_data'] and tickets() == n0 + 1 and tickets(pid) == [(t['ticket_id'],)]
          and m.get_proposal(pid, H1)['status'] == 'executed', t['ticket_id'])
    check('Exécution répétée et approbation répétée → même ticket (already_executed), aucun doublon',
          again['outcome'] == third['outcome'] == 'already_executed' and again['ticket']['ticket_id']
          == third['ticket']['ticket_id'] == t['ticket_id'] and approve_again['status'] == 'executed'
          and tickets() == n0 + 1)
    check('Annulation d’un brouillon exécuté refusée (already_executed) ; modification refusée',
          prop_error(lambda: m.cancel_proposal(pid, H1)) == 'already_executed'
          and prop_error(lambda: m.update_proposal(pid, H1, 2, 'a', 'b')) == 'already_executed')
    with closing(sqlite3.connect(DB)) as con:
        dup = None
        try:
            with con:
                con.execute("INSERT INTO tickets (ticket_id, equipment_id, status, title, description, data_label, "
                            "proposal_id) VALUES ('DEMO-TCK-9999', ?, 'open', 't', 'd', 'DEMONSTRATION DATA', ?)",
                            (EQ, pid))
        except sqlite3.IntegrityError as exc:
            dup = exc
    check('SQLite impose un ticket par brouillon (index unique tickets.proposal_id), indépendamment de l’interface',
          dup is not None and tickets() == n0 + 1)
    events = [e['event'] for e in m.get_proposal(pid, H1)['events'] if e['event'] != 'access_refused']
    check('Journal d’audit des transitions et de l’exécution', events == [
        'created', 'execution_refused', 'approved', 'edited', 'execution_refused', 'approved', 'execution_refused',
        'executed', 'execution_repeated', 'approve_repeated', 'execution_repeated'], events)
    return t['ticket_id']


def part_concurrency():
    n0 = tickets()
    pid = m.create_proposal(H1, EQ, 'Test de concurrence', 'Brouillon de test de concurrence.')['proposal_id']
    m.approve_proposal(pid, H1, 1)
    conns = [MaintenanceMCPConnection(MCPServerConfig(db_path=DB), errlog=LOG) for _ in range(3)]
    for c in conns:
        c.open()
    servers = len(mcp_servers())
    outs, barrier = [], threading.Barrier(9)

    def via_mcp(c):
        barrier.wait()
        try:
            outs.append(('mcp', c.call('create_ticket', {'proposal_id': pid})))
        except Exception as exc:   # noqa: BLE001
            outs.append(('mcp', exc))

    def direct():
        barrier.wait()
        try:
            outs.append(('db', m.execute_proposal(pid)))
        except Exception as exc:   # noqa: BLE001
            outs.append(('db', exc))
    threads = [threading.Thread(target=via_mcp, args=(c,)) for c in conns for _ in range(2)] + \
              [threading.Thread(target=direct) for _ in range(3)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(60)
    for c in conns:
        c.close()
    ok = [o for _, o in outs if isinstance(o, dict)]
    ids = {o['ticket']['ticket_id'] for o in ok}
    check('[RÉEL MCP] 9 exécutions simultanées (3 serveurs MCP × 2 + 3 directes) → UN seul ticket, une seule '
          'création, les autres renvoient le même ticket', servers >= 3 and len(ok) == 9 and len(ids) == 1
          and sorted(o['outcome'] for o in ok).count('created') == 1 and tickets() == n0 + 1
          and len(tickets(pid)) == 1, f'{len(ok)} succès, {ids}, erreurs {[o for _, o in outs if not isinstance(o, dict)]}')
    return ids.pop() if ids else None


def part_cancel(conn):
    n0 = tickets()
    pid = m.create_proposal(H1, EQ, 'À annuler', 'Brouillon de test annulé.')['proposal_id']
    c = m.cancel_proposal(pid, H1)
    e = mcp_error(lambda: conn.call('create_ticket', {'proposal_id': pid}))
    pid2 = m.create_proposal(H1, EQ, 'Approuvé puis annulé', 'Brouillon approuvé puis annulé.')['proposal_id']
    m.approve_proposal(pid2, H1, 1)
    m.cancel_proposal(pid2, H1)
    e2 = mcp_error(lambda: conn.call('create_ticket', {'proposal_id': pid2}))
    check('Annulation (pending ou approuvé non exécuté) → aucun ticket ; exécution ultérieure refusée (cancelled) ; '
          'ré-approbation et modification refusées', c['status'] == 'cancelled' and e and 'cancelled' in str(e)
          and e2 and 'cancelled' in str(e2) and prop_error(lambda: m.approve_proposal(pid, H1, 1)) == 'cancelled'
          and prop_error(lambda: m.update_proposal(pid, H1, 1, 'a', 'b')) == 'cancelled' and tickets() == n0
          and not tickets(pid) and not tickets(pid2))


def part_reads(conn, created):
    before = digest(DB)
    h = conn.call('get_equipment_history', {'equipment_id': 'DEMO-EQ-ARRAY-01'})
    t = conn.call('list_equipment_tickets', {'equipment_id': EQ, 'status': 'open'})
    o = conn.call('list_equipment_tickets', {'equipment_id': 'DEMO-EQ-ARRAY-01', 'status': 'all'})
    check('[RÉEL MCP] Outils de lecture inchangés et sans écriture : historique (3), tickets créés visibles en '
          'lecture, tickets existants intacts ; base identique octet pour octet après les lectures',
          h['count'] == 3 and created <= {r['ticket_id'] for r in t['records']} and o['count'] == 3
          and digest(DB) == before)


# --- API réelle (lifespan + MCP réel) ---

def part_api():
    from fastapi.testclient import TestClient
    real_run = wf.run_workflow
    noop = lambda *a, **k: None   # noqa: E731
    fakes, audit = [], []

    class Cap(logging.Handler):
        def emit(self, record):
            audit.append(record.getMessage())
    logging.getLogger('maintidoc.api').addHandler(Cap())

    def patched(question, visual_query='', **kw):
        f = fakes.pop(0)
        return real_run(question, visual_query, **kw,
                        plan_fn=functools.partial(planner.make_plan, call_groq=f.groq, check_groq_model=noop),
                        answer_fn=functools.partial(g.answer, call_groq=f.groq, check_groq_model=noop,
                                                    tokenizer=FakeTok()) if f.generation else
                        (lambda *a, **k: (_ for _ in ()).throw(AssertionError('génération'))))
    api.workflow.run_workflow = patched
    g.load_settings = lambda env_file=None: dict(SETTINGS)
    created = set()
    with TestClient(api.app) as client:
        H, O = fx.bearer(T1), fx.bearer(T2)   # deux techniciens jetables (tâche 5.1)
        s1, s2 = H['Authorization'][7:], O['Authorization'][7:]
        n0 = tickets()
        fakes[:] = [Fake(plan_json())]
        r = client.post('/query', json={'question': Q}, headers=H)
        j = r.json()
        pid = j['proposal']['proposal_id']
        check('[API] POST /query (technicien authentifié) → draft_ready, brouillon pending renvoyé, 0 ticket, aucun '
              'jeton dans la réponse', r.status_code == 200 and j['status'] == 'draft_ready' and not j['failed']
              and j['route'] == 'ticket' and j['proposal']['status'] == 'pending' and tickets() == n0
              and s1 not in r.text and s1 != s2)
        with closing(sqlite3.connect(DB)) as con:
            n_props = con.execute('SELECT COUNT(*) FROM ticket_proposals').fetchone()[0]
        r_nos = client.post('/query', json={'question': Q})
        with closing(sqlite3.connect(DB)) as con:
            n_props2 = con.execute('SELECT COUNT(*) FROM ticket_proposals').fetchone()[0]
        check('[API] Sans authentification : 401, graphe non exécuté, aucun brouillon',
              r_nos.status_code == 401 and n_props2 == n_props and fakes == [])
        codes = [client.get(f'/proposals/{pid}', headers=O).status_code,
                 client.put(f'/proposals/{pid}', json={'expected_revision': 1, 'title': 'x', 'description': 'y'},
                            headers=O).status_code,
                 client.post(f'/proposals/{pid}/approve', json={'expected_revision': 1}, headers=O).status_code,
                 client.post(f'/proposals/{pid}/cancel', headers=O).status_code,
                 client.get(f'/proposals/{pid}').status_code,
                 client.get(f'/proposals/{pid}', headers={'Authorization': 'Bearer court'}).status_code]
        check('[API] Autre technicien → 404 (lire/modifier/approuver/annuler) ; sans jeton → 401 ; jeton invalide → '
              '401', codes == [404, 404, 404, 404, 401, 401], codes)
        bad = client.post(f'/proposals/{pid}/approve', json={'expected_revision': 1, 'approved': True,
                                                              'title': 'remplacé'}, headers=H)
        ed = client.put(f'/proposals/{pid}', json={'expected_revision': 1, 'title': 'Erreurs CRC port 4 (API)',
                                                   'description': DESCR + ' Relu par le technicien.'}, headers=H)
        stale = client.post(f'/proposals/{pid}/approve', json={'expected_revision': 1}, headers=H)
        check('[API] Approbation : aucun contenu ni booléen accepté (422) ; modification → révision 2 ; '
              'approbation de la révision 1 périmée → 409 stale_revision, 0 ticket',
              bad.status_code == 422 and ed.status_code == 200 and ed.json()['revision'] == 2
              and stale.status_code == 409 and stale.json()['detail']['code'] == 'stale_revision' and tickets() == n0)
        a1 = client.post(f'/proposals/{pid}/approve', json={'expected_revision': 2}, headers=H)
        a2 = client.post(f'/proposals/{pid}/approve', json={'expected_revision': 2}, headers=H)
        x1, x2 = a1.json()['execution'], a2.json()['execution']
        created.add(x1['ticket']['ticket_id'])
        check('[API + MCP RÉEL] Approbation explicite de la révision relue → ticket créé (contenu révisé, confirmé, '
              'aucun appel fournisseur) ; double approbation → même ticket',
              a1.status_code == a2.status_code == 200 and x1['outcome'] == 'created' and x1['confirmed']
              and x1['ticket']['title'] == 'Erreurs CRC port 4 (API)' and x2['outcome'] == 'already_executed'
              and x2['ticket']['ticket_id'] == x1['ticket']['ticket_id'] and tickets() == n0 + 1 and not fakes
              and a1.json()['proposal']['status'] == 'executed', x1['ticket']['ticket_id'])

        # serveur MCP perdu avant l'exécution : issue incertaine, brouillon approuvé, puis reprise du MÊME brouillon
        fakes[:] = [Fake(plan_json(title='Port 4 en erreur', descr='Le port 4 affiche des erreurs CRC.'))]
        pid2 = client.post('/query', json={'question': Q}, headers=H).json()['proposal']['proposal_id']
        kill_tree(mcp_servers()[0])
        u = client.post(f'/proposals/{pid2}/approve', json={'expected_revision': 1}, headers=H).json()
        st_mid = client.get(f'/proposals/{pid2}', headers=H).json()['status']
        n_mid = tickets()
        rr = client.post(f'/proposals/{pid2}/approve', json={'expected_revision': 1}, headers=H).json()
        created.add(rr['execution']['ticket']['ticket_id'])
        check('[API + MCP RÉEL] Serveur perdu → issue « uncertain » non confirmée (jamais « créé »), brouillon '
              'approuvé non exécuté ; nouvelle approbation du MÊME brouillon → reconnexion, un ticket',
              u['execution']['outcome'] == 'uncertain' and not u['execution']['confirmed']
              and u['execution']['ticket'] is None and st_mid == 'approved' and n_mid == n0 + 1
              and rr['execution']['outcome'] == 'created' and tickets() == n0 + 2 and len(tickets(pid2)) == 1,
              f"{u['execution']['outcome']} / {u['execution'].get('error_kind')} → {rr['execution']['outcome']}")

        # réponse perdue APRÈS validation de la transaction : la base confirme, la reprise renvoie le même ticket
        fakes[:] = [Fake(plan_json(title='Erreurs CRC', descr='Le port 4 affiche des erreurs CRC depuis ce matin.'))]
        pid3 = client.post('/query', json={'question': Q}, headers=H).json()['proposal']['proposal_id']
        real_call = api.RES.mcp_call

        def lose_response(name, args):
            real_call(name, args)
            raise MaintenanceMCPError('timeout', f'{name} : pas de réponse (simulée)')
        api.RES.mcp_call = lose_response
        lost = client.post(f'/proposals/{pid3}/approve', json={'expected_revision': 1}, headers=H).json()
        api.RES.mcp_call = real_call
        retry = client.post(f'/proposals/{pid3}/approve', json={'expected_revision': 1}, headers=H).json()
        created.add(retry['execution']['ticket']['ticket_id'])
        check('[API + MCP RÉEL] Réponse de l’outil perdue après création → confirmée par la base (created, '
              'confirmed) ; reprise → already_executed, même ticket, aucun doublon',
              lost['execution']['outcome'] == 'created' and lost['execution']['confirmed']
              and lost['execution']['error_kind'] == 'timeout' and retry['execution']['outcome'] == 'already_executed'
              and retry['execution']['ticket']['ticket_id'] == lost['execution']['ticket']['ticket_id']
              and len(tickets(pid3)) == 1 and tickets() == n0 + 3)

        fakes[:] = [Fake(plan_json(title='Erreurs CRC port 4 ce matin', descr='Le port 4 affiche des erreurs CRC.'))]
        pid4 = client.post('/query', json={'question': Q}, headers=H).json()['proposal']['proposal_id']
        cc = client.post(f'/proposals/{pid4}/cancel', headers=H)
        ca = client.post(f'/proposals/{pid4}/approve', json={'expected_revision': 1}, headers=H)
        check('[API] Annulation → cancelled, aucun ticket ; approbation ultérieure → 409 cancelled',
              cc.status_code == 200 and cc.json()['status'] == 'cancelled' and ca.status_code == 409
              and ca.json()['detail']['code'] == 'cancelled' and not tickets(pid4) and tickets() == n0 + 3)
        e_graph = mcp_error(lambda: api.RES.mcp_read_call('create_ticket', {'proposal_id': pid4}))
        check('[API] L’appel MCP remis au graphe refuse create_ticket (lecture seule) : seule la route d’approbation '
              'écrit', e_graph and e_graph.kind == 'not_allowed')
        # brouillons laissés en attente / approuvés avant un redémarrage
        fakes[:] = [Fake(plan_json(title='Port 4 : erreurs', descr='Le port 4 affiche des erreurs CRC.')),
                    Fake(plan_json(title='CRC sur le port 4', descr='Le port 4 affiche des erreurs CRC.'))]
        p_pend = client.post('/query', json={'question': Q}, headers=H).json()['proposal']['proposal_id']
        p_appr = client.post('/query', json={'question': Q}, headers=H).json()['proposal']['proposal_id']
        m.approve_proposal(p_appr, H1, 1)   # approuvé, exécution jamais lancée
        n_before_restart = tickets()
    with TestClient(api.app) as client:   # redémarrage du backend (nouveau lifespan, nouvelle connexion MCP)
        st_p = client.get(f'/proposals/{p_pend}', headers=H).json()['status']
        st_a = client.get(f'/proposals/{p_appr}', headers=H).json()['status']
        n_after_restart = tickets()
        lost_session = client.post(f'/proposals/{p_appr}/approve', json={'expected_revision': 1},
                                   headers=fx.bearer(T2))
        resumed = client.post(f'/proposals/{p_appr}/approve', json={'expected_revision': 1}, headers=H).json()
        created.add(resumed['execution']['ticket']['ticket_id'])
        check('[API] Redémarrage : aucun brouillon exécuté automatiquement (pending et approved conservés, 0 ticket) ; '
              'autre compte → 404 (propriété jamais devinée) ; reprise explicite par le propriétaire → un ticket',
              st_p == 'pending' and st_a == 'approved' and n_after_restart == n_before_restart
              and lost_session.status_code == 404 and resumed['execution']['outcome'] == 'created'
              and len(tickets(p_appr)) == 1 and not tickets(p_pend))
        fakes[:] = [Fake(json.dumps({**json.loads(plan_json(action='maintenance_lookup', title='', descr='')),
                                     'maintenance_tools': ['list_equipment_tickets'], 'equipment_id': EQ}),
                    generation=True)]
        rq = client.post('/query', json={'question': f'Tickets ouverts de {EQ} ?'}, headers=H).json()
        check('[API] Question opérationnelle en lecture toujours servie (route maintenance, MCP lecture, réponse '
              'citant un ticket créé par approbation)',
              rq['route'] == 'maintenance' and rq['mcp_calls'][0]['status'] == 'ok' and rq['proposal'] is None
              and rq['status'] == 'answered' and any(src['record_id'] in created for c in rq['result']['answer']['claims']
                                                     for src in c['sources']), rq['status'])
    text = '\n'.join(audit)
    check('[API] Journal d’audit : brouillon créé, modifié, approuvé, exécution (created / uncertain / '
          'already_executed), annulation ; aucun jeton porteur',
          all(w in text for w in ('créé (pending', 'modifié → révision 2', 'approuvé (révision', '→ created',
                                  '→ uncertain', '→ already_executed', 'annulé'))
          and s1 not in text and s2 not in text)
    api.workflow.run_workflow = real_run
    check('[API] Arrêt : aucun serveur MCP restant', not mcp_servers())
    return created


def main() -> int:
    print('[MOCK] transport Groq de planification ; [RÉEL] base SQLite jetable, serveurs/clients MCP stdio, '
          f'API FastAPI + lifespan — {DB}')
    project_db = m.DEFAULT_DB
    project_state = project_db.exists() and digest(project_db)
    part_migration()
    original = original_rows()
    conn = MaintenanceMCPConnection(MCPServerConfig(db_path=DB), errlog=LOG)
    check('[RÉEL MCP] Connexion ouverte ; create_ticket publié', conn.open() and 'create_ticket' in conn.tool_names,
          conn.error or '')
    try:
        pid = part_workflow(conn)
        t1 = part_lifecycle(conn, pid)
        t2 = part_concurrency()
        part_cancel(conn)
        part_reads(conn, {t1, t2})
    finally:
        conn.close()
    api_created = part_api()
    created = sorted({t1, t2} | api_created)
    check('Données préexistantes inchangées (équipements, historique, DEMO-TCK-0001..0004) ; base par défaut du '
          'projet non touchée', original_rows() == original
          and (project_db.exists() and digest(project_db)) == project_state)
    print(f'Tickets créés dans la base JETABLE (conservée pour inspection) : {", ".join(created)} — {DB}')
    print(f'\n{sum(results)} réussis, {len(results) - sum(results)} échoués')
    return 0 if all(results) else 1


if __name__ == '__main__':
    sys.exit(main())
