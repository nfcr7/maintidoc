"""MaintiDoc — tâche 5.1 : authentification, rôles appliqués par le backend, propriété des brouillons.

[MOCK] transport Groq de PLANIFICATION (plans scriptés ; aucune génération sauf une réponse scriptée), liste des
documents (aucun Qdrant requis pour tester l'autorisation).
[RÉEL] auth.py (Argon2id, sessions hachées) sur une base des comptes JETABLE ; base de maintenance JETABLE ;
serveur/client MCP stdio ; API FastAPI avec son lifespan (TestClient) ; Streamlit (AppTest) → HTTP réel (uvicorn,
même processus) → API. Comptes jetables à mots de passe aléatoires ; ni data/auth/auth.db ni la base de
maintenance du projet ne sont touchés.

Usage : .venv\\Scripts\\python verify_task_5_1.py
"""
from __future__ import annotations

import functools
import hashlib
import json
import logging
import os
import sqlite3
import sys
import tempfile
import threading
import time
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

import maintenance_db as m

TMP = Path(tempfile.mkdtemp(prefix='maintidoc_51_'))
DB = TMP / 'maintenance_test.db'
os.environ['MAINTIDOC_MAINTENANCE_DB'] = str(DB)
os.environ.pop('MAINTIDOC_API_DOCS', None)   # documentation désactivée par défaut : vérifié
import test_auth_fixtures as fx  # noqa: E402
AUTH_DB = fx.use_disposable_auth_db()
fx.grant('DOC-A')   # tâche 5.2 : droit explicite (base de politiques jetable)

import api  # noqa: E402
import auth  # noqa: E402
import generation as g  # noqa: E402
import planner  # noqa: E402
import workflow as wf  # noqa: E402

KEY = 'gsk_FAKE_TEST_KEY_never_real_0123456789'
SETTINGS = {'groq_key': KEY, 'groq_model': 'openai/gpt-oss-20b', 'groq_configured': True}
META = {'seconds': 0.0, 'prompt_tokens': None, 'completion_tokens': 1, 'finish': 'stop'}
EQ = 'DEMO-EQ-SWITCH-01'
Q = f'Crée un ticket pour {EQ} : le port 4 affiche des erreurs CRC depuis ce matin.'
TITLE, DESCR = 'Erreurs CRC sur le port 4', 'Le port 4 affiche des erreurs CRC depuis ce matin.'
results, SECRETS, LOGS = [], [], []


def check(name, ok, detail=''):
    results.append(bool(ok))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f' — {detail}' if detail else ''))


def digest(p):
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


class Capture(logging.Handler):
    def emit(self, record):
        try:
            LOGS.append(record.getMessage())
        except Exception:   # noqa: BLE001
            pass


logging.getLogger().addHandler(Capture())
logging.getLogger().setLevel(logging.DEBUG)


def plan_for(question):
    """[MOCK] planificateur à règles : brouillon si « ticket » + verbe de création, consultation si « tickets
    ouverts », sinon recherche documentaire. Contenu repris de la question (passe l'ancrage réel)."""
    base = {'action': 'search', 'tool': 'text', 'search_query': question[:200], 'visual_query': '',
            'alternative_query': '', 'clarification_question': '', 'maintenance_tools': [], 'equipment_id': '',
            'ticket_status': 'open', 'also_needs_manual': False, 'ticket_title': '', 'ticket_description': '',
            'operational_request': '', 'clarification_reason': 'none', 'unresolved_reference': ''}   # tâche 6.2
    eid = next((w.strip(' :?.') for w in question.split() if w.startswith('DEMO-EQ-')), '')
    if question.startswith(('Crée un ticket', 'Ouvre un ticket')):
        descr = question.split(':', 1)[1].strip()
        base.update(action='ticket_draft', equipment_id=eid, ticket_title=descr[:60], ticket_description=descr)
    elif 'tickets ouverts' in question.lower():
        base.update(action='maintenance_lookup', equipment_id=eid, maintenance_tools=['list_equipment_tickets'])
    return json.dumps(base)


class Fake:
    def __init__(self):
        self.sent = []

    def groq(self, messages, model, schema, *, key, transport=None, max_completion=None, schema_name=None):
        if 'action' in schema['properties']:
            self.sent.append('plan')
            return plan_for(messages[-1]['content'].removeprefix('QUESTION : ')), dict(META)
        self.sent.append('gen')
        enum = schema['properties']['claims']['items']['properties']['sources']['items']['enum']
        return json.dumps({'status': 'answered', 'claims': [{'text': f'Enregistrement {enum[0]} (réponse simulée).',
                                                             'sources': [enum[0]]}],
                           'clarification_question': '', 'missing_information': ''}), dict(META)


class FakeTok:
    def apply_chat_template(self, messages, tokenize=False, add_generation_prompt=True, **kw):
        return ' '.join(x['content'] for x in messages)

    def __call__(self, text, **kw):
        return {'input_ids': text.split()}


FAKE = Fake()
REAL_RUN = wf.run_workflow


def patched_run(question, visual_query='', **kw):
    noop = lambda *a, **k: None   # noqa: E731
    return REAL_RUN(question, visual_query, **kw,
                    plan_fn=functools.partial(planner.make_plan, call_groq=FAKE.groq, check_groq_model=noop),
                    answer_fn=functools.partial(g.answer, call_groq=FAKE.groq, check_groq_model=noop,
                                                tokenizer=FakeTok()))


api.workflow.run_workflow = patched_run
g.load_settings = lambda env_file=None: dict(SETTINGS)
api.list_documents = lambda: [api.DocumentInfo(document_id='DOC-A', document_sha256='a' * 64, source_filename='a.pdf',
                                               revision=1, state='current', usable=True)]


def acct(role):
    a = fx.make_user(role)
    SECRETS.append(a['password'])
    return a


def hdr(a):
    h = fx.bearer(a)
    SECRETS.append(h['Authorization'][7:])
    return h


def count(sql, *args):
    with closing(sqlite3.connect(DB)) as con:
        return con.execute(sql, args).fetchone()[0]


def tickets():
    return count('SELECT COUNT(*) FROM tickets')


# --- API (TestClient + lifespan réel + MCP réel) ---

def part_api():
    from fastapi.testclient import TestClient
    reader, tech1, tech2, admin = acct('reader'), acct('technician'), acct('technician'), acct('admin')
    with TestClient(api.app) as c:
        h = c.get('/health')
        anon = {p: c.request(meth, p, **kw).status_code for meth, p, kw in (
            ('GET', '/status', {}), ('GET', '/documents', {}), ('GET', '/auth/me', {}),
            ('POST', '/query', {'json': {'question': 'Que signifie le voyant orange ?'}}),
            ('GET', '/proposals/prop_' + '0' * 24, {}),
            ('POST', '/proposals/prop_' + '0' * 24 + '/approve', {'json': {'expected_revision': 1}}),
            ('GET', f"/documents/DOC-A/{'a' * 64}/figures/P05-IMG01", {}))}
        docs = (c.get('/docs').status_code, c.get('/openapi.json').status_code)
        check('Surface publique : /health minimal (aucun détail sur documents, modèles, outils) ; /docs et '
              '/openapi.json désactivés par défaut ; sans jeton : inventaire, statut, requête, brouillons, '
              'figures → 401 (WWW-Authenticate)', h.status_code == 200 and set(h.json()) == {'status', 'auth_required'}
              and docs == (404, 404) and set(anon.values()) == {401}
              and c.get('/documents').headers.get('www-authenticate') == 'Bearer', anon)

        bad_pw = c.post('/auth/login', json={'username': reader['username'], 'password': 'mauvais-mot-de-passe'})
        unknown = c.post('/auth/login', json={'username': 'personne-ici', 'password': 'mauvais-mot-de-passe'})
        ok = c.post('/auth/login', json={'username': reader['username'], 'password': reader['password']})
        tok = ok.json()['token']
        SECRETS.append(tok)
        me = c.get('/auth/me', headers={'Authorization': f'Bearer {tok}'}).json()
        check('Connexion : identifiants valides → jeton opaque + rôle ; mot de passe faux et compte inconnu → MÊME '
              'erreur générique 401', ok.status_code == 200 and len(tok) >= 43 and me['role'] == 'reader'
              and me['user_id'] == reader['user']['user_id'] and bad_pw.status_code == unknown.status_code == 401
              and bad_pw.json() == unknown.json() and 'password' not in json.dumps(me))
        R, T1, T2, A = hdr(reader), hdr(tech1), hdr(tech2), hdr(admin)

        # lecteur : lecture permise, écriture refusée
        r_docs = c.get('/documents', headers=R)
        r_fig = c.get(f"/documents/DOC-A/{'a' * 64}/figures/P05-IMG01", headers=R)
        n_props = count('SELECT COUNT(*) FROM ticket_proposals')
        FAKE.sent.clear()
        r_draft = c.post('/query', json={'question': Q}, headers=R).json()
        r_look = c.post('/query', json={'question': f'Quels sont les tickets ouverts pour {EQ} ?'}, headers=R).json()
        check('Lecteur : inventaire et accès figure autorisés (404 = figure absente, pas un refus) ; consultation MCP '
              'en lecture servie ; demande de ticket → permission_denied explicite, AUCUN brouillon, aucun outil',
              r_docs.status_code == 200 and r_fig.status_code == 404 and r_look['status'] == 'answered'
              and r_look['mcp_calls'][0]['tool'] == 'list_equipment_tickets' and r_draft['status'] == 'permission_denied'
              and r_draft['failed'] and r_draft['proposal'] is None and r_draft['mcp_calls'] == []
              and 'technicien' in ' '.join(r_draft['errors'])
              and count('SELECT COUNT(*) FROM ticket_proposals') == n_props, r_draft['status'])

        # technicien 1 : brouillon à lui
        d = c.post('/query', json={'question': Q}, headers=T1).json()
        pid = d['proposal']['proposal_id']
        owner = count('SELECT COUNT(*) FROM ticket_proposals WHERE proposal_id = ? AND owner_user_id = ?', pid,
                      tech1['user']['user_id'])
        r_write = [c.get(f'/proposals/{pid}', headers=R).status_code,
                   c.put(f'/proposals/{pid}', json={'expected_revision': 1, 'title': 'x', 'description': 'y'},
                         headers=R).status_code,
                   c.post(f'/proposals/{pid}/approve', json={'expected_revision': 1}, headers=R).status_code,
                   c.post(f'/proposals/{pid}/cancel', headers=R).status_code]
        check('Technicien : brouillon lié à SON identifiant ; lecteur en appel direct sur les routes de brouillon → '
              '403 (lire, modifier, approuver, annuler)', d['status'] == 'draft_ready' and owner == 1
              and r_write == [403] * 4, r_write)
        takeover = {who: [c.get(f'/proposals/{pid}', headers=H).status_code,
                          c.put(f'/proposals/{pid}', json={'expected_revision': 1, 'title': 'x', 'description': 'y'},
                                headers=H).status_code,
                          c.post(f'/proposals/{pid}/approve', json={'expected_revision': 1}, headers=H).status_code,
                          c.post(f'/proposals/{pid}/cancel', headers=H).status_code]
                    for who, H in (('technicien 2', T2), ('admin', A))}
        st = c.get(f'/proposals/{pid}', headers=T1).json()
        check('Autre technicien ET administrateur : 404 sur lire/modifier/approuver/annuler (aucun contournement par '
              'identifiant de requête) ; brouillon intact, 0 ticket', all(v == [404] * 4 for v in takeover.values())
              and st['status'] == 'pending' and st['revision'] == 1 and not st['ticket_id'], takeover)

        spoof = [c.post('/query', json={'question': Q, 'user_id': tech1['user']['user_id'], 'role': 'admin'},
                        headers=R).status_code,
                 c.post(f'/proposals/{pid}/approve', json={'expected_revision': 1,
                                                           'user_id': tech1['user']['user_id']}, headers=T2).status_code,
                 c.post(f'/proposals/{pid}/approve', json={'expected_revision': 1},
                        headers={**R, 'X-User-Id': tech1['user']['user_id'], 'X-Role': 'admin',
                                 'X-MaintiDoc-Session': 'A' * 43}).status_code,
                 c.get('/auth/me', headers={'Authorization': 'Bearer ' + 'x' * 43}).status_code,
                 c.get('/auth/me', headers={'Authorization': f'Basic {tok}'}).status_code]
        check('Usurpation : champs rôle/identifiant dans le corps → 422 ; en-têtes X-User-Id / X-Role / ancienne '
              'session ignorés (403) ; jeton forgé ou schéma non Bearer → 401',
              spoof == [422, 422, 403, 401, 401], spoof)

        # cycle normal du propriétaire : révision, approbation, idempotence
        c.put(f'/proposals/{pid}', json={'expected_revision': 1, 'title': TITLE + ' (relu)', 'description': DESCR},
              headers=T1)
        stale = c.post(f'/proposals/{pid}/approve', json={'expected_revision': 1}, headers=T1)
        n0 = tickets()
        a1 = c.post(f'/proposals/{pid}/approve', json={'expected_revision': 2}, headers=T1).json()
        a2 = c.post(f'/proposals/{pid}/approve', json={'expected_revision': 2}, headers=T1).json()
        ev = c.get(f'/proposals/{pid}', headers=T1).json()['events']
        check('Propriétaire : révision périmée → 409 ; approbation de la révision 2 → UN ticket (MCP réel) ; '
              'nouvelle approbation → même ticket ; journal avec l’acteur, sans jeton',
              stale.status_code == 409 and a1['execution']['outcome'] == 'created'
              and a2['execution']['outcome'] == 'already_executed'
              and a1['execution']['ticket']['ticket_id'] == a2['execution']['ticket']['ticket_id']
              and a1['execution']['ticket']['title'] == TITLE + ' (relu)' and tickets() == n0 + 1
              and any(tech1['user']['user_id'] in (e['detail'] or '') for e in ev if e['event'] == 'approved')
              and not any(s in json.dumps(ev) for s in SECRETS))
        a_own = c.post('/query', json={'question': Q}, headers=A).json()
        a_pid = a_own['proposal']['proposal_id']
        a_ok = c.post(f'/proposals/{a_pid}/approve', json={'expected_revision': 1}, headers=A).json()
        check('Administrateur : droits technicien sur SES propres brouillons (création + approbation)',
              a_ok['execution']['outcome'] == 'created' and tickets() == n0 + 2)

        # désactivation, rétrogradation, revérification juste avant l'exécution
        p2 = c.post('/query', json={'question': Q}, headers=T2).json()['proposal']['proposal_id']
        auth.set_active(tech2['username'], False)
        dis = c.post(f'/proposals/{p2}/approve', json={'expected_revision': 1}, headers=T2)
        relog = c.post('/auth/login', json={'username': tech2['username'], 'password': tech2['password']})
        auth.set_active(tech2['username'], True)
        T2b = hdr(tech2)
        old_token_after_enable = c.get('/auth/me', headers=T2).status_code
        auth.set_role(tech2['username'], 'reader')
        down = c.post(f'/proposals/{p2}/approve', json={'expected_revision': 1}, headers=T2b)
        me_down = c.get('/auth/me', headers=T2b).json()['role']
        auth.set_role(tech2['username'], 'technician')
        check('Compte désactivé : sessions révoquées (401), connexion refusée (erreur générique) ; réactivé : l’ancien '
              'jeton reste révoqué ; rétrogradé lecteur : approbation 403 à la requête suivante ; brouillon pending, '
              '0 ticket', dis.status_code == 401 and relog.status_code == 401
              and relog.json()['detail']['message'] == auth.GENERIC_LOGIN_ERROR and old_token_after_enable == 401
              and down.status_code == 403 and me_down == 'reader'
              and c.get(f'/proposals/{p2}', headers=T2b).json()['status'] == 'pending' and tickets() == n0 + 2)
        real_approve = api.maintenance_db.approve_proposal

        def approve_then_disable(*args, **kw):   # l'administrateur désactive le compte pendant l'approbation
            out = real_approve(*args, **kw)
            auth.set_active(tech2['username'], False)
            return out
        api.maintenance_db.approve_proposal = approve_then_disable
        try:
            race = c.post(f'/proposals/{p2}/approve', json={'expected_revision': 1}, headers=T2b)
        finally:
            api.maintenance_db.approve_proposal = real_approve
        auth.set_active(tech2['username'], True)
        T2c = hdr(tech2)
        st2 = c.get(f'/proposals/{p2}', headers=T2c).json()
        resumed = c.post(f'/proposals/{p2}/approve', json={'expected_revision': 1}, headers=T2c).json()
        check('Revérification AVANT exécution : compte désactivé entre l’approbation et l’appel MCP → 401, aucune '
              'création (brouillon approved, 0 ticket) ; propriétaire réactivé → reprise, un ticket',
              race.status_code == 401 and st2['status'] == 'approved' and not st2['ticket_id']
              and resumed['execution']['outcome'] == 'created' and tickets() == n0 + 3)

        # brouillon anonyme hérité de la tâche 4.3
        legacy = 'prop_' + 'ab' * 12
        with closing(sqlite3.connect(DB)) as con, con:
            con.execute("INSERT INTO ticket_proposals (proposal_id, session_hash, owner_user_id, equipment_id, title, "
                        "description, status, revision, data_label, created_at, updated_at) VALUES (?, ?, NULL, ?, "
                        "'Ancien brouillon', 'Brouillon anonyme 4.3.', 'pending', 1, 'DEMONSTRATION DATA', "
                        "'2026-12-01T00:00:00+00:00', '2026-12-01T00:00:00+00:00')",
                        (legacy, hashlib.sha256(b'old-capability').hexdigest(), EQ))
        leg = [c.get(f'/proposals/{legacy}', headers=H).status_code for H in (T1, A)] + \
              [c.post(f'/proposals/{legacy}/approve', json={'expected_revision': 1}, headers=H).status_code
               for H in (T1, A)]
        check('Brouillon anonyme hérité (4.3, sans propriétaire) : inaccessible à tout compte (404), jamais '
              'réattribué ni exécuté', leg == [404] * 4
              and count('SELECT COUNT(*) FROM ticket_proposals WHERE proposal_id = ? AND owner_user_id IS NULL '
                        "AND status = 'pending'", legacy) == 1, leg)

        # déconnexion, expiration, réinitialisation
        c.post('/auth/logout', headers=R)
        after_logout = c.get('/documents', headers=R).status_code
        still = c.get('/auth/me', headers=T1).status_code
        with closing(sqlite3.connect(AUTH_DB)) as con, con:
            con.execute('UPDATE sessions SET expires_at = ? WHERE token_sha256 = ?',
                        ((datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat(timespec='seconds'),
                         auth.token_digest(T1['Authorization'][7:])))
        expired = c.get('/auth/me', headers=T1).status_code
        os.environ['MAINTIDOC_SESSION_TTL_MINUTES'] = '2'
        short = auth.login(tech1['username'], tech1['password'])
        SECRETS.append(short['token'])
        ttl = datetime.fromisoformat(short['expires_at']) - datetime.now(timezone.utc)
        os.environ.pop('MAINTIDOC_SESSION_TTL_MINUTES')
        auth.reset_password(tech1['username'], tech1['password'] + '-nouveau')
        SECRETS.append(tech1['password'] + '-nouveau')
        after_reset = c.get('/auth/me', headers={'Authorization': f"Bearer {short['token']}"}).status_code
        check('Déconnexion → jeton révoqué (401), autres sessions intactes ; session expirée → 401 ; durée '
              'configurable (2 min) ; réinitialisation du mot de passe → sessions révoquées',
              after_logout == 401 and still == 200 and expired == 401 and timedelta(seconds=90) < ttl
              <= timedelta(minutes=2) and after_reset == 401, (after_logout, still, expired, ttl, after_reset))

        # limitation des échecs (compte dédié)
        victim = acct('reader')
        codes = [c.post('/auth/login', json={'username': victim['username'], 'password': 'faux-mot-de-passe-123'})
                 .status_code for _ in range(auth.USER_THROTTLE.max_failures)]
        blocked = c.post('/auth/login', json={'username': victim['username'], 'password': victim['password']})
        small = auth.LoginThrottle(max_failures=2, window_s=60, max_keys=3)
        for i in range(10):
            small.failure(f'k{i}')
        other = c.post('/auth/login', json={'username': reader['username'], 'password': reader['password']})
        check('Limitation : 5 échecs sur un compte → 429 générique, même avec le bon mot de passe ; autre compte du '
              'même client encore servi (limite client 20) ; mémoire bornée (clés anciennes oubliées)',
              codes == [401] * auth.USER_THROTTLE.max_failures and blocked.status_code == 429
              and other.status_code == 200 and blocked.json()['detail']['code'] == 'throttled'
              and len(small._fails) == 3, codes)
        SECRETS.append(other.json()['token'])
        auth.USER_THROTTLE.success(f"user:{victim['username'].casefold()}")
    check('Arrêt du backend : aucun serveur MCP restant', not api.RES.mcp.connected)
    return reader, tech1, admin


def part_storage():
    with closing(sqlite3.connect(AUTH_DB)) as con:
        dump = '\n'.join(str(r) for t in ('users', 'sessions', 'account_events') for r in con.execute(f'SELECT * FROM {t}'))
        hashes = [r[0] for r in con.execute('SELECT password_hash FROM users')]
    with closing(sqlite3.connect(DB)) as con:
        mdump = '\n'.join(str(r) for t in ('ticket_proposals', 'proposal_events') for r in con.execute(f'SELECT * FROM {t}'))
    logs = '\n'.join(LOGS)
    check('Stockage : mots de passe en Argon2id uniquement, jetons seulement en empreinte SHA-256 ; aucun mot de '
          'passe ni jeton dans les bases, ni dans les journaux capturés (API, httpx, MCP)',
          hashes and all(h.startswith('$argon2id$') for h in hashes)
          and not any(s in dump or s in mdump or s in logs for s in SECRETS)
          and 'Authorization' not in logs and 'Bearer ' not in logs, f'{len(SECRETS)} secrets contrôlés')


# --- Streamlit (AppTest → HTTP réel → API) ---

def part_ui(reader, tech, admin):
    import httpx
    import uvicorn
    from streamlit.testing.v1 import AppTest
    port = 8766
    server = uvicorn.Server(uvicorn.Config(api.app, host='127.0.0.1', port=port, log_level='warning'))
    th = threading.Thread(target=server.run, daemon=True)
    th.start()
    for _ in range(200):
        try:
            httpx.get(f'http://127.0.0.1:{port}/health', timeout=1)
            break
        except httpx.HTTPError:
            time.sleep(0.1)
    os.environ['MAINTIDOC_API_URL'] = f'http://127.0.0.1:{port}'
    tech_pw = tech['password'] + '-nouveau'   # réinitialisé dans part_api

    def button(at, label):
        return next(b for b in at.button if b.label == label)

    def login(at, username, password):
        next(t for t in at.text_input if t.label == 'Identifiant').input(username)
        next(t for t in at.text_input if t.label == 'Mot de passe').input(password)
        button(at, 'Se connecter').click().run()

    def texts(at):
        return ' '.join(str(x.value) for x in [*at.warning, *at.markdown, *at.caption, *at.error, *at.info,
                                                 *at.success, *at.subheader])
    try:
        a = AppTest.from_file('app.py', default_timeout=120)
        a.run()
        first = (not a.exception and any(t.label == 'Mot de passe' for t in a.text_input)
                 and not any(s.label == 'Document indexé' for s in a.selectbox))
        login(a, reader['username'], 'mauvais-mot-de-passe-x')
        refused = 'auth' not in a.session_state and 'Identifiant ou mot de passe incorrect.' in texts(a)
        check('[UI] Écran de connexion avant tout contenu ; échec → message générique, aucune session',
              first and refused)
        login(a, tech['username'], tech_pw)
        next(s for s in a.selectbox if s.label == 'Document indexé').set_value('').run()   # « Aucun document »
        a.text_area[0].input(Q).run()
        button(a, 'Ask MaintiDoc').click().run()
        tok = a.session_state['auth']['token']
        has_draft = 'proposal_id' in a.session_state and 'Brouillon de ticket (approbation humaine requise)' in texts(a)
        rev_btn = next(b for b in a.button if b.label.startswith('Approuver la révision'))
        rev_btn.click().run()
        created = 'Ticket créé et confirmé par la base' in texts(a)
        check('[UI] Technicien connecté (nom + rôle affichés) : brouillon affiché puis approuvé, ticket confirmé',
              f"Connecté : {tech['username']}" in texts(a) and 'technician' in texts(a) and has_draft and created
              and not a.exception)
        button(a, 'Se déconnecter').click().run()
        sensitive = ('auth', 'run', 'proposal_id', 'approval', 'pending', 'figures', 'api_error')
        cleared = not any(k in a.session_state for k in sensitive) and 'Déconnecté.' in texts(a)
        revoked = httpx.get(f'http://127.0.0.1:{port}/auth/me', headers={'Authorization': f'Bearer {tok}'}).status_code
        login(a, reader['username'], reader['password'])
        rd = texts(a)
        check('[UI] Déconnexion : état de session entièrement effacé, jeton révoqué côté serveur ; changement de '
              'compte : aucun résultat, source ou brouillon du compte précédent', cleared and revoked == 401
              and 'run' not in a.session_state and 'proposal_id' not in a.session_state
              and 'Brouillon de ticket' not in rd and 'Ticket créé' not in rd and f"Connecté : {reader['username']}" in rd,
              cleared)
        next(s for s in a.selectbox if s.label == 'Document indexé').set_value('').run()
        a.text_area[0].input(Q).run()
        button(a, 'Ask MaintiDoc').click().run()
        check('[UI] Lecteur : demande de ticket refusée clairement, aucun panneau de brouillon',
              'Action non autorisée pour votre rôle' in texts(a) and 'proposal_id' not in a.session_state
              and not any(b.label.startswith('Approuver') for b in a.button))
        auth.logout(a.session_state['auth']['token'])   # révocation côté serveur (ou expiration)
        a.run()
        check('[UI] Session révoquée/expirée : au prochain affichage, état effacé et retour à la connexion',
              'auth' not in a.session_state and 'run' not in a.session_state
              and any(t.label == 'Mot de passe' for t in a.text_input) and 'reconnectez-vous' in texts(a))
    finally:
        server.should_exit = True
        th.join(timeout=10)


def main() -> int:
    print(f'[MOCK] planificateur Groq (règles), liste des documents ; [RÉEL] auth (Argon2id), MCP stdio, API + '
          f'lifespan, HTTP Streamlit → API — bases jetables {TMP} / {AUTH_DB.parent}')
    project_auth = auth.DEFAULT_AUTH_DB
    auth_state = project_auth.exists() and digest(project_auth)
    project_db = m.DEFAULT_DB
    db_state = project_db.exists() and digest(project_db)
    m.seed_demo(DB)
    reader, tech, admin = part_api()
    part_ui(reader, tech, admin)
    part_storage()
    check('Base des comptes réelle (data/auth/auth.db) et base de maintenance du projet non touchées',
          (project_auth.exists() and digest(project_auth)) == auth_state
          and (project_db.exists() and digest(project_db)) == db_state)
    print(f'\n{sum(results)} réussis, {len(results) - sum(results)} échoués')
    return 0 if all(results) else 1


if __name__ == '__main__':
    sys.exit(main())
