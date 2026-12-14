"""MaintiDoc — authentification locale et rôles fixes (tâche 5.1).

Stockage : base SQLite DÉDIÉE (MAINTIDOC_AUTH_DB, sinon data/auth/auth.db), distincte de la base de maintenance :
le serveur MCP (qui lit la base de maintenance) n'a jamais accès aux comptes ni aux sessions.

- Comptes : identifiant stable (usr_<hex>), nom d'utilisateur unique (insensible à la casse), rôle fixe, actif /
  désactivé. Mot de passe : Argon2id (argon2-cffi, paramètres par défaut RFC 9106), jamais stocké ni affiché en
  clair. Aucun compte par défaut, aucune inscription publique : comptes créés par la CLI d'administration locale.
- Sessions : jeton porteur opaque aléatoire (256 bits) ; seule son empreinte SHA-256 est stockée. Expiration
  configurable (MAINTIDOC_SESSION_TTL_MINUTES, défaut 480). Révocation à la déconnexion, à la réinitialisation du
  mot de passe et à la désactivation du compte. Le rôle et l'état actif sont relus à CHAQUE requête : un
  changement de rôle s'applique à la requête suivante.
- Connexion : erreur générique unique ; vérification Argon2 même pour un compte inconnu (temps comparable) ;
  limitation bornée des échecs par nom d'utilisateur et par client (fenêtre glissante, mémoire bornée).
- Rien n'est journalisé de sensible : ni mot de passe, ni jeton, ni en-tête Authorization.

CLI (machine de confiance, saisie MASQUÉE et interactive du mot de passe, jamais en argument) :
  python auth.py create-user <nom> --role reader|technician|admin
  python auth.py set-role <nom> <rôle>
  python auth.py disable <nom>          (révoque ses sessions)
  python auth.py enable <nom>
  python auth.py reset-password <nom>   (révoque ses sessions)
  python auth.py list
"""
from __future__ import annotations

import argparse
import getpass
import hashlib
import os
import re
import secrets
import sqlite3
import sys
import threading
import time
from collections import OrderedDict, deque
from contextlib import closing, contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

PROJECT_DIR = Path(__file__).resolve().parent
DEFAULT_AUTH_DB = PROJECT_DIR / 'data' / 'auth' / 'auth.db'
ROLES = ('reader', 'technician', 'admin')
PERMISSIONS = {
    'reader': {'documents.read', 'query', 'maintenance.read'},
    'technician': {'documents.read', 'query', 'maintenance.read', 'proposals.manage'},
    'admin': {'documents.read', 'query', 'maintenance.read', 'proposals.manage', 'accounts.admin', 'policies.manage',
              'documents.ingest'},
}
USERNAME_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]{2,63}$')
MIN_PASSWORD, MAX_PASSWORD = 12, 256
DEFAULT_TTL_MINUTES = 480
GENERIC_LOGIN_ERROR = 'Identifiant ou mot de passe incorrect.'
SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    user_id             TEXT PRIMARY KEY,
    username            TEXT NOT NULL UNIQUE COLLATE NOCASE,
    password_hash       TEXT NOT NULL,
    role                TEXT NOT NULL CHECK (role IN ('reader', 'technician', 'admin')),
    active              INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
    created_at          TEXT NOT NULL,
    updated_at          TEXT NOT NULL,
    password_changed_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sessions (
    token_sha256 TEXT PRIMARY KEY,
    user_id      TEXT NOT NULL REFERENCES users(user_id),
    created_at   TEXT NOT NULL,
    expires_at   TEXT NOT NULL,
    revoked_at   TEXT,
    revoked_why  TEXT
);
CREATE INDEX IF NOT EXISTS idx_sessions_user ON sessions(user_id);
CREATE TABLE IF NOT EXISTS account_events (
    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
    at       TEXT NOT NULL,
    user_id  TEXT,
    event    TEXT NOT NULL,
    detail   TEXT
);
"""
_HASHER = PasswordHasher()   # Argon2id, paramètres par défaut de la bibliothèque (profil RFC 9106 bas-mémoire)
_DUMMY_HASH = _HASHER.hash(secrets.token_urlsafe(16))   # compte inconnu : même coût de vérification


class AuthError(RuntimeError):
    """code : invalid_credentials, throttled, unauthenticated, forbidden, invalid, exists, not_found."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def auth_db_path(path=None) -> Path:
    return Path(path or os.environ.get('MAINTIDOC_AUTH_DB') or DEFAULT_AUTH_DB).resolve()


def session_ttl() -> timedelta:
    try:
        minutes = int(os.environ.get('MAINTIDOC_SESSION_TTL_MINUTES', DEFAULT_TTL_MINUTES))
    except ValueError:
        minutes = DEFAULT_TTL_MINUTES
    return timedelta(minutes=min(max(minutes, 1), 7 * 24 * 60))


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.isoformat(timespec='seconds')


def token_digest(token: str) -> str:
    return hashlib.sha256(token.encode('utf-8')).hexdigest()


@contextmanager
def _db(path=None, *, create=False):
    p = auth_db_path(path)
    if not p.is_file() and not create:
        raise AuthError('unavailable', 'Base des comptes absente : créez un compte avec « python auth.py create-user ».')
    p.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(p, timeout=15, isolation_level=None)
    try:
        con.row_factory = sqlite3.Row
        con.execute('PRAGMA foreign_keys = ON')
        con.executescript(SCHEMA)
        con.execute('BEGIN IMMEDIATE')
        try:
            yield con
        except BaseException:
            con.execute('ROLLBACK')
            raise
        con.execute('COMMIT')
    finally:
        con.close()


def _event(con, user_id, event, detail=None):
    con.execute('INSERT INTO account_events (at, user_id, event, detail) VALUES (?, ?, ?, ?)',
                (_iso(_now()), user_id, event, detail))


def _check_password(password: str):
    if not isinstance(password, str) or not MIN_PASSWORD <= len(password) <= MAX_PASSWORD:
        raise AuthError('invalid', f'Mot de passe : {MIN_PASSWORD} à {MAX_PASSWORD} caractères.')


def _user(con, username):
    return con.execute('SELECT * FROM users WHERE username = ?', (username,)).fetchone()


def public_user(row) -> dict:
    return {'user_id': row['user_id'], 'username': row['username'], 'role': row['role'], 'active': bool(row['active'])}


# --- Administration (CLI de confiance ; aussi utilisée par les tests sur des bases jetables) ---

def create_user(username: str, password: str, role: str, *, path=None) -> dict:
    if not USERNAME_RE.match(username or ''):
        raise AuthError('invalid', 'Nom d’utilisateur : 3 à 64 caractères (lettres, chiffres, . _ -).')
    if role not in ROLES:
        raise AuthError('invalid', f'Rôle inconnu : {role} ({", ".join(ROLES)}).')
    _check_password(password)
    with _db(path, create=True) as con:
        if _user(con, username):
            raise AuthError('exists', f'Le compte {username} existe déjà.')
        uid, now = 'usr_' + secrets.token_hex(12), _iso(_now())
        con.execute('INSERT INTO users VALUES (?, ?, ?, ?, 1, ?, ?, ?)',
                    (uid, username, _HASHER.hash(password), role, now, now, now))
        _event(con, uid, 'created', f'role={role}')
        return public_user(_user(con, username))


def _revoke_all(con, user_id, why):
    return con.execute('UPDATE sessions SET revoked_at = ?, revoked_why = ? WHERE user_id = ? AND revoked_at IS NULL',
                       (_iso(_now()), why, user_id)).rowcount


def set_role(username: str, role: str, *, path=None) -> dict:
    if role not in ROLES:
        raise AuthError('invalid', f'Rôle inconnu : {role} ({", ".join(ROLES)}).')
    with _db(path) as con:
        row = _user(con, username)
        if row is None:
            raise AuthError('not_found', f'Compte {username} introuvable.')
        con.execute('UPDATE users SET role = ?, updated_at = ? WHERE user_id = ?', (role, _iso(_now()), row['user_id']))
        _event(con, row['user_id'], 'role_changed', f"{row['role']}->{role}")
        return public_user(_user(con, username))


def set_active(username: str, active: bool, *, path=None) -> tuple[dict, int]:
    with _db(path) as con:
        row = _user(con, username)
        if row is None:
            raise AuthError('not_found', f'Compte {username} introuvable.')
        con.execute('UPDATE users SET active = ?, updated_at = ? WHERE user_id = ?',
                    (int(active), _iso(_now()), row['user_id']))
        revoked = 0 if active else _revoke_all(con, row['user_id'], 'disabled')
        _event(con, row['user_id'], 'enabled' if active else 'disabled', f'sessions_revoked={revoked}')
        return public_user(_user(con, username)), revoked


def reset_password(username: str, password: str, *, path=None) -> tuple[dict, int]:
    _check_password(password)
    with _db(path) as con:
        row = _user(con, username)
        if row is None:
            raise AuthError('not_found', f'Compte {username} introuvable.')
        now = _iso(_now())
        con.execute('UPDATE users SET password_hash = ?, password_changed_at = ?, updated_at = ? WHERE user_id = ?',
                    (_HASHER.hash(password), now, now, row['user_id']))
        revoked = _revoke_all(con, row['user_id'], 'password_reset')
        _event(con, row['user_id'], 'password_reset', f'sessions_revoked={revoked}')
        return public_user(_user(con, username)), revoked


def list_users(*, path=None) -> list[dict]:
    with _db(path) as con:
        return [public_user(r) for r in con.execute('SELECT * FROM users ORDER BY username')]


# --- Limitation des échecs de connexion (mémoire bornée, fenêtre glissante) ---

class LoginThrottle:
    def __init__(self, max_failures=5, window_s=300.0, max_keys=10_000):
        self.max_failures, self.window_s, self.max_keys = max_failures, window_s, max_keys
        self._fails: OrderedDict[str, deque] = OrderedDict()
        self._lock = threading.Lock()

    def _recent(self, key, now):
        q = self._fails.get(key)
        while q and now - q[0] > self.window_s:
            q.popleft()
        return q

    def blocked(self, *keys) -> bool:
        now = time.monotonic()
        with self._lock:
            return any((q := self._recent(k, now)) and len(q) >= self.max_failures for k in keys)

    def failure(self, *keys):
        now = time.monotonic()
        with self._lock:
            for k in keys:
                q = self._fails.pop(k, None) or deque(maxlen=self.max_failures)
                q.append(now)
                self._fails[k] = q
                while len(self._fails) > self.max_keys:   # borne : les plus anciennes clés sont oubliées
                    self._fails.popitem(last=False)

    def success(self, *keys):
        with self._lock:
            for k in keys:
                self._fails.pop(k, None)


USER_THROTTLE = LoginThrottle(max_failures=5)      # par nom d'utilisateur : protège chaque compte
CLIENT_THROTTLE = LoginThrottle(max_failures=20)   # par client : borne les essais sur de nombreux comptes


# --- Connexion, sessions ---

def login(username: str, password: str, *, client: str = 'local', path=None) -> dict:
    """Renvoie {token, expires_at, user}. Échec : AuthError générique (invalid_credentials / throttled)."""
    ukey, ckey = f'user:{(username or "").casefold()[:64]}', f'client:{client}'
    if USER_THROTTLE.blocked(ukey) or CLIENT_THROTTLE.blocked(ckey):
        raise AuthError('throttled', 'Trop de tentatives de connexion : réessayez dans quelques minutes.')
    with _db(path, create=True) as con:
        row = _user(con, username) if isinstance(username, str) and len(username) <= 64 else None
        ok = False
        try:
            ok = _HASHER.verify(row['password_hash'] if row else _DUMMY_HASH, password or '') and row is not None
        except (VerifyMismatchError, VerificationError, InvalidHashError):
            ok = False
        if not ok or not row['active']:
            USER_THROTTLE.failure(ukey)
            CLIENT_THROTTLE.failure(ckey)
            if row is not None:   # échec journalisé (validé avant l'erreur ; jamais le mot de passe saisi)
                _event(con, row['user_id'], 'login_failed', 'disabled' if ok else None)
            failed = True
        else:
            failed = False
    if failed:
        raise AuthError('invalid_credentials', GENERIC_LOGIN_ERROR)
    with _db(path) as con:
        row = con.execute('SELECT * FROM users WHERE user_id = ?', (row['user_id'],)).fetchone()
        if row is None or not row['active']:
            raise AuthError('invalid_credentials', GENERIC_LOGIN_ERROR)
        if _HASHER.check_needs_rehash(row['password_hash']):   # paramètres renforcés : nouvelle empreinte
            con.execute('UPDATE users SET password_hash = ? WHERE user_id = ?', (_HASHER.hash(password), row['user_id']))
        token = secrets.token_urlsafe(32)
        now = _now()
        expires = now + session_ttl()
        con.execute('INSERT INTO sessions (token_sha256, user_id, created_at, expires_at) VALUES (?, ?, ?, ?)',
                    (token_digest(token), row['user_id'], _iso(now), _iso(expires)))
        _event(con, row['user_id'], 'login')
        USER_THROTTLE.success(ukey)
        return {'token': token, 'expires_at': _iso(expires), 'user': public_user(row)}


def resolve(token: str | None, *, path=None) -> dict:
    """Utilisateur ACTIF de la session (rôle relu en base). AuthError('unauthenticated') sinon."""
    if not token or not isinstance(token, str) or len(token) > 200:
        raise AuthError('unauthenticated', 'Authentification requise.')
    try:
        with _db(path) as con:
            row = con.execute('SELECT s.expires_at, s.revoked_at, u.* FROM sessions s JOIN users u USING (user_id) '
                              'WHERE s.token_sha256 = ?', (token_digest(token),)).fetchone()
    except AuthError as exc:
        raise AuthError('unauthenticated', 'Authentification requise.') from exc
    if row is None or row['revoked_at'] or not row['active'] \
            or datetime.fromisoformat(row['expires_at']) <= _now():
        raise AuthError('unauthenticated', 'Session invalide, expirée ou révoquée : reconnectez-vous.')
    return {**public_user(row), 'expires_at': row['expires_at'],
            'permissions': sorted(PERMISSIONS[row['role']])}


def require(token: str | None, permission: str, *, path=None) -> dict:
    user = resolve(token, path=path)
    if permission not in PERMISSIONS[user['role']]:
        raise AuthError('forbidden', f"Action non autorisée pour le rôle {user['role']}.")
    return user


def logout(token: str | None, *, path=None) -> bool:
    if not token:
        return False
    with _db(path) as con:
        row = con.execute('SELECT user_id FROM sessions WHERE token_sha256 = ? AND revoked_at IS NULL',
                          (token_digest(token),)).fetchone()
        if row is None:
            return False
        con.execute("UPDATE sessions SET revoked_at = ?, revoked_why = 'logout' WHERE token_sha256 = ?",
                    (_iso(_now()), token_digest(token)))
        _event(con, row['user_id'], 'logout')
        return True


# --- CLI ---

def _ask_password() -> str:
    if not sys.stdin.isatty():
        raise SystemExit('Saisie interactive requise (terminal) : le mot de passe ne se passe jamais en argument.')
    first = getpass.getpass(f'Nouveau mot de passe ({MIN_PASSWORD} caractères minimum, saisie masquée) : ')
    if first != getpass.getpass('Confirmez le mot de passe : '):
        raise SystemExit('Les deux saisies diffèrent : rien n’a été modifié.')
    return first


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description='Administration locale des comptes MaintiDoc (machine de confiance).')
    sub = ap.add_subparsers(dest='cmd', required=True)
    c = sub.add_parser('create-user'); c.add_argument('username'); c.add_argument('--role', required=True, choices=ROLES)
    r = sub.add_parser('set-role'); r.add_argument('username'); r.add_argument('role', choices=ROLES)
    for name in ('disable', 'enable', 'reset-password'):
        sub.add_parser(name).add_argument('username')
    sub.add_parser('list')
    a = ap.parse_args(argv)
    try:
        if a.cmd == 'create-user':
            u = create_user(a.username, _ask_password(), a.role)
            print(f"Compte créé : {u['username']} ({u['role']}), identifiant {u['user_id']}.")
        elif a.cmd == 'set-role':
            u = set_role(a.username, a.role)
            print(f"Rôle de {u['username']} : {u['role']} (appliqué dès la prochaine requête).")
        elif a.cmd in ('disable', 'enable'):
            u, n = set_active(a.username, a.cmd == 'enable')
            print(f"{u['username']} : {'actif' if u['active'] else 'désactivé'}"
                  + (f', {n} session(s) révoquée(s).' if not u['active'] else '.'))
        elif a.cmd == 'reset-password':
            u, n = reset_password(a.username, _ask_password())
            print(f"Mot de passe de {u['username']} réinitialisé ; {n} session(s) révoquée(s).")
        else:
            for u in list_users():
                print(f"{u['user_id']}  {u['username']:<24} {u['role']:<11} {'actif' if u['active'] else 'désactivé'}")
    except AuthError as exc:
        print(f'Erreur : {exc}', file=sys.stderr)
        return 1
    print(f'Base des comptes : {auth_db_path()}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
