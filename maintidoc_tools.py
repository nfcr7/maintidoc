"""MaintiDoc — outils LangChain de recherche en lecture seule (tâche 3.1).

Enveloppes minces autour de retrieval.retrieve (recherche gardée existante) : aucun nouveau pipeline,
aucune ingestion, aucune écriture. L'identité du document (document_id + sha256 complet), les réglages de
recherche et les modèles chargés sont liés à la construction depuis le contexte applicatif de confiance ;
le schéma d'arguments n'expose que la question (et la requête visuelle) et refuse tout champ supplémentaire,
de sorte qu'un futur argument produit par un modèle ne peut pas changer de document, de version ou de réglage.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable

from langchain_core.tools import StructuredTool
from pydantic import BaseModel, ConfigDict, Field

import retrieval

TEXT_TOOL = 'text_retrieval'
MULTIMODAL_TOOL = 'multimodal_retrieval'


@dataclass(frozen=True)
class RetrievalBinding:
    """Contexte de confiance lié aux outils (jamais fourni par un modèle)."""
    client: Any
    document_id: str
    document_sha256: str
    text_encoder: Callable[[], Any]       # fonction SANS argument qui renvoie l'encodeur BGE-M3 (chargé à l'usage)
    image_encoder: Any = None             # CLIP ou fonction sans argument ; utilisé par l'outil multimodal seulement
    reranker: Any = None                  # utilisé seulement si config['rerank']
    top_pages: int = 3
    max_images: int = 0
    config: dict = field(default_factory=dict)


class TextQuery(BaseModel):
    model_config = ConfigDict(extra='forbid')
    question: str = Field(min_length=1, description='Question du technicien (français).')


class MultimodalQuery(BaseModel):
    model_config = ConfigDict(extra='forbid')
    question: str = Field(min_length=1, description='Question du technicien (français).')
    visual_query: str = Field(min_length=1, description='Requête visuelle CLIP (anglais conseillé).')


def make_retrieval_tools(b: RetrievalBinding) -> dict[str, StructuredTool]:
    """Deux outils liés à b. Ils renvoient le résultat de retrieval.retrieve inchangé (preuves, provenance,
    diagnostic, état de version) et laissent passer RetrievalError / ValueError."""
    def common():
        return dict(text_encoder=b.text_encoder(), top_pages=b.top_pages, max_images=b.max_images,
                    config=dict(b.config), reranker=b.reranker)

    def text_retrieval(question: str) -> dict:
        # Requête visuelle vide et aucun encodeur CLIP : la branche visuelle ne peut pas s'exécuter.
        return retrieval.retrieve(b.client, question, '', b.document_id, b.document_sha256,
                                  image_encoder=None, **common())

    def multimodal_retrieval(question: str, visual_query: str) -> dict:
        if not visual_query.strip():
            raise ValueError('Requête visuelle vide : utilisez la recherche texte.')
        return retrieval.retrieve(b.client, question, visual_query, b.document_id, b.document_sha256,
                                  image_encoder=b.image_encoder, **common())

    return {
        TEXT_TOOL: StructuredTool.from_function(
            text_retrieval, name=TEXT_TOOL, args_schema=TextQuery,
            description='Recherche texte/tableau (BGE-M3) dans la version liée du manuel ; CLIP non utilisé.'),
        MULTIMODAL_TOOL: StructuredTool.from_function(
            multimodal_retrieval, name=MULTIMODAL_TOOL, args_schema=MultimodalQuery,
            description='Recherche texte (BGE-M3) + visuelle (CLIP) fusionnée par RRF dans la version liée du manuel.'),
    }
