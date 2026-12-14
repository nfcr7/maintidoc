"""Vérification de la tâche 1.1 : Qdrant persistant.

Usage : .venv\\Scripts\\python verify_qdrant.py
Seule la collection temporaire TEST_COLLECTION est supprimée à la fin.
Le volume Docker n'est jamais touché (le conteneur est recréé, le volume conservé).
"""
from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path

import httpx
from qdrant_client.models import Distance, PointStruct, VectorParams

from qdrant_store import COLLECTIONS, QDRANT_URL, CollectionConfigError, get_client, init_collections, validate_collection

TEST_COLLECTION = 'maintidoc_tmp_verify_task11'
TEST_VECTOR = [0.5, 0.5, 0.5, 0.5]   # déjà normé : Qdrant normalise les vecteurs en distance cosinus
results: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = '') -> bool:
    results.append((name, ok, detail))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f' — {detail}' if detail else ''))
    return ok


def wait_ready(timeout: int = 60) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            if httpx.get(f'{QDRANT_URL}/readyz', timeout=2).status_code == 200:
                return True
        except httpx.HTTPError:
            pass
        time.sleep(1)
    return False


def read_test_point(client) -> bool:
    pts = client.retrieve(TEST_COLLECTION, ids=[1], with_vectors=True, with_payload=True)
    return (len(pts) == 1 and pts[0].payload == {'synthetic': True}
            and all(abs(a - b) < 1e-6 for a, b in zip(pts[0].vector, TEST_VECTOR)))


def main() -> int:
    if not check('Connexion Qdrant', wait_ready(10), QDRANT_URL):
        print('Démarrez Qdrant : docker compose up -d')
        return 1
    client = get_client()
    try:
        first = init_collections(client)
        check('Initialisation n°1', True, f'créées={first}')
        second = init_collections(client)
        check('Initialisation n°2 (répétable)', not any(second.values()), f'créées={second}')
        for name, dim in COLLECTIONS.items():
            try:
                validate_collection(client, name, dim)
                check(f'Configuration {name}', True, f'size={dim}, cosine')
            except CollectionConfigError as exc:
                check(f'Configuration {name}', False, str(exc))

        if client.collection_exists(TEST_COLLECTION):   # reste d'une exécution interrompue
            client.delete_collection(TEST_COLLECTION)
        client.create_collection(TEST_COLLECTION, vectors_config=VectorParams(size=4, distance=Distance.COSINE))
        try:
            validate_collection(client, TEST_COLLECTION, 8)
            check('Détection d’un écart de dimension', False, 'aucune erreur levée')
        except CollectionConfigError:
            check('Détection d’un écart de dimension', True, 'CollectionConfigError levée')
        client.upsert(TEST_COLLECTION, points=[PointStruct(id=1, vector=TEST_VECTOR, payload={'synthetic': True})], wait=True)
        check('Écriture/lecture point synthétique', read_test_point(client))

        print('Recréation du conteneur Qdrant (volume conservé)…')
        proc = subprocess.run(['docker', 'compose', 'up', '-d', '--force-recreate', 'qdrant'],
                              cwd=Path(__file__).resolve().parent, capture_output=True, text=True)
        if check('Redémarrage Qdrant', proc.returncode == 0 and wait_ready(), proc.stderr.strip()[-300:]):
            client = get_client()
            check('Point synthétique conservé après redémarrage', read_test_point(client))
            check('Collections conservées après redémarrage',
                  all(client.collection_exists(n) for n in COLLECTIONS))
    finally:
        try:
            if client.collection_exists(TEST_COLLECTION):
                client.delete_collection(TEST_COLLECTION)
            check('Nettoyage collection temporaire', not client.collection_exists(TEST_COLLECTION), TEST_COLLECTION)
        except Exception as exc:
            check('Nettoyage collection temporaire', False, f'{type(exc).__name__}: {exc}')

    failed = [r for r in results if not r[1]]
    print(f"\n{len(results) - len(failed)} réussis, {len(failed)} échoués")
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(main())
