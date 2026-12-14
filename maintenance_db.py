"""MaintiDoc — tâche 4.1 : base locale de maintenance (SQLite, bibliothèque standard).

Données OPÉRATIONNELLES séparées du manuel SAN-MAN-001 : équipements, historique de maintenance, tickets.
Les seules données fournies sont des DONNÉES DE DÉMONSTRATION (identifiants DEMO-*), inventées pour le prototype :
ce ne sont pas des incidents SAN réels et elles ne sont jamais fusionnées avec l'historique d'incidents du manuel.

Initialisation / chargement explicites (jamais au démarrage du serveur MCP) :
    .venv\\Scripts\\python maintenance_db.py init              # crée le schéma (sans données)
    .venv\\Scripts\\python maintenance_db.py init --seed-demo  # + données de démonstration (répétable)
    .venv\\Scripts\\python maintenance_db.py status
Chemin : --db, sinon MAINTIDOC_MAINTENANCE_DB, sinon data/maintenance/maintenance.db.

Lecture : connexion SQLite en lecture seule (mode=ro + query_only), requêtes paramétrées, résultats bornés.

Tâche 4.3 (schéma v2, migration additive par « init ») : brouillons de tickets (ticket_proposals) avec identifiant
opaque, session propriétaire (empreinte SHA-256 seulement), contenu, révision et statut
pending → approved → executed / pending|approved → cancelled ; journal des transitions (proposal_events).
L'approbation porte sur une révision exacte (empreinte du contenu) ; une modification la révoque. La création du
ticket (execute_proposal, appelée par l'outil MCP create_ticket) vérifie l'approbation, crée le ticket et marque le
brouillon exécuté dans UNE transaction d'écriture (BEGIN IMMEDIATE) ; un ticket par brouillon au plus
(index unique tickets.proposal_id) ; une nouvelle tentative renvoie le ticket existant.

Tâche 5.1 (schéma v3, migration additive par « init ») : les brouillons appartiennent à un utilisateur authentifié
(owner_user_id, identifiant stable). Les brouillons « anonymes » de la tâche 4.3 (liés à une capacité de session,
owner_user_id NULL) ne sont attribués à personne : inaccessibles par le flux authentifié, jamais réattribués. Les
événements d'audit enregistrent l'utilisateur à l'origine de chaque transition (actor).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import secrets
import sqlite3
import sys
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parent
DEFAULT_DB = PROJECT_DIR / 'data' / 'maintenance' / 'maintenance.db'
SCHEMA_VERSION = 3
READABLE_VERSIONS = (1, 2, 3)   # les outils de lecture n'utilisent que les tables de la version 1
PROPOSAL_STATUSES = ('pending', 'approved', 'executed', 'cancelled')
PROPOSAL_ID_RE = re.compile(r'^prop_[0-9a-f]{24}$')
MAX_TITLE, MAX_DESCRIPTION = 120, 2000
DEMO_LABEL = 'DEMONSTRATION DATA'
DEMO_PREFIX = 'DEMO-'
TICKET_STATUSES = ('open', 'in_progress', 'closed')
MAX_RECORDS = 50   # plafond par appel (résultats bornés)

SCHEMA = f"""
CREATE TABLE IF NOT EXISTS equipment (
    equipment_id   TEXT PRIMARY KEY,
    name           TEXT NOT NULL,
    equipment_type TEXT NOT NULL,
    data_label     TEXT NOT NULL,
    CHECK (data_label <> '{DEMO_LABEL}' OR equipment_id LIKE '{DEMO_PREFIX}%')
);
CREATE TABLE IF NOT EXISTS maintenance_events (
    event_id         TEXT PRIMARY KEY,
    equipment_id     TEXT NOT NULL REFERENCES equipment(equipment_id),
    event_date       TEXT NOT NULL CHECK (event_date GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'),
    description      TEXT NOT NULL,
    follow_up_action TEXT NOT NULL,
    data_label       TEXT NOT NULL,
    CHECK (data_label <> '{DEMO_LABEL}' OR event_id LIKE '{DEMO_PREFIX}%')
);
CREATE TABLE IF NOT EXISTS tickets (
    ticket_id    TEXT PRIMARY KEY,
    equipment_id TEXT NOT NULL REFERENCES equipment(equipment_id),
    status       TEXT NOT NULL CHECK (status IN {TICKET_STATUSES}),
    title        TEXT NOT NULL,
    description  TEXT NOT NULL,
    data_label   TEXT NOT NULL,
    CHECK (data_label <> '{DEMO_LABEL}' OR ticket_id LIKE '{DEMO_PREFIX}%')
);
CREATE INDEX IF NOT EXISTS idx_events_equipment ON maintenance_events(equipment_id, event_date);
CREATE INDEX IF NOT EXISTS idx_tickets_equipment ON tickets(equipment_id, status);
"""

SCHEMA_V2 = f"""
CREATE UNIQUE INDEX IF NOT EXISTS idx_tickets_proposal ON tickets(proposal_id) WHERE proposal_id IS NOT NULL;
CREATE TABLE IF NOT EXISTS ticket_proposals (
    proposal_id       TEXT PRIMARY KEY,
    session_hash      TEXT NOT NULL,
    equipment_id      TEXT NOT NULL REFERENCES equipment(equipment_id),
    title             TEXT NOT NULL CHECK (length(title) BETWEEN 1 AND {MAX_TITLE}),
    description       TEXT NOT NULL CHECK (length(description) BETWEEN 1 AND {MAX_DESCRIPTION}),
    status            TEXT NOT NULL CHECK (status IN {PROPOSAL_STATUSES}),
    revision          INTEGER NOT NULL CHECK (revision >= 1),
    approved_revision INTEGER,
    approved_sha256   TEXT,
    ticket_id         TEXT UNIQUE REFERENCES tickets(ticket_id),
    data_label        TEXT NOT NULL,
    created_at        TEXT NOT NULL,
    updated_at        TEXT NOT NULL,
    CHECK (status <> 'executed' OR ticket_id IS NOT NULL),
    CHECK (status NOT IN ('approved', 'executed') OR (approved_revision = revision AND approved_sha256 IS NOT NULL))
);
CREATE TABLE IF NOT EXISTS proposal_events (
    event_id    INTEGER PRIMARY KEY AUTOINCREMENT,
    proposal_id TEXT NOT NULL,
    at          TEXT NOT NULL,
    event       TEXT NOT NULL,
    revision    INTEGER,
    detail      TEXT
);
CREATE INDEX IF NOT EXISTS idx_events_proposal ON proposal_events(proposal_id, event_id);
"""

D = DEMO_LABEL
DEMO_EQUIPMENT = [
    ('DEMO-EQ-ARRAY-01', 'Baie de stockage fictive A (démonstration)', 'baie de stockage', D),
    ('DEMO-EQ-SWITCH-01', 'Commutateur Fibre Channel fictif (démonstration)', 'commutateur FC', D),
    ('DEMO-EQ-HOST-01', 'Serveur hôte fictif (démonstration)', 'serveur', D),
]
DEMO_EVENTS = [
    ('DEMO-EVT-0001', 'DEMO-EQ-ARRAY-01', '2026-01-12', 'Remplacement planifié d’un disque signalé dégradé (exemple fictif).',
     'Surveiller la reconstruction pendant 48 h.', D),
    ('DEMO-EVT-0002', 'DEMO-EQ-ARRAY-01', '2026-03-03', 'Mise à jour du micrologiciel des contrôleurs (exemple fictif).',
     'Vérifier les journaux des deux contrôleurs à J+7.', D),
    ('DEMO-EVT-0003', 'DEMO-EQ-ARRAY-01', '2026-05-21', 'Alerte de température résolue après nettoyage des filtres (exemple fictif).',
     'Contrôle visuel des filtres au prochain passage.', D),
    ('DEMO-EVT-0004', 'DEMO-EQ-SWITCH-01', '2026-02-17', 'Port SFP remplacé après erreurs CRC (exemple fictif).',
     'Aucune action complémentaire.', D),
]
DEMO_TICKETS = [
    ('DEMO-TCK-0001', 'DEMO-EQ-ARRAY-01', 'open', 'Avertissement de capacité (exemple fictif)',
     'Le pool de démonstration dépasse 80 % d’occupation.', D),
    ('DEMO-TCK-0002', 'DEMO-EQ-ARRAY-01', 'in_progress', 'Vérification d’un chemin redondant (exemple fictif)',
     'Un chemin de démonstration apparaît intermittent dans la supervision.', D),
    ('DEMO-TCK-0003', 'DEMO-EQ-ARRAY-01', 'closed', 'Remplacement de disque terminé (exemple fictif)',
     'Ticket clos après le remplacement DEMO-EVT-0001.', D),
    ('DEMO-TCK-0004', 'DEMO-EQ-HOST-01', 'closed', 'Pilote HBA mis à jour (exemple fictif)',
     'Ticket de démonstration clos sans suite.', D),
]
TABLES = {  # table → (colonnes, enregistrements de démonstration) ; la 1re colonne est la clé
    'equipment': (('equipment_id', 'name', 'equipment_type', 'data_label'), DEMO_EQUIPMENT),
    'maintenance_events': (('event_id', 'equipment_id', 'event_date', 'description', 'follow_up_action', 'data_label'),
                           DEMO_EVENTS),
    'tickets': (('ticket_id', 'equipment_id', 'status', 'title', 'description', 'data_label'), DEMO_TICKETS),
}


class DatabaseUnavailable(RuntimeError):
    """Base absente, illisible, schéma manquant ou version de schéma inattendue."""


def db_path(path: str | os.PathLike | None = None) -> Path:
    """Configuration de confiance : argument explicite, sinon variable d'environnement, sinon défaut du projet."""
    return Path(path or os.environ.get('MAINTIDOC_MAINTENANCE_DB') or DEFAULT_DB).resolve()


# --- Écriture : uniquement depuis la commande d'initialisation ---

def init_db(path: str | os.PathLike | None = None) -> Path:
    """Crée le schéma s'il manque. N'efface ni ne modifie aucune donnée existante."""
    p = db_path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(p)) as con, con:
        version = con.execute('PRAGMA user_version').fetchone()[0]
        if version not in (0, *READABLE_VERSIONS):
            raise DatabaseUnavailable(f'Version de schéma inattendue : {version} (attendue {SCHEMA_VERSION}).')
        con.executescript(SCHEMA)
        # Migration additive v1 → v2 : colonne nullable + tables nouvelles ; aucune ligne existante modifiée.
        if 'proposal_id' not in [r[1] for r in con.execute('PRAGMA table_info(tickets)')]:
            con.execute('ALTER TABLE tickets ADD COLUMN proposal_id TEXT')
        con.executescript(SCHEMA_V2)
        # Migration additive v2 → v3 : propriétaire authentifié (NULL pour les brouillons anonymes existants).
        if 'owner_user_id' not in [r[1] for r in con.execute('PRAGMA table_info(ticket_proposals)')]:
            con.execute('ALTER TABLE ticket_proposals ADD COLUMN owner_user_id TEXT')
        con.execute('CREATE INDEX IF NOT EXISTS idx_proposals_owner ON ticket_proposals(owner_user_id)')
        con.execute(f'PRAGMA user_version = {SCHEMA_VERSION}')
    return p


def seed_demo(path: str | os.PathLike | None = None) -> dict:
    """Ajoute les données de démonstration manquantes (INSERT OR IGNORE) : répétable, sans doublon ni écrasement.
    Un enregistrement existant de même identifiant mais de contenu différent est laissé tel quel et signalé."""
    p = init_db(path)
    report = {}
    with closing(sqlite3.connect(p)) as con, con:
        con.execute('PRAGMA foreign_keys = ON')
        for table, (cols, rows) in TABLES.items():
            inserted = differing = 0
            for row in rows:
                cur = con.execute(f"INSERT OR IGNORE INTO {table} ({', '.join(cols)}) "
                                  f"VALUES ({', '.join('?' * len(cols))})", row)
                if cur.rowcount:
                    inserted += 1
                else:
                    existing = con.execute(f"SELECT {', '.join(cols)} FROM {table} WHERE {cols[0]} = ?",
                                           (row[0],)).fetchone()
                    differing += tuple(existing) != tuple(row)
            report[table] = {'inserted': inserted, 'already_present': len(rows) - inserted,
                             'differing_left_unchanged': differing}
    return report


# --- Lecture seule : utilisée par le serveur MCP ---

def connect_readonly(path: str | os.PathLike | None = None) -> sqlite3.Connection:
    """Connexion en lecture seule ; ne crée jamais le fichier. Lève DatabaseUnavailable."""
    p = db_path(path)
    if not p.is_file():
        raise DatabaseUnavailable(f'Base de maintenance introuvable ({p.name}). Initialisez-la : '
                                  f'python maintenance_db.py init --seed-demo')
    try:
        con = sqlite3.connect(f'{p.as_uri()}?mode=ro', uri=True, timeout=5)
        con.row_factory = sqlite3.Row
        con.execute('PRAGMA query_only = ON')
        version = con.execute('PRAGMA user_version').fetchone()[0]
    except sqlite3.Error as exc:
        raise DatabaseUnavailable(f'Base de maintenance illisible ({type(exc).__name__}).') from exc
    if version not in READABLE_VERSIONS:
        con.close()
        raise DatabaseUnavailable(f'Schéma de maintenance absent ou inattendu (version {version}, attendue '
                                  f'{SCHEMA_VERSION}).')
    return con


def _label(rows) -> dict:
    labels = sorted({r['data_label'] for r in rows})
    return {'database': 'maintidoc-maintenance (SQLite local)', 'labels': labels,
            'demonstration_data': DEMO_LABEL in labels,
            'note': ('Données de démonstration inventées : pas des incidents SAN réels, distinctes de l’historique du '
                     'manuel SAN-MAN-001.' if DEMO_LABEL in labels else '')}


def _query(path, equipment_id: str, sql: str, params: tuple, limit: int) -> dict:
    try:
        with closing(connect_readonly(path)) as con:
            equipment = con.execute('SELECT equipment_id, name, equipment_type, data_label FROM equipment '
                                    'WHERE equipment_id = ?', (equipment_id,)).fetchone()
            if equipment is None:
                return {'status': 'unknown_equipment', 'equipment_id': equipment_id, 'equipment': None,
                        'records': [], 'count': 0, 'truncated': False, 'limit': limit, 'data_source': _label([])}
            rows = con.execute(sql, (*params, limit + 1)).fetchall()
    except sqlite3.Error as exc:
        raise DatabaseUnavailable(f'Erreur de lecture de la base de maintenance ({type(exc).__name__}).') from exc
    records = [dict(r) for r in rows[:limit]]
    return {'status': 'ok' if records else 'no_records', 'equipment_id': equipment_id, 'equipment': dict(equipment),
            'records': records, 'count': len(records), 'truncated': len(rows) > limit, 'limit': limit,
            'data_source': _label([equipment, *rows[:limit]])}


def equipment_history(equipment_id: str, *, path=None, limit: int = MAX_RECORDS) -> dict:
    """Historique de maintenance d'un équipement, du plus récent au plus ancien (borné)."""
    return _query(path, equipment_id,
                  'SELECT event_id, equipment_id, event_date, description, follow_up_action, data_label '
                  'FROM maintenance_events WHERE equipment_id = ? ORDER BY event_date DESC, event_id LIMIT ?',
                  (equipment_id,), limit)


def equipment_tickets(equipment_id: str, status: str = 'open', *, path=None, limit: int = MAX_RECORDS) -> dict:
    """Tickets d'un équipement filtrés par statut ('all' : tous), triés par identifiant (borné)."""
    statuses = TICKET_STATUSES if status == 'all' else (status,)
    return _query(path, equipment_id,
                  'SELECT ticket_id, equipment_id, status, title, description, data_label FROM tickets '
                  f"WHERE equipment_id = ? AND status IN ({', '.join('?' * len(statuses))}) ORDER BY ticket_id LIMIT ?",
                  (equipment_id, *statuses), limit)


# --- Tâche 4.3 : brouillons de tickets et création approuvée (écriture) ---

class ProposalError(RuntimeError):
    """code : not_found (inexistant OU autre session), unknown_equipment, invalid, stale_revision, not_approved,
    cancelled, already_executed, approval_mismatch, schema."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


def content_digest(equipment_id: str, title: str, description: str, revision: int) -> str:
    return hashlib.sha256(json.dumps([equipment_id, title, description, revision], ensure_ascii=False)
                          .encode('utf-8')).hexdigest()


@contextmanager
def _write(path=None):
    """Transaction d'écriture dédiée (BEGIN IMMEDIATE : un seul écrivain à la fois), clés étrangères actives."""
    p = db_path(path)
    if not p.is_file():
        raise DatabaseUnavailable(f'Base de maintenance introuvable ({p.name}).')
    con = sqlite3.connect(p, timeout=15, isolation_level=None)
    try:
        con.row_factory = sqlite3.Row
        con.execute('PRAGMA foreign_keys = ON')
        if con.execute('PRAGMA user_version').fetchone()[0] != SCHEMA_VERSION:
            raise ProposalError('schema', f'Schéma v{SCHEMA_VERSION} requis pour les brouillons de tickets : '
                                          f'exécutez « python maintenance_db.py init ».')
        con.execute('BEGIN IMMEDIATE')
        try:
            yield con
        except ProposalError:   # refus levés AVANT toute modification : l'événement de refus est conservé
            con.execute('COMMIT')
            raise
        except BaseException:
            con.execute('ROLLBACK')
            raise
        con.execute('COMMIT')
    except sqlite3.Error as exc:
        raise DatabaseUnavailable(f'Écriture impossible dans la base de maintenance ({type(exc).__name__}).') from exc
    finally:
        con.close()


def _event(con, proposal_id, event, revision=None, **detail):
    con.execute('INSERT INTO proposal_events (proposal_id, at, event, revision, detail) VALUES (?, ?, ?, ?, ?)',
                (proposal_id, _now(), event, revision, json.dumps(detail, ensure_ascii=False) if detail else None))


def _public(row) -> dict:
    """Vue d'un brouillon renvoyée à l'application : jamais l'empreinte de session (héritée de la tâche 4.3)."""
    d = {k: row[k] for k in row.keys() if k != 'session_hash'}
    d['demonstration_data'] = d['data_label'] == DEMO_LABEL
    return d


def _owned(con, proposal_id, owner_user_id, action):
    """Le brouillon doit appartenir à CET utilisateur (identifiant de confiance issu de l'authentification).
    Aucun contournement (administrateur compris) ; brouillon anonyme (owner NULL) : jamais accessible."""
    if not owner_user_id:
        raise ProposalError('not_found', 'Brouillon introuvable pour cet utilisateur.')
    row = con.execute('SELECT * FROM ticket_proposals WHERE proposal_id = ?', (proposal_id,)).fetchone() \
        if PROPOSAL_ID_RE.match(proposal_id or '') else None
    if row is None or not row['owner_user_id'] or not secrets.compare_digest(row['owner_user_id'], owner_user_id):
        if row is not None:   # tentative d'un autre utilisateur : journalisée (identifiant, jamais de jeton)
            _event(con, proposal_id, 'access_refused', row['revision'], action=action, actor=owner_user_id)
        raise ProposalError('not_found', 'Brouillon introuvable pour cet utilisateur.')
    return row


def _check_content(title, description):
    title, description = (title or '').strip(), (description or '').strip()
    if not title or len(title) > MAX_TITLE:
        raise ProposalError('invalid', f'Titre requis (1 à {MAX_TITLE} caractères).')
    if not description or len(description) > MAX_DESCRIPTION:
        raise ProposalError('invalid', f'Description requise (1 à {MAX_DESCRIPTION} caractères).')
    return title, description


def create_proposal(owner_user_id, equipment_id, title, description, *, path=None, origin='planner') -> dict:
    """Brouillon pending lié à l'utilisateur authentifié. L'équipement doit exister (aucune correspondance devinée)."""
    if not owner_user_id:
        raise ProposalError('invalid', 'Utilisateur authentifié requis pour un brouillon.')
    title, description = _check_content(title, description)
    with _write(path) as con:
        eq = con.execute('SELECT equipment_id, data_label FROM equipment WHERE equipment_id = ?',
                         (equipment_id,)).fetchone()
        if eq is None:
            raise ProposalError('unknown_equipment', f'Équipement {equipment_id} inconnu de la base de maintenance.')
        pid, now = 'prop_' + secrets.token_hex(12), _now()
        con.execute('INSERT INTO ticket_proposals (proposal_id, session_hash, owner_user_id, equipment_id, title, '
                    'description, status, revision, data_label, created_at, updated_at) '
                    "VALUES (?, '', ?, ?, ?, ?, ?, 1, ?, ?, ?)",
                    (pid, owner_user_id, equipment_id, title, description, 'pending', eq['data_label'], now, now))
        _event(con, pid, 'created', 1, origin=origin, actor=owner_user_id)
        return _public(con.execute('SELECT * FROM ticket_proposals WHERE proposal_id = ?', (pid,)).fetchone())


def get_proposal(proposal_id, owner_user_id, *, path=None) -> dict:
    with _write(path) as con:   # écriture : un refus d'accès est journalisé
        row = _owned(con, proposal_id, owner_user_id, 'read')
        events = [dict(e) for e in con.execute('SELECT at, event, revision, detail FROM proposal_events '
                                               'WHERE proposal_id = ? ORDER BY event_id', (proposal_id,))]
        ticket = con.execute('SELECT ticket_id, equipment_id, status, title, description, data_label, proposal_id '
                             'FROM tickets WHERE proposal_id = ?', (proposal_id,)).fetchone()
        return {**_public(row), 'events': events, 'ticket': dict(ticket) if ticket else None}


def update_proposal(proposal_id, owner_user_id, expected_revision, title, description, *, path=None) -> dict:
    """Modification : nouvelle révision, approbation précédente révoquée (retour à pending)."""
    title, description = _check_content(title, description)
    with _write(path) as con:
        row = _owned(con, proposal_id, owner_user_id, 'edit')
        if row['status'] in ('executed', 'cancelled'):
            raise ProposalError('already_executed' if row['status'] == 'executed' else 'cancelled',
                                f"Brouillon {row['status']} : modification impossible.")
        if row['revision'] != expected_revision:
            raise ProposalError('stale_revision', f"Révision {expected_revision} périmée (actuelle {row['revision']}).")
        rev = row['revision'] + 1
        con.execute("UPDATE ticket_proposals SET title = ?, description = ?, revision = ?, status = 'pending', "
                    "approved_revision = NULL, approved_sha256 = NULL, updated_at = ? WHERE proposal_id = ?",
                    (title, description, rev, _now(), proposal_id))
        _event(con, proposal_id, 'edited', rev, approval_revoked=row['status'] == 'approved', actor=owner_user_id)
        return _public(con.execute('SELECT * FROM ticket_proposals WHERE proposal_id = ?', (proposal_id,)).fetchone())


def approve_proposal(proposal_id, owner_user_id, expected_revision, *, path=None) -> dict:
    """Approbation explicite (action de l'utilisateur dans l'application) de la révision EXACTE affichée."""
    with _write(path) as con:
        row = _owned(con, proposal_id, owner_user_id, 'approve')
        if row['status'] == 'cancelled':
            raise ProposalError('cancelled', 'Brouillon annulé : approbation impossible.')
        if row['revision'] != expected_revision:
            raise ProposalError('stale_revision', f"Révision {expected_revision} périmée (actuelle {row['revision']}) : "
                                                  f"relisez le brouillon avant d'approuver.")
        if row['status'] == 'pending':
            digest = content_digest(row['equipment_id'], row['title'], row['description'], row['revision'])
            con.execute("UPDATE ticket_proposals SET status = 'approved', approved_revision = revision, "
                        "approved_sha256 = ?, updated_at = ? WHERE proposal_id = ?", (digest, _now(), proposal_id))
            _event(con, proposal_id, 'approved', row['revision'], actor=owner_user_id)
        else:   # déjà approuvé ou exécuté : idempotent
            _event(con, proposal_id, 'approve_repeated', row['revision'], status=row['status'], actor=owner_user_id)
        return _public(con.execute('SELECT * FROM ticket_proposals WHERE proposal_id = ?', (proposal_id,)).fetchone())


def cancel_proposal(proposal_id, owner_user_id, *, path=None) -> dict:
    with _write(path) as con:
        row = _owned(con, proposal_id, owner_user_id, 'cancel')
        if row['status'] == 'executed':
            raise ProposalError('already_executed', f"Ticket {row['ticket_id']} déjà créé : annulation impossible.")
        if row['status'] != 'cancelled':
            con.execute("UPDATE ticket_proposals SET status = 'cancelled', updated_at = ? WHERE proposal_id = ?",
                        (_now(), proposal_id))
            _event(con, proposal_id, 'cancelled', row['revision'], previous=row['status'], actor=owner_user_id)
        return _public(con.execute('SELECT * FROM ticket_proposals WHERE proposal_id = ?', (proposal_id,)).fetchone())


def _next_ticket_id(con, demo: bool) -> str:
    prefix = 'DEMO-TCK-' if demo else 'TCK-'
    nums = [int(r[0][len(prefix):]) for r in con.execute('SELECT ticket_id FROM tickets WHERE ticket_id LIKE ?',
                                                         (prefix + '%',)) if r[0][len(prefix):].isdigit()]
    return f'{prefix}{max(nums, default=0) + 1:04d}'


def execute_proposal(proposal_id, *, path=None) -> dict:
    """Outil MCP create_ticket : charge le brouillon depuis la base, exige l'approbation de sa révision exacte, crée
    le ticket et marque le brouillon exécuté, atomiquement. Déjà exécuté : renvoie le ticket existant."""
    if not PROPOSAL_ID_RE.match(proposal_id or ''):
        raise ProposalError('not_found', 'Identifiant de brouillon invalide.')
    with _write(path) as con:
        row = con.execute('SELECT * FROM ticket_proposals WHERE proposal_id = ?', (proposal_id,)).fetchone()
        if row is None:
            raise ProposalError('not_found', 'Brouillon inexistant.')
        if row['status'] == 'executed':
            ticket = con.execute('SELECT ticket_id, equipment_id, status, title, description, data_label, proposal_id '
                                 'FROM tickets WHERE ticket_id = ?', (row['ticket_id'],)).fetchone()
            _event(con, proposal_id, 'execution_repeated', row['revision'], ticket_id=row['ticket_id'])
            return {'outcome': 'already_executed', 'proposal_id': proposal_id, 'ticket': dict(ticket)}
        refused = None
        if row['status'] != 'approved':
            refused = ('cancelled' if row['status'] == 'cancelled' else 'not_approved',
                       f"Brouillon {row['status']} : création refusée (approbation explicite requise).")
        elif row['approved_revision'] != row['revision'] or not secrets.compare_digest(
                row['approved_sha256'] or '', content_digest(row['equipment_id'], row['title'], row['description'],
                                                             row['revision'])):
            refused = ('approval_mismatch', 'Le contenu ne correspond plus à la révision approuvée : création refusée.')
        if refused:
            _event(con, proposal_id, 'execution_refused', row['revision'], reason=refused[0])
            # le refus est journalisé (transaction validée), puis signalé
            result = ProposalError(*refused)
        else:
            demo = row['data_label'] == DEMO_LABEL
            ticket_id = _next_ticket_id(con, demo)
            con.execute('INSERT INTO tickets (ticket_id, equipment_id, status, title, description, data_label, '
                        'proposal_id) VALUES (?, ?, ?, ?, ?, ?, ?)', (ticket_id, row['equipment_id'], 'open',
                                                                       row['title'], row['description'],
                                                                       row['data_label'], proposal_id))
            con.execute("UPDATE ticket_proposals SET status = 'executed', ticket_id = ?, updated_at = ? "
                        "WHERE proposal_id = ? AND status = 'approved'", (ticket_id, _now(), proposal_id))
            _event(con, proposal_id, 'executed', row['revision'], ticket_id=ticket_id)
            ticket = con.execute('SELECT ticket_id, equipment_id, status, title, description, data_label, proposal_id '
                                 'FROM tickets WHERE ticket_id = ?', (ticket_id,)).fetchone()
            result = {'outcome': 'created', 'proposal_id': proposal_id, 'ticket': dict(ticket)}
    if isinstance(result, ProposalError):
        raise result
    return result


def counts(path=None) -> dict:
    with closing(connect_readonly(path)) as con:
        out = {t: con.execute(f'SELECT COUNT(*), SUM(data_label = ?) FROM {t}', (DEMO_LABEL,)).fetchone()[:]
               for t in TABLES}
        if con.execute('PRAGMA user_version').fetchone()[0] >= 2:
            out['ticket_proposals'] = con.execute('SELECT COUNT(*), SUM(data_label = ?) FROM ticket_proposals',
                                                  (DEMO_LABEL,)).fetchone()[:]
        return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description='Base locale de maintenance MaintiDoc (SQLite).')
    ap.add_argument('command', choices=('init', 'status'))
    ap.add_argument('--db', help='chemin de la base (défaut : MAINTIDOC_MAINTENANCE_DB ou data/maintenance/maintenance.db)')
    ap.add_argument('--seed-demo', action='store_true', help=f'ajouter les {DEMO_LABEL} (identifiants DEMO-*)')
    a = ap.parse_args(argv)
    try:
        if a.command == 'init':
            p = init_db(a.db)
            print(f'Schéma prêt (version {SCHEMA_VERSION}) : {p}')
            if a.seed_demo:
                for table, r in seed_demo(a.db).items():
                    print(f"  {table} : {r['inserted']} ajouté(s), {r['already_present']} déjà présent(s)"
                          + (f", {r['differing_left_unchanged']} différent(s) laissé(s) inchangé(s)"
                             if r['differing_left_unchanged'] else ''))
                print(f'  Données ajoutées : {DEMO_LABEL} (identifiants {DEMO_PREFIX}*), pas des incidents SAN réels.')
        for table, (total, demo) in counts(a.db).items():
            print(f'{table} : {total} enregistrement(s), dont {demo or 0} {DEMO_LABEL}')
    except DatabaseUnavailable as exc:
        print(f'Erreur : {exc}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
