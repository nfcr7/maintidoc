"""MaintiDoc — préparation UNIQUE du cache de modèles du conteneur (tâche 7.1).

Copie depuis un cache Hugging Face existant (dossier « hub » de l'hôte monté en lecture seule) les dépôts requis,
puis vérifie qu'ils se chargent HORS LIGNE. Téléchargement seulement avec --allow-download (jamais implicite).
Le marqueur .maintidoc_models_ready n'est écrit qu'après vérification : le backend n'active le mode hors ligne
qu'à cette condition.

Requis   : BAAI/bge-m3 (texte), sentence-transformers/clip-ViT-B-32 (images), Qwen/Qwen3-0.6B (tokenizer de
           comptage du repli Ollama).
Facultatif (--with-reranker) : BAAI/bge-reranker-v2-m3 (reranker désactivé par défaut, chargé à la demande).

Usage : docker compose --profile setup run --rm models-init [--with-reranker] [--allow-download]
"""
from __future__ import annotations

import argparse
import os
import shutil
import sys
from pathlib import Path

REQUIRED = ('BAAI/bge-m3', 'sentence-transformers/clip-ViT-B-32', 'Qwen/Qwen3-0.6B')
OPTIONAL = ('BAAI/bge-reranker-v2-m3',)
HF_HOME = Path(os.environ.get('HF_HOME', '/models/huggingface'))
HUB = HF_HOME / 'hub'
MARKER = HF_HOME / '.maintidoc_models_ready'


def folder(repo: str) -> str:
    return 'models--' + repo.replace('/', '--')


def size_mb(path: Path) -> int:
    return int(sum(f.stat().st_size for f in path.rglob('*') if f.is_file()) / 2**20)


def copy_repo(repo: str, source: Path | None) -> str:
    dst = HUB / folder(repo)
    if dst.is_dir() and any(dst.glob('snapshots/*')):
        return f'déjà présent ({size_mb(dst)} Mo)'
    src = source / folder(repo) if source else None
    if src is None or not src.is_dir():
        return 'absent du cache source'
    tmp = dst.with_name(dst.name + '.partial')
    shutil.rmtree(tmp, ignore_errors=True)
    shutil.copytree(src, tmp, symlinks=True)   # liens symboliques HF (Linux) conservés ; copie Windows = fichiers
    tmp.rename(dst)
    return f'copié ({size_mb(dst)} Mo)'


def verify(repo: str) -> None:
    """Chargement HORS LIGNE réel (aucune requête réseau)."""
    os.environ['HF_HUB_OFFLINE'] = '1'
    if repo == 'Qwen/Qwen3-0.6B':
        from transformers import AutoTokenizer
        AutoTokenizer.from_pretrained(repo, local_files_only=True)
    elif repo == 'BAAI/bge-reranker-v2-m3':
        from sentence_transformers import CrossEncoder
        CrossEncoder(repo, device='cpu')
    else:
        from sentence_transformers import SentenceTransformer
        m = SentenceTransformer(repo, device='cpu')
        m.encode(['vérification'], show_progress_bar=False)
        del m


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--source', type=Path, help='dossier « hub » d’un cache Hugging Face existant (lecture seule)')
    ap.add_argument('--with-reranker', action='store_true')
    ap.add_argument('--allow-download', action='store_true', help='télécharger ce qui manque (une seule fois)')
    a = ap.parse_args()
    HUB.mkdir(parents=True, exist_ok=True)
    source = a.source if a.source and a.source.is_dir() and any(a.source.glob('models--*')) else None
    print(f'Cache cible : {HUB} ; source : {source or "aucune"}')
    repos = REQUIRED + (OPTIONAL if a.with_reranker else ())
    missing = []
    for repo in repos:
        state = copy_repo(repo, source)
        if state == 'absent du cache source':
            if a.allow_download:
                from huggingface_hub import snapshot_download
                snapshot_download(repo, cache_dir=str(HUB))
                state = f'téléchargé ({size_mb(HUB / folder(repo))} Mo)'
            else:
                missing.append(repo)
        print(f'  {repo} : {state}')
    if missing:
        print('MANQUANT : ' + ', '.join(missing) + ' — relancer avec --allow-download (téléchargement unique) ou '
              'monter un cache qui les contient (MAINTIDOC_HOST_HF_CACHE).', file=sys.stderr)
        return 1
    for repo in repos:
        verify(repo)
        print(f'  {repo} : chargé hors ligne — OK')
    MARKER.write_text('ok\n', encoding='utf-8')
    print(f'Cache prêt ({size_mb(HUB)} Mo) ; marqueur {MARKER.name} écrit : le backend démarrera hors ligne.')
    return 0


if __name__ == '__main__':
    sys.exit(main())
