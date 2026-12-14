"""MaintiDoc — transcription vocale (tâche 9.1) : enregistrement WAV court → texte, via Groq whisper-large-v3-turbo.

- Clé : celle du BACKEND (generation.load_settings), jamais transmise au frontend.
- Audio : gardé en mémoire seulement (aucun fichier temporaire), borné en taille et en durée, refusé s'il est vide
  ou silencieux. Jamais journalisé ni conservé ; seul le texte transcrit est renvoyé à l'utilisateur, qui le relit
  et le corrige AVANT tout envoi : la transcription ne déclenche jamais de question.
- Budget : ces appels sont distincts des appels de génération (MAX_SUBMISSION_CALLS) et ne passent pas par /query.
"""
from __future__ import annotations

import array
import io
import sys
import time
import wave

import httpx

import generation

STT_MODEL = 'whisper-large-v3-turbo'
LANGUAGE = 'fr'
MAX_SECONDS = 30.0
MIN_SECONDS = 0.5
MAX_BYTES = 1_500_000             # 30 s à 16 kHz mono 16 bits ≈ 0,96 Mo (format de st.audio_input)
SILENCE_PEAK = 200                # amplitude maximale (sur 32 767) en dessous de laquelle l'enregistrement est muet
TIMEOUT = httpx.Timeout(60.0, connect=5.0)


class VoiceError(RuntimeError):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status, self.code = status, code


def inspect_wav(data: bytes) -> float:
    """Durée en secondes d'un WAV PCM ; VoiceError si vide, trop gros, illisible, trop court/long ou muet."""
    if not data:
        raise VoiceError(422, 'empty_audio', 'Enregistrement vide : aucun son reçu.')
    if len(data) > MAX_BYTES:
        raise VoiceError(413, 'audio_too_large', f'Enregistrement trop volumineux (limite {MAX_BYTES // 1000} ko, '
                                                 f'environ {int(MAX_SECONDS)} s).')
    try:
        with wave.open(io.BytesIO(data)) as w:
            frames, rate, width, channels = w.getnframes(), w.getframerate(), w.getsampwidth(), w.getnchannels()
            pcm = w.readframes(frames)
    except (wave.Error, EOFError) as exc:
        raise VoiceError(415, 'unsupported_audio', f'Format audio non pris en charge (WAV PCM attendu) : {exc}') from None
    seconds = frames / rate if rate else 0.0
    if seconds < MIN_SECONDS:
        raise VoiceError(422, 'empty_audio', f'Enregistrement trop court ({seconds:.1f} s).')
    if seconds > MAX_SECONDS:
        raise VoiceError(413, 'audio_too_long', f'Enregistrement trop long ({seconds:.0f} s ; limite {int(MAX_SECONDS)} s).')
    if width == 2:
        samples = array.array('h', pcm[:len(pcm) - len(pcm) % 2])
        if sys.byteorder == 'big':
            samples.byteswap()
        if not samples or max(abs(min(samples)), max(samples)) < SILENCE_PEAK:
            raise VoiceError(422, 'silent_audio', 'Enregistrement muet : vérifiez le micro et parlez plus près.')
    return round(seconds, 1)


def transcribe(data: bytes, key: str, *, transport=None) -> dict:
    """Un seul appel Groq (aucune relance automatique). Renvoie {text, model, audio_seconds, seconds}."""
    if not key:
        raise VoiceError(503, 'groq_not_configured', 'Transcription indisponible : clé Groq absente côté backend '
                                                     '(GROQ_API_KEY). La saisie au clavier reste disponible.')
    duration = inspect_wav(data)
    t = time.time()
    try:
        with httpx.Client(timeout=TIMEOUT, transport=transport) as c:
            resp = c.post(f'{generation.GROQ_URL}/audio/transcriptions', headers={'Authorization': f'Bearer {key}'},
                          files={'file': ('question.wav', data, 'audio/wav')},
                          data={'model': STT_MODEL, 'language': LANGUAGE, 'response_format': 'json', 'temperature': '0'})
    except httpx.HTTPError as exc:
        raise VoiceError(502, 'provider_unavailable', f'Groq injoignable : {type(exc).__name__}.') from None
    if resp.status_code != 200:
        err = generation._groq_error(resp)
        status = {'rate_limit': 429, 'auth': 502, 'unavailable': 502}.get(err.kind, 502)
        raise VoiceError(status, f'provider_{err.kind}', str(err))
    try:
        text = (resp.json().get('text') or '').strip()
    except ValueError:
        raise VoiceError(502, 'provider_invalid', 'Réponse de transcription illisible.') from None
    if not text:
        raise VoiceError(422, 'empty_transcript', 'Aucune parole reconnue : réessayez ou tapez la question.')
    return {'text': text[:4000], 'model': STT_MODEL, 'audio_seconds': duration, 'seconds': round(time.time() - t, 1)}
