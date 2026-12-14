"""MaintiDoc — assistant vocal côté Streamlit (tâche 9.1) : personnage animé + lecture à voix haute du navigateur.

Aucun modèle, aucune clé, aucun service externe ici. La voix de sortie est la synthèse vocale DU NAVIGATEUR
(speechSynthesis), une voix française du système si elle existe. Le texte lu est celui de la réponse affichée
(affirmations, clarification, absence de preuve), sans réécriture par un modèle et sans identifiants de sources.

Sécurité : le texte (question, réponse du modèle) n'est jamais inséré comme HTML ni comme code JavaScript. Il est
sérialisé en JSON avec « < > & » échappés, placé dans un <script type="application/json"> (non exécuté), relu par
JSON.parse et affiché uniquement par textContent.
"""
from __future__ import annotations

import io
import json
import re
import wave

HEIGHT = 250
MAX_SPEECH_CHARS = 3000
STATES = {'idle': 'Prêt', 'transcribing': 'Transcription en cours (Groq)…',
          'searching': 'Recherche dans la documentation…', 'error': 'Échec : voir le message ci-dessous'}
# Identifiants internes de sources (ex. P06-TEXT-C01/P1, P12-TAB01-C00/R2, P01-IMG01) : jamais prononcés.
_SOURCE_ID = re.compile(r'\(?\[?\bP\d{1,3}-(?:TEXT|TAB\d*|IMG\d*)(?:-C\d+)?(?:/[A-Z]?\d+)?\b\]?\)?')


def _clean(text: str) -> str:
    text = _SOURCE_ID.sub('', str(text))
    text = re.sub(r'[*_`#>|]+', ' ', text)          # balisage Markdown et séparateurs de cellules
    return re.sub(r'\s+', ' ', text).strip()


def speech_text(query_response: dict | None) -> str:
    """Texte à lire, construit à partir de la réponse AFFICHÉE ; '' s'il n'y a pas de réponse validée."""
    out = (query_response or {}).get('result')
    if not out or out.get('status') in ('provider_error', 'context_error', 'validation_failed'):
        return ''
    ans = out.get('answer') or {}
    parts = []
    if ans.get('status') == 'needs_clarification' and ans.get('clarification_question'):
        parts.append('Clarification nécessaire : ' + _clean(ans['clarification_question']))
    elif ans.get('status') == 'insufficient_evidence':
        parts.append('Non trouvé dans les preuves fournies ; cela ne prouve pas que l’information n’existe pas. '
                     + _clean(ans.get('missing_information') or ''))
    claims = ans.get('claims') or []
    for n, claim in enumerate(claims, 1):
        parts.append((f'Point {n} : ' if len(claims) > 1 else '') + _clean(claim.get('text', '')))
    if claims:
        parts.append('Les sources citées sont affichées à l’écran.')
    return ' '.join(p for p in parts if p)[:MAX_SPEECH_CHARS]


def check_recording(data: bytes, cfg: dict) -> str | None:
    """Contrôle local AVANT l'envoi (le backend refait les mêmes contrôles) ; message d'erreur ou None."""
    if not data:
        return 'Enregistrement vide.'
    if len(data) > cfg.get('max_bytes', 1_500_000):
        return 'Enregistrement trop volumineux : recommencez plus court.'
    try:
        with wave.open(io.BytesIO(data)) as w:
            seconds = w.getnframes() / (w.getframerate() or 1)
    except (wave.Error, EOFError):
        return 'Format audio illisible : recommencez l’enregistrement.'
    if seconds < 0.5:
        return 'Enregistrement trop court : maintenez la parole au moins une seconde.'
    if seconds > cfg.get('max_seconds', 30):
        return f"Enregistrement trop long ({seconds:.0f} s ; limite {int(cfg.get('max_seconds', 30))} s)."
    return None


def _safe_json(payload: dict) -> str:
    return (json.dumps(payload, ensure_ascii=True).replace('<', '\\u003c').replace('>', '\\u003e')
            .replace('&', '\\u0026'))


# Arrêt de toute lecture en cours (écran de connexion après une déconnexion, par exemple).
STOP_HTML = '<script>try{window.speechSynthesis&&window.speechSynthesis.cancel()}catch(e){}</script>'

_TEMPLATE = r"""<!DOCTYPE html><html lang="fr"><head><meta charset="utf-8"><style>
body{margin:0;font-family:"Source Sans Pro",sans-serif;color:#31333F;background:transparent}
#root{display:flex;gap:14px;align-items:center;padding:4px 2px}
svg{width:170px;height:210px;flex:none;overflow:visible}
.panel{flex:1;min-width:0}
#status{font-weight:600;font-size:15px;margin-bottom:8px}
#status .dot{display:inline-block;width:9px;height:9px;border-radius:50%;background:#21c354;margin-right:6px}
.searching #status .dot,.transcribing #status .dot{background:#ffa421;animation:pulse 1s infinite}
.speaking #status .dot{background:#ff4b4b}
.error #status .dot{background:#ff2b2b}
button,select{font:inherit;font-size:14px;border:1px solid rgba(49,51,63,.25);border-radius:8px;background:#fff;
 padding:5px 12px;margin:0 6px 6px 0;color:#31333F;cursor:pointer}
button:hover:not(:disabled){border-color:#ff4b4b;color:#ff4b4b}
button:disabled{opacity:.45;cursor:not-allowed}
select{max-width:100%;cursor:pointer}
#note{font-size:13px;color:#6b6f7b;margin-top:4px}
#preview{font-size:13px;color:#6b6f7b;margin-top:6px;max-height:58px;overflow:hidden}
/* personnage */
#char{transform-origin:85px 200px;animation:bob 3.2s ease-in-out infinite}
.eyelid{transform-box:fill-box;transform-origin:center;animation:blink 4.5s infinite}
#mouth{transform-box:fill-box;transform-origin:center;transform:scaleY(.35)}
.speaking #mouth{animation:talk .22s ease-in-out infinite alternate}
#pupils{transition:transform .3s}
.searching #pupils{animation:look 1.4s ease-in-out infinite}
#lens{opacity:0;transition:opacity .3s}
.searching #lens{opacity:1;animation:scan 1.4s ease-in-out infinite}
#waves{opacity:0}
.speaking #waves{opacity:1;animation:pulse .8s infinite}
.transcribing #ear{animation:pulse .9s infinite}
.error #brows{transform:translateY(2px) rotate(-4deg);transform-origin:85px 70px}
@keyframes bob{0%,100%{transform:translateY(0)}50%{transform:translateY(-4px)}}
@keyframes blink{0%,92%,100%{transform:scaleY(0)}95%{transform:scaleY(1)}}
@keyframes talk{from{transform:scaleY(.25)}to{transform:scaleY(1.15)}}
@keyframes look{0%,100%{transform:translateX(-3px)}50%{transform:translateX(3px)}}
@keyframes scan{0%,100%{transform:translate(0,0)}50%{transform:translate(-10px,4px)}}
@keyframes pulse{0%,100%{opacity:1}50%{opacity:.35}}
</style></head><body>
<div id="root" class="idle">
<svg viewBox="0 0 170 210" role="img" aria-label="Assistant de maintenance MaintiDoc">
 <g id="char">
  <path d="M30 210 Q30 150 85 145 Q140 150 140 210 Z" fill="#1f5fa8"/>
  <rect x="62" y="150" width="46" height="60" rx="6" fill="#2a74c6"/>
  <rect x="70" y="166" width="30" height="14" rx="3" fill="#fff"/>
  <text x="85" y="176.5" font-size="8" text-anchor="middle" fill="#1f5fa8" font-weight="700">MAINTI</text>
  <rect x="78" y="128" width="14" height="20" fill="#e8b48f"/>
  <ellipse cx="85" cy="88" rx="40" ry="44" fill="#f2c6a0"/>
  <ellipse id="ear" cx="45" cy="92" rx="7" ry="10" fill="#e8b48f"/>
  <ellipse cx="125" cy="92" rx="7" ry="10" fill="#e8b48f"/>
  <path d="M41 72 Q85 20 129 72 L131 80 L39 80 Z" fill="#f5c400"/>
  <rect x="33" y="76" width="104" height="9" rx="4" fill="#e0b000"/>
  <rect x="80" y="36" width="10" height="40" rx="4" fill="#ffd633"/>
  <g id="brows" stroke="#6b4a2f" stroke-width="3" stroke-linecap="round"><path d="M60 82 L74 80"/><path d="M96 80 L110 82"/></g>
  <ellipse cx="67" cy="95" rx="8" ry="9" fill="#fff"/><ellipse cx="103" cy="95" rx="8" ry="9" fill="#fff"/>
  <g id="pupils" fill="#2b2b38"><circle cx="68" cy="96" r="4"/><circle cx="104" cy="96" r="4"/></g>
  <ellipse class="eyelid" cx="67" cy="95" rx="9" ry="10" fill="#f2c6a0"/>
  <ellipse class="eyelid" cx="103" cy="95" rx="9" ry="10" fill="#f2c6a0"/>
  <ellipse id="mouth" cx="85" cy="117" rx="11" ry="7" fill="#8a2c2c"/>
  <path d="M45 96 Q40 120 62 122" stroke="#333" stroke-width="3" fill="none"/>
  <circle cx="63" cy="122" r="4" fill="#333"/>
  <g id="waves" stroke="#ff4b4b" stroke-width="3" fill="none" stroke-linecap="round">
   <path d="M140 105 Q148 117 140 129"/><path d="M150 98 Q162 117 150 136"/></g>
  <g id="lens"><circle cx="138" cy="150" r="13" fill="rgba(160,200,255,.35)" stroke="#555" stroke-width="4"/>
   <path d="M147 160 L160 174" stroke="#555" stroke-width="6" stroke-linecap="round"/></g>
 </g>
</svg>
<div class="panel">
 <div id="status"><span class="dot"></span><span id="statustext"></span></div>
 <div><button id="play" type="button">Écouter</button><button id="stop" type="button" disabled>Arrêter</button></div>
 <select id="voice" aria-label="Voix" hidden></select>
 <div id="note"></div>
 <div id="preview"></div>
</div></div>
<script id="payload" type="application/json">__PAYLOAD__</script>
<script>
(function () {
  "use strict";
  var P = JSON.parse(document.getElementById("payload").textContent);
  var root = document.getElementById("root"), statusText = document.getElementById("statustext");
  var play = document.getElementById("play"), stop = document.getElementById("stop");
  var select = document.getElementById("voice"), note = document.getElementById("note");
  var synth = window.speechSynthesis, voices = [], speaking = false, stopping = false;
  var events = window.__maintidocEvents = [];
  function log(e) { events.push(e); }
  function setState(s, label) { root.className = s; statusText.textContent = label; log("state:" + s); }
  function base() { setState(P.state, P.label); }
  document.getElementById("preview").textContent = P.text ? "À lire : " + P.text : "";
  base();
  if (P.note) { note.textContent = P.note; }
  function setSpeaking(on) {
    speaking = on; stop.disabled = !on; play.disabled = on || !P.text || !voices.length;
    if (on) { setState("speaking", "Lecture à voix haute…"); } else { base(); }
  }
  if (!synth || typeof SpeechSynthesisUtterance === "undefined") {
    play.disabled = true; stop.disabled = true;
    note.textContent = "Lecture à voix haute indisponible dans ce navigateur : la réponse reste affichée.";
    log("no-speech-api"); return;
  }
  try { synth.cancel(); } catch (e) {}          // nouvelle réponse ou nouvel affichage : rien ne continue
  window.addEventListener("pagehide", function () { try { synth.cancel(); } catch (e) {} });
  function loadVoices() {
    voices = synth.getVoices().filter(function (v) { return (v.lang || "").toLowerCase().indexOf("fr") === 0; });
    while (select.firstChild) { select.removeChild(select.firstChild); }
    voices.forEach(function (v, i) {
      var o = document.createElement("option"); o.value = String(i); o.textContent = v.name + " (" + v.lang + ")";
      select.appendChild(o);
    });
    select.hidden = voices.length < 2;
    var saved = null; try { saved = window.localStorage.getItem("maintidoc-voice"); } catch (e) {}
    voices.forEach(function (v, i) { if (v.name === saved) { select.value = String(i); } });
    if (!P.text) { play.disabled = true; if (!P.note) { note.textContent = P.state === "idle" ? "Aucune réponse à lire pour le moment." : ""; } }
    else if (!voices.length) {
      play.disabled = true;
      note.textContent = "Aucune voix française n’est installée dans ce navigateur : lecture désactivée, la réponse reste affichée.";
    } else { play.disabled = speaking; if (!P.note) { note.textContent = voices.length + " voix française(s) disponible(s)."; } }
    log("voices:" + voices.length);
  }
  loadVoices();
  if ("onvoiceschanged" in synth) { synth.onvoiceschanged = loadVoices; }
  setTimeout(loadVoices, 800);
  select.addEventListener("change", function () {
    try { window.localStorage.setItem("maintidoc-voice", voices[Number(select.value)].name); } catch (e) {}
  });
  function chunks(text) {
    var parts = text.match(/[^.!?;:]+[.!?;:]*\s*/g) || [text], out = [], cur = "";
    parts.forEach(function (p) { if ((cur + p).length > 180 && cur) { out.push(cur); cur = p; } else { cur += p; } });
    if (cur.trim()) { out.push(cur); }
    return out;
  }
  play.addEventListener("click", function () {
    if (!P.text || !voices.length) { return; }
    stopping = false; synth.cancel();
    var list = chunks(P.text), voice = voices[Number(select.value) || 0];
    list.forEach(function (t, i) {
      var u = new SpeechSynthesisUtterance(t);
      u.voice = voice; u.lang = voice.lang; u.rate = 1;
      if (i === 0) { u.onstart = function () { log("speech:start"); setSpeaking(true); }; }
      if (i === list.length - 1) { u.onend = function () { log("speech:end"); setSpeaking(false); }; }
      u.onerror = function (ev) {
        log("speech:error:" + ev.error);
        setSpeaking(false);
        if (!stopping && ev.error !== "interrupted" && ev.error !== "canceled") {
          setState("error", "Lecture interrompue"); note.textContent = "Erreur de synthèse vocale : " + ev.error;
        }
      };
      synth.speak(u);
    });
    log("speech:requested");
  });
  stop.addEventListener("click", function () { stopping = true; synth.cancel(); log("speech:stopped"); setSpeaking(false); });
})();
</script></body></html>"""


def avatar_html(state: str, text: str = '', note: str = '') -> str:
    """Composant complet ; state ∈ STATES. Le personnage ne « parle » que sur les événements réels de lecture."""
    state = state if state in STATES else 'idle'
    return _TEMPLATE.replace('__PAYLOAD__', _safe_json({'state': state, 'label': STATES[state], 'text': text or '',
                                                        'note': note or ''}))
