"""Vérification de la tâche 1.2 (lecture seule, processus Python indépendant).

Usage : .venv\\Scripts\\python verify_ingest.py --document-id SAN-MAN-001 --sha256 <empreinte complète>
"""
from __future__ import annotations

import argparse
import io
import re
import sys
from pathlib import Path

import numpy as np
import pymupdf
from PIL import Image

from extraction import MIN_IMAGE_SIZE, sha256
from ingest import IMAGE_MODEL, PROJECT_DIR, TEXT_MODEL, document_filter
from qdrant_store import IMAGE_COLLECTION, TEXT_COLLECTION, get_client

results = []


def check(name, ok, detail=''):
    results.append(ok)
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f' — {detail}' if detail else ''))


def norm(text: str) -> str:
    return re.sub(r'\s+', ' ', text).strip()


def page_png_hashes(pdf, page_no: int) -> set[str]:
    """Empreintes des images de la page, ré-encodées comme dans extraction.parse_pdf."""
    out = set()
    for info in pdf[page_no - 1].get_images(full=True):
        im = Image.open(io.BytesIO(pdf.extract_image(info[0])['image'])).convert('RGB')
        if im.width >= MIN_IMAGE_SIZE[0] and im.height >= MIN_IMAGE_SIZE[1]:
            buf = io.BytesIO(); im.save(buf, format='PNG'); out.add(sha256(buf.getvalue()))
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--document-id', required=True)
    ap.add_argument('--sha256', required=True)
    ap.add_argument('--text-query', default='Que signifie le voyant orange sur le SAN-LAB 2000 ?')
    ap.add_argument('--image-query', default='orange warning LED storage array front panel')
    args = ap.parse_args()
    client, flt = get_client(), document_filter(args.document_id, args.sha256)

    text_pts = client.scroll(TEXT_COLLECTION, scroll_filter=flt, limit=10_000, with_payload=True)[0]
    image_pts = client.scroll(IMAGE_COLLECTION, scroll_filter=flt, limit=10_000, with_payload=True)[0]
    print(f'Points lus : {len(text_pts)} texte/tableau, {len(image_pts)} image')
    check('Points présents pour ce document', bool(text_pts) and bool(image_pts))

    required = {'document_id', 'document_sha256', 'source_filename', 'page', 'element_id',
                'modality', 'embedding_model', 'source_pdf'}
    missing = [str(p.id) for p in text_pts + image_pts if not required <= set(p.payload)]
    check('Provenance complète sur chaque point', not missing, f'{len(missing)} incomplets')
    check('Modèles d’embedding attendus',
          all(p.payload['embedding_model'] == TEXT_MODEL for p in text_pts)
          and all(p.payload['embedding_model'] == IMAGE_MODEL for p in image_pts))

    pdf_path = PROJECT_DIR / text_pts[0].payload['source_pdf']
    check('PDF conservé dans le projet', pdf_path.is_file() and sha256(pdf_path.read_bytes()) == args.sha256,
          pdf_path.relative_to(PROJECT_DIR).as_posix())
    pdf = pymupdf.open(pdf_path)

    # Échantillons texte et tableau comparés au PDF conservé.
    for modality in ('text', 'table'):
        pts = sorted((p for p in text_pts if p.payload['modality'] == modality),
                     key=lambda p: (p.payload['page'], p.payload['chunk_id']))
        sample = next((p for p in pts if p.payload['page'] == 5), pts[0] if pts else None)
        if sample is None:
            check(f'Échantillon {modality}', False, 'aucun point'); continue
        pl = sample.payload
        page = pdf[pl['page'] - 1]
        if modality == 'text':
            source = page.get_text('text', sort=True)
        else:
            source = '\n'.join('\n'.join(' | '.join(str(v or '').strip() for v in r) for r in t.extract())
                               for t in page.find_tables().tables)
        print(f"  {pl['chunk_id']} p.{pl['page']} : {norm(pl['content'])[:160]!r}")
        check(f"Contenu {modality} {pl['chunk_id']} présent page {pl['page']} du PDF",
              norm(pl['content']) in norm(source))

    # Toutes les images : fichier présent, empreinte, correspondance avec la page source.
    for p in sorted(image_pts, key=lambda p: p.payload['element_id']):
        pl = p.payload
        path = PROJECT_DIR / pl['image_path']
        ok = (not Path(pl['image_path']).is_absolute() and path.is_file()
              and sha256(path.read_bytes()) == pl['image_sha256']
              and pl['image_sha256'] in page_png_hashes(pdf, pl['page']))
        check(f"Image {pl['element_id']} ({pl.get('figure_id')}) = image de la page {pl['page']}", ok, pl['image_path'])

    # Requêtes filtrées sur ce document et cette version.
    from llama_index.embeddings.huggingface import HuggingFaceEmbedding
    emb = HuggingFaceEmbedding(model_name=TEXT_MODEL, device='cpu')
    q = emb.get_query_embedding(args.text_query)
    del emb
    hits = client.query_points(TEXT_COLLECTION, query=q, query_filter=flt, limit=3, with_payload=True).points
    print(f'\nRequête texte : {args.text_query!r}')
    for h in hits:
        print(f"  {h.score:.3f}  {h.payload['chunk_id']}  p.{h.payload['page']}  {norm(h.payload['content'])[:110]!r}")

    from sentence_transformers import SentenceTransformer
    clip = SentenceTransformer(IMAGE_MODEL, device='cpu')
    qv = np.asarray(clip.encode([args.image_query], normalize_embeddings=True), dtype=np.float32)[0]
    hits = client.query_points(IMAGE_COLLECTION, query=qv.tolist(), query_filter=flt, limit=3, with_payload=True).points
    print(f'\nRequête CLIP : {args.image_query!r}')
    for h in hits:
        print(f"  {h.score:.3f}  {h.payload['element_id']}  {h.payload.get('figure_id')}  p.{h.payload['page']}  {h.payload['image_path']}")
    print('(Pertinence des résultats : à juger manuellement, non évaluée automatiquement.)')

    print(f'\n{sum(results)} réussis, {len(results) - sum(results)} échoués')
    return 0 if all(results) else 1


if __name__ == '__main__':
    sys.exit(main())
