"""MaintiDoc — tâche 7.2 : sauvegarde / restauration des données de suivi MLflow (volume mlflow_data).

Sauvegarde (MLflow peut rester démarré) : copie cohérente de la base SQLite (API de sauvegarde SQLite, contrôle
d'intégrité), archive des artefacts, manifest SHA-256 → /backups/tracking-<horodatage>/ (.\docker-backups côté hôte).
  docker compose --profile tracking run --rm --no-deps --entrypoint python mlflow docker/backup_tracking.py backup
Restauration (MLflow ARRÊTÉ) : empreintes vérifiées d'abord ; exige --confirm ; l'état courant est DÉPLACÉ dans
/mlflow/.pre-restore-<horodatage>/ (jamais supprimé).
  docker compose --profile tracking stop mlflow
  docker compose --profile tracking run --rm --no-deps --entrypoint python mlflow docker/backup_tracking.py restore /backups/tracking-<horodatage> --confirm
Les données de suivi sont aussi reconstructibles : un nouvel import des évaluations enregistrées suffit.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sqlite3
import sys
import tarfile
from datetime import datetime, timezone
from pathlib import Path

ROOT, OUT = Path('/mlflow'), Path('/backups')


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for block in iter(lambda: f.read(1 << 20), b''):
            h.update(block)
    return h.hexdigest()


def backup() -> int:
    stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    dest = OUT / f'tracking-{stamp}'
    dest.mkdir(parents=True)
    with sqlite3.connect(f'file:{ROOT / "mlflow.db"}?mode=ro', uri=True) as s, sqlite3.connect(dest / 'mlflow.db') as d:
        s.backup(d)
    with sqlite3.connect(dest / 'mlflow.db') as d:
        if d.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
            raise RuntimeError('copie incohérente de mlflow.db')
        runs = d.execute('select count(*) from runs').fetchone()[0]
    with tarfile.open(dest / 'artifacts.tar.gz', 'w:gz') as tar:
        tar.add(ROOT / 'artifacts', arcname='artifacts')
    files = {p.name: {'sha256': sha256(p), 'bytes': p.stat().st_size} for p in sorted(dest.iterdir())}
    (dest / 'manifest.json').write_text(json.dumps({'created_at': stamp, 'runs': runs, 'files': files}, indent=1),
                                        encoding='utf-8')
    print(json.dumps({'backup': str(dest), 'runs': runs, 'files': list(files)}))
    return 0


def restore(src: Path, confirm: bool) -> int:
    manifest = json.loads((src / 'manifest.json').read_text(encoding='utf-8'))
    bad = [n for n, m in manifest['files'].items() if sha256(src / n) != m['sha256']]
    if bad:
        print(f'Sauvegarde altérée : {bad}', file=sys.stderr)
        return 2
    if not confirm:
        print('Vérification OK. Rien restauré : relancer avec --confirm (MLflow arrêté).')
        return 0
    current = [p for p in (ROOT / 'mlflow.db', ROOT / 'artifacts') if p.exists()]
    if current:
        aside = ROOT / f".pre-restore-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}"
        aside.mkdir()
        for p in current:
            shutil.move(str(p), aside / p.name)
        print(f'État courant déplacé dans {aside}')
    shutil.copy2(src / 'mlflow.db', ROOT / 'mlflow.db')
    with tarfile.open(src / 'artifacts.tar.gz') as tar:
        tar.extractall(ROOT, filter='data')
    print(f"Restauration terminée ({manifest['runs']} exécution(s)).")
    return 0


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('action', choices=['backup', 'restore'])
    ap.add_argument('source', nargs='?', type=Path)
    ap.add_argument('--confirm', action='store_true')
    a = ap.parse_args()
    sys.exit(backup() if a.action == 'backup' else restore(a.source, a.confirm))
