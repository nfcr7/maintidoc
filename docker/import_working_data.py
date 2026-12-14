"""MaintiDoc — import UNIQUE des données de travail Windows dans le volume du conteneur (tâche 7.1).

Source : le dossier data/ du projet, monté en LECTURE SEULE sur /import (jamais modifié).
Cible  : /app/data (volume nommé). Refus si la cible contient déjà des comptes, politiques, tickets ou documents :
aucun écrasement, aucune fusion, aucun compte par défaut, aucune politique initialisée.

- Bases SQLite (comptes, politiques, maintenance) : copie COHÉRENTE par l'API de sauvegarde SQLite, puis
  PRAGMA integrity_check sur la copie.
- Documents : arborescence copiée telle quelle (chemins relatifs data/documents/… conservés : les image_path
  enregistrés dans Qdrant restent valides) ; empreinte SHA-256 de chaque source.pdf revérifiée.
- Les vecteurs ne sont pas copiés : le volume Qdrant existant (mantidoc_youssef_qdrant_storage) est réutilisé.
Arrêter d'abord le backend Windows (.venv) pour qu'aucune écriture n'ait lieu pendant l'import.

Usage (PowerShell, depuis le projet) :
  docker compose run --rm --no-deps -v "${PWD}\\data:/import:ro" backend python docker/import_working_data.py
"""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sqlite3
import sys
from pathlib import Path

DBS = ('auth/auth.db', 'auth/document_policies.db', 'maintenance/maintenance.db')


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for block in iter(lambda: f.read(1 << 20), b''):
            h.update(block)
    return h.hexdigest()


def target_in_use(target: Path) -> list[str]:
    used = [rel for rel in DBS if (target / rel).exists()]
    docs = target / 'documents'
    if docs.is_dir() and any(docs.iterdir()):
        used.append('documents/')
    return used


def copy_db(src: Path, dst: Path) -> dict:
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(dst.name + '.partial')
    tmp.unlink(missing_ok=True)
    with sqlite3.connect(f'file:{src.as_posix()}?mode=ro', uri=True) as s, sqlite3.connect(tmp) as d:
        s.backup(d)
    with sqlite3.connect(tmp) as d:
        ok = d.execute('PRAGMA integrity_check').fetchone()[0]
        tables = [r[0] for r in d.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
        counts = {t: d.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0] for t in tables}
    if ok != 'ok':
        tmp.unlink()
        raise RuntimeError(f'{src.name} : integrity_check = {ok}')
    tmp.rename(dst)
    return counts


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--source', type=Path, default=Path('/import'))
    ap.add_argument('--target', type=Path, default=Path('/app/data'))
    a = ap.parse_args()
    src, dst = a.source, a.target
    if not (src / 'documents').is_dir():
        print(f'Source invalide : {src}/documents absent (monter le dossier data/ du projet sur /import).', file=sys.stderr)
        return 2
    used = target_in_use(dst)
    if used:
        print('Refus : la cible contient déjà des données (' + ', '.join(used) + '). Aucun écrasement : restaurer '
              'une sauvegarde (docker/restore.py) ou utiliser un volume vide.', file=sys.stderr)
        return 3
    report = {'databases': {}, 'documents': []}
    for rel in DBS:
        if (src / rel).is_file():
            report['databases'][rel] = copy_db(src / rel, dst / rel)
        else:
            report['databases'][rel] = 'absente de la source (non créée)'
    shutil.copytree(src / 'documents', dst / 'documents', dirs_exist_ok=True)
    for cur in sorted((dst / 'documents').glob('*/current.json')):
        info = json.loads(cur.read_text(encoding='utf-8'))
        doc = cur.parent.name
        pdfs = list(cur.parent.glob('*/source.pdf'))
        ok = all(sha256(p).startswith(p.parent.name) for p in pdfs)
        report['documents'].append({'document_id': doc, 'versions': len(pdfs), 'pdf_sha256_matches_folder': ok,
                                    'current': {k: info.get(k) for k in ('document_sha256', 'ingest_config', 'counts') if k in info}})
        if not ok:
            print(f'ERREUR : empreinte PDF incohérente pour {doc}', file=sys.stderr)
            return 4
    (dst / 'uploads' / 'tmp').mkdir(parents=True, exist_ok=True)
    print(json.dumps(report, ensure_ascii=False, indent=1))
    print('Import terminé. Source inchangée (lecture seule).')
    return 0


if __name__ == '__main__':
    sys.exit(main())
