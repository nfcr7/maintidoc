"""MaintiDoc — recherche dans Qdrant (tâche 1.3), indépendante de Streamlit.

Lecture seule : aucune ingestion, aucun embedding de contenu documentaire,
aucune écriture. Toute recherche exige document_id ET document_sha256 complet.
"""
from __future__ import annotations

import re

from qdrant_client.models import FieldCondition, Filter, MatchAny, MatchValue

from ingest import IMAGE_MODEL, PROJECT_DIR, TEXT_MODEL, VALID_CONFIG_IDS
from qdrant_store import IMAGE_COLLECTION, QDRANT_URL, TEXT_COLLECTION
from versions import VersionError, find_superseding, read_current

SCROLL_LIMIT = 10_000

# Réglages de la recherche/fusion (tâche 2.1). Les scores bruts BGE et CLIP ne sont jamais additionnés :
# seule la contribution RRF pondérée de chaque branche, poids × 1/(rrf_k + rang), est combinée.
DEFAULT_FUSION = {
    'text_top_k': 8,              # candidats texte/tableau (inchangé)
    'image_top_k': 6,             # candidats visuels éligibles (inchangé)
    'rrf_k': 60,                  # constante RRF (inchangée)
    'text_weight': 1.0,
    'image_weight': 0.5,          # choisi sur les questions de réglage (eval/task_2_1_compare.json)
    'exclude_decorative': True,   # images classées décoratives exclues AVANT le top-k visuel
    # Tâche 2.2 : reranking texte/tableau (cross-encodeur) avant la sélection des pages.
    'rerank': False,              # voir task_2_2_report.md pour le choix par défaut
    'rerank_candidates': 20,      # taille du réservoir texte/tableau quand le reranker est actif
    'rank_context': True,         # contexte : segments classés d'abord (rang final), puis le reste des pages
    # Tâche 2.2b : les preuves texte/tableau sont choisies directement dans le classement texte (final),
    # sans exiger que leur page survive à la fusion RRF multimodale ; la RRF sert à l'association des figures.
    'evidence_selection': 'text_rank',   # 'pages' = comportement des tâches 2.1/2.2 (comparaison uniquement)
    'text_evidence_k': 8,         # nombre maximal de segments texte/tableau transmis (= ancienne limite top-8)
    'max_context_chars': 8500,    # budget de contexte texte (inchangé)
    'excerpt_chars': 2700,        # plafond par segment (inchangé) ; une coupe est signalée
}


class RetrievalError(RuntimeError):
    """Recherche impossible : Qdrant inaccessible, document absent, incomplet ou ambigu."""


def _qdrant(call, *args, **kwargs):
    try:
        return call(*args, **kwargs)
    except Exception as exc:   # erreurs réseau/HTTP du client Qdrant
        raise RetrievalError(f'Qdrant inaccessible ou en erreur : {type(exc).__name__}: {exc}. Vérifiez QDRANT_URL '
                             f'(par défaut {QDRANT_URL}) et démarrez Qdrant avec « docker compose up -d ».') from exc


def document_filter(document_id: str, document_sha256: str, pages=None) -> Filter:
    if not document_id or not re.fullmatch(r'[0-9a-f]{64}', document_sha256 or ''):
        raise ValueError('document_id et document_sha256 complet (64 caractères hexadécimaux) sont obligatoires.')
    must = [FieldCondition(key='document_id', match=MatchValue(value=document_id)),
            FieldCondition(key='document_sha256', match=MatchValue(value=document_sha256))]
    if pages is not None:
        must.append(FieldCondition(key='page', match=MatchAny(any=[int(p) for p in pages])))
    return Filter(must=must)


# --- Encodeurs de requêtes (mêmes modèles et réglages que ingest.py / verify_ingest.py) ---

def load_text_encoder():
    from llama_index.embeddings.huggingface import HuggingFaceEmbedding
    return HuggingFaceEmbedding(model_name=TEXT_MODEL, device='cpu')


def load_image_encoder():
    from sentence_transformers import SentenceTransformer
    return SentenceTransformer(IMAGE_MODEL, device='cpu')


def embed_text_query(encoder, query: str) -> list[float]:
    return list(encoder.get_query_embedding(query))


def embed_visual_query(clip, query: str) -> list[float]:
    return clip.encode([query], normalize_embeddings=True)[0].tolist()


# --- Résolution du document indexé ---

def _scroll(client, collection, flt, fields):
    return _qdrant(client.scroll, collection, scroll_filter=flt, limit=SCROLL_LIMIT,
                   with_payload=fields, with_vectors=False)[0]


def resolve_document(client, document_sha256: str, expected_text_ids, expected_image_ids) -> str:
    """Renvoie le document_id de cette version exacte du PDF, si elle est indexée complètement.

    expected_*_ids : identifiants d'éléments extraits du PDF (extraction.parse_pdf).
    """
    by_sha = Filter(must=[FieldCondition(key='document_sha256', match=MatchValue(value=document_sha256))])
    fields = ['document_id', 'element_id', 'chunk_index', 'chunk_count', 'ingest_config', 'extraction_method']
    text_pts = _scroll(client, TEXT_COLLECTION, by_sha, fields)
    image_pts = _scroll(client, IMAGE_COLLECTION, by_sha, fields)
    doc_ids = {p.payload['document_id'] for p in text_pts + image_pts}
    if len(doc_ids) == 1:   # lecture cohérente : état pris AVANT les points validés, revérifié après
        snap = read_state(next(iter(doc_ids)))
        text_pts = _scroll(client, TEXT_COLLECTION, by_sha, fields)
        image_pts = _scroll(client, IMAGE_COLLECTION, by_sha, fields)
    if not doc_ids:
        superseding = find_superseding(document_sha256)
        if superseding:
            raise RetrievalError(f'Ce PDF est une version remplacée de {superseding[0]} (version courante : '
                                 f'sha256 {superseding[1][:16]}…). Sélectionnez le PDF courant.')
        raise RetrievalError(f'Cette version du PDF (sha256 {document_sha256[:16]}…) n’est pas indexée.')
    if len(doc_ids) > 1:
        raise RetrievalError(f'Version indexée sous plusieurs document_id {sorted(doc_ids)} : ambigu.')
    document_id = next(iter(doc_ids))
    current = current_version(document_id)
    if current is None:
        raise RetrievalError(f'{document_id} n’a pas de version courante enregistrée (current.json). '
                             f'Relancez ingest.py avec ce PDF pour l’enregistrer.')
    if current != document_sha256:
        raise RetrievalError(f'Ce PDF n’est pas la version courante de {document_id} (courante : sha256 '
                             f'{current[:16]}…) : version remplacée ou en cours d’indexation.')
    problems = []
    recorded = (read_current(document_id) or {}).get('ingest_config')
    if {p.payload.get('ingest_config') for p in text_pts + image_pts} != {recorded} or recorded not in VALID_CONFIG_IDS:
        problems.append('configuration d’ingestion différente de la configuration actuelle ou mélangée (réindexation '
                        f'en cours ou à faire : relancez ingest.py avec ce PDF et --document-id {document_id})')
    chunks = {}
    for p in text_pts:
        chunks.setdefault(p.payload['element_id'], []).append(p.payload)
    # Les éléments issus de l'OCR (ingestion seulement) ne peuvent pas être attendus d'une extraction sans OCR.
    native = {e for e, pls in chunks.items() if pls[0].get('extraction_method') != 'ocr'}
    if native != set(expected_text_ids):
        problems.append(f'éléments texte/tableau indexés {len(chunks)} ≠ extraits {len(set(expected_text_ids))}')
    for eid, pls in chunks.items():
        if sorted(pl['chunk_index'] for pl in pls) != list(range(pls[0]['chunk_count'])):
            problems.append(f'segments incomplets pour {eid}')
    if {p.payload['element_id'] for p in image_pts} != set(expected_image_ids):
        problems.append(f'images indexées {len(image_pts)} ≠ extraites {len(set(expected_image_ids))}')
    if problems:
        raise RetrievalError('Indexation incomplète : ' + ' ; '.join(problems) + '.')
    check_unchanged(document_id, snap)
    return document_id


def read_state(document_id: str) -> tuple:
    """Instantané (sha courant, révision, état) de current.json. Refuse un document en réindexation sur place
    (state=reindexing, posé par ingest.py sous le verrou avant toute écriture et effacé seulement après validation)."""
    try:
        cur = read_current(document_id) or {}
    except VersionError as exc:
        raise RetrievalError(str(exc)) from exc
    if cur.get('state') == 'reindexing':
        raise RetrievalError(f'{document_id} est en cours de réindexation, ou sa réindexation a été interrompue '
                             f'(depuis {cur.get("reindex_started_at", "?")}) : lecture refusée. Attendez la fin, ou '
                             f'relancez ingest.py avec ce PDF et --document-id {document_id}.')
    return cur.get('document_sha256'), cur.get('revision'), cur.get('state')


def check_unchanged(document_id: str, before: tuple) -> None:
    """Après les lectures Qdrant : si current.json a changé entre-temps, les résultats peuvent mélanger deux états."""
    if read_state(document_id) != before:
        raise RetrievalError(f'{document_id} a été modifié pendant la lecture (réindexation ou remplacement) : '
                             f'résultats écartés, relancez la recherche.')


def current_version(document_id: str) -> str | None:
    """Empreinte complète de la version courante enregistrée (current.json), ou None."""
    try:
        current = read_current(document_id)
    except VersionError as exc:
        raise RetrievalError(str(exc)) from exc
    return current['document_sha256'] if current else None


# --- Recherches ---

def _hit(rank, point):
    pl = point.payload
    return {'rank': rank, 'score': float(point.score), 'point_id': str(point.id),
            'id': pl.get('chunk_id') or pl['element_id'], **pl}


def search_text(client, encoder, query: str, document_id: str, document_sha256: str, top_k: int = 8):
    flt = document_filter(document_id, document_sha256)
    vector = embed_text_query(encoder, query)
    res = _qdrant(client.query_points, TEXT_COLLECTION, query=vector, query_filter=flt,
                  limit=top_k, with_payload=True)
    return [_hit(r, p) for r, p in enumerate(res.points, 1)]


def search_images(client, clip, query: str, document_id: str, document_sha256: str, top_k: int = 6,
                  exclude_decorative: bool = True):
    flt = document_filter(document_id, document_sha256)
    if exclude_decorative:   # les images de rôle inconnu ou absent restent éligibles
        flt.must_not = [FieldCondition(key='image_role', match=MatchValue(value='decorative'))]
    vector = embed_visual_query(clip, query)
    res = _qdrant(client.query_points, IMAGE_COLLECTION, query=vector, query_filter=flt,
                  limit=top_k, with_payload=True)
    return [_hit(r, p) for r, p in enumerate(res.points, 1)]


def decorative_images(client, document_id: str, document_sha256: str):
    """Images stockées classées décoratives pour cette version (diagnostic)."""
    flt = document_filter(document_id, document_sha256)
    flt.must.append(FieldCondition(key='image_role', match=MatchValue(value='decorative')))
    return [p.payload for p in _scroll(client, IMAGE_COLLECTION, flt,
                                       ['element_id', 'page', 'image_role_source', 'image_path'])]


def get_page_records(client, document_id: str, document_sha256: str, pages):
    """Points texte/tableau et images stockés pour les pages choisies, dans un ordre stable."""
    flt = document_filter(document_id, document_sha256, pages)
    texts = [p.payload for p in _scroll(client, TEXT_COLLECTION, flt, True)]
    images = [p.payload for p in _scroll(client, IMAGE_COLLECTION, flt, True)]
    order = {'text': 0, 'table': 1}   # comme app.py : textes puis tableaux sur une page
    texts.sort(key=lambda d: (d['page'], order.get(d['modality'], 2), d['element_id'], d['chunk_index']))
    images.sort(key=lambda d: (d['page'], d['element_id']))
    return texts, images


def read_image(record) -> bytes:
    path = PROJECT_DIR / record['image_path']
    if not path.is_file():
        raise RetrievalError(f"Image introuvable pour {record['element_id']} : {record['image_path']}")
    return path.read_bytes()


# --- Fusion RRF et constitution des preuves (déplacées depuis app.py) ---

def page_key(d):
    return (d['document_id'], d['document_sha256'], d['page'])


def fuse_rrf(text_hits, visual_hits, k=60, text_weight=1.0, image_weight=1.0):
    # Fusion au niveau des pages (document, version, page), utile pour réunir figures et explications proches.
    # Chaque branche apporte poids × 1/(k + meilleur rang de la page) ; poids 1/1 = RRF d'origine.
    totals = {}
    contributors = {}
    detail = {}
    for source, hits, weight in [('texte', text_hits, text_weight), ('visuel', visual_hits, image_weight)]:
        pages_seen = set()
        for h in hits:
            key = page_key(h)
            if key in pages_seen:
                continue
            pages_seen.add(key)
            contrib = weight * 1.0 / (k + h['rank'])
            totals[key] = totals.get(key, 0) + contrib
            contributors.setdefault(key, []).append(source)
            detail.setdefault(key, {})[source] = (h['rank'], contrib, h['id'])
    out = []
    for key, s in sorted(totals.items(), key=lambda x: -x[1]):
        d = detail[key]
        out.append({'page': key[2], 'rrf': s, 'sources': sorted(set(contributors[key])),
                    'text_rank': d.get('texte', (None,))[0], 'text_contrib': d.get('texte', (0, 0.0))[1],
                    'text_best': d.get('texte', (0, 0, None))[2],
                    'image_rank': d.get('visuel', (None,))[0], 'image_contrib': d.get('visuel', (0, 0.0))[1],
                    'image_best': d.get('visuel', (0, 0, None))[2],
                    'document_id': key[0], 'document_sha256': key[1]})
    return out


def select_text_evidence(text_hits, limit=8, max_chars=8500, excerpt_chars=2700):
    """Preuves texte/tableau prises dans l'ordre du classement texte, quelle que soit la fusion des pages.

    Seuls les `limit` premiers candidats sont considérés. Un segment qui ne tient pas dans le budget restant
    est exclu en entier (pas de demi-tableau) et signalé ; les suivants peuvent encore entrer.
    Renvoie (preuves, exclusions, caractères utilisés).
    """
    evidence, excluded, used, seen = [], [], 0, set()
    for h in text_hits:
        if h['id'] in seen:
            continue
        seen.add(h['id'])
        info = {'id': h['id'], 'page': h['page'], 'rank': h['rank'], 'chars': len(h['content'])}
        if len(seen) > limit:
            excluded.append({**info, 'reason': f'au-delà des {limit} premiers candidats texte'})
            continue
        excerpt = h['content'][:excerpt_chars]
        if used + len(excerpt) > max_chars:
            excluded.append({**info, 'reason': f'budget de contexte ({used}/{max_chars} caractères déjà utilisés)'})
            continue
        used += len(excerpt)
        evidence.append({'id': h['id'], 'page': h['page'], 'type': 'tableau' if h['modality'] == 'table' else 'texte',
                         'content': excerpt, 'element_id': h['element_id'], 'document_id': h['document_id'],
                         'document_sha256': h['document_sha256'], 'text_rank': h['rank'],
                         'cut': len(excerpt) < len(h['content']),
                         'extraction_method': h.get('extraction_method'), 'table_has_header': h.get('table_has_header')})
    return evidence, excluded, used


def select_images(pages, page_images, max_images, seen=()):
    """Images non décoratives des pages associées par la RRF, transmises au modèle dans la limite max_images."""
    chosen, evidence, seen = [], [], set(seen)
    for key in [page_key(p) for p in pages]:
        for d in page_images:
            if (page_key(d) == key and len(chosen) < max_images and d['element_id'] not in seen
                    and d.get('image_role') != 'decorative'):   # une image décorative n'est jamais transmise
                seen.add(d['element_id'])
                chosen.append({**d, 'id': d['element_id'], 'bytes': read_image(d)})
                evidence.append({'id': d['element_id'], 'page': d['page'], 'type': 'image',
                                 'content': f'Image originale (dimensions {d["width"]}×{d["height"]}).',
                                 'element_id': d['element_id'], 'document_id': d['document_id'],
                                 'document_sha256': d['document_sha256']})
    return evidence, chosen


def build_context(pages, page_texts, page_images, max_images=1, max_chars=8500, text_ranks=None):
    """Preuves issues des points Qdrant des pages retenues ; un segment = une preuve.

    text_ranks ({chunk_id: rang final texte}) : si fourni, les segments classés des pages retenues
    passent d'abord, par rang, puis les autres segments de ces pages (ordre des pages, puis stockage),
    pour que l'ordre de stockage ne fasse pas sortir du budget un passage bien classé.
    """
    keys = [page_key(p) for p in pages]
    evidence = []
    used_chars = 0
    seen = set()
    ordered = [d for key in keys for d in page_texts if page_key(d) == key]
    if text_ranks:
        ordered.sort(key=lambda d: (text_ranks.get(d['chunk_id']) is None, text_ranks.get(d['chunk_id'], 0)))
    for d in ordered:
        if used_chars >= max_chars or d['chunk_id'] in seen:
            continue
        excerpt = d['content'][:min(2700, max_chars-used_chars)]
        if not excerpt:
            continue
        seen.add(d['chunk_id'])
        evidence.append({'id': d['chunk_id'], 'page': d['page'],
                         'type': 'tableau' if d['modality'] == 'table' else 'texte', 'content': excerpt,
                         'element_id': d['element_id'], 'document_id': d['document_id'],
                         'document_sha256': d['document_sha256'], 'text_rank': (text_ranks or {}).get(d['chunk_id'])})
        used_chars += len(excerpt)
    image_evidence, chosen_images = select_images(pages, page_images, max_images, seen)
    return evidence + image_evidence, chosen_images


def retrieve(client, question: str, visual_query: str, document_id: str, document_sha256: str, *,
             text_encoder, image_encoder=None, top_pages: int = 3, max_images: int = 0, config: dict | None = None,
             reranker=None):
    """Recherche complète, réutilisable hors Streamlit : texte, visuel facultatif, RRF, preuves.

    image_encoder : encodeur CLIP ou fonction sans argument qui le renvoie ; il n'est appelé
    que si visual_query n'est pas vide (requête vide → branche visuelle entièrement ignorée).
    reranker : cross-encodeur ou fonction sans argument qui le renvoie ; appelé seulement si
    config['rerank']. En cas d'échec, repli explicite sur l'ordre BGE-M3 de la tâche 2.1 (text_top_k).
    """
    cfg = {**DEFAULT_FUSION, **(config or {})}
    snap = read_state(document_id)   # refus si réindexation ; revérifié après toutes les lectures
    pool = max(cfg['text_top_k'], cfg['rerank_candidates']) if cfg['rerank'] else cfg['text_top_k']
    t_hits = search_text(client, text_encoder, question, document_id, document_sha256, top_k=pool)
    rr = {'requested': bool(cfg['rerank']), 'applied': False, 'pool': len(t_hits), 'seconds': None,
          'truncated': [], 'status': 'désactivé (ordre BGE-M3)'}
    if cfg['rerank']:
        from reranker import DEFAULT_RERANK, rerank
        try:
            model = reranker() if callable(reranker) and not hasattr(reranker, 'predict') else reranker
            if model is None:
                raise RuntimeError('aucun modèle de reranking fourni')
            t_hits, info = rerank(model, question, t_hits, batch_size=DEFAULT_RERANK['batch_size'],
                                  max_length=getattr(model, 'max_length', None) or DEFAULT_RERANK['max_length'])
            rr.update(applied=True, seconds=info['seconds'], truncated=info['truncated'],
                      status=f"appliqué sur {info['pairs']} candidats ({info['seconds']:.1f} s)")
        except Exception as exc:   # jamais présenté comme réussi : repli étiqueté sur l'ordre initial
            t_hits = [h for h in t_hits if h['rank'] <= cfg['text_top_k']]
            rr.update(pool=len(t_hits), status=f"ÉCHEC — repli sur l'ordre BGE-M3 (top {cfg['text_top_k']}) : {exc}")
    v_hits, branch = [], 'ignorée (requête visuelle vide)'
    if visual_query and visual_query.strip():
        clip = image_encoder() if callable(image_encoder) and not hasattr(image_encoder, 'encode') else image_encoder
        if clip is None:
            raise ValueError('Requête visuelle fournie sans encodeur CLIP.')
        v_hits = search_images(client, clip, visual_query, document_id, document_sha256,
                               top_k=cfg['image_top_k'], exclude_decorative=cfg['exclude_decorative'])
        branch = 'exécutée'
    excluded = decorative_images(client, document_id, document_sha256) if cfg['exclude_decorative'] else []
    pages = fuse_rrf(t_hits, v_hits, k=cfg['rrf_k'], text_weight=cfg['text_weight'],
                     image_weight=cfg['image_weight'])[:top_pages]
    page_texts, page_images = get_page_records(client, document_id, document_sha256, [p['page'] for p in pages])
    text_excluded = []
    if cfg['evidence_selection'] == 'pages':   # ancien chemin (2.1/2.2), gardé pour la comparaison
        ranks = {h['id']: h['rank'] for h in t_hits} if cfg['rank_context'] else None
        evidence, sent_images = build_context(pages, page_texts, page_images, max_images=max_images, text_ranks=ranks)
    else:
        evidence, text_excluded, _ = select_text_evidence(t_hits, limit=cfg['text_evidence_k'],
                                                          max_chars=cfg['max_context_chars'],
                                                          excerpt_chars=cfg['excerpt_chars'])
        image_evidence, sent_images = select_images(pages, page_images, max_images)
        evidence = evidence + image_evidence
    evidence_pages = list(dict.fromkeys(e['page'] for e in evidence))
    check_unchanged(document_id, snap)
    return {'state': snap, 'config': cfg, 'text_hits': t_hits, 'visual_hits': v_hits, 'visual_branch': branch, 'rerank': rr,
            'decorative_excluded': excluded, 'pages': pages, 'evidence': evidence, 'evidence_pages': evidence_pages,
            'text_excluded': text_excluded, 'context_chars': sum(len(e['content']) for e in evidence if e['type'] != 'image'),
            'images': sent_images, 'page_images': page_images}
