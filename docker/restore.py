"""MaintiDoc — restauration d'une sauvegarde docker/backup.py (tâche 7.1).

Vérifie d'abord les empreintes du manifest. Restaure dans /app/data (bases, documents) et dans Qdrant (instantanés,
priorité « snapshot »). Opération DESTRUCTIVE pour l'état courant : exige --confirm ; si la cible contient déjà des
données, exige en plus --replace-existing et déplace d'abord l'état courant dans /app/data/.pre-restore-<horodatage>/
(jamais supprimé). Les collections Qdrant restaurées remplacent les collections de même nom.
Backend ARRÊTÉ (aucune requête en cours) :
  docker compose stop backend frontend
  docker compose run --rm backend python docker/restore.py /backups/<horodatage> --confirm [--replace-existing]
  docker compose up -d
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sys
import tarfile
from datetime import datetime, timezone
from pathlib import Path

import httpx

DATA = Path(os.environ.get('MAINTIDOC_DATA_DIR', '/app/data'))
QDRANT = os.environ.get('QDRANT_URL', 'http://qdrant:6333').rstrip('/')
OPS = Path(os.environ.get('MAINTIDOC_OPS_LOG_DIR') or '/nonexistent')
DBS = ('auth/auth.db', 'auth/document_policies.db', 'maintenance/maintenance.db')


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for block in iter(lambda: f.read(1 << 20), b''):
            h.update(block)
    return h.hexdigest()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('backup', type=Path)
    ap.add_argument('--confirm', action='store_true')
    ap.add_argument('--replace-existing', action='store_true')
    a = ap.parse_args()
    src = a.backup
    manifest = json.loads((src / 'manifest.json').read_text(encoding='utf-8'))
    bad = [rel for rel, m in manifest['files'].items() if sha256(src / rel) != m['sha256']]
    if bad:
        print(f'Sauvegarde altérée : {bad}', file=sys.stderr)
        return 2
    if not a.confirm:
        print('Vérification OK. Rien restauré : relancer avec --confirm.')
        return 0
    existing = [p for p in (DATA / 'documents', DATA / 'auth', DATA / 'maintenance') if p.exists() and any(p.iterdir())]
    if existing and not a.replace_existing:
        print('Refus : la cible contient déjà des données ; ajouter --replace-existing (l’état courant sera déplacé, '
              'pas supprimé).', file=sys.stderr)
        return 3
    if existing:
        aside = DATA / f".pre-restore-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}"
        aside.mkdir()
        for p in existing:
            shutil.move(str(p), aside / p.name)
        print(f'État courant déplacé dans {aside}')
    for rel in DBS:
        if (src / 'db' / rel).is_file():
            (DATA / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src / 'db' / rel, DATA / rel)
    with tarfile.open(src / 'documents.tar.gz') as tar:
        tar.extractall(DATA, filter='data')
    (DATA / 'uploads' / 'tmp').mkdir(parents=True, exist_ok=True)
    if (src / 'ops_logs.tar.gz').is_file():   # tâche 7.2 : seulement si le journal courant est vide (jamais écrasé)
        if OPS.is_dir() and not any(OPS.iterdir()):
            with tarfile.open(src / 'ops_logs.tar.gz') as tar:
                for m in tar.getmembers():
                    if m.isfile() and m.name.startswith('ops/'):
                        m.name = m.name[4:]
                        tar.extract(m, OPS, filter='data')
            print('Journal opérationnel restauré.')
        else:
            print('Journal opérationnel courant conservé (non vide ou absent) : ops_logs.tar.gz non restauré.')
    with httpx.Client(base_url=QDRANT, timeout=600) as q:
        for snap in sorted((src / 'qdrant').glob('*.snapshot')):
            col = snap.stem
            with open(snap, 'rb') as f:
                q.post(f'/collections/{col}/snapshots/upload', params={'priority': 'snapshot', 'wait': 'true'},
                       files={'snapshot': (snap.name, f)}).raise_for_status()
            n = q.post(f'/collections/{col}/points/count', json={'exact': True}).json()['result']['count']
            expected = manifest['collections'].get(col, {}).get('points')
            print(f'Qdrant {col} : {n} points (attendu {expected})')
            if expected is not None and n != expected:
                return 4
    print('Restauration terminée.')
    return 0


if __name__ == '__main__':
    sys.exit(main())
