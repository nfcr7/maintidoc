"""MaintiDoc — version courante de chaque document (tâche 1.4).

data/documents/<document_id>/current.json est la SEULE source de vérité de la
version courante. Il est écrit de façon atomique (fichier temporaire + os.replace).
Champ « state » = reindexing : réindexation sur place en cours ou interrompue
(lecture refusée) ; « revision » change à chaque écriture de current.json.
Le champ « status » de chaque <version>/source.json est informatif
(indexing / current / superseded) : il ne rend jamais une version courante.
"""
from __future__ import annotations

import json
import os
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parent
DOCUMENTS_DIR = PROJECT_DIR / 'data' / 'documents'


class VersionError(RuntimeError):
    """État de version incohérent, verrou actif ou remplacement non autorisé."""


def document_dir(document_id: str) -> Path:
    return DOCUMENTS_DIR / document_id


def version_dir(document_id: str, doc_sha: str) -> Path:
    return document_dir(document_id) / doc_sha[:16]


def write_json_atomic(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f'.{path.name}.{os.getpid()}.tmp')
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def read_current(document_id: str) -> dict | None:
    path = document_dir(document_id) / 'current.json'
    if not path.exists():
        return None
    data = json.loads(path.read_text(encoding='utf-8'))
    if data.get('document_id') != document_id or len(data.get('document_sha256', '')) != 64:
        raise VersionError(f'{path} est invalide : corrigez-le manuellement.')
    return data


def set_current(document_id: str, doc_sha: str, source_filename: str, ingest_config: str,
                counts: dict, pending_cleanup: list[str]) -> dict:
    previous = read_current(document_id)
    history = list((previous or {}).get('history', []))
    if previous and previous['document_sha256'] != doc_sha:
        history.append({'document_sha256': previous['document_sha256'],
                        'source_filename': previous.get('source_filename'),
                        'superseded_at': datetime.now(timezone.utc).isoformat()})
    data = {'document_id': document_id, 'document_sha256': doc_sha, 'source_filename': source_filename,
            'ingest_config': ingest_config, 'counts': counts,
            'activated_at': (previous or {}).get('activated_at') if previous and previous['document_sha256'] == doc_sha
            else datetime.now(timezone.utc).isoformat(),
            'pending_cleanup': sorted(set(pending_cleanup)), 'history': history,
            'revision': (previous or {}).get('revision', 0) + 1}   # sans « state » : version validée, lisible
    write_json_atomic(document_dir(document_id) / 'current.json', data)
    return data


def mark_reindexing(document_id: str, doc_sha: str) -> None:
    """Avant toute écriture sur les points de la version COURANTE (réindexation sur place, même PDF) :
    state=reindexing et nouvelle révision. Les lecteurs refusent le document jusqu'à ce qu'une ingestion
    réussie (set_current) efface cet état ; une interruption le laisse donc refusé. Appelé sous document_lock."""
    data = read_current(document_id)
    if not data or data['document_sha256'] != doc_sha:
        return   # nouvelle version : écrite à côté, la version courante n'est pas touchée
    data.update(state='reindexing', revision=data.get('revision', 0) + 1,
                reindex_started_at=datetime.now(timezone.utc).isoformat())
    write_json_atomic(document_dir(document_id) / 'current.json', data)


def set_version_status(document_id: str, doc_sha: str, status: str) -> None:
    path = version_dir(document_id, doc_sha) / 'source.json'
    if path.exists():
        data = json.loads(path.read_text(encoding='utf-8'))
        data['status'] = status
        write_json_atomic(path, data)


def find_superseding(doc_sha: str) -> tuple[str, str] | None:
    """(document_id, sha courant) si doc_sha figure dans l'historique d'un document."""
    for path in DOCUMENTS_DIR.glob('*/current.json'):
        data = json.loads(path.read_text(encoding='utf-8'))
        if any(h['document_sha256'] == doc_sha for h in data.get('history', [])):
            return data['document_id'], data['document_sha256']
    return None


@contextmanager
def document_lock(document_id: str):
    """Empêche deux ingestions simultanées du même document."""
    path = document_dir(document_id) / '.ingest.lock'
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        raise VersionError(f'Ingestion déjà en cours pour {document_id} ({path}). Si aucun processus '
                           f'ne tourne (arrêt brutal), supprimez ce fichier puis relancez.') from None
    try:
        os.write(fd, f'pid={os.getpid()} started={time.time():.0f}\n'.encode())
        os.close(fd)
        yield
    finally:
        path.unlink(missing_ok=True)
