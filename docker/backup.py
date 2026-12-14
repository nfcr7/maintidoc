"""MaintiDoc — sauvegarde cohérente du déploiement Docker (tâche 7.1).

Écrit /backups/<horodatage>/ (dossier docker-backups/ du projet côté hôte) :
- bases SQLite (comptes, politiques, maintenance) par l'API de sauvegarde SQLite (copie cohérente à chaud) ;
- documents/ (PDF, images, registre de versions) en archive tar.gz ;
- un instantané Qdrant par collection (API snapshots), téléchargé puis SUPPRIMÉ du serveur ;
- tâche 7.2 : journal opérationnel (MAINTIDOC_OPS_LOG_DIR) en ops_logs.tar.gz s'il existe (aucun contenu de requête) ;
- manifest.json (empreintes SHA-256, comptages). Aucun secret, aucun cache de modèle.
À lancer de préférence sans question ni téléversement en cours :
  docker compose exec backend python docker/backup.py
"""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import sys
import tarfile
from datetime import datetime, timezone
from pathlib import Path

import httpx

DATA = Path(os.environ.get('MAINTIDOC_DATA_DIR', '/app/data'))
OUT = Path(os.environ.get('MAINTIDOC_BACKUP_DIR', '/backups'))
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
    stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    dest = OUT / stamp
    dest.mkdir(parents=True)
    manifest = {'created_at': stamp, 'files': {}, 'databases': {}, 'collections': {}}
    for rel in DBS:
        src = DATA / rel
        if not src.is_file():
            manifest['databases'][rel] = 'absente'
            continue
        out = dest / 'db' / rel
        out.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(f'file:{src.as_posix()}?mode=ro', uri=True) as s, sqlite3.connect(out) as d:
            s.backup(d)
        with sqlite3.connect(out) as d:
            if d.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
                raise RuntimeError(f'copie incohérente : {rel}')
        manifest['databases'][rel] = 'ok'
    with tarfile.open(dest / 'documents.tar.gz', 'w:gz') as tar:
        tar.add(DATA / 'documents', arcname='documents')
    if OPS.is_dir() and any(OPS.iterdir()):   # tâche 7.2 : journal opérationnel (comptes, durées ; aucun texte)
        with tarfile.open(dest / 'ops_logs.tar.gz', 'w:gz') as tar:
            tar.add(OPS, arcname='ops')
        manifest['ops_logs'] = 'ok'
    with httpx.Client(base_url=QDRANT, timeout=600) as q:
        for col in [c['name'] for c in q.get('/collections').raise_for_status().json()['result']['collections']]:
            snap = q.post(f'/collections/{col}/snapshots', params={'wait': 'true'}).raise_for_status().json()['result']
            name, target = snap['name'], dest / 'qdrant' / f'{col}.snapshot'
            target.parent.mkdir(parents=True, exist_ok=True)
            try:
                with q.stream('GET', f'/collections/{col}/snapshots/{name}') as r, open(target, 'wb') as f:
                    r.raise_for_status()
                    for chunk in r.iter_bytes():
                        f.write(chunk)
                points = q.post(f'/collections/{col}/points/count', json={'exact': True}).json()['result']['count']
            finally:   # l'instantané ne reste pas dans le stockage Qdrant
                q.delete(f'/collections/{col}/snapshots/{name}')
            manifest['collections'][col] = {'points': points}
    for p in sorted(dest.rglob('*')):
        if p.is_file():
            manifest['files'][p.relative_to(dest).as_posix()] = {'sha256': sha256(p), 'bytes': p.stat().st_size}
    (dest / 'manifest.json').write_text(json.dumps(manifest, indent=1), encoding='utf-8')
    print(json.dumps({'backup': str(dest), 'databases': manifest['databases'], 'collections': manifest['collections'],
                      'files': len(manifest['files'])}, indent=1))
    return 0


if __name__ == '__main__':
    sys.exit(main())
