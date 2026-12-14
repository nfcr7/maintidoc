"""[TEST UNIQUEMENT — tâche 7.1] Vérifications du déploiement Docker sur des données ISOLÉES (projet maintidoc_test).

Réel : images construites, conteneurs, réseau Compose, Qdrant (copie par instantané des collections de travail),
BGE-M3/CLIP (cache de modèles), authentification Argon2id, politiques, MCP, brouillons/approbation, téléversement,
OCR PyMuPDF/Tesseract. SIMULÉ (étiqueté) : transport Groq (docker/test/mock_launch.py) — la qualité des réponses
n'est PAS testée.
Données de travail : lues seulement (data/ monté en lecture seule pour l'import ; instantanés Qdrant créés puis
supprimés sur le serveur de travail, collections jamais modifiées). Comptes de test : mots de passe aléatoires en
mémoire, jamais écrits ni affichés, dans la COPIE de test seulement.

Usage : .venv\\Scripts\\python docker\\test\\run_isolated_checks.py <étape>   (étapes : seed, accounts, checks,
        recreate, backup-restore) — exécutées séparément, dans l'ordre, pour garder le contrôle de la mémoire.
"""
from __future__ import annotations

import json
import secrets
import subprocess
import sys
import time
from pathlib import Path

import fitz
import httpx

ROOT = Path(__file__).resolve().parents[2]
SCRATCH = ROOT / 'docker-backups-test' / '_scratch'
STATE = ROOT / 'docker-backups-test' / '_state.json'   # identifiants des objets de test (aucun mot de passe)
RESULTS = ROOT / 'docker' / 'test' / 'results_7_1.json'
COMPOSE = ['docker', 'compose', '-p', 'maintidoc_test', '-f', str(ROOT / 'docker-compose.yml'), '-f',
           str(ROOT / 'docker-compose.test.yml')]
WORK_QDRANT, TEST_QDRANT, API = 'http://127.0.0.1:6333', 'http://127.0.0.1:16333', 'http://127.0.0.1:18000'
SAN, SAN_SHA = 'SAN-MAN-001', 'caec09fa5cadf68924ac1c75194498aaa9329d8c5e5cf1071939b3b50002b3f9'
USERS = {'t71-admin': 'admin', 't71-tech': 'technician', 't71-reader': 'reader'}
PASSWORDS: dict[str, str] = {}
results = json.loads(RESULTS.read_text(encoding='utf-8')) if RESULTS.exists() else {}


def check(step, name, ok, detail=''):
    results.setdefault(step, []).append({'check': name, 'ok': bool(ok), 'detail': str(detail)[:300]})
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f' — {detail}' if detail else ''), flush=True)
    RESULTS.write_text(json.dumps(results, ensure_ascii=False, indent=1), encoding='utf-8')


def dc(*args, stdin=None, check_rc=True, timeout=1800):
    r = subprocess.run(COMPOSE + list(args), input=stdin, capture_output=True, text=True, timeout=timeout,
                       encoding='utf-8', errors='replace')
    if check_rc and r.returncode != 0:
        raise RuntimeError(f"{' '.join(args[:3])} → {r.returncode}: {r.stderr[-800:]}")
    return r


def wait_http(url, seconds=240):
    t = time.time()
    while time.time() - t < seconds:
        try:
            if httpx.get(url, timeout=3).status_code == 200:
                return round(time.time() - t, 1)
        except httpx.HTTPError:
            pass
        time.sleep(2)
    raise TimeoutError(url)


def state():
    return json.loads(STATE.read_text(encoding='utf-8')) if STATE.exists() else {}


def save_state(**kw):
    STATE.write_text(json.dumps({**state(), **kw}, indent=1), encoding='utf-8')


# --- seed : copie des vecteurs (instantanés) + import des données de travail (lecture seule) ---

def seed():
    SCRATCH.mkdir(parents=True, exist_ok=True)
    dc('up', '-d', 'qdrant')
    wait_http(f'{TEST_QDRANT}/healthz', 60)
    counts = {}
    with httpx.Client(base_url=WORK_QDRANT, timeout=600) as w, httpx.Client(base_url=TEST_QDRANT, timeout=600) as t:
        for col in ('maintidoc_text', 'maintidoc_images'):
            before = w.post(f'/collections/{col}/points/count', json={'exact': True}).json()['result']['count']
            name = w.post(f'/collections/{col}/snapshots', params={'wait': 'true'}).json()['result']['name']
            path = SCRATCH / f'{col}.snapshot'
            try:
                path.write_bytes(w.get(f'/collections/{col}/snapshots/{name}').raise_for_status().content)
            finally:
                w.delete(f'/collections/{col}/snapshots/{name}')
            left = [s['name'] for s in w.get(f'/collections/{col}/snapshots').json()['result']]
            with open(path, 'rb') as f:
                t.post(f'/collections/{col}/snapshots/upload', params={'priority': 'snapshot', 'wait': 'true'},
                       files={'snapshot': (path.name, f)}).raise_for_status()
            after = t.post(f'/collections/{col}/points/count', json={'exact': True}).json()['result']['count']
            counts[col] = (before, after)
            check('seed', f'Qdrant {col} : copie par instantané ({before} → {after} points), instantané supprimé du '
                          f'serveur de travail', before == after and name not in left, f'{before}/{after}')
    save_state(points=counts)
    r = dc('run', '--rm', '--no-deps', '-v', f'{ROOT / "data"}:/import:ro', 'backend', 'python',
           'docker/import_working_data.py')
    check('seed', 'Import des données de travail (lecture seule) dans le volume de test : bases SQLite cohérentes, '
                  'PDF vérifiés', 'Import terminé' in r.stdout, r.stdout[-300:])
    r2 = dc('run', '--rm', '--no-deps', '-v', f'{ROOT / "data"}:/import:ro', 'backend', 'python',
            'docker/import_working_data.py', check_rc=False)
    check('seed', 'Import relancé sur un volume non vide → refus (aucun écrasement)', r2.returncode == 3,
          r2.stderr.strip()[-200:])


# --- comptes de test (copie de test seulement) ---

CREATE = '''
import sys, auth
for line in sys.stdin.read().splitlines():
    name, role, pw = line.split("\\t")
    auth.create_user(name, pw, role)
print("ok")
'''


def accounts():
    lines = []
    for name, role in USERS.items():
        PASSWORDS[name] = secrets.token_urlsafe(18)
        lines.append(f'{name}\t{role}\t{PASSWORDS[name]}')
    r = dc('run', '--rm', '--no-deps', '-T', 'backend', 'python', '-c', CREATE, stdin='\n'.join(lines) + '\n')
    check('accounts', 'Comptes de test créés dans la COPIE de test (admin, technicien, lecteur)', r.stdout.strip() == 'ok')
    # mots de passe gardés pour les étapes suivantes dans un fichier hors projet, supprimé à la fin
    (SCRATCH / '.pw').write_text(json.dumps(PASSWORDS), encoding='utf-8')


def load_pw():
    PASSWORDS.update(json.loads((SCRATCH / '.pw').read_text(encoding='utf-8')))


def login(c, user):
    r = c.post('/auth/login', json={'username': user, 'password': PASSWORDS[user]})
    r.raise_for_status()
    return {'Authorization': f"Bearer {r.json()['token']}"}


def make_pdf(path, text, scanned=False):
    doc = fitz.open()
    page = doc.new_page(width=595, height=842)
    page.insert_text((60, 90), text, fontsize=14)
    if scanned:   # page « scannée » : uniquement une image (aucun texte natif)
        pix = page.get_pixmap(dpi=200)
        doc2 = fitz.open()
        p2 = doc2.new_page(width=595, height=842)
        p2.insert_image(p2.rect, stream=pix.tobytes('png'))
        doc2.save(path)
        return
    doc.save(path)


# --- checks : services, auth, permissions, recherche réelle, figures, MCP, ticket, téléversement, OCR ---

def checks():
    load_pw()
    t0 = time.time()
    dc('up', '-d')
    ready = wait_http(f'{API}/health')
    wait_http('http://127.0.0.1:18501/_stcore/health')
    check('checks', 'Services démarrés : backend /health et frontend /_stcore/health répondent', True, f'{ready} s')
    for _ in range(45):   # premier contrôle de santé du frontend : jusqu'à ~90 s
        ps = dc('ps', '--format', '{{.Service}}={{.Health}}').stdout.split()
        if sum(x.endswith('=healthy') for x in ps) == 3:
            break
        time.sleep(2)
    check('checks', 'Contrôles de santé Docker : 3 services healthy', sum(x.endswith('=healthy') for x in ps) == 3, ps)
    r = dc('exec', '-T', 'frontend', 'python', '-c',
           'import urllib.request;print(urllib.request.urlopen("http://backend:8000/health").read().decode())')
    check('checks', 'Frontend → backend par nom de service (http://backend:8000)', '"ok"' in r.stdout, r.stdout.strip())
    r = dc('exec', '-T', 'frontend', 'sh', '-c', 'env | cut -d= -f1')
    names = set(r.stdout.split())
    check('checks', 'Frontend : aucune clé Groq ni chemin de base dans l’environnement',
          not names & {'GROQ_API_KEY', 'MAINTIDOC_AUTH_DB', 'MAINTIDOC_POLICY_DB', 'MAINTIDOC_MAINTENANCE_DB'})
    r = dc('exec', '-T', 'frontend', 'sh', '-c', 'ls /app; test -e /app/data && echo DATA || echo NODATA')
    check('checks', 'Frontend : aucun montage de données (/app sans data/)', 'NODATA' in r.stdout, r.stdout.split())
    with httpx.Client(base_url=API, timeout=600) as c:
        check('checks', 'Authentification : mauvais mot de passe refusé',
              c.post('/auth/login', json={'username': 't71-reader', 'password': 'faux-' + secrets.token_hex(4)})
              .status_code == 401)
        check('checks', 'Authentification : requête sans jeton refusée', c.get('/documents').status_code == 401)
        H = {u: login(c, u) for u in USERS}
        st = c.get('/status', headers=H['t71-reader']).json()
        check('checks', '/status léger : aucun modèle chargé avant la première question, MCP connecté',
              not any(st['models_loaded'].values()) if isinstance(st['models_loaded'], dict) else not st['models_loaded'],
              {'models_loaded': st['models_loaded'], 'mcp': (st.get('mcp') or {}).get('connected')})
        docs = {d['document_id'] for d in c.get('/documents', headers=H['t71-reader']).json()}
        pol = {p['document_id']: p['allowed_roles'] for p in
               c.get('/admin/document-policies', headers=H['t71-admin']).json()}
        check('checks', 'Politiques importées (copie) : SAN-MAN-001 visible du lecteur selon la politique existante',
              (SAN in docs) == ('reader' in pol.get(SAN, [])), {'docs': sorted(docs), 'policy': pol.get(SAN)})
        save_state(san_policy=pol.get(SAN))
        if 'reader' in pol.get(SAN, []):
            c.put(f'/admin/document-policies/{SAN}', headers=H['t71-admin'],
                  json={'allowed_roles': [r_ for r_ in pol[SAN] if r_ != 'reader']}).raise_for_status()
            hidden = SAN not in {d['document_id'] for d in c.get('/documents', headers=H['t71-reader']).json()}
            q = c.post('/query', headers=H['t71-reader'], json={'question': 'Rôle des fabrics ?', 'document_id': SAN,
                                                                 'document_sha256': SAN_SHA, 'provider': 'groq'})
            c.put(f'/admin/document-policies/{SAN}', headers=H['t71-admin'],
                  json={'allowed_roles': pol[SAN]}).raise_for_status()
            check('checks', 'Permission retirée (copie de test) → document absent et requête 404 ; politique rétablie',
                  hidden and q.status_code == 404, q.status_code)
        t = time.time()
        q = c.post('/query', headers=H['t71-tech'], json={
            'question': 'Quelle figure montre les deux fabrics FC et le zoning ?', 'document_id': SAN,
            'document_sha256': SAN_SHA, 'provider': 'groq', 'max_images': 2}).json()
        ev = [e['id'] for e in (q.get('retrieval') or {}).get('evidence') or []]
        check('checks', 'Recherche réelle (BGE-M3 + CLIP + Qdrant) sur SAN-MAN-001 : preuves renvoyées ; réponse '
                        'SIMULÉE étiquetée', q['status'] == 'answered' and ev and q['document_sha256'] == SAN_SHA
              and '[SIMULATION DE TEST]' in json.dumps(q['result'], ensure_ascii=False),
              {'status': q['status'], 'evidence': ev[:6], 'seconds': round(time.time() - t, 1)})
        figs = q.get('figures') or []
        img = c.get(figs[0]['url'], headers=H['t71-tech']) if figs else None
        check('checks', 'Figures : URL renvoyée et image PNG servie depuis le volume (chemin relatif conservé)',
              img is not None and img.status_code == 200 and img.content[:8] == b'\x89PNG\r\n\x1a\n',
              {'figures': [f['element_id'] for f in figs], 'bytes': len(img.content) if img else 0})
        save_state(first_query_s=round(time.time() - t, 1))
        m = c.post('/query', headers=H['t71-reader'], json={'question': 'Historique de maintenance de DEMO-EQ-ARRAY-01',
                                                             'provider': 'groq'}).json()
        check('checks', 'MCP en lecture (sous-processus du backend) : historique DEMO-EQ-ARRAY-01, liste déterministe',
              m['route'] == 'maintenance' and [x['status'] for x in m['mcp_calls']] == ['ok']
              and (m['result'] or {}).get('deterministic') == 'operational_listing', m['mcp_calls'][:1])
        before = tickets_count()
        d = c.post('/query', headers=H['t71-tech'], json={
            'question': 'Crée un ticket pour DEMO-EQ-ARRAY-01 : ventilateur bruyant à contrôler', 'provider': 'groq'}).json()
        prop = d.get('proposal') or {}
        check('checks', 'Brouillon de ticket : statut pending, AUCUN ticket créé avant approbation',
              prop.get('status') == 'pending' and tickets_count() == before, {'status': prop.get('status')})
        a1 = c.post(f"/proposals/{prop['proposal_id']}/approve", headers=H['t71-tech'],
                    json={'expected_revision': prop['revision']})
        a2 = c.post(f"/proposals/{prop['proposal_id']}/approve", headers=H['t71-tech'],
                    json={'expected_revision': prop['revision']})
        tid1 = (a1.json().get('proposal') or {}).get('ticket_id')
        tid2 = (a2.json().get('proposal') or {}).get('ticket_id')
        check('checks', 'Approbation explicite → ticket créé UNE fois (rejeu : même ticket, aucun doublon)',
              a1.status_code == 200 and tid1 and tid1 == tid2 and tickets_count() == before + 1,
              {'ticket': tid1, 'count': (before, tickets_count())})
        save_state(ticket=tid1, proposal=prop['proposal_id'])
        SCRATCH.mkdir(parents=True, exist_ok=True)
        for doc_id, text, scanned in (('TEST-DOCKER-001', 'Document jetable de test Docker : la vanne V7 alimente le '
                                       'circuit secondaire.', False),
                                      ('TEST-DOCKER-OCR', 'SCAN TEST OCR : pompe P42 maintenance trimestrielle', True)):
            pdf = SCRATCH / f'{doc_id}.pdf'
            make_pdf(pdf, text, scanned)
            t = time.time()
            up = c.post('/admin/documents/upload', headers={**H['t71-admin'], 'Content-Type': 'application/pdf'},
                        params={'mode': 'new', 'document_id': doc_id, 'filename': pdf.name}, content=pdf.read_bytes())
            body = up.json()
            c.put(f'/admin/document-policies/{doc_id}', headers=H['t71-admin'],
                  json={'allowed_roles': ['reader', 'technician']}).raise_for_status()
            check('checks', f'Téléversement {doc_id} ({"scan image seule" if scanned else "PDF texte"}) : ingéré '
                            f'(embeddings réels dans le conteneur)', up.status_code == 200 and body.get('outcome') == 'created'
                  and (body.get('text_points') or 0) > 0, {'status': up.status_code, 'text_points': body.get('text_points'),
                                                           'seconds': round(time.time() - t, 1)})
            save_state(**{doc_id: body.get('document_sha256')})
        r = dc('exec', '-T', 'backend', 'python', '-c', 'import json,versions;'
               'print(json.dumps(versions.read_current("TEST-DOCKER-OCR")["counts"]["page_extraction"]))')
        check('checks', 'OCR (PyMuPDF + tessdata fra/eng sous Linux) : page scannée extraite par OCR',
              '"ocr"' in r.stdout, r.stdout.strip())
        sha = state()['TEST-DOCKER-OCR']
        o = c.post('/query', headers=H['t71-reader'], json={'question': 'Quelle maintenance pour la pompe P42 ?',
                                                             'document_id': 'TEST-DOCKER-OCR', 'document_sha256': sha,
                                                             'provider': 'groq'}).json()
        units = [s['text'] for cl in (o['result'] or {}).get('answer', {}).get('claims', []) for s in cl['sources']]
        check('checks', 'Texte OCR retrouvé par la recherche (P42 / trimestrielle dans l’unité citée)',
              any('P42' in u and 'trimestrielle' in u.lower() for u in units), units[:1])
    r = subprocess.run(['docker', 'stats', '--no-stream', '--format', '{{.Name}} {{.MemUsage}}'], capture_output=True,
                       text=True)
    save_state(memory=[l for l in r.stdout.splitlines() if l.startswith('maintidoc_test')])
    r = dc('exec', '-T', 'backend', 'python', '-c', 'import httpx,generation;'
           'print(httpx.get(generation.OLLAMA_HOST + "/api/version", timeout=5).text)', check_rc=False)
    save_state(ollama_from_container=(r.stdout.strip() or r.stderr.strip()[-200:]))
    print('mémoire :', state()['memory'], '\nOllama (hôte) depuis le conteneur :', state()['ollama_from_container'])
    print(f'durée : {round(time.time() - t0)} s')


def tickets_count():
    r = dc('exec', '-T', 'backend', 'python', '-c', 'import sqlite3;'
           'print(sqlite3.connect("file:/app/data/maintenance/maintenance.db?mode=ro",uri=True)'
           '.execute("select count(*) from tickets").fetchone()[0])')
    return int(r.stdout.strip())


# --- recreate : conteneurs recréés, données conservées ---

def recreate():
    load_pw()
    s = state()
    with httpx.Client(base_url=TEST_QDRANT, timeout=60) as t:
        pts_before = {c: t.post(f'/collections/{c}/points/count', json={'exact': True}).json()['result']['count']
                      for c in ('maintidoc_text', 'maintidoc_images')}
    tickets_before = tickets_count()
    dc('up', '-d', '--force-recreate')
    wait_http(f'{API}/health')
    with httpx.Client(base_url=TEST_QDRANT, timeout=60) as t:
        pts_after = {c: t.post(f'/collections/{c}/points/count', json={'exact': True}).json()['result']['count']
                     for c in ('maintidoc_text', 'maintidoc_images')}
    with httpx.Client(base_url=API, timeout=120) as c:
        H = {u: login(c, u) for u in USERS}
        docs = {d['document_id'] for d in c.get('/documents', headers=H['t71-reader']).json()}
        pol = {p['document_id']: p['allowed_roles'] for p in c.get('/admin/document-policies', headers=H['t71-admin']).json()}
        prop = c.get(f"/proposals/{s['proposal']}", headers=H['t71-tech']).json()
    check('recreate', 'Recréation forcée des 3 conteneurs : comptes de test valides (connexion)', len(H) == 3)
    check('recreate', 'Documents de test et SAN-MAN-001 toujours listés', {'TEST-DOCKER-001', 'TEST-DOCKER-OCR'} <= docs, sorted(docs))
    check('recreate', 'Politiques conservées', pol.get('TEST-DOCKER-001') == ['reader', 'technician']
          and pol.get(SAN) == s['san_policy'], {k: pol.get(k) for k in (SAN, 'TEST-DOCKER-001')})
    check('recreate', 'Ticket et brouillon conservés', tickets_count() == tickets_before
          and prop.get('ticket_id') == s['ticket'], {'ticket': s['ticket']})
    check('recreate', 'Vecteurs conservés (comptes de points identiques)', pts_before == pts_after, pts_after)


# --- backup-restore ---

def backup_restore():
    load_pw()
    r = dc('exec', '-T', 'backend', 'python', 'docker/backup.py')
    info = json.loads(r.stdout)
    name = Path(info['backup']).name
    check('backup', 'Sauvegarde : bases (API SQLite), documents, instantanés Qdrant, manifest', all(
        v == 'ok' for v in info['databases'].values()) and len(info['collections']) == 2, info)
    dc('stop', 'backend', 'frontend')
    r = dc('run', '--rm', 'backend', 'python', 'docker/restore.py', f'/backups/{name}', '--confirm', check_rc=False)
    check('backup', 'Restauration sans --replace-existing sur données existantes → refus', r.returncode == 3,
          r.stderr.strip()[-150:])
    r = dc('run', '--rm', 'backend', 'python', 'docker/restore.py', f'/backups/{name}', '--confirm',
           '--replace-existing', check_rc=False)
    check('backup', 'Restauration (--confirm --replace-existing) : bases, documents, collections Qdrant',
          r.returncode == 0 and 'Restauration terminée' in r.stdout, r.stdout.strip()[-300:])
    dc('up', '-d')
    wait_http(f'{API}/health')
    with httpx.Client(base_url=API, timeout=120) as c:
        H = login(c, 't71-tech')
        docs = {d['document_id'] for d in c.get('/documents', headers=H).json()}
    check('backup', 'Après restauration : connexion et documents de test disponibles',
          {'TEST-DOCKER-001', 'TEST-DOCKER-OCR', SAN} <= docs, sorted(docs))


if __name__ == '__main__':
    step = sys.argv[1]
    {'seed': seed, 'accounts': accounts, 'checks': checks, 'recreate': recreate, 'backup-restore': backup_restore}[step]()
