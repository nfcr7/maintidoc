"""Tâche 9.1 — contrôles SIMULÉS (aucun appel Groq réel, aucun micro, aucun navigateur).

  .venv\\Scripts\\python docker\\test\\check_task_9_1.py

1. voice.py : WAV vide/court/long/muet/illisible/trop gros refusés ; erreurs Groq typées ; appel Groq simulé
   (MockTransport) avec le bon modèle et la langue ; aucun fichier temporaire.
2. voice_ui.py : texte lu = réponse affichée sans identifiants de sources ; sérialisation sûre (pas de </script>
   ni de balise exécutable injectable).
3. Endpoint /voice/transcribe (TestClient, authentification réelle de l'API mais résolution de jeton simulée) :
   401 sans jeton / jeton invalide, 415 mauvais type, 413 trop gros, erreur fournisseur → message, succès.
4. app.py (Streamlit AppTest, API simulée) : la transcription relue n'atteint /query qu'UNE fois, y compris après
   plusieurs réaffichages ; une erreur de transcription laisse la question tapée fonctionner ; « Ask MaintiDoc »
   et la clarification passent toujours par /query ; l'approbation de ticket reste un bouton explicite.
"""
from __future__ import annotations

import io
import json
import math
import os
import struct
import sys
import tempfile
import wave
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)

import httpx  # noqa: E402

RESULTS = []


def check(name, cond, detail=''):
    RESULTS.append({'check': name, 'ok': bool(cond), 'detail': str(detail)[:300]})
    print(('PASS ' if cond else 'FAIL ') + name + (f' — {detail}' if detail and not cond else ''))


def wav(seconds=2.0, amp=8000, rate=16000):
    buf = io.BytesIO()
    with wave.open(buf, 'wb') as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(rate)
        n = int(seconds * rate)
        w.writeframes(b''.join(struct.pack('<h', int(amp * math.sin(i / 8))) for i in range(n)))
    return buf.getvalue()


# --- 1. voice.py ---
import voice  # noqa: E402

for label, data, code in [('vide', b'', 'empty_audio'), ('trop court', wav(0.2), 'empty_audio'),
                          ('muet', wav(2, amp=0), 'silent_audio'), ('illisible', b'RIFFxxxxWAVEjunk', 'unsupported_audio'),
                          ('trop long', wav(31, rate=8000), 'audio_too_long'), ('trop gros', b'0' * 1_600_000, 'audio_too_large')]:
    try:
        voice.inspect_wav(data)
        check(f'voice: enregistrement {label} refusé', False, 'accepté')
    except voice.VoiceError as e:
        check(f'voice: enregistrement {label} refusé ({e.code})', e.code == code, e.code)

seen = {}


def groq_ok(request: httpx.Request):
    seen['url'] = str(request.url); seen['auth'] = request.headers.get('authorization')
    seen['body'] = request.read()
    return httpx.Response(200, json={'text': ' Le SAN-LAB 2000 affiche l’alarme E12. '})


tmp_before = set(os.listdir(tempfile.gettempdir()))
out = voice.transcribe(wav(2), 'gsk_test', transport=httpx.MockTransport(groq_ok))
check('voice: transcription simulée renvoie le texte nettoyé', out['text'] == 'Le SAN-LAB 2000 affiche l’alarme E12.', out)
check('voice: endpoint Groq audio/transcriptions + clé backend en en-tête',
      seen['url'].endswith('/openai/v1/audio/transcriptions') and seen['auth'] == 'Bearer gsk_test', seen.get('url'))
check('voice: modèle whisper-large-v3-turbo et langue fr envoyés',
      b'whisper-large-v3-turbo' in seen['body'] and b'name="language"\r\n\r\nfr' in seen['body'])
check('voice: aucun fichier temporaire créé', set(os.listdir(tempfile.gettempdir())) - tmp_before == set())
for status, code in [(401, 'provider_auth'), (429, 'provider_rate_limit'), (503, 'provider_unavailable'),
                     (400, 'provider_request')]:
    try:
        voice.transcribe(wav(2), 'k', transport=httpx.MockTransport(
            lambda r, s=status: httpx.Response(s, json={'error': {'message': 'x'}})))
        check(f'voice: erreur Groq {status} signalée', False)
    except voice.VoiceError as e:
        check(f'voice: erreur Groq {status} → {code}', e.code == code, e.code)
try:
    voice.transcribe(wav(2), 'k', transport=httpx.MockTransport(lambda r: httpx.Response(200, json={'text': '  '})))
    check('voice: transcription vide refusée', False)
except voice.VoiceError as e:
    check('voice: transcription vide refusée', e.code == 'empty_transcript')


def boom(request):
    raise httpx.ConnectError('down')


try:
    voice.transcribe(wav(2), 'k', transport=httpx.MockTransport(boom))
except voice.VoiceError as e:
    check('voice: Groq injoignable → provider_unavailable', e.code == 'provider_unavailable')
try:
    voice.transcribe(wav(2), '')
except voice.VoiceError as e:
    check('voice: clé absente → groq_not_configured (503)', e.code == 'groq_not_configured' and e.status == 503)

# --- 2. voice_ui.py ---
import voice_ui  # noqa: E402

resp = {'result': {'status': 'answered', 'answer': {'status': 'answered', 'claims': [
    {'text': 'Selon P52-TEXT-C00/P5, la température maximale est **90 °C** (à vérifier).', 'sources': []},
    {'text': 'Le tableau P12-TAB01-C00/R2 indique probablement 37 kW.', 'sources': []}], 'ocr_warnings': []}}}
txt = voice_ui.speech_text(resp)
check('ui: identifiants de sources non prononcés', 'P52' not in txt and 'TAB01' not in txt, txt)
check('ui: qualifications conservées (à vérifier, probablement)', 'à vérifier' in txt and 'probablement' in txt, txt)
check('ui: balisage Markdown retiré', '**' not in txt, txt)
clar = {'result': {'status': 'answered', 'answer': {'status': 'needs_clarification',
                                                    'clarification_question': 'Quel équipement ?', 'claims': []}}}
check('ui: clarification lue', voice_ui.speech_text(clar) == 'Clarification nécessaire : Quel équipement ?')
check('ui: erreur de validation → rien à lire',
      voice_ui.speech_text({'result': {'status': 'validation_failed', 'answer': {}}}) == '')
evil = '</script><script>alert(1)</script><img src=x onerror=alert(2)> & " '
html = voice_ui.avatar_html('idle', evil)
payload = html.split('<script id="payload" type="application/json">')[1].split('</script>')[0]
check('ui: texte hostile sans </script>, <img> ni & dans la page',
      '</script><script>alert' not in html and '<img src=x' not in html and '<' not in payload and '&' not in payload)
check('ui: texte hostile relu à l’identique par JSON.parse', json.loads(payload)['text'] == evil)
check('ui: aucun innerHTML ni eval dans le composant', 'innerHTML' not in html and 'eval(' not in html)
check('ui: état inconnu ramené à idle', json.loads(voice_ui.avatar_html('hack').split(
    'type="application/json">')[1].split('</script>')[0])['state'] == 'idle')

# --- 3. Endpoint (TestClient : lifespan non lancé, aucun modèle chargé) ---
from fastapi.testclient import TestClient  # noqa: E402

import api  # noqa: E402
import auth  # noqa: E402

USER = {'user_id': 'u1', 'username': 't', 'role': 'reader', 'permissions': ['query']}


def fake_require(token, permission):
    if token != 'good':
        raise auth.AuthError('unauthenticated', 'Session invalide.')
    return USER


client = TestClient(api.app)
with mock.patch.object(auth, 'require', fake_require), \
        mock.patch.object(api.generation, 'load_settings', lambda: {'groq_key': 'gsk_x', 'groq_configured': True}):
    r = client.post('/voice/transcribe', content=wav(2), headers={'Content-Type': 'audio/wav'})
    check('api: sans jeton → 401', r.status_code == 401, r.status_code)
    r = client.post('/voice/transcribe', content=wav(2), headers={'Content-Type': 'audio/wav',
                                                                   'Authorization': 'Bearer bad'})
    check('api: jeton invalide → 401', r.status_code == 401, r.status_code)
    H = {'Authorization': 'Bearer good'}
    r = client.post('/voice/transcribe', content=b'abc', headers={**H, 'Content-Type': 'text/plain'})
    check('api: type non audio/wav → 415', r.status_code == 415, r.status_code)
    r = client.post('/voice/transcribe', content=b'0' * 1_600_000, headers={**H, 'Content-Type': 'audio/wav'})
    check('api: corps trop gros → 413', r.status_code == 413, r.status_code)
    r = client.post('/voice/transcribe', content=b'', headers={**H, 'Content-Type': 'audio/wav'})
    check('api: enregistrement vide → 422 empty_audio', r.status_code == 422 and
          r.json()['detail']['code'] == 'empty_audio', r.text)
    real_tr = voice.transcribe
    with mock.patch.object(voice, 'transcribe', lambda d, k: real_tr(d, k, transport=httpx.MockTransport(
            lambda req: httpx.Response(503, text='down')))):
        r = client.post('/voice/transcribe', content=wav(2), headers={**H, 'Content-Type': 'audio/wav'})
    check('api: Groq en panne → 502 provider_unavailable', r.status_code == 502 and
          r.json()['detail']['code'] == 'provider_unavailable', r.text)
    with mock.patch.object(voice, 'transcribe', lambda d, k: real_tr(d, k, transport=httpx.MockTransport(
            lambda req: httpx.Response(200, json={'text': 'Pompe P-101 alarme A12'})))):
        r = client.post('/voice/transcribe', content=wav(2), headers={**H, 'Content-Type': 'audio/wav'})
    check('api: succès simulé → texte, modèle, durée', r.status_code == 200 and r.json()['text'] ==
          'Pompe P-101 alarme A12' and r.json()['model'] == 'whisper-large-v3-turbo', r.text)
    check('api: réponse sans clé Groq', 'gsk_' not in r.text)

# --- 4. app.py (AppTest, API simulée) ---
from streamlit.testing.v1 import AppTest  # noqa: E402

CALLS = []
TRANSCRIBE = {'mode': 'ok'}
CLAIM_SRC = {'unit_id': 'P05-TEXT-C00', 'page': 5, 'document_id': 'DOC', 'document_sha256': 'a' * 64,
             'extraction_method': None, 'header': '', 'text': 'Extrait'}


def query_result(body):
    clar = 'clarif' in body['question'] and not body.get('followup')
    ans = ({'status': 'needs_clarification', 'clarification_question': 'Quel équipement ?', 'claims': [],
            'ocr_warnings': [], 'missing_information': None} if clar else
           {'status': 'answered', 'clarification_question': None, 'missing_information': None, 'ocr_warnings': [],
            'claims': [{'text': 'Réponse sur ' + body['question'], 'sources': [CLAIM_SRC]}]})
    return {'status': 'needs_clarification' if clar else 'answered', 'failed': False, 'errors': [],
            'question': body['question'], 'followup': bool(body.get('followup')), 'document_id': 'DOC',
            'document_sha256': 'a' * 64, 'document_revision': 1, 'route': 'document', 'proposal': None,
            'mcp_calls': [], 'mcp_results': [], 'limitations': [], 'retrieval': None, 'figures': [], 'plan': None,
            'plan_info': {}, 'selected_tool': 'search_text', 'round': 1, 'rounds': [], 'calls': [], 'call_budget': 3,
            'budget_exhausted': False, 'trace': [], 'timings': {'planning_s': 1, 'retrieval_s': 1,
                                                                'generation_s': 1, 'total_s': 3},
            'pending_clarification': {'original_question': body['question'],
                                      'clarification_question': 'Quel équipement ?'} if clar else None,
            'result': {'status': 'answered', 'calls': [], 'provider_requested': 'auto', 'provider': 'groq',
                       'model': 'm', 'seconds': 1, 'fallback': None, 'budget': None, 'answer': ans,
                       'units_sent': [], 'screening': {}, 'errors': [], 'drafts': [], 'deterministic': None}}


def handler(request: httpx.Request):
    path = request.url.path
    CALLS.append((request.method, path, request.content.decode('utf-8', 'replace')
                  if path == '/query' else len(request.content)))
    if path == '/auth/login':
        return httpx.Response(200, json={'token': 'tok', 'user': {'user_id': 'u1'}})
    if path == '/auth/me':
        return httpx.Response(200, json={'user_id': 'u1', 'username': 'tech', 'role': 'technician',
                                         'permissions': ['documents.read', 'query', 'proposals.manage'],
                                         'expires_at': '2026-12-14'})
    if path == '/status':
        return httpx.Response(200, json={'busy': False, 'models_loaded': [], 'groq_configured': True,
                                         'default_groq_model': 'g', 'default_ollama_model': 'o',
                                         'providers': ['auto', 'groq', 'ollama'], 'max_submission_calls': 3,
                                         'reranker_default': False, 'mcp': {'connected': True, 'tools': []},
                                         'voice': {'available': True, 'model': 'whisper-large-v3-turbo',
                                                   'max_seconds': 30.0, 'max_bytes': 1500000}})
    if path == '/documents':
        return httpx.Response(200, json=[{'document_id': 'DOC', 'document_sha256': 'a' * 64, 'usable': True,
                                          'source_filename': 'doc.pdf', 'revision': 1, 'reason': None}])
    if path == '/voice/transcribe':
        if TRANSCRIBE['mode'] == 'error':
            return httpx.Response(502, json={'detail': {'code': 'provider_unavailable', 'message': 'Groq KO'}})
        return httpx.Response(200, json={'text': 'Alarme E12 sur P-101', 'model': 'whisper-large-v3-turbo',
                                         'audio_seconds': 2.0, 'seconds': 0.4})
    if path == '/query':
        return httpx.Response(200, json=query_result(json.loads(request.content)))
    if path == '/auth/logout':
        return httpx.Response(200, json={'ok': True})
    return httpx.Response(404, json={'detail': 'x'})


_RealClient = httpx.Client


def patched_client(*a, **kw):
    kw['transport'] = httpx.MockTransport(handler)
    return _RealClient(*a, **kw)


def queries():
    return [json.loads(c[2]) for c in CALLS if c[1] == '/query']


def button(at, label):
    return next(b for b in at.button if b.label == label)


with mock.patch.object(httpx, 'Client', patched_client):
    at = AppTest.from_file(str(ROOT / 'app.py'), default_timeout=60)
    at.session_state['auth'] = {'token': 'tok', 'user_id': 'u1'}
    at.run()
    check('app: rendu sans exception', not at.exception, at.exception)
    labels = [b.label for b in at.button]
    check('app: zone « Assistant vocal » présente', any('Assistant vocal' in m.value for m in at.markdown))
    check('app: bouton Transcrire présent et désactivé sans enregistrement',
          button(at, 'Transcrire (envoi à Groq)').disabled, labels)
    check('app: mention de l’envoi à Groq visible', any('Groq' in c.value and 'envoyé' in c.value for c in at.caption))
    # Transcription réussie (l'enregistrement est simulé : AppTest ne pilote pas le micro → état posé directement)
    at.session_state['voice'] = {'hash': 'h', 'meta': {'model': 'whisper-large-v3-turbo', 'audio_seconds': 2.0,
                                                       'seconds': 0.4}}
    at.session_state['voice_transcript'] = 'Alarme E12 sur P-101'
    at.run()
    ta = next(t for t in at.text_area if t.label.startswith('Transcription à relire'))
    check('app: transcription affichée et modifiable', ta.value == 'Alarme E12 sur P-101')
    check('app: aucune question envoyée avant « Envoyer »', not queries())
    ta.set_value('Alarme E-12 sur la pompe P-101 corrigée')
    at.run()
    button(at, 'Envoyer').click()
    at.run()
    q = queries()
    check('app: « Envoyer » → exactement 1 POST /query', len(q) == 1, len(q))
    check('app: texte CORRIGÉ envoyé tel quel', q and q[0]['question'] == 'Alarme E-12 sur la pompe P-101 corrigée',
          q and q[0]['question'])
    check('app: même chemin que la saisie (document, fournisseur)', q and q[0].get('document_id') == 'DOC'
          and q[0]['provider'] == 'auto')
    for _ in range(3):
        at.run()
    check('app: 3 réaffichages → toujours 1 seul POST /query', len(queries()) == 1, len(queries()))
    check('app: réponse et source affichées', any('Réponse sur Alarme E-12' in m.value for m in at.markdown)
          and any('P05-TEXT-C00' in c.value for c in at.caption))
    check('app: transcription effacée après envoi', 'voice_transcript' not in at.session_state)
    # Erreur de transcription → la saisie au clavier marche
    TRANSCRIBE['mode'] = 'error'
    at.session_state['voice'] = {'hash': 'h2', 'error': 'API 502 (provider_unavailable) : Groq KO'}
    at.run()
    check('app: erreur de transcription affichée', any('Transcription impossible' in e.value for e in at.error))
    at.text_area(key='question_text').set_value('Question tapée après échec vocal')
    at.run()
    button(at, 'Ask MaintiDoc').click()
    at.run()
    check('app: question tapée envoyée malgré l’échec vocal', queries()[-1]['question'] == 'Question tapée après échec vocal'
          and len(queries()) == 2, len(queries()))
    # Clarification : réponse dictée → champ « Votre précision », envoi par le bouton existant
    at.text_area(key='question_text').set_value('clarif pompe')
    at.run()
    button(at, 'Ask MaintiDoc').click()
    at.run()
    check('app: clarification demandée', any('Clarification demandée' in m.value for m in at.markdown))
    at.session_state['voice'] = {'hash': 'h3', 'meta': {}}
    at.session_state['voice_transcript'] = 'la pompe P-101'
    at.run()
    button(at, 'Utiliser comme précision').click()
    at.run()
    reply = next(t for t in at.text_input if t.label == 'Votre précision')
    check('app: précision remplie par la dictée, sans envoi', reply.value == 'la pompe P-101' and len(queries()) == 3,
          (reply.value, len(queries())))
    button(at, 'Répondre et relancer').click()
    at.run()
    last = queries()[-1]
    check('app: clarification renvoyée par le flux existant (followup)', last.get('followup', {}).get('reply') ==
          'la pompe P-101' and last['question'] == 'clarif pompe' and len(queries()) == 4, last)
    check('app: aucune exception finale', not at.exception, at.exception)
    tc = [c for c in CALLS if c[1] == '/voice/transcribe']
    check('app: aucun appel de transcription sans clic « Transcrire »', not tc, tc)

# Approbation : contrôle explicite inchangé (comparaison textuelle avec la sauvegarde d'avant 9.1)
src_now = (ROOT / 'app.py').read_text(encoding='utf-8')
src_old = (ROOT / 'backup/task_9_1_before/app.py').read_text(encoding='utf-8')
seg = lambda s: s[s.index('# --- Brouillon de ticket'):]
check('app: section brouillon/approbation identique à la version d’avant 9.1', seg(src_now) == seg(src_old))
check('app: la dictée n’appelle jamais /approve', 'approve' not in src_now[src_now.index('# --- Assistant vocal'):
                                                                        src_now.index('def show_avatar')])

ok = sum(r['ok'] for r in RESULTS)
print(f'\n{ok}/{len(RESULTS)} PASS (contrôles SIMULÉS)')
(ROOT / 'docker/test/results_9_1_mocked.json').write_text(json.dumps(RESULTS, ensure_ascii=False, indent=1),
                                                         encoding='utf-8')
sys.exit(0 if ok == len(RESULTS) else 1)
