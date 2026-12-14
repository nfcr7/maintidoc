"""MaintiDoc — droits d'accès par document (tâche 5.2), avec les rôles fixes existants (auth.ROLES).

Stockage : base SQLite DÉDIÉE (MAINTIDOC_POLICY_DB, sinon data/auth/document_policies.db), distincte de la base
des comptes et de la base de maintenance. Une politique est indexée par document_id SEULEMENT : elle ne dépend
d'aucune version (empreinte PDF), donc un remplacement de document la conserve. Aucun champ d'accès n'est ajouté
aux points Qdrant, aucun embedding n'est modifié.

Règles (appliquées par can_access, seule fonction de décision) :
- admin : tous les documents enregistrés, et gestion des politiques ;
- reader, technician : appartenance EXPLICITE à la liste des rôles autorisés du document ; technician n'hérite
  pas de reader ;
- document sans politique : administrateurs seulement.

Initialisation (initialize, idempotente) : SAN-MAN-001 → reader + technician, UNE seule fois. Un marqueur
enregistre qu'elle a eu lieu ; une politique existante n'est jamais écrasée, et une révocation ultérieure n'est
jamais restaurée par une nouvelle initialisation. Les autres documents (TEST-INJECTION-001…) restent sans
politique, donc réservés aux administrateurs.

Tâche 5.3 : l'initialisation n'est PLUS faite au démarrage de l'API ; elle reste une commande explicite de
configuration (machine de confiance). Base absente, illisible ou jamais initialisée : PolicyStoreError avec un
message de reprise ; l'API refuse alors l'accès à TOUS les documents (administrateurs compris), jamais d'accès par
défaut et jamais de recréation silencieuse des droits.

Audit : chaque modification enregistre l'identifiant de l'acteur, le document, l'ancienne et la nouvelle liste
(jamais de jeton).

CLI (machine de confiance) :
  python doc_access.py init     (première installation SEULEMENT ; idempotente, jamais automatique)
  python doc_access.py check    (état de la base des politiques)
  python doc_access.py list     (politiques enregistrées)
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import sys
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parent
DEFAULT_POLICY_DB = PROJECT_DIR / 'data' / 'auth' / 'document_policies.db'
POLICY_ROLES = ('reader', 'technician')          # rôles attribuables ; admin a toujours accès
ADMIN_ROLE = 'admin'
DOCUMENT_ID_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$')
SEED = {'SAN-MAN-001': ('reader', 'technician')}   # disponibilité existante préservée (initialisation unique)
SEED_MARKER = 'seed:v1'
SCHEMA = """
CREATE TABLE IF NOT EXISTS document_policies (
    document_id   TEXT PRIMARY KEY,
    allowed_roles TEXT NOT NULL,           -- liste JSON triée, sous-ensemble de POLICY_ROLES (peut être vide)
    updated_at    TEXT NOT NULL,
    updated_by    TEXT NOT NULL            -- identifiant utilisateur de l'acteur, ou « initialisation »
);
CREATE TABLE IF NOT EXISTS policy_events (
    event_id      INTEGER PRIMARY KEY AUTOINCREMENT,
    at            TEXT NOT NULL,
    actor_user_id TEXT NOT NULL,
    document_id   TEXT NOT NULL,
    old_roles     TEXT,                    -- NULL : aucune politique (administrateurs seulement)
    new_roles     TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS policy_meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


RECOVERY = ('Base des politiques d’accès absente, illisible ou non initialisée : aucun document n’est accessible '
            '(administrateurs compris). Reprise : restaurez la sauvegarde de data/auth/document_policies.db '
            '(MAINTIDOC_POLICY_DB) ; s’il s’agit d’une PREMIÈRE installation seulement, lancez '
            '« python doc_access.py init » puis accordez les autres droits par l’administration.')


class PolicyStoreError(RuntimeError):
    """code : missing, corrupt, uninitialized. Message de reprise explicite."""

    def __init__(self, code: str, detail: str = ''):
        super().__init__(f'{RECOVERY} ({code}{": " + detail if detail else ""})')
        self.code = code


class PolicyError(ValueError):
    """code : invalid_document, invalid_roles."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def policy_db_path(path=None) -> Path:
    return Path(path or os.environ.get('MAINTIDOC_POLICY_DB') or DEFAULT_POLICY_DB).resolve()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


@contextmanager
def _db(path=None, *, create=False):
    """create=True : SEULEMENT pour initialize() (commande explicite). Sinon la base doit exister, être lisible
    et porter le marqueur d'initialisation ; elle n'est jamais créée ni complétée implicitement."""
    p = policy_db_path(path)
    if not create and not p.is_file():
        raise PolicyStoreError('missing', str(p))
    if create:
        p.parent.mkdir(parents=True, exist_ok=True)
    try:
        con = sqlite3.connect(p if create else f'file:{p.as_posix()}?mode=rw', timeout=15, isolation_level=None,
                              uri=not create)
    except sqlite3.Error as exc:
        raise PolicyStoreError('corrupt', type(exc).__name__) from None
    try:
        try:
            con.row_factory = sqlite3.Row
            if create:
                con.executescript(SCHEMA)
            elif not con.execute('SELECT 1 FROM policy_meta WHERE key = ?', (SEED_MARKER,)).fetchone():
                raise PolicyStoreError('uninitialized', str(p))
            con.execute('BEGIN IMMEDIATE')
        except sqlite3.Error as exc:   # fichier altéré, schéma absent…
            raise PolicyStoreError('corrupt', type(exc).__name__) from None
        try:
            yield con
        except BaseException:
            con.execute('ROLLBACK')
            raise
        con.execute('COMMIT')
    finally:
        con.close()


def check_store(*, path=None) -> dict:
    """État de la base (lecture seule) ; PolicyStoreError si inutilisable."""
    with _db(path) as con:
        n = con.execute('SELECT COUNT(*) FROM document_policies').fetchone()[0]
    return {'path': str(policy_db_path(path)), 'policies': n, 'initialized': True}


def validate_document_id(document_id) -> str:
    if not isinstance(document_id, str) or not DOCUMENT_ID_RE.fullmatch(document_id):
        raise PolicyError('invalid_document', 'Identifiant de document invalide.')
    return document_id


def normalize_roles(roles) -> list[str]:
    """Liste triée sans doublon ; refuse tout rôle hors POLICY_ROLES (admin compris : il a toujours accès)."""
    if not isinstance(roles, (list, tuple, set)) or not all(isinstance(r, str) for r in roles):
        raise PolicyError('invalid_roles', 'Rôles : liste de chaînes attendue.')
    bad = sorted(set(roles) - set(POLICY_ROLES))
    if bad:
        raise PolicyError('invalid_roles', f"Rôle(s) non attribuable(s) : {', '.join(bad)} "
                                           f"(valeurs permises : {', '.join(POLICY_ROLES)} ; admin a toujours accès).")
    return sorted(set(roles))


def _roles_of(con, document_id) -> list[str] | None:
    row = con.execute('SELECT allowed_roles FROM document_policies WHERE document_id = ?', (document_id,)).fetchone()
    return None if row is None else json.loads(row['allowed_roles'])


def get_roles(document_id: str, *, path=None) -> list[str] | None:
    """Rôles autorisés (hors admin), ou None si le document n'a pas de politique (administrateurs seulement)."""
    with _db(path) as con:
        return _roles_of(con, document_id)


def policies(*, path=None) -> dict[str, dict]:
    with _db(path) as con:
        return {r['document_id']: {'allowed_roles': json.loads(r['allowed_roles']), 'updated_at': r['updated_at'],
                                   'updated_by': r['updated_by']}
                for r in con.execute('SELECT * FROM document_policies ORDER BY document_id')}


def events(*, document_id: str | None = None, path=None) -> list[dict]:
    with _db(path) as con:
        rows = con.execute('SELECT * FROM policy_events' + (' WHERE document_id = ?' if document_id else '')
                           + ' ORDER BY event_id', (document_id,) if document_id else ()).fetchall()
    return [{**dict(r), 'old_roles': None if r['old_roles'] is None else json.loads(r['old_roles']),
             'new_roles': json.loads(r['new_roles'])} for r in rows]


def set_roles(actor_user_id: str, document_id: str, roles, *, path=None) -> tuple[list[str] | None, list[str]]:
    """Remplace la liste des rôles autorisés (transaction unique) et journalise (acteur, document, ancien, nouveau).
    Renvoie (ancienne liste ou None, nouvelle liste). L'appelant vérifie le droit d'administration et
    l'enregistrement du document."""
    validate_document_id(document_id)
    new = normalize_roles(roles)
    if not isinstance(actor_user_id, str) or not actor_user_id:
        raise PolicyError('invalid_actor', 'Acteur inconnu.')
    with _db(path) as con:
        old = _roles_of(con, document_id)
        con.execute('INSERT INTO document_policies (document_id, allowed_roles, updated_at, updated_by) '
                    'VALUES (?, ?, ?, ?) ON CONFLICT(document_id) DO UPDATE SET allowed_roles = excluded.allowed_roles, '
                    'updated_at = excluded.updated_at, updated_by = excluded.updated_by',
                    (document_id, json.dumps(new), _now(), actor_user_id))
        con.execute('INSERT INTO policy_events (at, actor_user_id, document_id, old_roles, new_roles) '
                    'VALUES (?, ?, ?, ?, ?)', (_now(), actor_user_id, document_id,
                                              None if old is None else json.dumps(old), json.dumps(new)))
    return old, new


def initialize(*, path=None) -> dict:
    """Initialisation UNIQUE des politiques par défaut (SEED). Idempotente : marqueur enregistré ; une politique
    existante n'est jamais écrasée ; une révocation ultérieure n'est jamais restaurée. Commande EXPLICITE de
    configuration : jamais appelée au démarrage de l'API. Une base existante illisible n'est jamais écrasée."""
    with _db(path, create=True) as con:
        if con.execute('SELECT 1 FROM policy_meta WHERE key = ?', (SEED_MARKER,)).fetchone():
            return {'performed': False, 'applied': [], 'kept': []}
        applied, kept = [], []
        for document_id, roles in SEED.items():
            if _roles_of(con, document_id) is not None:
                kept.append(document_id)   # politique déjà présente : jamais écrasée
                continue
            new = normalize_roles(roles)
            con.execute('INSERT INTO document_policies VALUES (?, ?, ?, ?)',
                        (document_id, json.dumps(new), _now(), 'initialisation'))
            con.execute('INSERT INTO policy_events (at, actor_user_id, document_id, old_roles, new_roles) '
                        'VALUES (?, ?, ?, NULL, ?)', (_now(), 'initialisation', document_id, json.dumps(new)))
            applied.append(document_id)
        con.execute('INSERT INTO policy_meta VALUES (?, ?)', (SEED_MARKER, _now()))
        return {'performed': True, 'applied': applied, 'kept': kept}


def can_access(user: dict, document_id: str, *, path=None) -> bool:
    """SEULE règle de décision. `user` vient d'auth.resolve (compte actif, rôle relu en base) : jamais d'un
    champ client ni du modèle. Identifiant invalide ou rôle inconnu : refus."""
    role = (user or {}).get('role')
    if not isinstance(document_id, str) or not DOCUMENT_ID_RE.fullmatch(document_id) or not (user or {}).get('active'):
        return False
    roles = get_roles(document_id, path=path)   # base inutilisable : PolicyStoreError, pour TOUS les rôles
    if role == ADMIN_ROLE:
        return True
    if role not in POLICY_ROLES:
        return False
    return roles is not None and role in roles


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description='Politiques d’accès aux documents MaintiDoc (machine de confiance).')
    sub = ap.add_subparsers(dest='cmd', required=True)
    sub.add_parser('init')
    sub.add_parser('check')
    sub.add_parser('list')
    a = ap.parse_args(argv)
    try:
        return _run(a)
    except PolicyStoreError as exc:
        print(f'Erreur : {exc}', file=sys.stderr)
        return 1


def _run(a) -> int:
    if a.cmd == 'check':
        st = check_store()
        print(f"Base des politiques utilisable : {st['policies']} politique(s) enregistrée(s).")
    elif a.cmd == 'init':
        out = initialize()
        print('Initialisation ' + ('effectuée' if out['performed'] else 'déjà faite auparavant : rien modifié')
              + (f" ; politiques créées : {', '.join(out['applied'])}" if out['applied'] else '')
              + (f" ; politiques existantes conservées : {', '.join(out['kept'])}" if out['kept'] else '') + '.')
    else:
        pol = policies()
        for doc, p in pol.items():
            print(f"{doc:<28} {', '.join(p['allowed_roles']) or '(aucun rôle : administrateurs seulement)':<40} "
                  f"{p['updated_at']}  par {p['updated_by']}")
        if not pol:
            print('Aucune politique : tous les documents sont réservés aux administrateurs.')
        print('Sans politique = administrateurs seulement.')
    print(f'Base des politiques : {policy_db_path()}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
