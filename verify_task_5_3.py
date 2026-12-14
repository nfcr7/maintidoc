"""Vérification de la tâche 5.3 : téléversement administrateur, remplacement, base des politiques sans recréation.

[RÉEL] auth.py (Argon2id), doc_access.py (SQLite jetable), API FastAPI servie par uvicorn en HTTP, ingest.ingest
       (extraction PyMuPDF, découpage, identifiants déterministes, validation, activation, nettoyage), registre
       data/documents, Qdrant (Docker) — documents jetables TEST-UP-* SEULEMENT, nettoyés au début et à la fin.
[MOCK] encodeurs (vecteurs factices déterministes, aucun modèle chargé) ; aucune génération (aucune question posée
       au fournisseur : la récupération de preuves est appelée directement).

Comptes et politiques : bases jetables (test_auth_fixtures). La base réelle des politiques, la base réelle des
comptes et les points SAN-MAN-001 sont seulement LUS (empreintes avant/après).

Usage : .venv\\Scripts\\python verify_task_5_3.py
"""
from __future__ import annotations

import hashlib
import io
import json
import logging
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

TMP = Path(tempfile.mkdtemp(prefix='maintidoc_53_'))
os.environ['MAINTIDOC_UPLOAD_DIR'] = str(TMP / 'uploads')
os.environ['MAINTIDOC_UPLOAD_MAX_MB'] = '1'
os.environ['MAINTIDOC_UPLOAD_MAX_PAGES'] = '4'
import test_auth_fixtures as fx  # noqa: E402
AUTH_DB = fx.use_disposable_auth_db()   # + base des politiques jetable, initialisée explicitement
POLICY_OK = os.environ['MAINTIDOC_POLICY_DB']
MISSING = str(TMP / 'absente' / 'policies.db')
os.environ['MAINTIDOC_POLICY_DB'] = MISSING   # démarrage de l'API sur une base ABSENTE (ne doit rien créer)

import httpx  # noqa: E402
import numpy as np  # noqa: E402
import pymupdf  # noqa: E402
from PIL import Image  # noqa: E402
from qdrant_client.models import FieldCondition, FilterSelector, Filter, MatchValue  # noqa: E402

import api  # noqa: E402
import auth  # noqa: E402
import doc_access  # noqa: E402
import ingest  # noqa: E402
import retrieval  # noqa: E402
from qdrant_store import IMAGE_COLLECTION, IMAGE_DIM, TEXT_COLLECTION, TEXT_DIM, get_client  # noqa: E402
from versions import DOCUMENTS_DIR, read_current  # noqa: E402

PORT = 8768
BASE = f'http://127.0.0.1:{PORT}'
A, B, C = 'TEST-UP-A', 'TEST-UP-B', 'TEST-UP-C'
TEST_IDS = (A, B, C)
UPLOADS = Path(os.environ['MAINTIDOC_UPLOAD_DIR'])
results, LOGS, TOKENS = [], [], []
COUNT = {'text_loader': 0, 'image_loader': 0, 'text_vectors': 0, 'image_vectors': 0}
HOOK: dict = {}


def check(name, ok, detail=''):
    results.append(bool(ok))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f' — {detail}' if detail else ''))


class Capture(logging.Handler):
    def emit(self, record):
        LOGS.append(record.getMessage())


logging.getLogger().addHandler(Capture())
logging.getLogger().setLevel(logging.INFO)


def fake_vec(text: str, dim: int) -> np.ndarray:
    v = np.random.default_rng(int(hashlib.sha256(text.encode()).hexdigest()[:8], 16)).standard_normal(dim)
    return (v / np.linalg.norm(v)).astype(np.float32)


class FakeText:
    def get_text_embedding_batch(self, texts):
        if HOOK.get('during_embed'):
            HOOK.pop('during_embed')()
        COUNT['text_vectors'] += len(texts)
        return [fake_vec(t, TEXT_DIM).tolist() for t in texts]

    def get_query_embedding(self, q):
        return fake_vec(q, TEXT_DIM).tolist()


class FakeClip:
    def encode(self, ims, normalize_embeddings=True, show_progress_bar=False):
        COUNT['image_vectors'] += len(ims)
        return np.stack([fake_vec(hashlib.sha256(im.tobytes()).hexdigest(), IMAGE_DIM) for im in ims])


def text_loader():
    COUNT['text_loader'] += 1
    return FAKE_TEXT


def image_loader():
    COUNT['image_loader'] += 1
    return FAKE_CLIP


FAKE_TEXT, FAKE_CLIP = FakeText(), FakeClip()
api.RES.text_encoder = text_loader     # encodeurs du backend (jamais rechargés par l'ingestion)
api.RES.image_encoder = image_loader


_PDFS: dict = {}


def make_pdf(marker: str, pages: int = 2, image: bool = True, password: str | None = None) -> bytes:
    """PDF synthétique ; mêmes arguments → mêmes OCTETS (PyMuPDF date chaque fichier : mémorisé)."""
    key = (marker, pages, image, password)
    if key not in _PDFS:
        _PDFS[key] = _make_pdf(marker, pages, image, password)
    return _PDFS[key]


def _make_pdf(marker, pages, image, password) -> bytes:
    doc = pymupdf.open()
    for n in range(1, pages + 1):
        page = doc.new_page()
        page.insert_textbox(pymupdf.Rect(50, 50, 550, 300), f'Procedure de test page {n}. Code {marker}. '
                            f'Verifier le module {n} avant remise en service.', fontsize=11)
        if image and n == 1:
            im = Image.new('RGB', (220, 160), (30 + len(marker) % 200, 120, 200))
            buf = io.BytesIO()
            im.save(buf, format='PNG')
            page.insert_image(pymupdf.Rect(50, 320, 270, 480), stream=buf.getvalue())
    kw = {'encryption': pymupdf.PDF_ENCRYPT_AES_256, 'owner_pw': password, 'user_pw': password} if password else {}
    out = doc.tobytes(**kw)
    doc.close()
    return out


def flt(doc_id, sha=None):
    must = [FieldCondition(key='document_id', match=MatchValue(value=doc_id))]
    if sha:
        must.append(FieldCondition(key='document_sha256', match=MatchValue(value=sha)))
    return Filter(must=must)


def points(client, doc_id, sha=None):
    return sum(client.count(c, count_filter=flt(doc_id, sha), exact=True).count for c in (TEXT_COLLECTION,
                                                                                         IMAGE_COLLECTION))


def cleanup(client):
    for d in TEST_IDS:
        for c in (TEXT_COLLECTION, IMAGE_COLLECTION):
            client.delete(c, points_selector=FilterSelector(filter=flt(d)), wait=True)
        shutil.rmtree(DOCUMENTS_DIR / d, ignore_errors=True)


def digest(p: Path):
    return p.exists() and hashlib.sha256(p.read_bytes()).hexdigest()


def san_digest(client):
    h, n = hashlib.sha256(), 0
    for coll in (TEXT_COLLECTION, IMAGE_COLLECTION):
        pts, off = [], None
        while True:
            batch, off = client.scroll(coll, scroll_filter=flt('SAN-MAN-001'), limit=256, offset=off,
                                       with_vectors=True, with_payload=True)
            pts += batch
            if off is None:
                break
        for p in sorted(pts, key=lambda p: str(p.id)):
            h.update(f'{coll}|{p.id}|'.encode() + json.dumps([p.vector, p.payload], sort_keys=True).encode())
        n += len(pts)
    reg = DOCUMENTS_DIR / 'SAN-MAN-001' / 'current.json'
    return n, h.hexdigest(), digest(reg)


def login(acc):
    h = fx.bearer(acc)
    TOKENS.append(h['Authorization'].split()[1])
    return h


def upload(h, data: bytes | None = None, *, stream=None, **params):
    kw = {'content': stream if stream is not None else data,
          'headers': {**(h or {}), 'Content-Type': 'application/pdf'}}
    return httpx.post(f'{BASE}/admin/documents/upload', params=params, timeout=120, **kw)


def code(r):
    try:
        d = r.json().get('detail')
        return d.get('code') if isinstance(d, dict) else r.status_code
    except ValueError:
        return r.status_code


def uploads_empty():
    return not UPLOADS.exists() or not any(UPLOADS.iterdir())


def evidence(client, doc_id):
    sha = retrieval.current_version(doc_id)
    if not sha:
        return None, ''
    out = retrieval.retrieve(client, 'procedure de test code', '', doc_id, sha, text_encoder=FAKE_TEXT)
    return sha, ' '.join(json.dumps(e, ensure_ascii=False, default=str) for e in out['evidence'])


def listed(h):
    return {d['document_id']: d for d in httpx.get(f'{BASE}/documents', headers=h, timeout=30).json()}


# --- Parties ---

def part_policy_store(ADM):
    r = httpx.get(f'{BASE}/documents', headers=ADM, timeout=30)
    check('[RÉEL] Démarrage de l’API sur une base des politiques ABSENTE : rien n’est créé ; accès refusé (503, '
          'administrateur compris) avec message de reprise',
          not Path(MISSING).exists() and not Path(MISSING).parent.exists() and r.status_code == 503
          and code(r) == 'policy_unavailable' and 'doc_access.py init' in r.text and 'restaurez' in r.text,
          f'{r.status_code}')
    rq = httpx.post(f'{BASE}/query', headers=ADM, json={'question': 'test', 'document_id': 'SAN-MAN-001',
                                                     'document_sha256': read_current('SAN-MAN-001')['document_sha256']},
                    timeout=30)
    pol = httpx.get(f'{BASE}/admin/document-policies', headers=ADM, timeout=30)
    check('[RÉEL] Base absente : question documentaire et administration des politiques refusées (503), base '
          'toujours absente', rq.status_code == 503 and pol.status_code == 503 and not Path(MISSING).exists(),
          f'query {rq.status_code} {rq.text[:200]}, policies {pol.status_code}')
    corrupt = TMP / 'corrupt.db'
    corrupt.write_bytes(b'ceci n est pas une base sqlite ' * 50)
    before = digest(corrupt)
    os.environ['MAINTIDOC_POLICY_DB'] = str(corrupt)
    r = httpx.get(f'{BASE}/documents', headers=ADM, timeout=30)
    rp = httpx.put(f'{BASE}/admin/document-policies/SAN-MAN-001', headers=ADM, json={'allowed_roles': ['reader']},
                   timeout=30)
    check('[RÉEL] Base ALTÉRÉE : lecture et écriture refusées (503, message de reprise), fichier non modifié',
          r.status_code == 503 and rp.status_code == 503 and 'doc_access.py init' in r.text
          and digest(corrupt) == before, f'{r.status_code}/{rp.status_code}')
    blank = TMP / 'uninit.db'
    with sqlite3.connect(blank) as con:
        con.executescript(doc_access.SCHEMA)
        con.execute('INSERT INTO document_policies VALUES (?, ?, ?, ?)',
                    ('SAN-MAN-001', '["reader"]', '2026-01-01T00:00:00+00:00', 'x'))
    con.close()
    os.environ['MAINTIDOC_POLICY_DB'] = str(blank)
    r = httpx.get(f'{BASE}/documents', headers=ADM, timeout=30)
    check('[RÉEL] Base jamais initialisée (schéma sans marqueur) : refus 503 (code uninitialized), aucun accès par '
          'défaut', r.status_code == 503 and 'uninitialized' in r.text)
    env = {**os.environ, 'MAINTIDOC_POLICY_DB': MISSING, 'PYTHONIOENCODING': 'utf-8'}
    cli = subprocess.run([sys.executable, 'doc_access.py', 'check'], capture_output=True, text=True, env=env,
                         encoding='utf-8')
    check('[RÉEL] CLI « doc_access.py check » sur base absente : code 1, message de reprise, rien créé',
          cli.returncode == 1 and 'doc_access.py init' in cli.stderr and not Path(MISSING).exists())
    os.environ['MAINTIDOC_POLICY_DB'] = POLICY_OK
    pol = doc_access.policies()
    r = httpx.get(f'{BASE}/documents', headers=ADM, timeout=30)
    check('[RÉEL] Base jetable initialisée EXPLICITEMENT (commande de première installation) : politiques '
          'existantes servies normalement', r.status_code == 200
          and pol.get('SAN-MAN-001', {}).get('allowed_roles') == ['reader', 'technician'])


def part_unauthorized(client, R, T, ADM):
    pdf = make_pdf('NOAUTH-1')
    before = (COUNT.copy(), points(client, A), (DOCUMENTS_DIR / A).exists())
    resp = {'sans jeton': upload(None, pdf, mode='new', document_id=A),
            'jeton invalide': upload({'Authorization': 'Bearer faux-jeton'}, pdf, mode='new', document_id=A),
            'reader': upload(R, pdf, mode='new', document_id=A),
            'technician': upload(T, pdf, mode='new', document_id=A),
            'reader + paramètres forgés': upload(R, pdf, mode='new', document_id=A, role='admin',
                                                  permission='documents.ingest'),
            'technician en remplacement': upload(T, pdf, mode='replace', document_id='SAN-MAN-001',
                                                 confirm_replace='true', expected_sha256='0' * 64)}
    statuses = {k: v.status_code for k, v in resp.items()}
    check('[RÉEL] Requêtes non autorisées refusées AVANT toute ingestion (401 sans/mauvais jeton, 403 reader et '
          'technician, même avec rôle/permission forgés en paramètres)',
          statuses == {'sans jeton': 401, 'jeton invalide': 401, 'reader': 403, 'technician': 403,
                       'reader + paramètres forgés': 403, 'technician en remplacement': 403}
          and (COUNT, points(client, A), (DOCUMENTS_DIR / A).exists()) == before and uploads_empty(), str(statuses))
    r = upload(ADM, pdf, mode='new', document_id=A, path='C:/Windows/win.ini')
    r2 = upload(ADM, pdf, mode='new', document_id=A, url='http://exemple.invalid/x.pdf')
    r3 = upload(ADM, pdf, mode='new', document_id=A, document_id_2='x', confirm_replace='true')
    check('[RÉEL] Admin : paramètres supplémentaires (chemin, URL, inconnus) refusés (422 unsupported_parameter), '
          'rien ingéré', [code(x) for x in (r, r2, r3)] == ['unsupported_parameter'] * 3
          and not (DOCUMENTS_DIR / A).exists())
    bad_ids = ['../evil', 'A/B', '', '.hidden', 'x' * 65, 'TEST UP']
    rs = [upload(ADM, pdf, mode='new', document_id=d) for d in bad_ids]
    check('[RÉEL] Identifiants de document invalides refusés (422), aucun dossier créé hors du registre',
          all(code(x) == 'invalid_document_id' for x in rs) and not (DOCUMENTS_DIR.parent / 'evil').exists()
          and uploads_empty())


def part_invalid_files(ADM):
    big = b'%PDF-1.4\n' + b'0' * (1024 * 1024 + 10)

    def chunks():
        for i in range(0, len(big), 65536):
            yield big[i:i + 65536]
    cases = {
        'vide': (upload(ADM, b'', mode='new', document_id=A), 'empty_file'),
        'pas un PDF (texte)': (upload(ADM, b'Bonjour, ceci est du texte.' * 10, mode='new', document_id=A), 'not_pdf'),
        'PNG renommé': (upload(ADM, bytes.fromhex('89504e470d0a1a0a') + b'0' * 200, mode='new', document_id=A,
                               filename='image.pdf'), 'not_pdf'),
        'PDF malformé': (upload(ADM, b'%PDF-1.7\n' + os.urandom(3000), mode='new', document_id=A), 'malformed_pdf'),
        'PDF chiffré': (upload(ADM, make_pdf('SECRET', password='mot-de-passe-test'), mode='new', document_id=A),
                        'encrypted_pdf'),
        'trop de pages': (upload(ADM, make_pdf('PAGES', pages=5, image=False), mode='new', document_id=A),
                          'too_many_pages'),
        'trop gros (Content-Length)': (upload(ADM, big, mode='new', document_id=A), 'too_large'),
        'trop gros (envoi par morceaux, sans longueur)': (upload(ADM, stream=chunks(), mode='new', document_id=A),
                                                          'too_large'),
    }
    got = {k: (v[0].status_code, code(v[0])) for k, v in cases.items()}
    check('[RÉEL] Fichiers invalides refusés avec un code clair : vide, non-PDF, malformé, chiffré, trop de pages, '
          'trop gros (limite appliquée pendant la réception, aussi sans Content-Length)',
          all(got[k][1] == v[1] for k, v in cases.items()) and not (DOCUMENTS_DIR / A).exists(), str(got))
    check('[RÉEL] Fichiers temporaires supprimés après chaque refus (dossier géré vide)', uploads_empty())


def part_new_and_grant(client, R, ADM, admin_id):
    pdf = make_pdf('ALPHA-111')
    evil = '..\\..\\..\\Windows\\evil<>|name.pdf'
    n0 = dict(COUNT)
    r = upload(ADM, pdf, mode='new', document_id=A, filename=evil)
    out = r.json() if r.status_code == 200 else {}
    cur = read_current(A) or {}
    sha = hashlib.sha256(pdf).hexdigest()
    check('[RÉEL] Nouveau PDF (admin) : ingéré, validé, activé (current.json = cette version), résultat réel renvoyé',
          r.status_code == 200 and out.get('outcome') == 'created' and cur.get('document_sha256') == sha
          and out.get('text_points', 0) > 0 and out.get('image_points') == 1
          and points(client, A, sha) == out['text_points'] + out['image_points'], f'{r.status_code} {str(out)[:160]}')
    stored = sorted(p.relative_to(DOCUMENTS_DIR).as_posix() for p in (DOCUMENTS_DIR / A).rglob('*') if p.is_file())
    check('[RÉEL] Nom de fichier hostile : métadonnée d’affichage seulement ; stockage sous un nom fixe dans le '
          'registre, rien hors du dossier du document, temporaire supprimé',
          out.get('source_filename') == 'evil<>|name.pdf' and f'{A}/{sha[:16]}/source.pdf' in stored
          and not any('evil' in s for s in stored) and uploads_empty()
          and not any(p.name.startswith('evil') for p in DOCUMENTS_DIR.parent.rglob('evil*')), str(stored))
    check('[MOCK encodeurs] Encodeurs DU BACKEND réutilisés (aucun modèle chargé par l’ingestion)',
          COUNT['text_loader'] > n0['text_loader'] and COUNT['image_loader'] > n0['image_loader'])
    check('[RÉEL] Nouveau document : administrateurs seulement (aucune politique) ; reader ne le voit pas, admin oui',
          doc_access.get_roles(A) is None and A not in listed(R) and A in listed(ADM)
          and out.get('access') == 'administrateurs seulement')
    g = httpx.put(f'{BASE}/admin/document-policies/{A}', headers=ADM, json={'allowed_roles': ['reader']}, timeout=30)
    vis = listed(R)
    s, ev = evidence(client, A)
    check('[RÉEL] Droit accordé par le panneau des politiques existant : reader voit le document ; la récupération '
          'renvoie ses preuves (version activée)',
          g.status_code == 200 and A in vis and vis[A]['document_sha256'] == sha and s == sha and 'ALPHA-111' in ev)
    return sha


def part_repeat(client, ADM, sha_a):
    pdf = make_pdf('ALPHA-111')
    before = (dict(COUNT), points(client, A), read_current(A)['revision'],
              sorted(p.name for p in (DOCUMENTS_DIR / A).iterdir()))
    r1 = upload(ADM, pdf, mode='new', document_id=A, filename='autre-nom.pdf')
    r2 = upload(ADM, pdf, mode='replace', document_id=A, confirm_replace='true', expected_sha256=sha_a)
    after = (dict(COUNT), points(client, A), read_current(A)['revision'],
             sorted(p.name for p in (DOCUMENTS_DIR / A).iterdir()))
    check('[RÉEL] Même PDF renvoyé (nouvel essai après délai, ou en remplacement) : « already_current », aucun '
          'embedding calculé, aucun point ni dossier en plus, révision inchangée',
          r1.status_code == r2.status_code == 200 and r1.json()['outcome'] == r2.json()['outcome'] == 'already_current'
          and before[1:] == after[1:] and before[0]['text_vectors'] == after[0]['text_vectors']
          and before[0]['image_vectors'] == after[0]['image_vectors'], f'{r1.status_code} {r1.text[:300]} | {r2.status_code} {r2.text[:200]}')
    # Ingestion idempotente du pipeline lui-même (identifiants déterministes) : seconde passe sans écriture.
    tmp = TMP / 'direct.pdf'
    tmp.write_bytes(pdf)
    vec0 = COUNT['text_vectors']
    rep = ingest.ingest(tmp, A, client=client, text_encoder=text_loader, image_encoder=image_loader)
    check('[RÉEL] Pipeline appelé deux fois sur le même PDF : mêmes identifiants, 0 vecteur recalculé, même nombre '
          'de points', rep['maintidoc_text_computed'] == 0 and COUNT['text_vectors'] == vec0
          and points(client, A) == before[1], rep.get('maintidoc_text_embedding'))


def part_replace(client, R, ADM, admin_id, sha_a):
    v2 = make_pdf('BRAVO-222')
    sha2 = hashlib.sha256(v2).hexdigest()
    pol_events = len(doc_access.events())
    nc = upload(ADM, v2, mode='replace', document_id=A, expected_sha256=sha_a)
    ne = upload(ADM, v2, mode='replace', document_id=A, confirm_replace='true')
    nf = upload(ADM, v2, mode='replace', document_id=A, confirm_replace='false', expected_sha256=sha_a)
    nn = upload(ADM, v2, mode='new', document_id=A)
    stale = upload(ADM, v2, mode='replace', document_id=A, confirm_replace='true', expected_sha256='a' * 64)
    unk = upload(ADM, v2, mode='replace', document_id=C, confirm_replace='true', expected_sha256=sha_a)
    check('[RÉEL] Remplacement sans confirmation, sans version attendue, ou via « nouveau » : refusé, rien modifié',
          [code(x) for x in (nc, ne, nf, nn)] == ['confirmation_required', 'expected_version_required',
                                                   'confirmation_required', 'document_exists']
          and read_current(A)['document_sha256'] == sha_a and not (DOCUMENTS_DIR / A / sha2[:16]).exists())
    check('[RÉEL] Remplacement périmé (version attendue ≠ courante) : 409 stale_version ; document inconnu : 404 ; '
          'rien modifié', code(stale) == 'stale_version' and stale.status_code == 409 and code(unk) == 'unknown_document'
          and read_current(A)['document_sha256'] == sha_a and not (DOCUMENTS_DIR / C).exists())
    r = upload(ADM, v2, mode='replace', document_id=A, confirm_replace='true', expected_sha256=sha_a,
               filename='manuel-v2.pdf')
    out = r.json() if r.status_code == 200 else {}
    s, ev = evidence(client, A)
    check('[RÉEL] Remplacement confirmé : nouvelle version activée, ancienne nettoyée de Qdrant ; la récupération '
          'utilise la nouvelle version seulement',
          r.status_code == 200 and out.get('outcome') == 'replaced' and out.get('previous_sha256') == sha_a
          and s == sha2 and 'BRAVO-222' in ev and 'ALPHA-111' not in ev and points(client, A, sha_a) == 0
          and points(client, A, sha2) > 0, f'{r.status_code} {str(out)[:120]}')
    check('[RÉEL] Remplacement : droits conservés tels quels (reader), aucune écriture de politique ; reader voit la '
          'nouvelle version', doc_access.get_roles(A) == ['reader'] and len(doc_access.events()) == pol_events
          and listed(R)[A]['document_sha256'] == sha2)
    replay = upload(ADM, make_pdf('CHARLIE-333'), mode='replace', document_id=A, confirm_replace='true',
                    expected_sha256=sha_a)
    check('[RÉEL] Rejeu de l’ancienne demande (attend encore v1) avec un autre PDF : 409 périmée, v2 reste courante',
          code(replay) == 'stale_version' and read_current(A)['document_sha256'] == sha2)
    return sha2


def part_failures(client, ADM, admin2, sha2):
    v3 = make_pdf('DELTA-444')
    sha3 = hashlib.sha256(v3).hexdigest()
    real = ingest.embed_texts
    ingest.embed_texts = lambda records, loader=None: (_ for _ in ()).throw(RuntimeError('panne provoquée (test)'))
    try:
        r = upload(ADM, v3, mode='replace', document_id=A, confirm_replace='true', expected_sha256=sha2)
    finally:
        ingest.embed_texts = real
    s, ev = evidence(client, A)
    check('[RÉEL] Échec avant activation (panne d’embedding) : 500 « aucune nouvelle version activée » ; l’ancienne '
          'version reste courante et utilisable', r.status_code == 500 and code(r) == 'ingestion_failed'
          and read_current(A)['document_sha256'] == sha2 and s == sha2 and 'BRAVO-222' in ev and uploads_empty())
    # Admin rétrogradé PENDANT l'ingestion (après la vérification d'entrée) : rien n'est activé.
    H2 = login(admin2)
    HOOK['during_embed'] = lambda: auth.set_role(admin2['username'], 'reader')
    r = upload(H2, v3, mode='replace', document_id=A, confirm_replace='true', expected_sha256=sha2)
    s, ev = evidence(client, A)
    check('[RÉEL] Compte rétrogradé pendant l’ingestion : revérifié avant l’activation → 403, v2 reste courante',
          r.status_code == 403 and code(r) == 'not_authorized_at_activation'
          and read_current(A)['document_sha256'] == sha2 and s == sha2 and 'BRAVO-222' in ev)
    auth.set_role(admin2['username'], 'admin')
    H2 = login(admin2)
    HOOK['during_embed'] = lambda: auth.set_active(admin2['username'], False)
    nb = make_pdf('ECHO-555')
    r = upload(H2, nb, mode='new', document_id=B)
    check('[RÉEL] Compte désactivé pendant l’ingestion d’un NOUVEAU document : 403, document non enregistré, aucun '
          'point ni dossier de version restant (jamais publiable plus tard)',
          r.status_code == 403 and read_current(B) is None and points(client, B) == 0
          and not any((DOCUMENTS_DIR / B).glob('*/source.pdf')) and B not in listed(ADM), f'{r.status_code}')
    auth.set_active(admin2['username'], True)
    HOOK.clear()
    # Verrou des tâches lourdes : ni ingestion pendant une question, ni l'inverse.
    api.RES.workflow_lock.acquire()
    try:
        busy = upload(ADM, nb, mode='new', document_id=B)
        q = httpx.post(f'{BASE}/query', headers=ADM, json={'question': 'test', 'document_id': A,
                                                                 'document_sha256': sha2}, timeout=30)
    finally:
        api.RES.workflow_lock.release()
    check('[RÉEL] Même verrou que les questions : téléversement refusé (503 busy) pendant une tâche lourde, sans '
          'lecture ni écriture ; question refusée pendant une ingestion (même verrou)',
          busy.status_code == 503 and code(busy) == 'busy' and q.status_code == 503 and read_current(B) is None
          and uploads_empty(), f'{busy.status_code}/{q.status_code}')


def part_cli(client):
    pdf = TMP / 'cli.pdf'
    pdf.write_bytes(make_pdf('FOXTROT-666', image=False))
    real_t = ingest.embed_texts
    ingest.embed_texts = lambda records: np.stack([fake_vec(r['embed_text'], TEXT_DIM) for r in records])
    argv = sys.argv
    sys.argv = ['ingest.py', '--pdf', str(pdf), '--document-id', C]
    try:
        rc = ingest.main()
    finally:
        sys.argv, ingest.embed_texts = argv, real_t
    cur = read_current(C) or {}
    check('[RÉEL] CLI ingest.py inchangée : ingestion d’un PDF local (nom du fichier conservé), code 0',
          rc == 0 and cur.get('source_filename') == 'cli.pdf' and points(client, C) > 0)


def part_ui(reader, admin):
    """Streamlit AppTest → HTTP → API. (AppTest ne pilote pas st.file_uploader : l'envoi réel est vérifié au navigateur.)"""
    from streamlit.testing.v1 import AppTest
    os.environ['MAINTIDOC_API_URL'] = BASE

    def login_ui(acc):
        at = AppTest.from_file('app.py', default_timeout=120)
        at.run()
        next(t for t in at.text_input if t.label == 'Identifiant').input(acc['username'])
        next(t for t in at.text_input if t.label == 'Mot de passe').input(acc['password'])
        next(b for b in at.button if b.label == 'Se connecter').click().run()
        return at

    r = login_ui(reader)
    check('[UI→HTTP] Reader : aucun panneau de téléversement', not r.exception
          and not any(x.label == 'Opération' for x in r.radio)
          and not any(b.label == 'Téléverser et indexer' for b in r.button))
    a = login_ui(admin)
    go = lambda: next(b for b in a.button if b.label == 'Téléverser et indexer')
    new_disabled = go().disabled
    next(x for x in a.radio if x.label == 'Opération').set_value('Remplacer un document existant').run()
    target = next(x for x in a.selectbox if x.label == 'Document à remplacer')
    empty = target.value is None and not any('Je confirme' in c.label for c in a.checkbox) and go().disabled
    target.set_value(A).run()
    conf = [c for c in a.checkbox if c.label == f'Je confirme le remplacement de la version courante de {A}']
    shown = ' '.join(str(c.value) for c in a.caption)
    if conf:
        conf[0].check().run()
    check('[UI→HTTP] Admin : panneau présent ; remplacement sans document présélectionné ; version courante affichée '
          '; case de confirmation propre au document ; bouton désactivé sans fichier',
          not a.exception and new_disabled and empty and len(conf) == 1
          and read_current(A)['document_sha256'][:16] in shown and go().disabled)


def main() -> int:
    print(f'[RÉEL] auth, politiques, API HTTP (uvicorn), ingest.ingest, registre, Qdrant (TEST-UP-*) ; '
          f'[MOCK] encodeurs — données jetables dans {TMP}')
    import uvicorn
    client = get_client()
    cleanup(client)
    real = {p: digest(p) for p in (auth.DEFAULT_AUTH_DB, doc_access.DEFAULT_POLICY_DB)}
    san_before = san_digest(client)
    reader, tech, admin, admin2 = (fx.make_user('reader'), fx.make_user('technician'), fx.make_user('admin'),
                                   fx.make_user('admin'))
    server = uvicorn.Server(uvicorn.Config(api.app, host='127.0.0.1', port=PORT, log_level='warning'))
    threading.Thread(target=server.run, daemon=True).start()
    for _ in range(300):
        try:
            httpx.get(f'{BASE}/health', timeout=1)
            break
        except httpx.HTTPError:
            time.sleep(0.1)
    try:
        R, T, ADM = login(reader), login(tech), login(admin)
        admin_id = admin['user']['user_id']
        part_policy_store(ADM)
        part_unauthorized(client, R, T, ADM)
        part_invalid_files(ADM)
        sha_a = part_new_and_grant(client, R, ADM, admin_id)
        part_repeat(client, ADM, sha_a)
        sha2 = part_replace(client, R, ADM, admin_id, sha_a)
        part_failures(client, ADM, admin2, sha2)
        part_cli(client)
        part_ui(reader, admin)
    finally:
        server.should_exit = True
        time.sleep(1.5)
    logs = '\n'.join(LOGS)
    ok_log = [l for l in LOGS if l.startswith('ingestion : document ')]
    check('[RÉEL] Journal : acteur, document, version et résultat ; aucun jeton, aucun contenu du PDF',
          any(admin_id in l and A in l and 'replaced' in l for l in ok_log)
          and any('refusée' in l for l in LOGS) and TOKENS and not any(t in logs for t in TOKENS)
          and not any(m in logs for m in ('ALPHA-111', 'BRAVO-222', 'Procedure de test')))
    check('[RÉEL] Dossier temporaire géré vide en fin de test', uploads_empty())
    cleanup(client)
    check('[RÉEL] Documents TEST-UP-* nettoyés (points Qdrant et registre)',
          all(points(client, d) == 0 and not (DOCUMENTS_DIR / d).exists() for d in TEST_IDS))
    check('[RÉEL] Base réelle des comptes et base réelle des politiques intactes',
          {p: digest(p) for p in real} == real)
    san_after = san_digest(client)
    check('[LECTURE SEULE] SAN-MAN-001 : points (identifiants, vecteurs, payloads) et current.json inchangés',
          san_before == san_after and san_before[0] > 0, f'{san_before[0]} points, sha256 {san_before[1][:16]}…')
    shutil.rmtree(TMP, ignore_errors=True)
    print(f'\n{sum(results)} réussis, {len(results) - sum(results)} échoués')
    return 0 if all(results) else 1


if __name__ == '__main__':
    sys.exit(main())
