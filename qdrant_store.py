"""MaintiDoc — stockage vectoriel persistant Qdrant (tâche 1.1).

Crée ou valide les deux collections. Ne supprime ni ne recrée jamais une
collection existante : une configuration incompatible lève une erreur explicite.
"""
from __future__ import annotations

import os

from qdrant_client import QdrantClient
from qdrant_client.models import Distance, VectorParams

QDRANT_URL = os.environ.get('QDRANT_URL', 'http://127.0.0.1:6333')   # 127.0.0.1 : sous Windows, « localhost » tente d'abord IPv6 (~2 s par requête)

TEXT_COLLECTION = 'maintidoc_text'      # textes et tableaux
IMAGE_COLLECTION = 'maintidoc_images'   # figures (CLIP)
TEXT_DIM = 1024   # BAAI/bge-m3, vecteur dense (utilisé dans app.py)
IMAGE_DIM = 512   # sentence-transformers/clip-ViT-B-32 (utilisé dans app.py)

COLLECTIONS = {TEXT_COLLECTION: TEXT_DIM, IMAGE_COLLECTION: IMAGE_DIM}


class CollectionConfigError(RuntimeError):
    """Une collection existante ne correspond pas à la configuration attendue."""


def get_client(url: str | None = None, timeout: int = 10) -> QdrantClient:
    return QdrantClient(url=url or QDRANT_URL, timeout=timeout)


def validate_collection(client: QdrantClient, name: str, dim: int,
                        distance: Distance = Distance.COSINE) -> None:
    vectors = client.get_collection(name).config.params.vectors
    if not isinstance(vectors, VectorParams):
        raise CollectionConfigError(
            f"Collection '{name}' : vecteurs nommés {sorted(vectors or {})}, "
            f"un vecteur unique de taille {dim} est attendu.")
    if vectors.size != dim or vectors.distance != distance:
        raise CollectionConfigError(
            f"Collection '{name}' : size={vectors.size}, distance={vectors.distance.value} ; "
            f"attendu size={dim}, distance={distance.value}. Aucune suppression automatique : "
            f"corrigez le modèle d'embedding ou supprimez la collection manuellement.")


def ensure_collection(client: QdrantClient, name: str, dim: int,
                      distance: Distance = Distance.COSINE) -> bool:
    """Crée la collection si elle est absente, sinon la valide. Renvoie True si créée."""
    if client.collection_exists(name):
        validate_collection(client, name, dim, distance)
        return False
    client.create_collection(name, vectors_config=VectorParams(size=dim, distance=distance))
    return True


def init_collections(client: QdrantClient | None = None) -> dict[str, bool]:
    """Garantit l'existence des collections MaintiDoc. Sans risque si répété."""
    client = client or get_client()
    return {name: ensure_collection(client, name, dim) for name, dim in COLLECTIONS.items()}
