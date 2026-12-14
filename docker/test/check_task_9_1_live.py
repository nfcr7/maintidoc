"""Tâche 9.1 — contrôles RÉELS sur les conteneurs (images 9.1), sans navigateur.

  .venv\\Scripts\\python docker\\test\\check_task_9_1_live.py <wav> <fichier_mots_de_passe.json>

- Backend EN SERVICE (127.0.0.1:8000) : seulement des requêtes NON authentifiées (refus 401) ; aucun compte réel utilisé.
- Instance ISOLÉE (127.0.0.1:8100, conteneur t91-backend) : même image 9.1, copie des données, base de comptes de test
  séparée (t91-tech, t91-reader) ; vraie transcription Groq whisper-large-v3-turbo et vraie question /query.
Le WAV est une voix de synthèse Windows (anglaise) lisant une phrase française : pas un micro réel.
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import httpx

LIVE, ISO = 'http://127.0.0.1:8000', 'http://127.0.0.1:8100'
wav = Path(sys.argv[1]).read_bytes()
pw = json.loads(Path(sys.argv[2]).read_text())
RESULTS = []


def check(name, cond, detail=''):
    RESULTS.append({'check': name, 'ok': bool(cond), 'detail': str(detail)[:400]})
    print(('PASS ' if cond else 'FAIL ') + name + (f' — {detail}' if detail else ''))


WAVH = {'Content-Type': 'audio/wav'}
with httpx.Client(base_url=LIVE, timeout=30) as c:
    r = c.post('/voice/transcribe', content=wav, headers=WAVH)
    check('EN SERVICE : /voice/transcribe sans jeton → 401', r.status_code == 401, r.status_code)
    r = c.post('/voice/transcribe', content=wav, headers={**WAVH, 'Authorization': 'Bearer faux-jeton'})
    check('EN SERVICE : /voice/transcribe jeton invalide → 401', r.status_code == 401, r.status_code)
    r = c.post('/query', json={'question': 'x'})
    check('EN SERVICE : /query sans jeton → 401 (inchangé)', r.status_code == 401, r.status_code)

with httpx.Client(base_url=ISO, timeout=httpx.Timeout(900, connect=5)) as c:
    def login(u):
        r = c.post('/auth/login', json={'username': u, 'password': pw[u]})
        return {'Authorization': f"Bearer {r.json()['token']}"}
    H = login('t91-tech')
    st = c.get('/status', headers=H).json()
    check('ISOLÉE : /status annonce la dictée (Groq whisper-large-v3-turbo)',
          st['voice']['available'] and st['voice']['model'] == 'whisper-large-v3-turbo', st['voice'])
    r = c.post('/voice/transcribe', content=b'', headers={**H, **WAVH})
    check('ISOLÉE : enregistrement vide → 422 (aucun appel Groq)', r.status_code == 422, r.text)
    r = c.post('/voice/transcribe', content=wav, headers={**H, 'Content-Type': 'audio/webm'})
    check('ISOLÉE : mauvais type → 415', r.status_code == 415, r.status_code)
    t = time.time()
    r = c.post('/voice/transcribe', content=wav, headers={**H, **WAVH})
    body = r.json()
    check('ISOLÉE : vraie transcription Groq (technicien)', r.status_code == 200 and body.get('text'),
          f"{r.status_code} {body} en {time.time() - t:.1f} s")
    check('ISOLÉE : réponse sans clé ni audio', 'gsk_' not in r.text and set(body) == {'text', 'model', 'audio_seconds',
                                                                                     'seconds'}, sorted(body))
    HR = login('t91-reader')
    r = c.post('/voice/transcribe', content=wav, headers={**HR, **WAVH})
    check('ISOLÉE : lecteur autorisé (permission query)', r.status_code == 200, r.status_code)
    # Question française confirmée → /query existant (comme « Envoyer »)
    docs = c.get('/documents', headers=H).json()
    san = next(d for d in docs if d['document_id'] == 'SAN-MAN-001')
    q = 'Que signifie le voyant orange sur le SAN-LAB 2000 ?'
    t = time.time()
    res = c.post('/query', headers=H, json={'question': q, 'document_id': san['document_id'],
                                            'document_sha256': san['document_sha256'], 'provider': 'auto',
                                            'visual_query': '', 'num_ctx': 4096, 'top_pages': 3, 'max_images': 0,
                                            'rerank': False}).json()
    out = res.get('result') or {}
    claims = (out.get('answer') or {}).get('claims') or []
    check('ISOLÉE : question française → réponse avec sources', res['status'] in ('answered', 'needs_clarification')
          and (claims and all(cl['sources'] for cl in claims) or res['status'] == 'needs_clarification'),
          f"{res['status']} · {out.get('provider')} {out.get('model')} · {time.time() - t:.0f} s · "
          + ' | '.join(cl['text'][:120] + ' [' + ','.join(s['unit_id'] for s in cl['sources']) + ']' for cl in claims))
    log = [line for line in __import__('subprocess').run(['docker', 'logs', 't91-backend'], capture_output=True,
                                                          text=True).stderr.splitlines() if 'voice.transcribe' in line]
    check('ISOLÉE : journal = issue et durée, jamais le texte', log and all('SAN' not in x and 'voyant' not in x
                                                                           for x in log), log[-2:])

ok = sum(r['ok'] for r in RESULTS)
print(f'\n{ok}/{len(RESULTS)} PASS (contrôles RÉELS conteneurs)')
Path(__file__).with_name('results_9_1_live.json').write_text(json.dumps(RESULTS, ensure_ascii=False, indent=1),
                                                             encoding='utf-8')
sys.exit(0 if ok == len(RESULTS) else 1)
