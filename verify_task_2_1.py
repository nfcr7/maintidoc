"""Contrôles headless de la tâche 2.1 (recherche/fusion). Lecture seule sur Qdrant.

Usage : .venv\\Scripts\\python verify_task_2_1.py
"""
from __future__ import annotations

import hashlib
import io
import json
import sys
from pathlib import Path

import pymupdf
from PIL import Image
from qdrant_client import QdrantClient
from qdrant_client.models import Distance, PointStruct, VectorParams

import retrieval
from extraction import parse_pdf
from qdrant_store import IMAGE_COLLECTION, TEXT_COLLECTION, get_client

DOC = 'SAN-MAN-001'
QUESTIONS = json.loads((Path(__file__).resolve().parent / 'eval' / 'questions_task_2_1.json').read_text(encoding='utf-8'))
results = []


def check(name, ok, detail=''):
    results.append(ok)
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f' — {detail}' if detail else ''))


def snapshot(client):
    out = {}
    for col in (TEXT_COLLECTION, IMAGE_COLLECTION):
        pts = sorted(client.scroll(col, limit=10_000, with_payload=True, with_vectors=True)[0], key=lambda p: str(p.id))
        out[col] = hashlib.sha256(json.dumps([[str(p.id), p.payload, [round(x, 7) for x in p.vector]] for p in pts],
                                             sort_keys=True).encode()).hexdigest()[:16]
    return out


def forbid(*_a, **_k):
    raise AssertionError('écriture interdite pendant la recherche')


def no_clip():
    raise AssertionError('CLIP chargé alors que la requête visuelle est vide')


def pdf_with_image(pages):
    """pages : liste de (texte, avec_image, légende ou None)."""
    doc = pymupdf.open()
    for text, with_image, caption in pages:
        page = doc.new_page()
        page.insert_textbox(pymupdf.Rect(50, 50, 550, 280), text, fontsize=11)
        if with_image:
            buf = io.BytesIO(); Image.new('RGB', (300, 200), 'gray').save(buf, format='PNG')
            page.insert_image(pymupdf.Rect(50, 300, 350, 500), stream=buf.getvalue())
            if caption:
                page.insert_text((50, 520), caption, fontsize=9)
    return doc.tobytes()


def main() -> int:
    client = get_client()
    sha = retrieval.current_version(DOC)
    before = snapshot(client)
    for name in ('upsert', 'upload_points', 'delete', 'set_payload', 'overwrite_payload', 'delete_payload',
                 'create_collection', 'delete_collection', 'update_vectors'):
        setattr(client, name, forbid)
    enc, clip = retrieval.load_text_encoder(), retrieval.load_image_encoder()

    # 1. Requêtes visuelles vides : branche ignorée, CLIP jamais appelé.
    for q in [q for q in QUESTIONS['questions'] if not q['visual_query']]:
        res = retrieval.retrieve(client, q['question'], '   ', DOC, sha, text_encoder=enc, image_encoder=no_clip)
        check(f"{q['qid']} : requête visuelle vide sans CLIP", res['visual_hits'] == [] and 'ignorée' in res['visual_branch']
              and all(p['image_rank'] is None for p in res['pages']), str([p['page'] for p in res['pages']]))

    # 2. Images décoratives exclues avant le top-k ; preuves sans doublon, provenance intacte.
    deco = {d['element_id'] for d in retrieval.decorative_images(client, DOC, sha)}
    for q in [q for q in QUESTIONS['questions'] if q['visual_query']]:
        res = retrieval.retrieve(client, q['question'], q['visual_query'], DOC, sha, text_encoder=enc, image_encoder=clip)
        ids = [e['id'] for e in res['evidence']]
        check(f"{q['qid']} : aucune image décorative parmi les candidats visuels",
              not deco & {h['id'] for h in res['visual_hits']}, f"visuel={[h['id'] for h in res['visual_hits']]}")
        check(f"{q['qid']} : preuves uniques et liées à la version courante",
              len(ids) == len(set(ids)) and all(e['document_sha256'] == sha and e['document_id'] == DOC for e in res['evidence']))

    # 3. Filtre de version : une autre empreinte ne renvoie rien.
    other = '0' * 64
    res = retrieval.retrieve(client, QUESTIONS['questions'][0]['question'], QUESTIONS['questions'][0]['visual_query'],
                             DOC, other, text_encoder=enc, image_encoder=clip)
    check('Autre empreinte : aucun résultat', not res['text_hits'] and not res['visual_hits'] and not res['evidence'])

    # 4. Aucune écriture : identifiants, payloads et vecteurs inchangés.
    check('Qdrant inchangé après les recherches (IDs, payloads, vecteurs)', snapshot(get_client()) == before, str(before))

    # 5. Une image sans rôle (ancien payload) reste éligible : sémantique du filtre vérifiée en mémoire.
    mem = QdrantClient(':memory:')
    mem.create_collection(IMAGE_COLLECTION, vectors_config=VectorParams(size=2, distance=Distance.COSINE))
    base = {'document_id': DOC, 'document_sha256': sha, 'page': 1}
    mem.upsert(IMAGE_COLLECTION, points=[
        PointStruct(id=1, vector=[1, 0], payload={**base, 'element_id': 'DECO', 'image_role': 'decorative'}),
        PointStruct(id=2, vector=[1, 0.1], payload={**base, 'element_id': 'SANS-ROLE'}),
        PointStruct(id=3, vector=[1, 0.2], payload={**base, 'element_id': 'INCONNU', 'image_role': 'unknown'})])

    class FakeClip:
        def encode(self, *_a, **_k):
            import numpy as np
            return np.array([[1.0, 0.0]])
    hits = retrieval.search_images(mem, FakeClip(), 'x', DOC, sha, top_k=1)
    check('Exclusion avant le top-k : le top-1 n’est pas la décorative (pourtant la plus proche)',
          [h['element_id'] for h in hits] == ['SANS-ROLE'])
    hits = retrieval.search_images(mem, FakeClip(), 'x', DOC, sha, top_k=5)
    check('Images sans rôle ou « unknown » éligibles', {h['element_id'] for h in hits} == {'SANS-ROLE', 'INCONNU'})

    # 6. Règle de classement : indépendante du numéro de page, prudente sans légendes.
    _, _, ims = parse_pdf(pdf_with_image([
        ('1. Installation\nTexte de procedure.', True, 'FIG-01 : schema de raccordement'),
        ('Rapport annuel\nPage de titre', True, None),
        ('2. Maintenance\nVerifier les ventilateurs.', True, None)]), 't.pdf')
    roles = [(i['page'], i['image_role']) for i in ims]
    check('Classement : légendée → technical, page de titre en page 2 → decorative, page de section sans légende → unknown',
          roles == [(1, 'technical'), (2, 'decorative'), (3, 'unknown')], str(roles))
    _, _, ims = parse_pdf(pdf_with_image([('Couverture', True, None), ('Contenu sans titres numerotes', True, None)]), 'u.pdf')
    check('Document sans aucune légende : rien de décoratif', all(i['image_role'] == 'unknown' for i in ims),
          str([(i['page'], i['image_role']) for i in ims]))

    print(f'\n{sum(results)} réussis, {len(results) - sum(results)} échoués')
    return 0 if all(results) else 1


if __name__ == '__main__':
    sys.exit(main())
