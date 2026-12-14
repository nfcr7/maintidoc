"""MaintiDoc — reranking texte/tableau (tâche 2.2), indépendant de Streamlit.

Cross-encodeur multilingue BAAI/bge-reranker-v2-m3 (sentence-transformers CrossEncoder), sur CPU.
Il ne lit que du texte : il ne sert jamais à juger une image ni à revendiquer une compréhension visuelle.
Ses scores sont des logits de pertinence relative (non bornés), PAS des probabilités de vérité.
"""
from __future__ import annotations

import time

RERANK_MODEL = 'BAAI/bge-reranker-v2-m3'
DEFAULT_RERANK = {
    'max_length': 512,    # jetons (question + segment) ; au-delà, le segment est tronqué et signalé
    'batch_size': 4,      # petits lots pour limiter la mémoire CPU
}


class RerankError(RuntimeError):
    """Chargement ou inférence du reranker impossible."""


def load_reranker(max_length: int = DEFAULT_RERANK['max_length']):
    """Charge le modèle (CPU) ; renvoie (modèle, secondes de chargement)."""
    t0 = time.perf_counter()
    try:
        from sentence_transformers import CrossEncoder
        model = CrossEncoder(RERANK_MODEL, device='cpu', max_length=max_length)
    except Exception as exc:
        raise RerankError(f'Chargement de {RERANK_MODEL} impossible : {type(exc).__name__}: {exc}') from exc
    return model, time.perf_counter() - t0


def rerank(model, question: str, hits, batch_size: int = DEFAULT_RERANK['batch_size'],
           max_length: int = DEFAULT_RERANK['max_length']):
    """Réordonne des candidats texte/tableau par paires (question d'origine, contenu réel du segment).

    Le contenu est le champ `content` du point Qdrant : pour un tableau, l'en-tête et toutes les lignes.
    Renvoie (candidats réordonnés, infos) ; chaque candidat garde son rang initial (`original_rank`),
    reçoit `rank` (nouveau rang), `rerank_score` et `truncated`.
    """
    if not hits:
        return [], {'seconds': 0.0, 'pairs': 0, 'truncated': []}
    import torch
    try:
        tok = model.tokenizer
        lengths = [len(tok(question, h['content'], truncation=False)['input_ids']) for h in hits]
        t0 = time.perf_counter()
        scores = model.predict([(question, h['content']) for h in hits], batch_size=batch_size,
                               activation_fn=torch.nn.Identity(), show_progress_bar=False)
        seconds = time.perf_counter() - t0
    except Exception as exc:
        raise RerankError(f'Inférence du reranker impossible : {type(exc).__name__}: {exc}') from exc
    scored = [{**h, 'original_rank': h['rank'], 'rerank_score': float(s), 'tokens': n, 'truncated': n > max_length}
              for h, s, n in zip(hits, scores, lengths)]
    # Tri stable : à score égal, l'ordre initial BGE-M3 est conservé.
    scored.sort(key=lambda h: (-h['rerank_score'], h['original_rank']))
    for r, h in enumerate(scored, 1):
        h['rank'] = r
    return scored, {'seconds': seconds, 'pairs': len(hits),
                    'truncated': [h['id'] for h in scored if h['truncated']]}
