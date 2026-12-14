"""MaintiDoc — ingestion d'un PDF dans Qdrant (tâche 1.2).

Usage : .venv\\Scripts\\python ingest.py --pdf "chemin\\manuel.pdf" --document-id SAN-MAN-001 [--replace] [--ocr auto|off]

Le PDF et ses images sont copiés sous data/documents/<document_id>/<sha256[:16]>/.
Les identifiants de points sont déterministes : une réimportation du même PDF
réécrit les mêmes points. Si la version est déjà entièrement indexée avec la même
configuration, aucun embedding n'est recalculé. Aucune collection n'est supprimée.

Versions (tâche 1.4) : un PDF différent sous un document_id existant exige --replace.
La nouvelle version est indexée à côté de l'ancienne, validée (points + fichiers),
puis activée atomiquement dans current.json (versions.py). Ensuite seulement, les
points des autres versions de ce document sont supprimés (filtre exact
document_id + empreinte complète). Un échec de nettoyage est noté dans
current.json et réessayé à la prochaine exécution ; la recherche n'utilise que la
version courante.

Tâche 5.3 : la même fonction ingest() sert l'API d'administration (téléversement). Paramètres facultatifs,
sans effet sur la CLI : nom de fichier d'AFFICHAGE (jamais un chemin), version courante attendue (refus d'un
remplacement périmé), exigence d'un document nouveau, point de contrôle appelé au début et JUSTE AVANT
l'activation (revérification du compte administrateur : un refus n'active rien), encodeurs déjà chargés
(aucun second chargement des modèles dans le backend).
"""
from __future__ import annotations

import argparse
import gc
import hashlib
import io
import json
import re
import shutil
import sys
import uuid
from pathlib import Path

import numpy as np
from PIL import Image
from qdrant_client.models import FieldCondition, Filter, FilterSelector, MatchValue, PointIdsList, PointStruct

from extraction import (OCR_DPI, OCR_ENGINE, OCR_LANGUAGE, OCR_MODES, TEXT_LAYOUT_RULE, ExtractionError, extract_pdf, page_count,
                        sha256)
from qdrant_store import IMAGE_COLLECTION, IMAGE_DIM, TEXT_COLLECTION, TEXT_DIM, get_client, init_collections
from versions import (VersionError, document_lock, mark_reindexing, read_current, set_current, set_version_status,
                      write_json_atomic)

PROJECT_DIR = Path(__file__).resolve().parent
from versions import DOCUMENTS_DIR  # noqa: E402  (même dossier que versions.py)
TEXT_MODEL = 'BAAI/bge-m3'                             # identique à app.py
IMAGE_MODEL = 'sentence-transformers/clip-ViT-B-32'    # identique à app.py
CHUNK_SIZE, CHUNK_OVERLAP = 1024, 200                  # SentenceSplitter par défaut de LlamaIndex (app.py)
POINT_NAMESPACE = uuid.UUID('6f1c1f0e-2b7a-4c55-9a51-4d61a1d0c0de')
BATCH = 64

TABLE_CHUNKING = 'row-boundaries-repeat-header-v1'   # tableaux longs : coupe entre lignes, en-tête répété
DEFAULT_OCR_MODE = 'auto'


def ingest_config(ocr_mode: str = DEFAULT_OCR_MODE) -> dict:
    """Réglages qui déterminent les points produits ; tout changement impose un retraitement du même PDF."""
    return {'extractor': 'extraction.extract_pdf/v3', 'text_layout': TEXT_LAYOUT_RULE,
            'splitter': 'llama_index.SentenceSplitter',
            'chunk_size': CHUNK_SIZE, 'chunk_overlap': CHUNK_OVERLAP, 'table_chunking': TABLE_CHUNKING,
            'ocr': {'mode': ocr_mode, 'language': OCR_LANGUAGE, 'dpi': OCR_DPI, 'engine': OCR_ENGINE},
            'text_model': TEXT_MODEL, 'image_model': IMAGE_MODEL}


def config_id(ocr_mode: str = DEFAULT_OCR_MODE) -> str:
    return hashlib.sha256(json.dumps(ingest_config(ocr_mode), sort_keys=True).encode()).hexdigest()[:16]


INGEST_CONFIG = ingest_config()
INGEST_CONFIG_ID = config_id()
VALID_CONFIG_IDS = {config_id(m): m for m in OCR_MODES}   # configurations actuelles acceptées par la recherche


def point_id(document_id: str, doc_sha: str, element_id: str, chunk_index: int | None = None) -> str:
    key = f'{document_id}|{doc_sha}|{element_id}' + ('' if chunk_index is None else f'|{chunk_index}')
    return str(uuid.uuid5(POINT_NAMESPACE, key))


def document_filter(document_id: str, doc_sha: str) -> Filter:
    return Filter(must=[FieldCondition(key='document_id', match=MatchValue(value=document_id)),
                        FieldCondition(key='document_sha256', match=MatchValue(value=doc_sha))])


def store_source(pdf_bytes: bytes, pdf_path: Path, document_id: str, doc_sha: str, status: str,
                 source_filename: str | None = None) -> Path:
    """Copie le PDF dans un dossier propre à la version (nom fixe source.pdf) ; renvoie ce dossier.
    source_filename : métadonnée d'affichage seulement."""
    version_dir = DOCUMENTS_DIR / document_id / doc_sha[:16]
    (version_dir / 'images').mkdir(parents=True, exist_ok=True)
    stored = version_dir / 'source.pdf'
    if not stored.exists() or sha256(stored.read_bytes()) != doc_sha:
        shutil.copyfile(pdf_path, stored)
    write_json_atomic(version_dir / 'source.json',
                      {'document_id': document_id, 'document_sha256': doc_sha,
                       'source_filename': source_filename or pdf_path.name, 'status': status})
    return version_dir


def table_row_chunks(d, meta):
    """Tableau trop long : segments coupés entre deux lignes, en-tête répété dans chaque segment.

    Renvoie [(texte, première ligne de données, dernière ligne, ligne seule trop longue)] ; lignes numérotées
    à partir de 1 hors en-tête. Aucune ligne n'est coupée ni perdue.
    """
    from llama_index.core.schema import MetadataMode, TextNode
    from llama_index.core.utils import get_tokenizer
    tok = get_tokenizer()
    header = ' | '.join(d['header']) if d.get('header') is not None else None
    budget = CHUNK_SIZE - len(tok(TextNode(text='', metadata=meta).get_metadata_str(MetadataMode.EMBED))) - 16
    chunks, rows, start = [], [], 1

    def flush(end):
        body = '\n'.join(([header] if header is not None else []) + rows)
        chunks.append((body, start, end, len(rows) == 1 and len(tok(body)) > budget))

    for n, row in enumerate(d['data_rows'], 1):
        line = ' | '.join(row)
        candidate = '\n'.join(([header] if header is not None else []) + rows + [line])
        if rows and len(tok(candidate)) > budget:
            flush(n - 1)
            rows, start = [], n
        rows.append(line)
    if rows:
        flush(len(d['data_rows']))
    return chunks


def build_text_records(texts, tables, base_payload):
    """Découpe page et tableaux comme app.py (Document LlamaIndex + SentenceSplitter).

    Un tableau qui tient en un segment reste intact (même contenu qu'avant) ; sinon, découpe par lignes.
    """
    from llama_index.core import Document
    from llama_index.core.node_parser import SentenceSplitter
    from llama_index.core.schema import MetadataMode, TextNode
    splitter = SentenceSplitter(chunk_size=CHUNK_SIZE, chunk_overlap=CHUNK_OVERLAP)
    records = []
    for d in [*texts, *tables]:
        meta = {'evidence_id': d['id'], 'page': d['page'], 'type': d['type']}   # métadonnées de app.py
        nodes = splitter.get_nodes_from_documents([Document(text=d['text'], metadata=meta)])
        extra = [{}] * len(nodes)
        if d['type'] == 'tableau':
            n_rows = len(d['data_rows'])
            if len(nodes) == 1:   # texte exact du tableau (le découpeur supprime l'espace d'une dernière cellule vide)
                nodes = [TextNode(text=d['text'], metadata=meta)]
                extra = [{'row_start': 1, 'row_end': n_rows, 'header_repeated': False}]
            else:
                parts = table_row_chunks(d, meta)
                nodes = [TextNode(text=t, metadata=meta) for t, *_ in parts]
                extra = [{'row_start': a, 'row_end': b, 'header_repeated': d.get('header') is not None,
                          **({'oversize_row': True} if big else {})} for _, a, b, big in parts]
            extra = [{'table_id': d['id'], 'table_data_rows': n_rows, 'table_has_header': d.get('header') is not None,
                      **e} for e in extra]
        prov = {k: d[k] for k in ('extraction_method', 'ocr_language', 'ocr_dpi') if k in d}
        if prov.get('extraction_method') == 'ocr':
            prov.update(base_payload.get('_ocr_provenance', {}))
        for i, node in enumerate(nodes):
            records.append({
                'id': point_id(base_payload['document_id'], base_payload['document_sha256'], d['id'], i),
                'embed_text': node.get_content(metadata_mode=MetadataMode.EMBED),  # comme LlamaIndex
                'payload': {**{k: v for k, v in base_payload.items() if not k.startswith('_')}, 'page': d['page'],
                            'element_id': d['id'], 'modality': 'table' if d['type'] == 'tableau' else 'text',
                            'chunk_id': f"{d['id']}-C{i:02d}", 'chunk_index': i, 'chunk_count': len(nodes),
                            'embedding_model': TEXT_MODEL, 'content': node.get_content(), **prov, **extra[i]},
            })
    return records


def build_image_records(images, base_payload, version_dir: Path):
    records = []
    base_payload = {k: v for k, v in base_payload.items() if not k.startswith('_')}
    for d in images:
        path = version_dir / 'images' / f"{d['id']}.png"
        if not path.exists() or sha256(path.read_bytes()) != sha256(d['bytes']):
            path.write_bytes(d['bytes'])
        records.append({
            'id': point_id(base_payload['document_id'], base_payload['document_sha256'], d['id']),
            'bytes': d['bytes'],
            'payload': {**base_payload, 'page': d['page'], 'element_id': d['id'], 'modality': 'image',
                        'chunk_id': None, 'figure_id': d.get('figure_id'),
                        'embedding_model': IMAGE_MODEL, 'width': d['width'], 'height': d['height'],
                        'image_path': path.relative_to(PROJECT_DIR).as_posix(),
                        'image_sha256': sha256(d['bytes']),
                        'image_role': d['image_role'], 'image_role_source': d['image_role_source']},
        })
    return records


ENRICHED_IMAGE_FIELDS = ('image_role', 'image_role_source')   # métadonnées sans effet sur les vecteurs


def enrich_image_payloads(client, image_records) -> int:
    """Met à jour image_role / image_role_source des points existants (payload seul).

    Ni vecteur ni identifiant ne change : aucun embedding n'est recalculé.
    """
    if not image_records:
        return 0
    stored = {str(p.id): p.payload for p in client.retrieve(
        IMAGE_COLLECTION, ids=[r['id'] for r in image_records], with_payload=list(ENRICHED_IMAGE_FIELDS))}
    updated = 0
    for r in image_records:
        wanted = {k: r['payload'][k] for k in ENRICHED_IMAGE_FIELDS}
        if r['id'] in stored and {k: stored[r['id']].get(k) for k in ENRICHED_IMAGE_FIELDS} != wanted:
            client.set_payload(IMAGE_COLLECTION, payload=wanted, points=[r['id']], wait=True)
            updated += 1
    return updated


def is_complete(client, collection: str, records, doc_sha: str, cfg_id: str = INGEST_CONFIG_ID) -> bool:
    """Vrai seulement si chaque point attendu existe, pour cette version et cette configuration."""
    if not records:
        return True
    ids = [r['id'] for r in records]
    found = {}
    for i in range(0, len(ids), 256):
        for pt in client.retrieve(collection, ids=ids[i:i + 256], with_payload=['document_sha256', 'ingest_config']):
            found[str(pt.id)] = pt.payload
    return all(found.get(i, {}).get('document_sha256') == doc_sha
               and found[i].get('ingest_config') == cfg_id for i in ids)


# Entrées de l'embedding : si elles sont identiques, le vecteur stocké est réutilisé (aucun recalcul).
EMBED_INPUT_FIELDS = {TEXT_COLLECTION: ('document_sha256', 'element_id', 'page', 'modality', 'content',
                                        'embedding_model'),
                      IMAGE_COLLECTION: ('document_sha256', 'image_sha256', 'embedding_model')}


def reusable_points(client, collection: str, records) -> dict:
    """{id: payload stocké} des points existants dont les entrées d'embedding sont inchangées."""
    found = {}
    ids = [r['id'] for r in records]
    for i in range(0, len(ids), 256):
        for pt in client.retrieve(collection, ids=ids[i:i + 256], with_payload=True):
            found[str(pt.id)] = pt.payload
    keys = EMBED_INPUT_FIELDS[collection]
    return {r['id']: found[r['id']] for r in records
            if r['id'] in found and all(found[r['id']].get(k) == r['payload'].get(k) for k in keys)}


def validate_vectors(vectors: np.ndarray, records, dim: int, label: str) -> None:
    if vectors.shape != (len(records), dim):
        raise ValueError(f'{label} : forme {vectors.shape}, attendu ({len(records)}, {dim}).')
    if not np.isfinite(vectors).all():
        raise ValueError(f'{label} : valeurs non finies (NaN/inf) dans les embeddings.')
    if (np.linalg.norm(vectors, axis=1) == 0).any():
        raise ValueError(f'{label} : vecteur nul, incompatible avec la distance cosinus.')


def embed_texts(records, loader=None) -> np.ndarray:
    """loader : fonction sans argument renvoyant l'encodeur BGE-M3 DÉJÀ chargé (backend) ; sinon chargé ici et
    libéré ensuite (CLI). Même modèle, mêmes réglages : vecteurs identiques."""
    if loader is not None:
        return np.asarray(loader().get_text_embedding_batch([r['embed_text'] for r in records]), dtype=np.float32)
    from llama_index.embeddings.huggingface import HuggingFaceEmbedding
    emb = HuggingFaceEmbedding(model_name=TEXT_MODEL, device='cpu')
    vectors = np.asarray(emb.get_text_embedding_batch([r['embed_text'] for r in records]), dtype=np.float32)
    del emb
    gc.collect()
    return vectors


def embed_images(records, loader=None) -> np.ndarray:
    ims = [Image.open(io.BytesIO(r['bytes'])).convert('RGB') for r in records]
    if loader is not None:
        return np.asarray(loader().encode(ims, normalize_embeddings=True, show_progress_bar=False), dtype=np.float32)
    from sentence_transformers import SentenceTransformer
    clip = SentenceTransformer(IMAGE_MODEL, device='cpu')
    vectors = np.asarray(clip.encode(ims, normalize_embeddings=True, show_progress_bar=False), dtype=np.float32)
    del clip
    gc.collect()
    return vectors


def upsert(client, collection: str, records, vectors: np.ndarray) -> None:
    for i in range(0, len(records), BATCH):
        client.upsert(collection, wait=True, points=[
            PointStruct(id=r['id'], vector=v.tolist(), payload=r['payload'])
            for r, v in zip(records[i:i + BATCH], vectors[i:i + BATCH])])


UNREADABLE = {'needs_ocr': 'sans texte natif, OCR désactivé (--ocr off)',
              'ocr_unavailable': 'sans texte natif, OCR indisponible',
              'ocr_no_text': 'OCR sans texte alors que la page n’est pas vide (échec d’extraction)'}


def prepare_records(pdf_bytes: bytes, source_filename: str, document_id: str, doc_sha: str, version_dir: Path,
                    ocr_mode: str = DEFAULT_OCR_MODE):
    """Extraction (+ OCR en mode auto) + découpage + fichiers images (sans embedding).

    Lève ExtractionError, avant toute écriture de points, si une page non vide reste illisible.
    """
    out = extract_pdf(pdf_bytes, source_filename, ocr_mode=ocr_mode)
    bad = {p['page']: UNREADABLE[p['extraction_method']] for p in out['pages'] if p['extraction_method'] in UNREADABLE}
    if bad:
        raise ExtractionError(f'Pages illisibles, version NON indexée : {bad}. '
                              + (out['ocr_setup'] or 'Relancez avec --ocr auto pour les pages scannées.'))
    texts, tables, images = out['texts'], out['tables'], out['images']
    ocr = out['ocr']
    base = {'document_id': document_id, 'document_sha256': doc_sha, 'source_filename': source_filename,
            'source_pdf': (version_dir / 'source.pdf').relative_to(PROJECT_DIR).as_posix(),
            'ingest_config': config_id(ocr_mode),
            '_ocr_provenance': {'ocr_engine': ocr.get('engine'), 'ocr_traineddata_sha256': ocr.get('traineddata_sha256')}}
    text_records = build_text_records(texts, tables, base)
    image_records = build_image_records(images, base, version_dir)
    if len({r['id'] for r in text_records + image_records}) != len(text_records) + len(image_records):
        raise ValueError('Identifiants de points en double : vérifier les identifiants des éléments.')
    return texts, tables, images, text_records, image_records, out['pages']


def versions_in_qdrant(client, document_id: str) -> set[str]:
    flt = Filter(must=[FieldCondition(key='document_id', match=MatchValue(value=document_id))])
    shas = set()
    for collection in (TEXT_COLLECTION, IMAGE_COLLECTION):
        pts = client.scroll(collection, scroll_filter=flt, limit=100_000, with_payload=['document_sha256'])[0]
        shas |= {p.payload['document_sha256'] for p in pts}
    return shas


def validate_version(client, document_id: str, doc_sha: str, text_records, image_records,
                     cfg_id: str = INGEST_CONFIG_ID) -> list[str]:
    """Problèmes empêchant l'activation : points manquants, fichiers absents ou altérés."""
    problems = []
    for label, collection, records in [('texte/tableaux', TEXT_COLLECTION, text_records),
                                       ('images', IMAGE_COLLECTION, image_records)]:
        if not is_complete(client, collection, records, doc_sha, cfg_id):
            problems.append(f'points {label} incomplets dans {collection}')
    pdf = DOCUMENTS_DIR / document_id / doc_sha[:16] / 'source.pdf'
    if not pdf.is_file() or sha256(pdf.read_bytes()) != doc_sha:
        problems.append(f'PDF source absent ou altéré : {pdf}')
    for r in image_records:   # zéro image : valide
        path = PROJECT_DIR / r['payload']['image_path']
        if not path.is_file() or sha256(path.read_bytes()) != r['payload']['image_sha256']:
            problems.append(f"image absente ou altérée : {r['payload']['image_path']}")
    return problems


def prune_unexpected(client, document_id: str, doc_sha: str, text_records, image_records) -> int:
    """Supprime, pour CETTE version seulement, les points qui ne correspondent plus à aucun élément."""
    removed = 0
    for collection, records in [(TEXT_COLLECTION, text_records), (IMAGE_COLLECTION, image_records)]:
        expected = {r['id'] for r in records}
        pts = client.scroll(collection, scroll_filter=document_filter(document_id, doc_sha),
                            limit=100_000, with_payload=False)[0]
        extra = [str(p.id) for p in pts if str(p.id) not in expected]
        if extra:
            client.delete(collection, points_selector=PointIdsList(points=extra), wait=True)
            removed += len(extra)
    return removed


def legacy_current(client, document_id: str, doc_sha: str) -> str | None:
    """Sans current.json : version existante vérifiée dans Qdrant, sinon None. Ambigu → erreur."""
    others = versions_in_qdrant(client, document_id) - {doc_sha}
    if not others:
        return None
    if len(others) > 1 or doc_sha in versions_in_qdrant(client, document_id):
        raise VersionError(f'État ambigu pour {document_id} : plusieurs versions dans Qdrant '
                           f'{sorted(s[:16] for s in others | {doc_sha})} sans current.json. Vérification manuelle requise.')
    old = others.pop()
    old_dir = DOCUMENTS_DIR / document_id / old[:16]
    meta_path = old_dir / 'source.json'
    if not (old_dir / 'source.pdf').is_file() or not meta_path.is_file():
        raise VersionError(f'Version existante {old[:16]} de {document_id} sans fichiers source : état ambigu.')
    meta = json.loads(meta_path.read_text(encoding='utf-8'))
    *_, t_rec, i_rec, _ = prepare_records((old_dir / 'source.pdf').read_bytes(), meta['source_filename'],
                                          document_id, old, old_dir)
    problems = validate_version(client, document_id, old, t_rec, i_rec)
    if problems:
        raise VersionError(f'Version existante {old[:16]} de {document_id} incomplète : {problems}. '
                           f'État ambigu : vérification manuelle requise.')
    set_current(document_id, old, meta['source_filename'], INGEST_CONFIG_ID,
                {'text_points': len(t_rec), 'image_points': len(i_rec)}, [])
    set_version_status(document_id, old, 'current')
    return old


def cleanup_versions(client, document_id: str, keep_sha: str, stale) -> dict:
    """Supprime les points des autres versions (filtre exact document_id + empreinte complète)."""
    done, failed = [], {}
    for old in sorted(stale):
        if old == keep_sha or not re.fullmatch(r'[0-9a-f]{64}', old):
            continue
        try:
            for collection in (TEXT_COLLECTION, IMAGE_COLLECTION):
                client.delete(collection, points_selector=FilterSelector(filter=document_filter(document_id, old)),
                              wait=True)
            left = sum(client.count(c, count_filter=document_filter(document_id, old), exact=True).count
                       for c in (TEXT_COLLECTION, IMAGE_COLLECTION))
            if left:
                raise RuntimeError(f'{left} points restants')
            done.append(old)
        except Exception as exc:
            failed[old] = f'{type(exc).__name__}: {exc}'
    current = read_current(document_id)
    set_current(document_id, keep_sha, current['source_filename'], current['ingest_config'], current['counts'],
                list(failed))
    return {'removed_versions': [s[:16] for s in done], 'failed': {s[:16]: e for s, e in failed.items()}}


def discard_unpublished(client, document_id: str, doc_sha: str) -> None:
    """Document NOUVEAU dont l'ingestion a échoué ou a été refusée avant l'activation : ses points et son dossier
    de version sont retirés, pour que legacy_current ne puisse jamais publier plus tard une version non approuvée.
    Sans effet si le document a une version courante (current.json)."""
    if read_current(document_id) is not None or not re.fullmatch(r'[0-9a-f]{64}', doc_sha):
        return
    for collection in (TEXT_COLLECTION, IMAGE_COLLECTION):
        client.delete(collection, points_selector=FilterSelector(filter=document_filter(document_id, doc_sha)),
                      wait=True)
    vdir = (DOCUMENTS_DIR / document_id / doc_sha[:16]).resolve()
    if DOCUMENTS_DIR.resolve() in vdir.parents and vdir.is_dir():
        shutil.rmtree(vdir)   # le dossier du document, sans current.json, reste ignoré par le registre


class IngestAborted(RuntimeError):
    """Point de contrôle refusé (ex. compte plus administrateur) : aucune activation."""


def ingest(pdf_path: Path, document_id: str, client=None, replace: bool = False,
           ocr_mode: str = DEFAULT_OCR_MODE, *, source_filename: str | None = None,
           expected_current: str | None = None, require_new: bool = False, checkpoint=None,
           text_encoder=None, image_encoder=None) -> dict:
    """checkpoint(stage, is_new) : appelé au début (stage='start', sous le verrou du document) et juste avant
    l'activation (stage='activate') ; toute exception l'interrompt et AUCUNE version n'est activée."""
    if not re.fullmatch(r'[A-Za-z0-9._-]+', document_id):
        raise ValueError('document_id : lettres, chiffres, « . », « _ » et « - » uniquement.')
    pdf_bytes = pdf_path.read_bytes()
    doc_sha = sha256(pdf_bytes)
    display_name = source_filename or pdf_path.name
    client = client or get_client()
    init_collections(client)
    with document_lock(document_id):
        current = read_current(document_id)
        current_sha = current['document_sha256'] if current else legacy_current(client, document_id, doc_sha)
        if current_sha and current_sha != doc_sha and require_new:
            raise VersionError(f'{document_id} existe déjà (version courante sha256 {current_sha[:16]}…) : '
                               f'choisissez « remplacer » avec confirmation. Rien n’a été modifié.')
        if current_sha and current_sha != doc_sha and not replace:
            raise VersionError(
                f'{document_id} a déjà une version courante (sha256 {current_sha[:16]}…) et ce PDF est différent '
                f'(sha256 {doc_sha[:16]}…). Rien n’a été modifié. Pour le remplacer :\n'
                f'  .venv\\Scripts\\python ingest.py --pdf "{pdf_path}" --document-id {document_id} --replace')
        if expected_current is not None and current_sha not in (expected_current, doc_sha):
            raise VersionError(f'Demande périmée : la version courante de {document_id} est '
                               f'{(current_sha or "aucune")[:16]}…, pas {expected_current[:16]}… attendue. '
                               f'Rien n’a été modifié : rechargez la liste et recommencez.')
        is_new = current_sha is None
        if checkpoint:
            checkpoint('start', is_new)

        activated = False
        try:
            version_dir = store_source(pdf_bytes, pdf_path, document_id, doc_sha,
                                       'current' if current_sha == doc_sha else 'indexing', display_name)
            cfg_id = config_id(ocr_mode)
            texts, tables, images, text_records, image_records, pages = prepare_records(
                pdf_bytes, display_name, document_id, doc_sha, version_dir, ocr_mode)
            n_pages = page_count(pdf_bytes)
            methods = {}
            for pg in pages:
                methods.setdefault(pg['extraction_method'], []).append(pg['page'])
            report = {'document_id': document_id, 'document_sha256': doc_sha, 'source_filename': display_name,
                      'version_dir': version_dir.relative_to(PROJECT_DIR).as_posix(), 'pages': n_pages,
                      'ocr_mode': ocr_mode, 'ingest_config': cfg_id, 'page_extraction': methods,
                      'pages_without_text': sorted(set(range(1, n_pages + 1)) - {t['page'] for t in texts}),
                      'text_elements': len(texts), 'table_elements': len(tables), 'images': len(images),
                      'figure_ids': {i['id']: i['figure_id'] for i in images},
                      'expected_text_vectors': len(text_records), 'expected_image_vectors': len(image_records),
                      'previous_current': current_sha}
            # Même PDF que la version courante : les écritures ci-dessous la modifient sur place → lecture refusée
            # (state=reindexing) jusqu'à la validation et la réactivation par set_current.
            mark_reindexing(document_id, doc_sha)

            for label, collection, records, dim, embed in [
                    ('texte/tableaux', TEXT_COLLECTION, text_records, TEXT_DIM,   # encodeur passé seulement s'il
                     lambda recs: embed_texts(recs, text_encoder) if text_encoder else embed_texts(recs)),   # existe
                    ('images', IMAGE_COLLECTION, image_records, IMAGE_DIM,
                     lambda recs: embed_images(recs, image_encoder) if image_encoder else embed_images(recs))]:
                # On ne recalcule que les points dont l'entrée d'embedding change (nouveaux ou modifiés) ; les autres
                # gardent leur vecteur et, si leur payload diffère (réglages, nom de fichier…), seul le payload est
                # réécrit (overwrite_payload). Même PDF et mêmes réglages : aucune écriture.
                reuse = reusable_points(client, collection, records)
                todo = [r for r in records if r['id'] not in reuse]
                changed = [r for r in records if r['id'] in reuse and reuse[r['id']] != r['payload']]
                for r in changed:
                    client.overwrite_payload(collection, payload=r['payload'], points=[r['id']], wait=True)
                if todo:
                    vectors = embed(todo)
                    validate_vectors(vectors, todo, dim, label)
                    upsert(client, collection, todo, vectors)
                report[f'{collection}_computed'], report[f'{collection}_reused'] = len(todo), len(reuse)
                report[f'{collection}_embedding'] = (
                    'ignoré (version déjà indexée avec cette configuration)' if not todo and not changed else
                    f'calculé {len(todo)} vecteurs, réutilisé {len(reuse)}, payloads réécrits {len(changed)}')

            report['pruned_points'] = prune_unexpected(client, document_id, doc_sha, text_records, image_records)
            report['image_payloads_enriched'] = enrich_image_payloads(client, image_records)
            problems = validate_version(client, document_id, doc_sha, text_records, image_records, cfg_id)
            if problems:   # l'ancienne version reste courante
                raise RuntimeError(f'Validation échouée, version non activée : {problems}')
            if checkpoint:
                try:   # dernière vérification avant de publier (ex. compte toujours administrateur actif)
                    checkpoint('activate', is_new)
                except BaseException:
                    if current and current_sha == doc_sha:   # même contenu, déjà validé : l'état courant est rétabli
                        set_current(document_id, doc_sha, current['source_filename'], current['ingest_config'],
                                    current['counts'], current.get('pending_cleanup', []))
                    raise

            # Activation atomique, puis nettoyage des autres versions de CE document uniquement.
            stale = versions_in_qdrant(client, document_id) - {doc_sha}
            set_current(document_id, doc_sha, display_name, cfg_id,
                        {'text_points': len(text_records), 'image_points': len(image_records),
                         'page_extraction': methods}, list(stale))
            activated = True
            set_version_status(document_id, doc_sha, 'current')
            for old in stale | ({current_sha} - {None, doc_sha}):
                set_version_status(document_id, old, 'superseded' if old == current_sha else 'abandoned')
            report['current'] = doc_sha
            report['cleanup'] = cleanup_versions(client, document_id, doc_sha, stale)

            flt = document_filter(document_id, doc_sha)
            report['stored_text_vectors'] = client.count(TEXT_COLLECTION, count_filter=flt, exact=True).count
            report['stored_image_vectors'] = client.count(IMAGE_COLLECTION, count_filter=flt, exact=True).count
        except BaseException:
            if is_new and not activated:   # tâche 5.3 : jamais de version orpheline publiable plus tard
                discard_unpublished(client, document_id, doc_sha)
            raise
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description='Ingestion d’un PDF MaintiDoc dans Qdrant.')
    parser.add_argument('--pdf', required=True, type=Path)
    parser.add_argument('--document-id', required=True)
    parser.add_argument('--replace', action='store_true',
                        help='remplacer la version courante de ce document_id par ce PDF')
    parser.add_argument('--ocr', choices=OCR_MODES, default=DEFAULT_OCR_MODE,
                        help='auto (défaut) : OCR des seules pages sans texte natif ; off : aucun OCR')
    args = parser.parse_args()
    if not args.pdf.is_file():
        print(f'PDF introuvable : {args.pdf}', file=sys.stderr)
        return 1
    try:
        report = ingest(args.pdf.resolve(), args.document_id, replace=args.replace, ocr_mode=args.ocr)
    except VersionError as exc:
        print(f'REFUSÉ : {exc}', file=sys.stderr)
        return 2
    except ExtractionError as exc:
        print(f'ÉCHEC D’EXTRACTION : {exc}', file=sys.stderr)
        return 3
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if report['pages_without_text']:
        print(f"Pages sans texte indexé (vides) : {report['pages_without_text']} ; extraction par page : "
              f"{report['page_extraction']}")
    ok = (report['stored_text_vectors'] == report['expected_text_vectors']
          and report['stored_image_vectors'] == report['expected_image_vectors'])
    print('Ingestion complète ; version courante :', report['current'][:16]
          if ok else 'ÉCHEC : nombres de vecteurs stockés différents des attendus.')
    if report['cleanup']['failed']:
        print('ATTENTION : nettoyage incomplet des anciennes versions (exclues de la recherche). '
              'Relancez la même commande pour réessayer :', report['cleanup']['failed'])
    return 0 if ok and not report['cleanup']['failed'] else 1


if __name__ == '__main__':
    sys.exit(main())
