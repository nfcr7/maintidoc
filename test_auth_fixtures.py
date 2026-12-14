"""MaintiDoc — comptes de test JETABLES pour les suites de vérification (tâche 5.1).

- La base des comptes est un fichier temporaire (MAINTIDOC_AUTH_DB) : jamais data/auth/auth.db. Refus explicite si
  la configuration désigne la base réelle.
- Mots de passe aléatoires générés à l'exécution, jamais écrits sur disque ni affichés.
- Tâche 5.2 : la base des politiques d'accès aux documents est AUSSI jetable (MAINTIDOC_POLICY_DB, même dossier
  temporaire) ; refus si elle désigne la base réelle. Les droits des documents de test sont accordés explicitement.
  Tâche 5.3 : elle est initialisée explicitement (doc_access.initialize), comme une première installation.
- La connexion passe par le VRAI auth.login (Argon2id, sessions hachées) : l'authentification n'est jamais
  désactivée pour faire passer un test.
"""
from __future__ import annotations

import os
import secrets
import tempfile
from pathlib import Path

import auth
import doc_access


def use_disposable_auth_db() -> Path:
    path = Path(tempfile.mkdtemp(prefix='maintidoc_auth_')) / 'auth_test.db'
    os.environ['MAINTIDOC_AUTH_DB'] = str(path)
    os.environ['MAINTIDOC_POLICY_DB'] = str(path.with_name('policies_test.db'))
    assert auth.auth_db_path() == path.resolve() != auth.DEFAULT_AUTH_DB.resolve()
    assert doc_access.policy_db_path() != doc_access.DEFAULT_POLICY_DB.resolve()
    # Tâche 5.3 : l'API n'initialise plus rien au démarrage ; la commande explicite de première installation est
    # exécutée ici, sur la base jetable seulement.
    doc_access.initialize()
    return path


def grant(document_id: str, roles=('reader', 'technician'), actor: str = 'test-fixture'):
    """Politique EXPLICITE dans la base jetable (jamais la base réelle)."""
    if doc_access.policy_db_path() == doc_access.DEFAULT_POLICY_DB.resolve():
        raise RuntimeError('Refus : politiques de test interdites dans la base réelle.')
    return doc_access.set_roles(actor, document_id, list(roles))


def make_user(role: str, username: str | None = None) -> dict:
    """Compte jetable ; renvoie {username, password, user}. Le mot de passe ne quitte pas la mémoire du test."""
    if auth.auth_db_path() == auth.DEFAULT_AUTH_DB.resolve():
        raise RuntimeError('Refus : comptes de test interdits dans la base des comptes réelle.')
    username = username or f'test-{role}-{secrets.token_hex(3)}'
    password = secrets.token_urlsafe(18)
    return {'username': username, 'password': password, 'user': auth.create_user(username, password, role)}


def bearer(account: dict) -> dict:
    """En-tête d'une nouvelle session ouverte par le vrai auth.login."""
    return {'Authorization': f"Bearer {auth.login(account['username'], account['password'])['token']}"}
