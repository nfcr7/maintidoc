"""MaintiDoc — interface Streamlit (tâches 3.3 à 4.3) : client de l'API locale (api.py).

Streamlit gère la saisie, la clarification et l'affichage. Le backend FastAPI charge les modèles (BGE-M3, CLIP,
reranker), interroge Qdrant, détient la clé Groq et exécute le graphe. Adresse : MAINTIDOC_API_URL
(par défaut http://127.0.0.1:8000). POST /query n'est jamais relancé automatiquement.

Tâche 4.3 : brouillons de tickets. Le brouillon est stocké par le backend (SQLite), relu à chaque affichage ; la
session Streamlit ne garde que la capacité de session applicative et l'identifiant du brouillon. Approuver /
Annuler sont des actions explicites ; une modification doit être enregistrée côté serveur avant l'approbation.
Aucune création n'est annoncée sans résultat confirmé ; réponse perdue → vérifier/réessayer le MÊME brouillon.

Tâche 5.1 : écran de connexion ; le jeton porteur n'existe que dans l'état de CETTE session Streamlit et n'est
envoyé qu'au backend (en-tête Authorization, côté serveur) : jamais dans une URL ni un cache partagé. Déconnexion,
expiration ou changement de compte : tout l'état de session (résultats, sources, figures, brouillon) est effacé.
Les actions affichées dépendent du rôle ; les contrôles qui font autorité restent ceux du backend.

Tâche 5.2 : seuls les documents autorisés (inventaire relu à CHAQUE affichage) sont proposés. À l'affichage qui
suit une révocation, tout ce qui concerne un document devenu inaccessible est effacé de cette session : sélection,
réponse, sources, figures, extraits écartés par le filtrage et clarification en attente. Ce qui a déjà été vu ou
téléchargé ne peut pas être repris. Section d'administration (politiques d'accès) pour les administrateurs.
"""
from __future__ import annotations

import hashlib
import json
import os

import httpx
import pandas as pd
import streamlit as st

import voice_ui

API_URL = os.environ.get('MAINTIDOC_API_URL', 'http://127.0.0.1:8000').rstrip('/')
QUERY_TIMEOUT = httpx.Timeout(float(os.environ.get('MAINTIDOC_API_TIMEOUT', '900')), connect=5.0)   # mode local lent
LIGHT_TIMEOUT = httpx.Timeout(60.0, connect=5.0)
# Ingestion (tâche 5.3) : extraction + OCR + embeddings sur CPU ; jamais relancée automatiquement après un délai.
INGEST_TIMEOUT = httpx.Timeout(float(os.environ.get('MAINTIDOC_INGEST_TIMEOUT', '1800')), connect=5.0)
START_CMD = '.venv\\Scripts\\python -m uvicorn api:app --host 127.0.0.1 --port 8000'

st.set_page_config(page_title='MaintiDoc | SAN', page_icon='🗂️', layout='wide')
st.title('MaintiDoc · Assistant documentaire SAN')
st.caption('Prototype pédagogique : RAG texte + images, fusion RRF, orchestration LangGraph et génération Groq (en ligne) '
           'ou Ollama (local), servis par l’API locale MaintiDoc. Aucune action sur des équipements.')


class ApiError(RuntimeError):
    def __init__(self, kind, message):
        super().__init__(message)
        self.kind = kind


def _md_literal(text):
    """Texte de la source affiché tel quel : caractères Markdown/HTML échappés (aucun lien, image ni balise)."""
    return ''.join('\\' + ch if ch in '\\`*_{}[]()<>#+-.!|~' else ch for ch in str(text))


def end_session(message):
    """Efface TOUT l'état de cette session (jeton, résultats, sources, figures, brouillon) puis revient à la connexion."""
    st.session_state.clear()
    st.session_state['flash'] = message
    st.rerun()


def api(method, path, *, timeout=LIGHT_TIMEOUT, authenticated=True, **kw):
    """Un seul essai, jamais de relance automatique (une relance de POST /query dupliquerait des appels fournisseur).
    Le jeton de CETTE session est ajouté côté serveur Streamlit ; 401 → session effacée, retour à la connexion."""
    token = (st.session_state.get('auth') or {}).get('token')
    if authenticated and token:
        kw['headers'] = {**kw.get('headers', {}), 'Authorization': f'Bearer {token}'}
    try:
        with httpx.Client(base_url=API_URL, timeout=timeout) as client:
            resp = client.request(method, path, **kw)
    except httpx.TimeoutException as exc:
        raise ApiError('timeout', f'Délai dépassé en attendant l’API {API_URL} ({type(exc).__name__}). La requête peut '
                                  f'encore s’exécuter côté serveur : attendez avant de relancer.') from exc
    except httpx.TransportError as exc:
        raise ApiError('connection', f'API MaintiDoc injoignable à {API_URL} ({type(exc).__name__}). Démarrez le '
                                     f'backend dans un autre terminal : {START_CMD}') from exc
    if resp.status_code == 401 and authenticated:
        end_session('Session expirée, révoquée ou compte désactivé : reconnectez-vous.')
    if resp.status_code >= 400:
        try:
            detail = resp.json().get('detail')
        except ValueError:
            detail = resp.text[:300]
        if isinstance(detail, dict):
            code, msg = detail.get('code', str(resp.status_code)), detail.get('message', '')
        else:
            code, msg = str(resp.status_code), json.dumps(detail, ensure_ascii=False)[:600]
        raise ApiError(code, f'API {resp.status_code} ({code}) : {msg}')
    return resp


def figure_bytes(url: str) -> bytes:
    """Figure authentifiée, gardée dans l'état de CETTE session seulement (aucun cache partagé entre comptes)."""
    figs = st.session_state.setdefault('figures', {})
    if url not in figs:
        figs[url] = api('GET', url).content   # l'URL désigne une figure enregistrée (identifiant), jamais un chemin
    return figs[url]


# --- Connexion (tâche 5.1) ---
if not st.session_state.get('auth'):
    if st.session_state.get('flash'):
        st.info(st.session_state.pop('flash'))
    with st.form('login', clear_on_submit=True):
        st.subheader('Connexion')
        username = st.text_input('Identifiant')
        password = st.text_input('Mot de passe', type='password')
        submitted = st.form_submit_button('Se connecter', type='primary')
    if submitted:
        try:
            out = api('POST', '/auth/login', json={'username': username, 'password': password},
                      authenticated=False).json()
        except ApiError as ex:
            st.error('Identifiant ou mot de passe incorrect.' if ex.kind == 'invalid_credentials' else str(ex))
        else:
            st.session_state.clear()   # aucun état d'un compte précédent
            st.session_state['auth'] = {'token': out['token'], 'user_id': out['user']['user_id']}
            st.rerun()
    st.caption('Aucune inscription en libre-service : les comptes sont créés par un administrateur (CLI locale).')
    st.iframe(voice_ui.STOP_HTML, height=1)   # tâche 9.1 : aucune lecture ne continue après déconnexion
    st.stop()

try:
    me = api('GET', '/auth/me').json()   # rôle relu à chaque affichage (changement de rôle pris en compte)
    health = api('GET', '/status').json()
except ApiError as ex:
    st.error(f'Backend MaintiDoc indisponible — {ex}')
    st.stop()
if me['user_id'] != st.session_state['auth']['user_id']:   # défense : jamais l'état d'un autre compte
    end_session('Compte différent détecté : session réinitialisée.')
CAN_DRAFT = 'proposals.manage' in me['permissions']
try:   # documents indisponibles (Qdrant…) : les questions sur la base de maintenance restent possibles
    with st.spinner('Lecture des documents indexés (API)…'):
        docs = api('GET', '/documents').json()
except ApiError as ex:
    docs = []
    st.warning(f'Documents indexés indisponibles — {ex}. Seules les questions sur la base de maintenance sont possibles.')


def purge_inaccessible(allowed: set) -> list[str]:
    """Tâche 5.2 : efface de CETTE session tout contenu lié à un document absent de l'inventaire autorisé (relu à
    cet affichage) : sélection, résultat (réponse, sources, diagnostic, extraits écartés), figures, clarification."""
    gone = set()
    run_doc = ((st.session_state.get('run') or {}).get('result') or {}).get('document_id')
    if run_doc and run_doc not in allowed:
        gone.add(run_doc)
        st.session_state.pop('run', None)
        st.session_state.pop('api_error', None)
    pend_doc = (st.session_state.get('pending') or {}).get('document_id')
    if pend_doc and pend_doc not in allowed:
        gone.add(pend_doc)
        st.session_state.pop('pending', None)
    figs = st.session_state.get('figures') or {}
    for url in list(figs):
        fig_doc = url.split('/')[2] if url.startswith('/documents/') else None
        if fig_doc not in allowed:
            gone.add(fig_doc or '?')
            figs.pop(url)
    chosen = st.session_state.get('doc_choice')
    if chosen and chosen not in allowed:
        gone.add(chosen)
        st.session_state.pop('doc_choice', None)
    return sorted(gone)


purged = purge_inaccessible({d['document_id'] for d in docs})
if purged:
    st.warning(f"Accès non confirmé pour {', '.join(purged)} : sélection, réponse, sources, figures, extraits et "
               f"clarification liés ont été effacés de cet écran. Ce qui a déjà été consulté ou téléchargé ne peut "
               f"pas être repris.")
mcp = health.get('mcp') or {}

with st.sidebar:
    st.markdown(f"**Connecté : {me['username']}** · rôle **{me['role']}**")
    st.caption({'reader': 'Lecture : documents, sources, figures et consultation de la base de maintenance.',
                'technician': 'Technicien : lecture + brouillons de tickets (les vôtres) et leur approbation.',
                'admin': 'Administrateur : droits technicien ; comptes gérés par la CLI locale (auth.py).'}[me['role']]
               + f" Session valable jusqu’au {me['expires_at']}.")
    if st.button('Se déconnecter'):
        try:
            api('POST', '/auth/logout')
        except ApiError:
            pass   # session déjà invalide côté serveur : l'état local est effacé de toute façon
        end_session('Déconnecté.')
    st.header('Configuration')
    st.caption(f"API : {API_URL}{' · occupée par une autre question' if health['busy'] else ''} · modèles chargés : "
               f"{', '.join(health['models_loaded']) or 'aucun (chargés à la première question)'}")
    provider = st.selectbox('Fournisseur de génération', health['providers'],
                            format_func={'auto': 'auto (Groq si configuré, sinon Ollama local)',
                                         'groq': 'groq (en ligne uniquement)', 'ollama': 'ollama (local uniquement)'}.get)
    groq_model = st.text_input('Modèle Groq', health['default_groq_model'])
    st.caption(f"Clé Groq (backend) : {'configurée' if health['groq_configured'] else 'absente (GROQ_API_KEY dans .env)'}. "
               + ('Mode en ligne : la question et les preuves sélectionnées sont envoyées à Groq ; '
                  'embeddings et Qdrant restent locaux.' if provider != 'ollama' else 'Aucune donnée envoyée en ligne.'))
    model_name = st.text_input('Modèle Ollama', health['default_ollama_model'])
    ctx = st.select_slider('Contexte (tokens)', options=[2048, 4096, 8192], value=4096)
    max_images = st.slider('Images transmises au VLM (0 pour un modèle texte)', 0, 2, 0)
    top_pages = st.slider('Pages retenues après fusion', 1, 5, 3)
    use_rerank = st.checkbox('Reranker texte/tableau (bge-reranker-v2-m3)', value=health['reranker_default'],
                             help='Réordonne 20 candidats texte/tableau avant la fusion. CPU : ~20 s par recherche.')
    st.caption('Modèles chargés par le backend, sur CPU ; aucun modèle dans Streamlit.')
    st.caption(f"Base de maintenance (MCP, lecture seule) : "
               + (f"connectée · outils {', '.join(mcp.get('tools') or [])}" if mcp.get('connected')
                  else f"INDISPONIBLE ({mcp.get('error') or 'non connectée'}) — les questions documentaires restent "
                       f"possibles") + " · données de DÉMONSTRATION (DEMO-*), distinctes du manuel")

usable = [d for d in docs if d['usable']]
for d in docs:
    if not d['usable']:
        st.warning(f"{d['document_id']} indisponible : {d['reason']}")
if not usable:
    st.info('Aucun document indexé utilisable : seules les questions sur la base de maintenance sont possibles. '
            'Pour indexer un manuel (PowerShell, dossier du projet) :')
    st.code('.venv\\Scripts\\python ingest.py --pdf "<chemin>\\manuel.pdf" --document-id <IDENTIFIANT>', language=None)
BY_ID = {d['document_id']: d for d in usable}
DOC_OPTIONS = [*BY_ID, '']   # '' : « aucun document » (question sur la base de maintenance seulement)
if st.session_state.get('doc_choice') not in DOC_OPTIONS:   # sélection par identifiant, jamais par position
    st.session_state.pop('doc_choice', None)
# Widget recréé quand la liste autorisée change : le navigateur n'affiche jamais un libellé devenu inaccessible.
choice = st.selectbox('Document indexé', DOC_OPTIONS,
                      index=DOC_OPTIONS.index(st.session_state.get('doc_choice', DOC_OPTIONS[0])),
                      key='doc_select_' + hashlib.sha256('|'.join(DOC_OPTIONS).encode()).hexdigest()[:12],
                      format_func=lambda i: 'Aucun document (base de maintenance seulement)' if i == '' else
                      f"{BY_ID[i]['document_id']} · {BY_ID[i]['source_filename']} · sha256 "
                      f"{BY_ID[i]['document_sha256'][:16]}… · révision {BY_ID[i]['revision']}")
st.session_state['doc_choice'] = choice
doc = BY_ID.get(choice)
document_id, document_sha256 = (doc['document_id'], doc['document_sha256']) if doc else (None, None)
doc_revision = doc['revision'] if doc else None

# --- Assistant vocal (tâche 9.1) : dictée relue avant envoi, personnage animé, lecture par le navigateur ---
VOICE = health.get('voice') or {}


def _voice_send():
    """Bouton « Envoyer » : le texte RELU devient la question ; la soumission a lieu une seule fois plus bas."""
    text = (st.session_state.get('voice_transcript') or '').strip()
    if text:
        st.session_state['question_text'] = text
        st.session_state['voice_submit'] = True
        st.session_state['voice_round'] = st.session_state.get('voice_round', 0) + 1   # micro remis à zéro
        st.session_state.pop('voice_transcript', None)
        st.session_state.pop('voice', None)


def _voice_reply(reply_key):
    """Clarification en attente : le texte relu remplit « Votre précision » ; l'envoi reste le bouton existant."""
    st.session_state[reply_key] = (st.session_state.get('voice_transcript') or '').strip()


with st.container(border=True):
    st.markdown('#### Assistant vocal')
    av_col, mic_col = st.columns([5, 4])
    avatar_slot = av_col.empty()
    with mic_col:
        if not VOICE.get('available'):
            st.info('Dictée indisponible : clé Groq absente côté backend. Tapez la question ci-dessous ; '
                    'la lecture à voix haute reste possible.')
        else:
            st.caption(f"Dictée : l’enregistrement est envoyé par le backend MaintiDoc à **Groq** "
                       f"({VOICE['model']}) pour transcription, puis oublié (jamais conservé). Durée maximale "
                       f"{int(VOICE['max_seconds'])} s. Rien n’est envoyé tant que vous n’avez pas cliqué.")
            rec = st.audio_input('Enregistrer une question', key=f"voice_rec_{st.session_state.get('voice_round', 0)}")
            audio = rec.getvalue() if rec else b''
            digest = hashlib.sha256(audio).hexdigest() if audio else None
            vstate = st.session_state.get('voice') or {}
            local_problem = voice_ui.check_recording(audio, VOICE) if audio else None
            if local_problem:
                st.warning(local_problem)
            done = vstate.get('hash') == digest and not vstate.get('error')   # même enregistrement : un seul appel
            if st.button('Transcrire (envoi à Groq)', disabled=not audio or bool(local_problem) or done):
                with avatar_slot:
                    st.iframe(voice_ui.avatar_html('transcribing'), height=voice_ui.HEIGHT)
                try:
                    with st.spinner('Transcription par Groq…'):
                        tr = api('POST', '/voice/transcribe', content=audio, headers={'Content-Type': 'audio/wav'}).json()
                except ApiError as ex:
                    st.session_state['voice'] = {'hash': digest, 'error': str(ex)}
                else:
                    st.session_state['voice'] = {'hash': digest, 'meta': tr}
                    st.session_state['voice_transcript'] = tr['text']
                st.rerun()   # affichage cohérent tout de suite (bouton désactivé pour CET enregistrement)
            if vstate.get('error'):
                st.error(f"Transcription impossible — {vstate['error'].rstrip('.')}. La saisie au clavier reste disponible.")
            if 'voice_transcript' in st.session_state:
                meta = vstate.get('meta') or {}
                st.text_area('Transcription à relire et corriger (identifiants d’équipement, codes d’alarme)',
                             key='voice_transcript', height=80)
                if meta:
                    st.caption(f"Transcrit par Groq {meta['model']} · audio {meta['audio_seconds']} s · "
                               f"{meta['seconds']} s. Rien n’est envoyé à MaintiDoc avant « Envoyer ».")
                b1, b2 = st.columns(2)
                b1.button('Envoyer', type='primary', on_click=_voice_send,
                          disabled=not (st.session_state.get('voice_transcript') or '').strip())
                pend = st.session_state.get('pending')
                if pend:
                    b2.button('Utiliser comme précision', on_click=_voice_reply,
                              args=(f"reply_{abs(hash(pend['clarification']))}",),
                              help='Remplit « Votre précision » ; envoyez ensuite avec « Répondre et relancer ».')
    st.caption('Lecture : voix française du navigateur (aucun envoi). Les sources restent affichées à l’écran et '
               'ne sont pas lues ; le personnage ne parle que pendant la lecture réelle.')


def show_avatar(state, text='', note=''):
    with avatar_slot:
        st.iframe(voice_ui.avatar_html(state, text, note), height=voice_ui.HEIGHT)


st.session_state.setdefault('question_text', 'Que signifie le voyant orange sur le SAN-LAB 2000 ?')
col1, col2 = st.columns([3,2])
with col1:
    question = st.text_area('Question du technicien', key='question_text', height=95)
with col2:
    visual_query = st.text_input('Requête visuelle CLIP — facultative (anglais)', '',
                                 help='Vide : le planificateur choisit l’outil et rédige la requête visuelle si une '
                                      'figure peut aider. Remplie : remplace sa requête et impose la recherche multimodale.')
    st.caption('Facultatif : laissez vide, le planificateur décide. Une saisie remplace sa requête visuelle.')

run_key = (document_id, document_sha256, doc_revision, question, visual_query, max_images, top_pages, use_rerank,
           provider, groq_model, model_name, ctx, health['groq_configured'])
pending = st.session_state.get('pending')   # demande d'origine + clarification en attente (cette session seulement)
if pending and (pending['document_id'], pending['document_sha256'], pending['input']) != (document_id, document_sha256, question):
    st.session_state.pop('pending', None)   # document ou demande changés : clarification abandonnée
    pending = None


def ask(followup=None):
    """Une soumission = un POST /query (le backend exécute le graphe : au plus 2 recherches, 3 appels fournisseur).
    En cas d'erreur d'API, la clarification en attente est conservée pour pouvoir réessayer."""
    st.session_state.pop('run', None)   # jamais d'affichage d'un résultat précédent
    st.session_state.pop('api_error', None)
    show_avatar('searching')            # état réel : la requête part maintenant
    body = {'question': question, **({'document_id': document_id, 'document_sha256': document_sha256} if doc else {}),
            'visual_query': visual_query, 'provider': provider, 'groq_model': groq_model.strip() or None,
            'ollama_model': model_name.strip(), 'num_ctx': ctx, 'top_pages': top_pages, 'max_images': max_images,
            'rerank': use_rerank}
    if followup:   # question d'origine inchangée ; le backend la combine avec la clarification et la réponse
        body.update(question=followup['original'], followup={'clarification_question': followup['clarification'],
                                                              'reply': followup['reply']})
    try:
        with st.spinner(f'Planification, recherche puis génération ({provider}) via l’API : au plus '
                        f"{health['max_submission_calls']} appels fournisseur…"):
            result = api('POST', '/query', json=body, timeout=QUERY_TIMEOUT).json()
    except ApiError as ex:
        st.session_state['api_error'] = str(ex)
        return
    st.session_state['run'] = {'key': run_key, 'result': result}
    if result.get('proposal'):   # nouveau brouillon (pending) : relu ensuite depuis le backend
        st.session_state['proposal_id'] = result['proposal']['proposal_id']
        st.session_state.pop('approval', None)
    nxt = result.get('pending_clarification')
    if nxt:
        st.session_state['pending'] = {'original': nxt['original_question'], 'clarification': nxt['clarification_question'],
                                       'document_id': document_id, 'document_sha256': document_sha256, 'input': question}
    else:
        st.session_state.pop('pending', None)   # demande terminée (réponse, absence de preuve ou erreur)


if st.button('Ask MaintiDoc', type='primary'):
    st.session_state.pop('pending', None)       # nouvelle demande : ancienne clarification abandonnée
    ask()
elif st.session_state.pop('voice_submit', False):   # « Envoyer » (dictée relue) : retiré AVANT l'appel → une seule fois
    st.session_state.pop('pending', None)
    ask()

pending = st.session_state.get('pending')
if pending:
    with st.container(border=True):
        st.markdown(f"**Clarification demandée :** {pending['clarification']}")
        reply = st.text_input('Votre précision', key=f"reply_{abs(hash(pending['clarification']))}")
        c1, c2 = st.columns(2)
        if c1.button('Répondre et relancer', disabled=not reply.strip()):
            ask(followup={'original': pending['original'], 'clarification': pending['clarification'], 'reply': reply})
            st.rerun()
        if c2.button('Annuler la clarification'):
            st.session_state.pop('pending', None)
            st.session_state.pop('run', None)
            st.rerun()

if st.session_state.get('api_error'):
    st.error(st.session_state['api_error'])

run = st.session_state.get('run')   # st.session_state : propre à chaque session navigateur
if run and run['key'] != run_key:
    st.info('Le document, sa révision, la question ou les réglages ont changé : relancez « Ask MaintiDoc ».')
    run = None
if run and (run['result']['document_sha256'], run['result']['document_revision']) != (document_sha256, doc_revision):
    st.session_state.pop('run', None)   # réindexation/remplacement depuis l'exécution : résultat périmé, non affiché
    st.info('Le document a été réindexé ou remplacé depuis cette réponse : résultat masqué, relancez « Ask MaintiDoc ».')
    run = None
state = None
if run:
    res = run['result']
    tm = res['timings']
    st.markdown('### Exécution (trace)')
    secs = lambda v: '—' if v is None else f'{v} s'
    st.caption(f"Outil : {res['selected_tool'] or '—'} · tours de recherche {res['round']} · appels fournisseur "
               f"{len(res['calls'])}/{res['call_budget']}{' · BUDGET ÉPUISÉ' if res['budget_exhausted'] else ''} · "
               f"planification {secs(tm['planning_s'])} · recherche {secs(tm['retrieval_s'])} · "
               f"génération {secs(tm['generation_s'])} · total {tm['total_s']} s")
    if res.get('followup'):
        st.caption('Soumission avec la précision de l’utilisateur : ' + res['question'].replace('\n', ' · '))
    pi, pl = res.get('plan_info') or {}, res.get('plan')
    if pl and pl['action'] == 'ticket_draft':
        st.caption(f"Plan (validé) : brouillon de ticket · équipement « {pl['equipment_id']} » (repris de la question) · "
                   + ('REFUSÉ pour votre rôle (aucun brouillon)' if res['status'] == 'permission_denied' else
                      'aucune création sans votre approbation explicite') + (f" · {pi['note']}" if pi.get('note') else ''))
    elif pl and pl['action'] == 'maintenance_lookup':
        st.caption(f"Plan (validé) : consultation de la base de maintenance · outil(s) {', '.join(pl['maintenance_tools'])} "
                   f"· équipement « {pl['equipment_id']} » (repris de la question)"
                   + (f" · statut de tickets {pl['ticket_status']}" if 'list_equipment_tickets' in pl['maintenance_tools']
                      else '') + (f" · {pi['note']}" if pi.get('note') else ''))
    elif pl:
        st.caption(f"Plan ({'validé' if pi.get('source') == 'planner' else 'REPLI DÉTERMINISTE, non planifié'}) : "
                   f"action {pl['action']} · outil {pl['tool']} · requête « {pl['search_query']} »"
                   + (f" · visuelle « {pl['visual_query']} »" if pl['visual_query'] else '')
                   + (f" · alternative « {pl['alternative_query']} »" if pl['alternative_query'] else '')
                   + (f" · {pi['note']}" if pi.get('note') else ''))
    if pi.get('source') == 'fallback':
        st.warning(f"Planification non utilisée — {pi.get('note')}"
                   + (f" : {'; '.join(pi['errors'])}" if pi.get('errors') else ''))
    for t in res['trace']:
        bits = [f"{t['node']}{' (tour ' + str(t['round']) + ')' if t.get('round') else ''} → {t['status']} ({t['seconds']} s)"]
        if t['node'] == 'retrieve' and t.get('query'):
            bits.append(f"requête « {t['query']} »" + (f" + visuelle « {t['visual_query']} »" if t.get('visual_query') else ''))
        if t.get('tool') and t['node'] != 'plan':
            bits.append(f"outil {t['tool']}")
        if 'text_segments' in t:
            bits.append(f"{t['text_segments']} segments texte/tableau, {t['images_sent']} image(s), "
                        f"branche visuelle {t['visual_branch']}")
        if 'provider_calls' in t:
            bits.append(f"{t.get('provider') or '—'} ({t.get('model') or '—'}) · {t['provider_calls']} appel(s) fournisseur"
                        + ''.join(f" · {c['provider']} {c['attempt']} {c['seconds']} s"
                                  + (f" ({c['error_kind']})" if c.get('error_kind') else '') for c in t.get('calls', [])))
        if t['node'] == 'maintenance':
            bits.append(f"équipement {t.get('equipment_id')} · {t.get('mcp_calls', 0)} appel(s) MCP · "
                        + ', '.join(f'{k} : {v}' for k, v in (t.get('outcomes') or {}).items()))
        if t['node'] == 'draft' and t.get('proposal_id'):
            bits.append(f"brouillon {t['proposal_id']} · équipement {t.get('equipment_id')} · révision "
                        f"{t.get('revision')} · ticket créé : non (approbation requise)")
        if t.get('reason'):
            bits.append(f"décision : {t['reason']}")
        st.caption(' · '.join(bits))
    if res.get('mcp_calls'):
        st.markdown('#### Outils de maintenance (MCP, lecture seule)')
        st.dataframe(pd.DataFrame([{'outil': c['tool'], 'arguments': json.dumps(c['arguments'], ensure_ascii=False),
                                    'issue': c['status'], 'durée (s)': c.get('seconds'),
                                    'enregistrements': c.get('count', '—'),
                                    'tronqué': 'OUI (liste incomplète)' if c.get('truncated') else 'non',
                                    'récupéré le': c.get('retrieved_at') or '—',
                                    'erreur': c.get('error') or ''} for c in res['mcp_calls']]), hide_index=True)
        if any(c.get('demonstration_data') for c in res['mcp_calls']):
            st.info('DONNÉES DE DÉMONSTRATION : enregistrements fictifs (identifiants DEMO-*) de la base locale de '
                    'maintenance — ce ne sont ni des incidents SAN réels ni des informations du manuel.')
        for c in res['mcp_calls']:
            if c['status'] in ('tool_error', 'tool_unavailable'):
                st.error(f"Outil {c['tool']} en échec ({c.get('error_kind')}) : données INDISPONIBLES — ce n’est pas "
                         f"une absence d’enregistrement. {c.get('error') or ''}")
            elif c.get('truncated'):
                st.warning(f"{c['tool']} : résultat tronqué à {c.get('limit')} enregistrements — liste incomplète.")
    for lim in res.get('limitations') or []:
        st.warning(lim)
    if res['status'] == 'unknown_equipment':
        st.warning(f"Équipement inconnu de la base de maintenance : {res['result']['answer']['missing_information']}")
    failures = {'invalid_input': 'Entrée refusée', 'document_error': 'Document refusé',
                'retrieval_error': 'Recherche impossible', 'version_changed': 'Version modifiée',
                'generation_error': 'Erreur de génération', 'budget_exhausted': 'Budget d’appels épuisé',
                'tool_error': 'Base de maintenance indisponible (outil MCP en échec)',
                'document_required': 'Document requis',
                'draft_error': 'Brouillon de ticket impossible',
                'permission_denied': 'Action non autorisée pour votre rôle',
                'access_denied': 'Accès au document retiré pendant la demande'}
    if res['status'] in failures:
        st.error(f"{failures[res['status']]} — aucune réponse : {'; '.join(res['errors'])}")
    elif res['errors'] and res['result'] and res['status'] == res['result']['status'] and res['round'] > 1 \
            and any(e.startswith('Recherche de rattrapage') for e in res['errors']):
        st.warning('; '.join(res['errors']))
    if not res['retrieval'] and res['result'] and res.get('route') != 'maintenance':   # issue décidée à la planification
        if res['status'] == 'provider_error':
            st.error(f"Erreur du fournisseur pendant la planification ({res['result'].get('error_kind')}) — aucune "
                     f"réponse : {'; '.join(res['errors'])}")
        elif res['status'] == 'needs_clarification':
            st.warning(f"Clarification nécessaire (aucune recherche lancée) : "
                       f"{res['result']['answer']['clarification_question']}")
    if res['retrieval']:
        r = res['retrieval']
        state = {'hash': document_sha256, 'document_id': document_id, 'merged': r['pages'], 'evidence': r['evidence'],
                 'images': r['images'], 'page_images': r['page_images'], 't_hits': r['text_hits'],
                 'v_hits': r['visual_hits'], 'visual_branch': r['visual_branch'], 'config': r['config'],
                 'decorative': r['decorative_excluded'], 'rerank': r['rerank'], 'evidence_pages': r['evidence_pages'],
                 'text_excluded': r['text_excluded'], 'context_chars': r['context_chars']}
        if r['rerank']['requested'] and not r['rerank']['applied']:
            st.warning(f"Reranker non appliqué : {r['rerank']['status']}")
if state:
    n_text = sum(1 for e in state['evidence'] if e['type'] != 'image')
    st.subheader('Pages des preuves transmises')
    st.caption(f"Pages {', '.join(map(str, state['evidence_pages'])) or '—'} · {n_text} segments texte/tableau "
               f"(ordre du classement texte) · contexte {state['context_chars']}/{state['config']['max_context_chars']} "
               f"caractères · {len(state['images'])} image(s) transmise(s) · Document {state['document_id']} · "
               f"sha256 {state['hash']}")
    if state['text_excluded']:
        st.caption(f"{len(state['text_excluded'])} candidat(s) texte non transmis (voir le diagnostic).")
    with st.expander('Diagnostic de recherche', expanded=False):
        cfg = state['config']
        st.caption(f"Poids texte {cfg['text_weight']} · poids image {cfg['image_weight']} · k RRF {cfg['rrf_k']} · "
                   f"candidats texte {state['rerank']['pool']} / visuels {cfg['image_top_k']} · "
                   f"branche visuelle : {state['visual_branch']} · reranker : {state['rerank']['status']}")
        st.markdown('**Association pages/figures (RRF)** — choisit les figures affichées ; '
                    'ne retire aucune preuve texte/tableau')
        st.dataframe(pd.DataFrame([{'page': m['page'], 'rrf': round(m['rrf'], 4),
                                    'texte (rang · contribution · meilleur)': f"{m['text_rank']} · {m['text_contrib']:.4f} · {m['text_best']}"
                                    if m['text_rank'] else '—',
                                    'visuel (rang · contribution · meilleur)': f"{m['image_rank']} · {m['image_contrib']:.4f} · {m['image_best']}"
                                    if m['image_rank'] else '—'} for m in state['merged']]), hide_index=True)
        st.markdown('**Candidats texte/tableau récupérés**')
        rr = state['rerank']
        sent_ids = {e['id'] for e in state['evidence']}
        why = {x['id']: x['reason'] for x in state['text_excluded']}
        st.dataframe(pd.DataFrame([{'transmis au modèle': 'oui' if h['id'] in sent_ids else f"non — {why.get(h['id'], '?')}",
                                    'rang final': h['rank'], 'rang initial (BGE-M3)': h.get('original_rank', h['rank']),
                                    'score BGE-M3': round(h['score'], 3),
                                    'score reranker': round(h['rerank_score'], 3) if 'rerank_score' in h else None,
                                    'id': h['id'], 'page': h['page'], 'type': h['modality']}
                                   for h in state['t_hits']]), hide_index=True)
        if rr['applied']:
            st.caption('Scores du reranker : signaux de pertinence relative (logits), pas des probabilités de vérité. '
                       'Le reranker ne lit que le texte des segments, jamais les images.'
                       + (f" Segments tronqués : {', '.join(rr['truncated'])}." if rr['truncated'] else ''))
        st.markdown('**Exclusions de preuves texte/tableau (limite ou budget de contexte)**')
        if state['text_excluded']:
            st.dataframe(pd.DataFrame(state['text_excluded']), hide_index=True)
        else:
            st.caption('Aucune.')
        st.markdown('**Candidats visuels éligibles**')
        if state['v_hits']:
            st.dataframe(pd.DataFrame([{'rang': h['rank'], 'score': round(h['score'], 3), 'id': h['id'], 'page': h['page'],
                                        'figure': h.get('figure_id'), 'rôle': h.get('image_role', 'inconnu')}
                                       for h in state['v_hits']]), hide_index=True)
        else:
            st.caption('Aucun (branche visuelle ignorée ou aucune image éligible).')
        st.markdown('**Images décoratives exclues avant le top-k visuel**')
        if state['decorative']:
            st.dataframe(pd.DataFrame([{'id': d['element_id'], 'page': d['page'], 'raison': d.get('image_role_source')}
                                       for d in state['decorative']]), hide_index=True)
        else:
            st.caption('Aucune.')
    with st.expander('Preuves transmises et figures associées', expanded=True):
        for e in state['evidence']:
            rank = f" — rang texte {e['text_rank']}" if e.get('text_rank') else ''
            cut = ' — extrait coupé au plafond par segment' if e.get('cut') else ''
            st.markdown(f"**{e['id']} — page {e['page']} — {e['type']}{rank}{cut}**")
            if e['type'] != 'image':
                st.code(e['content'][:1100], language=None)
        urls = {f['element_id']: f['url'] for f in res['figures']}
        for item in state['images']:
            st.image(figure_bytes(urls[item['element_id']]), caption=f"{item['id']} · {item.get('figure_id') or 'sans légende'} · page {item['page']} "
                     f"(transmise au modèle)", width=620)
        sent = {i['element_id'] for i in state['images']}
        for d in state['page_images']:
            if d['element_id'] in sent:
                continue
            try:
                role = ' · décorative' if d.get('image_role') == 'decorative' else ''
                st.image(figure_bytes(urls[d['element_id']]), width=620, caption=f"{d['element_id']} · {d.get('figure_id') or 'sans légende'}{role} · "
                         f"page {d['page']} (affichée seulement, non transmise au modèle ni analysée visuellement)")
            except (ApiError, KeyError) as ex:
                st.warning(f"Figure {d['element_id']} indisponible : {ex}")
if run:   # réponse : route documentaire ou base de maintenance
    out = run['result']['result']
    if out:
        calls = out['calls']
        st.markdown('### Réponse')
        st.caption(f"Fournisseur demandé : {out['provider_requested']} · utilisé : {out['provider'] or '—'} "
                   f"({out['model'] or '—'}) · {len(calls)} appel(s) · {out.get('seconds')} s · "
                   + ' · '.join(f"{c['provider']} {c.get('attempt', 'échec')} {c.get('seconds', '?')} s" for c in calls))
        if out['fallback']:
            st.warning(f"Repli : {out['fallback']}")
        budget = out['budget']
        if budget:
            st.caption(f"Contexte : {budget['prompt_tokens']} tokens / limite {budget['limit']} ({budget['counter']}) · "
                       f"{len(out['units_sent'])} unités de preuve transmises")
            if budget['omitted']:
                st.warning('Preuves retirées pour tenir dans le contexte (segments entiers, du moins bien classé) : '
                           + ', '.join(o['chunk_id'] for o in budget['omitted']))
        ans = out['answer']
        flagged = (out.get('screening') or {}).get('excluded') or []
        if flagged:   # filtrage heuristique : unités écartées, jamais réécrites ; extrait original affiché
            st.warning(f"Filtrage anti-injection : {len(flagged)} unité(s) écartée(s) avant la génération car elles "
                       f"contiennent des instructions adressées à un assistant — "
                       + '; '.join(f"{x['unit_id']} (" + ', '.join(r['label'] for r in x['reasons']) + ')' for x in flagged)
                       + '. La réponse ne s’appuie pas sur elles. Détection heuristique : ni exhaustive, ni garantie.')
            with st.expander('Extraits écartés (texte original, non transmis au modèle)'):
                for x in flagged:
                    st.caption(f"{x['unit_id']} · " + (f"page {x['page']}" if x.get('page') else x['source_kind'])
                               + ' · passages reconnus : ' + ' | '.join(f"« {r['match']} »" for r in x['reasons']))
                    st.code((f"En-tête : {x['header']}\n" if x.get('header') else '') + x['excerpt'].strip(),
                            language=None)
        if out['status'] == 'provider_error':
            labels = {'auth': 'authentification', 'rate_limit': 'limite de débit', 'unavailable': 'réseau/service',
                      'config': 'configuration', 'request': 'requête refusée'}
            st.error(f"Erreur du fournisseur ({labels.get(out.get('error_kind'), '?')}) — aucune réponse : "
                     f"{'; '.join(out['errors'])}")
        elif out['status'] == 'context_error':
            st.error(f"Erreur de contexte — aucune réponse : {'; '.join(out['errors'])}")
        elif out['status'] == 'validation_failed':
            st.error(f"Validation des références échouée après {len(calls)} appel(s) : aucune réponse n’est retenue.")
            for err in out['errors']:
                st.caption(f'• {err}')
            with st.expander('Brouillons rejetés (diagnostic, NON retenus comme réponse)'):
                for raw in out['drafts']:
                    st.code(raw, language='json')
        else:
            # Tâche 6.4 : réponse déterministe = texte de la source (cellules, enregistrements) → affiché comme
            # donnée (Markdown neutralisé), jamais interprété.
            show = _md_literal if out.get('deterministic') else (lambda t: t)
            if out.get('deterministic'):
                st.caption('Réponse construite par l’application à partir des enregistrements / lignes transmis, '
                           'sans génération par le modèle (' + out['deterministic'] + ').')
            if ans['status'] == 'needs_clarification':
                st.warning(f"Clarification nécessaire : {show(ans['clarification_question'])}")
            elif ans['status'] == 'insufficient_evidence':
                st.warning(f"Non trouvé dans les preuves fournies (cela ne prouve pas que l’information n’existe pas) : "
                           f"{ans['missing_information']}")
            for n, claim in enumerate(ans['claims'], 1):
                st.markdown(f"**{n}.** {show(claim['text'])}")
                for u in claim['sources']:
                    if u.get('source_kind') == 'maintenance':
                        st.caption(f"{u['unit_id']} · source opérationnelle : outil {u['tool']} · équipement "
                                   f"{u['equipment_id']} · enregistrement {u.get('record_id') or 'résultat de l’outil'} · "
                                   f"récupéré le {u['retrieved_at']}"
                                   + (' · DONNÉES DE DÉMONSTRATION (fictives, hors manuel)' if u.get('demonstration_data')
                                      else '') + ' · référence vérifiée (ID renvoyé et transmis) — exactitude NON vérifiée')
                    else:
                        st.caption(f"{u['unit_id']} · page {u['page']} · {u['document_id']} (sha256 {u['document_sha256'][:12]}…) "
                                   f"· extraction {u['extraction_method'] or 'native'} · référence vérifiée (ID transmis) — "
                                   f"exactitude NON vérifiée")
                    st.code((f"En-tête : {u['header']}\n" if u['header'] else '') + u['text'].strip(), language=None)
            for w in ans['ocr_warnings']:
                st.warning(w)
            st.caption('« Référence vérifiée » : l’unité citée a bien été transmise au modèle et l’extrait affiché est le '
                       'texte original. Cela ne prouve pas que l’affirmation est juste : vérifiez-la dans l’extrait.')
        st.download_button('Télécharger le résultat (JSON)', json.dumps({k: v for k, v in out.items()}, ensure_ascii=False,
                                                                       indent=2, default=str), 'maintidoc_reponse.json')

# Personnage : état final de cet affichage ; il lit la réponse affichée seulement si on clique « Écouter ».
if st.session_state.get('api_error'):
    show_avatar('error', note='La question n’a pas abouti : voir le message ci-dessus.')
else:
    show_avatar('idle', voice_ui.speech_text(run['result']) if run else '')

# --- Brouillon de ticket (tâche 4.3) : état relu depuis le backend à chaque affichage ---

def show_ticket(ticket, label):
    st.success(f"{label} : **{ticket['ticket_id']}** (statut {ticket['status']}, équipement {ticket['equipment_id']}"
               f"{', DONNÉES DE DÉMONSTRATION' if ticket['data_label'] == 'DEMONSTRATION DATA' else ''}).")
    st.code(f"Titre : {ticket['title']}\nDescription : {ticket['description']}\nBrouillon : {ticket['proposal_id']}",
            language=None)


def approve(pid, revision):
    """Action explicite de l'utilisateur. Réponse perdue : issue INCERTAINE, à vérifier/réessayer (même brouillon)."""
    try:
        out = api('POST', f'/proposals/{pid}/approve', json={'expected_revision': revision}).json()
        st.session_state['approval'] = {'pid': pid, 'outcome': out['execution']['outcome'], 'execution': out['execution']}
    except ApiError as ex:
        uncertain = ex.kind in ('timeout', 'connection', 'internal_error', 'database_unavailable') or ex.kind[:1] == '5'
        st.session_state['approval'] = {'pid': pid, 'outcome': 'uncertain' if uncertain else 'refused',
                                        'error': str(ex), 'revision': revision}


pid = st.session_state.get('proposal_id') if CAN_DRAFT else None
if pid:
    st.markdown('### Brouillon de ticket (approbation humaine requise)')
    try:
        prop = api('GET', f'/proposals/{pid}').json()
    except ApiError as ex:
        prop = None
        st.error(f'Brouillon {pid} illisible — aucune action possible : {ex}')
        if st.button('Fermer ce brouillon'):
            st.session_state.pop('proposal_id', None); st.session_state.pop('approval', None); st.rerun()
    if prop:
        if prop['demonstration_data']:
            st.info('DONNÉES DE DÉMONSTRATION : équipement fictif (DEMO-*) ; le ticket créé sera lui aussi étiqueté '
                    'DEMONSTRATION DATA (identifiant DEMO-TCK-…).')
        st.caption(f"Brouillon {prop['proposal_id']} · équipement {prop['equipment_id']} · statut **{prop['status']}** · "
                   f"révision {prop['revision']} · créé le {prop['created_at']} · étiquette {prop['data_label']}")
        appr = st.session_state.get('approval') if (st.session_state.get('approval') or {}).get('pid') == pid else None
        if prop['status'] == 'executed':
            show_ticket(prop['ticket'], 'Ticket créé et confirmé par la base')
        elif prop['status'] == 'cancelled':
            st.warning('Brouillon annulé : aucun ticket créé ; il ne peut plus être exécuté.')
        else:
            rev = prop['revision']
            title = st.text_input('Titre du ticket', prop['title'], max_chars=120, key=f'title_{pid}_{rev}')
            descr = st.text_area('Description du ticket', prop['description'], max_chars=2000, height=110,
                                 key=f'descr_{pid}_{rev}')
            edited = (title.strip(), descr.strip()) != (prop['title'], prop['description'])
            if edited:
                st.warning('Modifications NON enregistrées : enregistrez-les avant d’approuver (l’approbation porte sur '
                           'le brouillon stocké, révision affichée).')
            c1, c2, c3 = st.columns(3)
            if c1.button('Enregistrer les modifications', disabled=not edited or not title.strip() or not descr.strip()):
                try:
                    api('PUT', f'/proposals/{pid}', json={'expected_revision': rev, 'title': title.strip(),
                                                          'description': descr.strip()})
                    st.session_state.pop('approval', None)
                except ApiError as ex:
                    st.session_state['approval'] = {'pid': pid, 'outcome': 'refused', 'error': str(ex)}
                st.rerun()
            if c2.button(f'Approuver la révision {rev} et créer le ticket', type='primary', disabled=edited):
                with st.spinner('Création du ticket (outil MCP create_ticket, sans appel au modèle)…'):
                    approve(pid, rev)
                st.rerun()
            if c3.button('Annuler le brouillon'):
                try:
                    api('POST', f'/proposals/{pid}/cancel')
                    st.session_state.pop('approval', None)
                except ApiError as ex:
                    st.session_state['approval'] = {'pid': pid, 'outcome': 'refused', 'error': str(ex)}
                st.rerun()
            if prop['status'] == 'approved':
                st.warning(f"Révision {rev} approuvée mais ticket NON confirmé (exécution inachevée). Relancez "
                           f"l’approbation : même brouillon, aucun doublon possible.")
        if appr and appr['outcome'] == 'uncertain' and prop['status'] != 'executed':
            st.error('Issue INCERTAINE : la création n’est pas confirmée (communication interrompue). Ne recréez pas '
                     'de brouillon : vérifiez ou réessayez CE brouillon.' + (f" Détail : {appr.get('error') or appr.get('execution', {}).get('error')}"))
            if st.button('Vérifier / réessayer la même approbation'):
                if prop['status'] == 'approved':
                    approve(pid, prop['revision'])
                st.rerun()
        elif appr and appr['outcome'] == 'refused':
            st.error(f"Action refusée : {appr['error']}")
        elif appr and appr['outcome'] == 'already_executed':
            st.caption('Approbation répétée : le ticket existant est renvoyé (aucun doublon).')
        with st.expander('Journal du brouillon (audit)'):
            st.dataframe(pd.DataFrame(prop.get('events') or []), hide_index=True)
        if prop['status'] in ('executed', 'cancelled') and st.button('Fermer ce brouillon'):
            st.session_state.pop('proposal_id', None); st.session_state.pop('approval', None); st.rerun()

# --- Administration des droits d'accès aux documents (tâche 5.2) : le backend reste seul juge ---
if 'policies.manage' in me['permissions']:
    with st.expander('Administration · accès aux documents', expanded=False):
        if st.session_state.get('policy_flash'):
            kind, msg = st.session_state.pop('policy_flash')
            (st.success if kind == 'ok' else st.error)(msg)
        try:
            pols = {p['document_id']: p for p in api('GET', '/admin/document-policies').json()}
        except ApiError as ex:
            pols = {}
            st.error(f'Politiques illisibles — {ex}')
        if pols:
            target = st.selectbox('Document enregistré', list(pols), key='policy_doc')
            pol = pols[target]
            st.caption('Politique actuelle : ' + ((', '.join(pol['allowed_roles']) or 'aucun rôle') + ' + admin'
                                                   + f" (modifiée le {pol['updated_at']} par {pol['updated_by']})"
                                                   if pol['explicit'] else 'aucune — administrateurs seulement'))
            roles = st.multiselect('Rôles autorisés (admin a toujours accès ; technician n’hérite pas de reader)',
                                   ['reader', 'technician'], default=pol['allowed_roles'],
                                   key=f"policy_roles_{target}_{pol['updated_at']}")
            if st.button('Enregistrer la politique', key='policy_save'):
                try:
                    out = api('PUT', f'/admin/document-policies/{target}', json={'allowed_roles': roles}).json()
                    st.session_state['policy_flash'] = ('ok', f"Politique de {target} enregistrée : "
                                                        + (', '.join(out['allowed_roles']) or 'aucun rôle') + ' + admin.')
                except ApiError as ex:
                    st.session_state['policy_flash'] = ('error', f'Politique non enregistrée — {ex}')
                st.rerun()
        st.caption('Ajout ou remplacement d’un PDF : panneau « Administration · documents » ci-dessous. Aucune '
                   'suppression de document ni gestion de comptes ici (CLI locale auth.py).')

# --- Supervision (tâche 7.2) : agrégats d'une fenêtre récente bornée ; aucune requête brute ni contenu ---
def _measure(dist, unit='', digits=2):
    """Valeur manquante affichée « non mesuré », jamais 0."""
    if not dist or not dist.get('n'):
        return f"non mesuré ({(dist or {}).get('n_missing', 0)} req. sans mesure)"
    return (f"médiane {dist['median']:.{digits}f}{unit} · p90 {dist['p90']:.{digits}f}{unit} · max "
            f"{dist['max']:.{digits}f}{unit} (n={dist['n']}, sans mesure : {dist['n_missing']})")


if 'accounts.admin' in me['permissions']:
    with st.expander('Administration · supervision (métriques opérationnelles)', expanded=False):
        if st.button('Actualiser', key='ops_refresh'):
            st.rerun()
        try:
            mon = api('GET', '/admin/monitoring').json()
        except ApiError as ex:
            mon = None
            st.error(f'Métriques illisibles — {ex}')
        if mon:
            w, stg = mon['window'], mon['storage']
            st.caption(f"Fenêtre : {w['requests']} dernière(s) requête(s) /query sur {w['max_requests']} au plus"
                       + (f" · du {w['from']} au {w['to']} (UTC)" if w['requests'] else ' · aucune requête'))
            st.caption(('Persistant : ' if stg['survives_restart'] else 'NON persistant : ') + stg['explanation'])
            for msg in mon['warnings']:
                st.warning(msg)
            pe, dg = mon['provider_errors'], mon['degraded']
            c1, c2, c3, c4 = st.columns(4)
            c1.metric('Requêtes', w['requests'])
            c2.metric('Échecs fournisseur', pe['requests_failed_by_provider'])
            c3.metric('Limites de débit (429)', pe['requests_rate_limited'])
            c4.metric('Réponses dégradées', dg['requests'])
            st.markdown('**Issues**')
            st.dataframe(pd.DataFrame([{'issue': k, 'requêtes': v} for k, v in mon['by_outcome'].items()]),
                         hide_index=True)
            cols = st.columns(2)
            cols[0].dataframe(pd.DataFrame([{'statut final': k, 'requêtes': v} for k, v in mon['by_status'].items()]),
                              hide_index=True)
            cols[1].dataframe(pd.DataFrame([{'raison d’échec typée': k, 'requêtes': v}
                                            for k, v in mon['by_failure'].items()]), hide_index=True)
            lat = mon['latency_s']
            st.markdown('**Latence (s)**')
            st.text('\n'.join(f'{label:<14} {_measure(lat[key], " s")}' for label, key in (
                ('graphe total', 'total'), ('gestionnaire', 'handler'), ('planification', 'planning_s'),
                ('recherche', 'retrieval_s'), ('maintenance', 'maintenance_s'), ('génération', 'generation_s'))))
            st.markdown('**Appels et jetons**')
            st.text('\n'.join((
                f"appels fournisseur / requête : {_measure(mon['provider_calls'], '', 1)}",
                f"appels fournisseur en erreur : {pe['provider_call_errors_total']} "
                f"(requêtes au nombre inconnu : {pe['requests_with_unknown_call_errors']})",
                f"appels MCP / requête         : {_measure(mon['mcp_calls'], '', 1)}",
                f"jetons prompt                : {_measure(mon['tokens']['prompt'], '', 0)}",
                f"jetons complétion            : {_measure(mon['tokens']['completion'], '', 0)}")))
            if st.checkbox('Afficher les définitions des métriques', key='ops_defs'):
                st.json(mon['definitions'] | {'tokens_scope': mon['tokens']['scope']})

# --- Téléversement administrateur (tâche 5.3) : le backend vérifie le rôle, le PDF, les limites et la version ---
if 'documents.ingest' in me['permissions']:
    with st.expander('Administration · documents (ajout / remplacement d’un PDF)', expanded=False):
        res = st.session_state.get('ingest_result')
        if res:
            kind, payload = res
            if kind == 'ok':
                verb = {'created': 'Nouveau document indexé et activé',
                        'replaced': 'Document remplacé : nouvelle version indexée, validée et activée',
                        'repaired': 'Version courante réindexée et revalidée',
                        'already_current': 'Ce PDF est déjà la version courante : rien n’a été réécrit'}[payload['outcome']]
                st.success(f"{verb} — {payload['document_id']} · version {payload['document_sha256'][:16]}… · "
                           f"révision {payload['revision']} · accès : {payload['access']}.")
                st.json(payload, expanded=False)
            elif kind == 'uncertain':
                st.warning('Résultat INCERTAIN : le délai d’attente est dépassé, l’ingestion peut encore se terminer '
                           'côté serveur. Rien n’est renvoyé automatiquement. Vérifiez la version enregistrée avant '
                           'de réessayer (un nouvel essai du MÊME PDF ne crée pas de doublon).')
                if st.button('Vérifier la version enregistrée', key='ingest_check'):
                    try:
                        docs = {d['document_id']: d for d in api('GET', '/documents').json()}
                        cur = docs.get(payload['document_id'])
                        if cur and cur['document_sha256'] == payload['sha256']:
                            st.session_state['ingest_result'] = ('checked', f"{payload['document_id']} : ce PDF est "
                                                                 f"bien la version courante (révision {cur['revision']}).")
                        else:
                            now = ((cur or {}).get('document_sha256') or 'aucune')[:16]
                            st.session_state['ingest_result'] = ('checked', f"{payload['document_id']} : ce PDF n’est "
                                                                 f"PAS (encore) la version courante (actuelle : {now}). "
                                                                 'Patientez puis revérifiez, ou réessayez si aucune '
                                                                 'ingestion n’est en cours.')
                    except ApiError as ex:
                        st.session_state['ingest_result'] = ('error', f'Vérification impossible — {ex}')
                    st.rerun()
            elif kind == 'checked':
                st.info(payload)
            else:
                st.error(payload)
            if st.button('Effacer ce résultat', key='ingest_clear'):
                st.session_state.pop('ingest_result', None)
                st.rerun()
        try:
            registered = {d['document_id']: d for d in api('GET', '/documents').json()}
        except ApiError as ex:
            registered = {}
            st.error(f'Liste des documents illisible — {ex}')
        mode = st.radio('Opération', ['Nouveau document', 'Remplacer un document existant'], key='ingest_mode',
                        horizontal=True)
        up = st.file_uploader('PDF (un seul fichier)', type=['pdf'], accept_multiple_files=False, key='ingest_file')
        params, ready = {}, False
        if mode == 'Nouveau document':
            new_id = st.text_input('Identifiant du nouveau document (lettres, chiffres, . _ -)', key='ingest_new_id',
                                   max_chars=64).strip()
            st.caption('Un nouveau document est réservé aux administrateurs ; accordez ensuite l’accès avec le panneau '
                       '« accès aux documents ».')
            if new_id in registered:
                st.warning(f'{new_id} existe déjà : choisissez « Remplacer un document existant ».')
            params = {'mode': 'new', 'document_id': new_id}
            ready = bool(up and new_id and new_id not in registered)
        elif registered:
            # Aucun document présélectionné : la cible d'un remplacement est toujours un choix explicite.
            target = st.selectbox('Document à remplacer', list(registered), index=None, key='ingest_target',
                                  placeholder='Choisissez le document à remplacer…')
            if target is not None:
                cur = registered[target]
                st.caption(f"Version courante : {(cur['document_sha256'] or '?')[:16]}… · révision {cur['revision']} · "
                           f"fichier {cur['source_filename']}. Les droits d’accès sont conservés.")
                confirm = st.checkbox(f'Je confirme le remplacement de la version courante de {target}',
                                      key=f"ingest_confirm_{target}_{cur['document_sha256']}")
                params = {'mode': 'replace', 'document_id': target, 'expected_sha256': cur['document_sha256'] or '',
                          'confirm_replace': 'true'}
                ready = bool(up and confirm and cur['document_sha256'])
        if st.button('Téléverser et indexer', key='ingest_go', disabled=not ready):
            data = up.getvalue()
            params['filename'] = up.name   # métadonnée d'affichage ; le serveur génère le nom de stockage
            sha = hashlib.sha256(data).hexdigest()
            try:
                with st.spinner('Extraction, indexation et validation en cours (plusieurs minutes possibles)…'):
                    out = api('POST', '/admin/documents/upload', params=params, content=data,
                              headers={'Content-Type': 'application/pdf'}, timeout=INGEST_TIMEOUT).json()
                st.session_state['ingest_result'] = ('ok', out)
            except ApiError as ex:
                st.session_state['ingest_result'] = (
                    ('uncertain', {'document_id': params['document_id'], 'sha256': sha}) if ex.kind == 'timeout'
                    else ('error', f'Ingestion non effectuée — {ex}'))
            st.rerun()

st.divider()
st.caption('Prototype didactique : authentification locale, rôles et droits d’accès par document appliqués par le backend ; base de maintenance de DÉMONSTRATION consultée par MCP ; tickets créés uniquement après approbation explicite d’un brouillon. Pour production : comptes, permissions, stockage contrôlé, validation des preuves et protections complémentaires obligatoires.')
