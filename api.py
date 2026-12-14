"""MaintiDoc — backend FastAPI minimal (tâches 3.3, 4.2, 4.3) autour de workflow.run_workflow.

Tâche 4.2 : UNE connexion MCP persistante (serveur de maintenance en sous-processus stdio, mcp_client) ouverte au
démarrage de l'application et fermée à son arrêt (lifespan), réutilisée par toutes les requêtes ; jamais un
serveur par appel d'outil. MCP indisponible : les questions documentaires fonctionnent ; les questions
opérationnelles rendent un échec explicite (tool_error), jamais « aucun ticket ». Document facultatif pour une
question opérationnelle (aucun modèle chargé).

Le backend détient le chargement des modèles (BGE-M3, CLIP, reranker), l'accès Qdrant et les identifiants
fournisseur. Streamlit n'envoie que la question, le document/version choisi et les réglages déjà proposés.

- GET  /health                      : vérification légère (aucun modèle chargé, aucun appel fournisseur).
- GET  /documents                   : documents enregistrés, version courante, utilisable ou non (garde existante).
- POST /query                       : exécute le graphe existant (au plus 2 tours, 3 appels fournisseur).
- GET  /documents/{id}/{sha}/figures/{element_id} : fichier d'une figure enregistrée de la version courante.

Tâche 5.1 — authentification et rôles appliqués par le backend (auth.py) :
- POST /auth/login, POST /auth/logout, GET /auth/me ; jeton porteur opaque (en-tête Authorization: Bearer),
  empreinte seule stockée, expiration configurable, révocation (déconnexion, mot de passe, désactivation).
- Rôles fixes : reader (documents, sources, figures, consultations MCP en lecture), technician (+ ses PROPRES
  brouillons de tickets), admin (+ administration des comptes, par la CLI auth.py). Contrôles centralisés
  (dépendance requires) ; publics : /auth/login et /health minimal seulement. Documentation /docs et
  /openapi.json désactivées sauf MAINTIDOC_API_DOCS=1 (poste de développement local).
- L'identité de confiance vient du jeton, jamais d'un champ client ni du planificateur ; elle est liée à
  l'exécution hors des arguments du modèle (fonction de brouillon liée à l'utilisateur).

Tâche 5.2 — droits d'accès par document (doc_access.py, politique par document_id, sans version) :
- UN contrôle réutilisable (document_allowed / require_document) : compte actif et rôle relus en base + politique.
  Appliqué à l'inventaire (documents refusés absents), à /query (avant la planification et toute recherche, puis
  DANS le graphe avant la recherche, avant la transmission des preuves au fournisseur et après la génération, puis
  avant de rendre la réponse), aux figures. Refus ou document inconnu : MÊME réponse 404, sans nom de fichier,
  extrait, métadonnée ni image. Le rôle n'est jamais lu dans la requête ni dans une sortie du modèle.
- GET /admin/document-policies, PUT /admin/document-policies/{id} : administrateurs seulement ; audit (acteur,
  document, ancienne/nouvelle liste). Initialisation unique des politiques par défaut au démarrage.
- Questions opérationnelles (MCP) sans document : aucune permission documentaire requise.
- Limite : une requête déjà envoyée à un fournisseur externe ne peut pas être reprise par une révocation ultérieure.

Tâche 5.3 — téléversement et remplacement de PDF par un administrateur (POST /admin/documents/upload) :
- corps brut = octets du PDF (aucun chemin, aucune URL) ; paramètres de requête fermés (mode, document_id,
  expected_sha256, confirm_replace, filename) ; taille limitée PENDANT la réception (MAINTIDOC_UPLOAD_MAX_MB),
  nombre de pages limité (MAINTIDOC_UPLOAD_MAX_PAGES) ; contenu vérifié (en-tête PDF, ouverture par PyMuPDF, PDF
  chiffré refusé) ; fichier temporaire au nom généré par le serveur dans un dossier géré, toujours supprimé.
- MÊME pipeline que la CLI (ingest.ingest) : identifiants déterministes, idempotence, OCR, tableaux, validation
  avant activation, nettoyage. Remplacement : confirmation explicite + version courante attendue (sinon 409).
  Compte administrateur revérifié juste avant l'activation. Nouveau document : administrateurs seulement.
- Même verrou que les questions (une seule tâche lourde à la fois) ; encodeurs du backend réutilisés.
- Politiques : plus d'initialisation au démarrage ; base absente ou illisible → 503 avec message de reprise.

Tâche 4.3 — brouillons de tickets avec approbation humaine explicite (propriétaire : utilisateur authentifié) :
- GET  /proposals/{id}              : brouillon de CET utilisateur (contenu, révision, statut, journal, ticket).
- PUT  /proposals/{id}              : modification (révision attendue) → nouvelle révision, approbation révoquée.
- POST /proposals/{id}/approve      : SEULE voie d'approbation (révision exacte affichée), puis création par l'outil
                                      MCP create_ticket, déterministe (aucun appel fournisseur). Rejouable : renvoie
                                      le même ticket ; jamais de nouveau brouillon.
- POST /proposals/{id}/cancel       : annulation (aucun ticket ; exécution ultérieure refusée).
Un brouillon d'un autre utilisateur (administrateur compris) ou un brouillon anonyme de la tâche 4.3 répond 404 :
jamais deviné ni réattribué. Au redémarrage, aucun brouillon n'est exécuté automatiquement.

Codes HTTP : 200 = le graphe s'est exécuté et rend une issue ; le champ « status » (et « failed ») dit si c'est une
réponse, une clarification, une absence de preuve ou un échec (provider_error, retrieval_error…).
404 document inconnu · 409 version périmée / document inutilisable · 422 requête invalide · 503 occupé ou
Qdrant indisponible · 500 erreur interne. Une requête en échec n'est jamais rendue comme une réponse vide réussie.

Lancement (un seul worker, localhost) : .venv\\Scripts\\python -m uvicorn api:app --host 127.0.0.1 --port 8000
"""
from __future__ import annotations

import hashlib
import logging
import unicodedata
import uuid
import mimetypes
import os
import re
import sys
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Literal

import anyio.to_thread

from fastapi import Depends, FastAPI, HTTPException, Path as PathParam, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field, model_validator
from qdrant_client.models import FieldCondition, MatchValue

import auth
import doc_access
import generation
import maintenance_db
import ops_metrics as ops
import retrieval
import voice
import workflow
from mcp_client import READ_TOOLS, MaintenanceMCPConnection, MaintenanceMCPError, MCPServerConfig
import ingest as ingest_pipeline
from extraction import ExtractionError, parse_pdf, pymupdf
from ingest import PROJECT_DIR
from qdrant_store import IMAGE_COLLECTION, get_client
from versions import DOCUMENTS_DIR, VersionError, read_current

ID_PATTERN = r'^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$'
SHA_PATTERN = r'^[0-9a-f]{64}$'
MODEL_PATTERN = r'^[A-Za-z0-9][A-Za-z0-9._:/-]{0,99}$'
SUCCESS = ('answered', 'needs_clarification', 'insufficient_evidence')
STATUSES = SUCCESS + ('validation_failed', 'provider_error', 'context_error', 'invalid_input', 'document_error',
                      'retrieval_error', 'version_changed', 'generation_error', 'budget_exhausted',
                      'document_required', 'tool_error', 'unknown_equipment', 'draft_ready', 'draft_error',
                      'permission_denied', 'access_denied')
OUTCOMES = SUCCESS + ('unknown_equipment', 'draft_ready')   # issues valides (pas des échecs)
API_DOCS = os.environ.get('MAINTIDOC_API_DOCS') == '1'   # documentation exposée seulement sur demande explicite
PROPOSAL_HTTP = {'not_found': 404, 'invalid': 422, 'unknown_equipment': 422, 'stale_revision': 409,
                 'cancelled': 409, 'already_executed': 409, 'approval_mismatch': 409, 'not_approved': 409,
                 'schema': 503}
log = logging.getLogger('maintidoc.api')
if not log.handlers:   # journal d'audit sur stderr : utilisateurs, brouillons, issues ; JAMAIS de jeton ni de mot de passe
    _h = logging.StreamHandler(sys.stderr)
    _h.setFormatter(logging.Formatter('%(asctime)s %(name)s %(levelname)s %(message)s'))
    log.addHandler(_h)
    log.setLevel(logging.INFO)
HIDDEN_KEYS = {'image_path', 'bytes', 'groq_key', 'settings'}

@asynccontextmanager
async def lifespan(app):
    """Connexion MCP ouverte une fois au démarrage (dans un fil : le portail possède la session asynchrone) et
    fermée à l'arrêt (session + sous-processus). Un échec de connexion n'empêche pas le démarrage.
    Tâche 5.3 : AUCUNE initialisation des politiques au démarrage (commande explicite doc_access.py init) ;
    l'état de la base est seulement signalé. Base inutilisable : tout accès documentaire est refusé (503)."""
    try:
        st = doc_access.check_store()
        log.info('politiques d’accès : base utilisable (%d politique(s))', st['policies'])
    except doc_access.PolicyStoreError as exc:
        log.error('politiques d’accès : %s', exc)
    RES.mcp = MaintenanceMCPConnection(MCPServerConfig(), errlog=sys.stderr)
    await anyio.to_thread.run_sync(RES.mcp.open)
    try:
        yield
    finally:
        await anyio.to_thread.run_sync(RES.mcp.close)


app = FastAPI(title='MaintiDoc API', version='5.2', lifespan=lifespan,
              docs_url='/docs' if API_DOCS else None, redoc_url=None,
              openapi_url='/openapi.json' if API_DOCS else None,
              description='Backend local de MaintiDoc : documents indexés, graphe de question-réponse documentaire, '
                          'consultation de la base de maintenance (MCP) et création de tickets après approbation '
                          'humaine explicite d’un brouillon.')


# --- Ressources partagées (un seul processus, un seul worker) ---

class Resources:
    """Client Qdrant et modèles chargés à la première utilisation, réutilisés entre requêtes."""

    def __init__(self):
        self._lock = threading.Lock()
        self._models: dict[str, Any] = {}
        self._client = None
        self.mcp: MaintenanceMCPConnection | None = None   # connexion persistante (lifespan), hors état du graphe
        self._extractions: dict[str, tuple] = {}
        self.workflow_lock = threading.Lock()   # une seule exécution lourde à la fois

    def client(self):
        with self._lock:
            if self._client is None:
                self._client = get_client()
            return self._client

    def _model(self, name, loader):
        with self._lock:
            if name not in self._models:
                self._models[name] = loader()
            return self._models[name]

    def text_encoder(self):
        return self._model('bge-m3', retrieval.load_text_encoder)

    def image_encoder(self):
        return self._model('clip', retrieval.load_image_encoder)

    def reranker(self):
        from reranker import load_reranker
        return self._model('reranker', lambda: load_reranker()[0])

    def loaded(self):
        return sorted(self._models)

    def expected_ids(self, document_id: str, sha: str):
        """Identifiants extraits du PDF stocké de cette version (garde resolve_document existante), en cache."""
        if sha not in self._extractions:
            pdf = DOCUMENTS_DIR / document_id / sha[:16] / 'source.pdf'
            if not pdf.is_file():
                raise retrieval.RetrievalError(f'PDF source de {document_id} introuvable dans le registre.')
            data = pdf.read_bytes()
            if hashlib.sha256(data).hexdigest() != sha:
                raise retrieval.RetrievalError(f'PDF source de {document_id} différent de la version enregistrée.')
            texts, tables, images = parse_pdf(data, pdf.name)
            self._extractions[sha] = ([d['id'] for d in [*texts, *tables]], [d['id'] for d in images])
        return self._extractions[sha]


    def mcp_call(self, name, arguments):
        """Appel d'outil sur la connexion persistante ; UNE tentative de reconnexion si elle est absente."""
        if self.mcp is None:
            from mcp_client import MaintenanceMCPError
            raise MaintenanceMCPError('connection', 'Connexion MCP non initialisée.')
        if not self.mcp.connected:
            self.mcp.reconnect()
        return self.mcp.call(name, arguments)

    def mcp_read_call(self, name, arguments):
        """Seul appel MCP remis au graphe : outils de LECTURE uniquement (le graphe ne peut jamais écrire)."""
        if name not in READ_TOOLS:
            raise MaintenanceMCPError('not_allowed', f'Outil {name!r} interdit au graphe (lecture seule).')
        return self.mcp_call(name, arguments)

    def mcp_status(self):
        m = self.mcp
        return {'connected': bool(m and m.connected), 'tools': m.tool_names if m else [],
                'error': m.error if m else 'non initialisée', 'server_starts': m.connects if m else 0}


RES = Resources()


# --- Schémas ---

class DocumentInfo(BaseModel):
    document_id: str
    document_sha256: str | None
    source_filename: str | None
    revision: int | None
    state: str | None
    usable: bool
    reason: str | None = None


class FollowUp(BaseModel):
    model_config = ConfigDict(extra='forbid')
    clarification_question: str = Field(min_length=1, max_length=500)
    reply: str = Field(min_length=1, max_length=500)


class QueryRequest(BaseModel):
    """Seuls la question, le document/version et les réglages déjà proposés par l'interface sont acceptés :
    aucune preuve, métadonnée de source ou chemin de fichier."""
    model_config = ConfigDict(extra='forbid')
    question: str = Field(min_length=1, max_length=workflow.MAX_QUESTION_CHARS,
                          description='Question d’origine du technicien (inchangée lors d’une réponse de clarification).')
    document_id: str | None = Field(None, pattern=ID_PATTERN,
                                    description='Facultatif pour une question sur la base de maintenance.')
    document_sha256: str | None = Field(None, pattern=SHA_PATTERN)
    visual_query: str = Field('', max_length=300, description='Remplacement facultatif de la requête visuelle du plan.')
    followup: FollowUp | None = Field(None, description='Réponse à la clarification demandée par la soumission précédente.')
    provider: Literal['auto', 'groq', 'ollama'] = 'auto'
    groq_model: str | None = Field(None, pattern=MODEL_PATTERN)
    ollama_model: str = Field(generation.DEFAULT_MODEL, pattern=MODEL_PATTERN)
    num_ctx: Literal[2048, 4096, 8192] = generation.DEFAULT_NUM_CTX
    top_pages: int = Field(3, ge=1, le=5)
    max_images: int = Field(0, ge=0, le=2)
    rerank: bool = False

    @model_validator(mode='after')
    def _document_pair(self):
        if (self.document_id is None) != (self.document_sha256 is None):
            raise ValueError('document_id et document_sha256 vont ensemble')
        return self


class Proposal(BaseModel):
    """Brouillon de ticket tel qu'il est enregistré (jamais l'empreinte de session)."""
    proposal_id: str
    equipment_id: str
    title: str
    description: str
    status: Literal['pending', 'approved', 'executed', 'cancelled']
    revision: int
    approved_revision: int | None
    ticket_id: str | None
    data_label: str
    demonstration_data: bool
    created_at: str
    updated_at: str
    events: list[dict] | None = None
    ticket: dict | None = None


class ProposalEdit(BaseModel):
    model_config = ConfigDict(extra='forbid')
    expected_revision: int = Field(ge=1, description='Révision affichée et modifiée par l’utilisateur.')
    title: str = Field(min_length=1, max_length=maintenance_db.MAX_TITLE)
    description: str = Field(min_length=1, max_length=maintenance_db.MAX_DESCRIPTION)


class ProposalApproval(BaseModel):
    """Aucun contenu ni booléen d'approbation : seule la révision relue est désignée."""
    model_config = ConfigDict(extra='forbid')
    expected_revision: int = Field(ge=1, description='Révision exacte relue et approuvée par l’utilisateur.')


class Execution(BaseModel):
    outcome: Literal['created', 'already_executed', 'uncertain']
    confirmed: bool = Field(description='Vrai seulement si le ticket est confirmé (outil ou base).')
    ticket: dict | None
    error_kind: str | None = None
    error: str | None = None
    seconds: float


class ApprovalResponse(BaseModel):
    proposal: Proposal
    execution: Execution


class UnitRef(BaseModel):
    """Unité citée : extrait de document (page, empreinte) OU enregistrement opérationnel (outil, équipement,
    enregistrement, heure de récupération, étiquette de démonstration) — jamais de page inventée pour la base."""
    unit_id: str
    chunk_id: str
    element_id: str | None
    page: int | None
    type: str
    source_kind: Literal['document', 'maintenance'] = 'document'
    tool: str | None = None
    equipment_id: str | None = None
    record_id: str | None = None
    record_type: str | None = None
    retrieved_at: str | None = None
    data_label: str | None = None
    demonstration_data: bool = False
    document_id: str | None
    document_sha256: str | None
    extraction_method: str | None
    text_rank: int | None
    text: str
    header: str | None


class Claim(BaseModel):
    text: str
    sources: list[UnitRef]


class Answer(BaseModel):
    status: Literal['answered', 'needs_clarification', 'insufficient_evidence']
    claims: list[Claim]
    clarification_question: str
    missing_information: str
    ocr_warnings: list[str]


class GenerationResult(BaseModel):
    """Résultat de generation.answer (ou équivalent sans appel), sens inchangé."""
    status: str
    answer: Answer | None
    errors: list[str]
    error_kind: str | None = None
    calls: list[dict]
    drafts: list[str]
    provider_requested: str | None
    provider: str | None
    model: str | None
    fallback: str | None
    units_sent: list[str]
    budget: dict | None
    seconds: float | None = None
    screening: dict | None = Field(None, description='Filtrage applicatif (heuristique) : unités écartées avant '
                                                     'génération, motifs et extrait original.')
    deterministic: str | None = Field(None, description='Tâche 6.4 : réponse construite par l’application sans appel '
                                                        'fournisseur (operational_listing, table_ambiguity), sinon null.')


class Figure(BaseModel):
    element_id: str
    page: int
    figure_id: str | None
    image_role: str | None
    sent_to_model: bool
    url: str


class PendingClarification(BaseModel):
    original_question: str
    clarification_question: str


class QueryResponse(BaseModel):
    status: Literal[STATUSES]
    failed: bool = Field(description='Vrai si aucune réponse documentaire valide n’a été produite (erreur, validation…).')
    errors: list[str]
    question: str = Field(description='Question soumise au graphe (origine + clarification + réponse le cas échéant).')
    followup: bool
    document_id: str | None
    document_sha256: str | None
    document_revision: int | None
    route: Literal['document', 'maintenance', 'ticket'] | None
    proposal: Proposal | None = Field(None, description='Brouillon de ticket enregistré (pending) : rien n’est créé '
                                                        'avant l’approbation explicite.')
    mcp_calls: list[dict] = Field(description='Appels d’outils MCP (séparés des appels fournisseur).')
    mcp_results: list[dict] = Field(description='Résultats structurés renvoyés par les outils (≤ 50 enregistrements).')
    limitations: list[str]
    result: GenerationResult | None
    retrieval: dict | None = Field(description='Diagnostic de recherche du dernier tour (sans chemin de fichier).')
    figures: list[Figure]
    plan: dict | None
    plan_info: dict | None
    selected_tool: str | None
    round: int
    rounds: list[dict]
    calls: list[dict]
    call_budget: int
    budget_exhausted: bool
    trace: list[dict]
    timings: dict
    pending_clarification: PendingClarification | None
    degraded: dict | None = Field(None, description='Tâche 6.3 : 2e tour facultatif en échec fournisseur temporaire ; '
                                                     'résultat du 1er tour conservé (étape, erreur typée, appels).')


# --- Documents ---

def _sanitize(value):
    """Retire récursivement chemins de fichiers, octets et toute clé de configuration sensible."""
    if isinstance(value, dict):
        return {k: _sanitize(v) for k, v in value.items() if k not in HIDDEN_KEYS}
    if isinstance(value, (list, tuple)):
        return [_sanitize(v) for v in value]
    return value


def list_documents() -> list[DocumentInfo]:
    """Documents du registre (current.json) ; « usable » = la garde existante resolve_document réussit :
    version courante, pas de réindexation, configuration d'ingestion valide, indexation complète."""
    client = RES.client()
    out = []
    for path in sorted(DOCUMENTS_DIR.glob('*/current.json')):
        document_id = path.parent.name
        try:
            cur = read_current(document_id) or {}
        except VersionError as exc:
            out.append(DocumentInfo(document_id=document_id, document_sha256=None, source_filename=None,
                                    revision=None, state='invalid', usable=False, reason=str(exc)))
            continue
        sha = cur.get('document_sha256')
        info = dict(document_id=document_id, document_sha256=sha, source_filename=cur.get('source_filename'),
                    revision=cur.get('revision'), state=cur.get('state') or 'current')
        try:
            text_ids, image_ids = RES.expected_ids(document_id, sha)
            resolved = retrieval.resolve_document(client, sha, text_ids, image_ids)
            if resolved != document_id:
                raise retrieval.RetrievalError(f'version indexée sous {resolved}')
            out.append(DocumentInfo(**info, usable=True))
        except retrieval.RetrievalError as exc:
            if 'Qdrant inaccessible' in str(exc):
                raise HTTPException(503, {'code': 'qdrant_unavailable', 'message': str(exc)}) from exc
            out.append(DocumentInfo(**info, usable=False, reason=str(exc)))
    return out


def _resolve(document_id: str, sha: str) -> DocumentInfo:
    docs = {d.document_id: d for d in list_documents()}
    doc = docs.get(document_id)
    if doc is None:
        raise no_document(document_id)
    if doc.document_sha256 != sha:
        raise HTTPException(409, {'code': 'stale_version',
                                  'message': f'Version périmée ou inconnue de {document_id} : la version courante est '
                                             f'sha256 {(doc.document_sha256 or "?")[:16]}… Rechargez la liste.'})
    if not doc.usable:
        raise HTTPException(409, {'code': 'document_unusable', 'message': doc.reason or 'document inutilisable'})
    return doc


# --- Authentification et autorisation (tâche 5.1) : contrôles centralisés ---

def _bearer(request: Request) -> str | None:
    """Jeton porteur de l'en-tête Authorization (jamais journalisé, jamais renvoyé)."""
    scheme, _, token = (request.headers.get('authorization') or '').partition(' ')
    if scheme.lower() != 'bearer':
        return None
    return token.strip() or None


def _auth_http(exc: auth.AuthError) -> HTTPException:
    if exc.code == 'forbidden':
        return HTTPException(403, {'code': 'forbidden', 'message': str(exc)})
    return HTTPException(401, {'code': 'unauthenticated', 'message': str(exc)}, headers={'WWW-Authenticate': 'Bearer'})


def requires(permission: str | None):
    """Dépendance FastAPI : utilisateur ACTIF de la session (rôle relu en base à chaque requête) et, si demandé,
    permission de son rôle. Le rôle ou l'identifiant fournis par le client ne sont jamais lus."""
    def dependency(request: Request) -> dict:
        token = _bearer(request)
        try:
            user = auth.resolve(token) if permission is None else auth.require(token, permission)
        except auth.AuthError as exc:
            raise _auth_http(exc) from None
        request.state.token = token   # nouvelle vérification avant une exécution (approbation)
        return user
    return dependency


# --- Droits d'accès par document (tâche 5.2) : UN contrôle réutilisable ---

def no_document(document_id: str) -> HTTPException:
    """Document inconnu OU refusé : réponse identique (rien ne révèle l'existence d'un document refusé)."""
    return HTTPException(404, {'code': 'unknown_document', 'message': f'Document inconnu ou non autorisé : {document_id}.'})


def document_allowed(user: dict, document_id: str) -> bool:
    """`user` vient d'auth.resolve (actif, rôle relu en base à cette requête). Base des politiques illisible :
    503, jamais un accès par défaut."""
    try:
        return 'documents.read' in user['permissions'] and doc_access.can_access(user, document_id)
    except doc_access.PolicyStoreError as exc:
        log.error('politiques d’accès inutilisables (%s) : accès refusé', exc.code)
        raise HTTPException(503, {'code': 'policy_unavailable', 'message': str(exc)}) from None
    except Exception as exc:
        log.error('politiques d’accès illisibles (%s) : accès refusé', type(exc).__name__)
        raise HTTPException(503, {'code': 'policy_unavailable', 'message': doc_access.RECOVERY}) from None


@app.exception_handler(doc_access.PolicyStoreError)
async def _policy_store_error(request, exc):
    """Toute route qui lit les politiques (administration comprise) : 503 explicite, jamais un accès par défaut."""
    from fastapi.responses import JSONResponse
    return JSONResponse({'detail': {'code': 'policy_unavailable', 'message': str(exc)}}, status_code=503)


def require_document(token: str | None, document_id: str) -> dict:
    """Revérification COMPLÈTE au moment présent : session et compte relus (401 si révoqués), puis politique (404
    uniforme). Utilisée pendant et à la fin d'une exécution."""
    try:
        user = auth.resolve(token)
    except auth.AuthError as exc:
        raise _auth_http(exc) from None
    if not document_allowed(user, document_id):
        raise no_document(document_id)
    return user


def still_allowed(token: str | None, document_id: str) -> bool:
    """Forme booléenne pour le graphe (ctx.access_check) : toute erreur = refus."""
    try:
        require_document(token, document_id)
        return True
    except HTTPException:
        return False


def registered_ids() -> list[str]:
    """Documents ENREGISTRÉS (registre current.json), sans Qdrant."""
    return sorted(p.parent.name for p in DOCUMENTS_DIR.glob('*/current.json'))


class PolicyUpdate(BaseModel):
    """Seule la liste des rôles autorisés est acceptée (admin a toujours accès, il n'est pas attribuable)."""
    model_config = ConfigDict(extra='forbid')
    allowed_roles: list[Literal['reader', 'technician']] = Field(max_length=2)


class DocumentPolicy(BaseModel):
    document_id: str
    allowed_roles: list[str]
    explicit: bool = Field(description='Faux : aucune politique, document réservé aux administrateurs.')
    updated_at: str | None
    updated_by: str | None


def _policy_view(document_id: str, pol: dict | None) -> DocumentPolicy:
    return DocumentPolicy(document_id=document_id, allowed_roles=(pol or {}).get('allowed_roles', []),
                          explicit=pol is not None, updated_at=(pol or {}).get('updated_at'),
                          updated_by=(pol or {}).get('updated_by'))


# --- Routes ---

@app.get('/health')
def health():
    """PUBLIC et minimal : aucune information sur les documents, les modèles, les fournisseurs ou les outils."""
    return {'status': 'ok', 'auth_required': True}


@app.get('/status')
def status(user: dict = Depends(requires(None))):
    """Détails de fonctionnement pour un utilisateur connecté. Léger : aucun modèle chargé, aucun appel fournisseur."""
    settings = generation.load_settings()
    return {'status': 'ok', 'busy': RES.workflow_lock.locked(), 'models_loaded': RES.loaded(),
            'groq_configured': settings['groq_configured'], 'default_groq_model': settings['groq_model'],
            'default_ollama_model': generation.DEFAULT_MODEL, 'providers': list(generation.PROVIDERS),
            'max_submission_calls': generation.MAX_SUBMISSION_CALLS, 'max_rounds': workflow.MAX_ROUNDS,
            'reranker_default': retrieval.DEFAULT_FUSION['rerank'], 'mcp': RES.mcp_status(),
            'max_mcp_calls': workflow.MAX_MCP_CALLS, 'ops_logging': ops.MONITOR.health()['state'],
            'voice': {'available': settings['groq_configured'], 'provider': 'groq', 'model': voice.STT_MODEL,
                      'max_seconds': voice.MAX_SECONDS, 'max_bytes': voice.MAX_BYTES}}


class Transcription(BaseModel):
    text: str
    model: str
    audio_seconds: float
    seconds: float


@app.post('/voice/transcribe', response_model=Transcription)
async def transcribe_voice(request: Request, user: dict = Depends(requires('query'))):
    """Tâche 9.1 : WAV court (corps brut, audio/wav) → texte à RELIRE par l'utilisateur ; ne lance aucune question.
    Rôle vérifié AVANT la lecture du corps ; limite appliquée pendant la réception ; audio gardé en mémoire puis
    oublié (aucun fichier). Appel Groq distinct du budget de /query ; jamais relancé automatiquement."""
    if (request.headers.get('content-type') or '').split(';')[0].strip().lower() not in ('audio/wav', 'audio/x-wav',
                                                                                        'audio/wave'):
        raise HTTPException(415, {'code': 'unsupported_audio', 'message': 'Corps audio/wav attendu.'})
    try:
        declared = int(request.headers.get('content-length') or 0)
    except ValueError:
        raise HTTPException(400, {'code': 'invalid_length', 'message': 'Content-Length invalide.'}) from None
    if declared > voice.MAX_BYTES:
        raise HTTPException(413, {'code': 'audio_too_large', 'message': 'Enregistrement trop volumineux.'})
    buf = bytearray()
    async for chunk in request.stream():
        buf += chunk
        if len(buf) > voice.MAX_BYTES:   # limite appliquée PENDANT la réception
            raise HTTPException(413, {'code': 'audio_too_large', 'message': 'Enregistrement trop volumineux.'})
    t0 = time.time()
    try:
        out = await anyio.to_thread.run_sync(voice.transcribe, bytes(buf), generation.load_settings()['groq_key'])
    except voice.VoiceError as exc:
        log.info('voice.transcribe user=%s outcome=%s bytes=%d', user['user_id'], exc.code, len(buf))
        raise HTTPException(exc.status, {'code': exc.code, 'message': str(exc)}) from None
    finally:
        buf.clear()   # audio oublié dès l'appel terminé (jamais écrit sur disque)
    log.info('voice.transcribe user=%s outcome=ok audio_s=%s total_s=%.1f', user['user_id'], out['audio_seconds'],
             time.time() - t0)   # jamais le texte ni l'audio
    return out


@app.get('/admin/monitoring')
def monitoring(user: dict = Depends(requires('accounts.admin'))):
    """Tâche 7.2 : agrégats opérationnels d'une fenêtre récente bornée (administrateurs seulement). Aucune requête
    brute, aucun contenu documentaire ; aucun modèle chargé, aucun appel fournisseur."""
    return ops.MONITOR.summary()


@app.get('/documents', response_model=list[DocumentInfo])
def documents(user: dict = Depends(requires('documents.read'))):
    """Seulement les documents autorisés pour CE compte (rôle relu à cette requête) ; les autres sont absents."""
    return [d for d in list_documents() if document_allowed(user, d.document_id)]


@app.get('/admin/document-policies', response_model=list[DocumentPolicy])
def read_policies(user: dict = Depends(requires('policies.manage'))):
    """Politique de chaque document enregistré (administrateurs seulement)."""
    pol = doc_access.policies()
    return [_policy_view(d, pol.get(d)) for d in registered_ids()]


@app.put('/admin/document-policies/{document_id}', response_model=DocumentPolicy)
def update_policy(body: PolicyUpdate, document_id: str = PathParam(pattern=ID_PATTERN),
                  user: dict = Depends(requires('policies.manage'))):
    """Remplace les rôles autorisés d'un document ENREGISTRÉ. Acteur = utilisateur authentifié (jamais un champ
    client). Audit : acteur, document, ancienne et nouvelle liste."""
    if document_id not in registered_ids():
        raise HTTPException(404, {'code': 'unknown_document', 'message': f'Document non enregistré : {document_id}.'})
    try:
        old, new = doc_access.set_roles(user['user_id'], document_id, body.allowed_roles)
    except doc_access.PolicyError as exc:
        raise HTTPException(422, {'code': exc.code, 'message': str(exc)}) from None
    log.info('politique d’accès %s : %s → %s par %s', document_id,
             'aucune (admin seulement)' if old is None else (old or '[]'), new or '[] (admin seulement)', user['user_id'])
    return _policy_view(document_id, doc_access.policies().get(document_id))


def _figures(final, document_id, sha) -> list[Figure]:
    r = final.get('retrieval') or {}
    sent = {i['element_id'] for i in r.get('images', [])}
    return [Figure(element_id=d['element_id'], page=d['page'], figure_id=d.get('figure_id'),
                   image_role=d.get('image_role'), sent_to_model=d['element_id'] in sent,
                   url=f'/documents/{document_id}/{sha}/figures/{d["element_id"]}')
            for d in r.get('page_images', [])]


def _proposal_error(exc):
    if isinstance(exc, maintenance_db.ProposalError):
        return HTTPException(PROPOSAL_HTTP.get(exc.code, 409), {'code': exc.code, 'message': str(exc)})
    return HTTPException(503, {'code': 'database_unavailable', 'message': str(exc)})


class LoginRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    username: str
    password: str


@app.post('/auth/login')
def login(body: LoginRequest, request: Request):
    """Jeton porteur opaque (renvoyé une seule fois ; seule son empreinte est stockée). Erreur générique."""
    try:
        if len(body.username) > 64 or len(body.password) > auth.MAX_PASSWORD:
            raise auth.AuthError('invalid_credentials', auth.GENERIC_LOGIN_ERROR)
        out = auth.login(body.username, body.password, client=request.client.host if request.client else 'local')
    except auth.AuthError as exc:
        if exc.code == 'throttled':
            log.info('connexion refusée : trop de tentatives')
            raise HTTPException(429, {'code': 'throttled', 'message': str(exc)}) from None
        log.info('connexion refusée')   # ni identifiant saisi, ni mot de passe
        raise HTTPException(401, {'code': 'invalid_credentials', 'message': auth.GENERIC_LOGIN_ERROR}) from None
    log.info('connexion : utilisateur %s (rôle %s)', out['user']['user_id'], out['user']['role'])
    return out


@app.post('/auth/logout')
def logout(request: Request, user: dict = Depends(requires(None))):
    auth.logout(request.state.token)
    log.info('déconnexion : utilisateur %s (session révoquée)', user['user_id'])
    return {'status': 'logged_out'}


@app.get('/auth/me')
def me(user: dict = Depends(requires(None))):
    return user


@app.get('/proposals/{proposal_id}', response_model=Proposal)
def read_proposal(proposal_id: str, user: dict = Depends(requires('proposals.manage'))):
    try:
        return maintenance_db.get_proposal(proposal_id, user['user_id'])
    except (maintenance_db.ProposalError, maintenance_db.DatabaseUnavailable) as exc:
        raise _proposal_error(exc) from exc


@app.put('/proposals/{proposal_id}', response_model=Proposal)
def edit_proposal(proposal_id: str, edit: ProposalEdit, user: dict = Depends(requires('proposals.manage'))):
    try:
        out = maintenance_db.update_proposal(proposal_id, user['user_id'], edit.expected_revision, edit.title,
                                             edit.description)
    except (maintenance_db.ProposalError, maintenance_db.DatabaseUnavailable) as exc:
        log.info('brouillon %s : modification refusée (%s, utilisateur %s)', proposal_id,
                 getattr(exc, 'code', 'database'), user['user_id'])
        raise _proposal_error(exc) from exc
    log.info('brouillon %s : modifié → révision %d par %s (statut pending : toute approbation antérieure est '
             'révoquée)', proposal_id, out['revision'], user['user_id'])
    return out


@app.post('/proposals/{proposal_id}/cancel', response_model=Proposal)
def cancel_proposal(proposal_id: str, user: dict = Depends(requires('proposals.manage'))):
    try:
        out = maintenance_db.cancel_proposal(proposal_id, user['user_id'])
    except (maintenance_db.ProposalError, maintenance_db.DatabaseUnavailable) as exc:
        log.info('brouillon %s : annulation refusée (%s, utilisateur %s)', proposal_id,
                 getattr(exc, 'code', 'database'), user['user_id'])
        raise _proposal_error(exc) from exc
    log.info('brouillon %s : annulé par %s', proposal_id, user['user_id'])
    return out


@app.post('/proposals/{proposal_id}/approve', response_model=ApprovalResponse)
def approve_proposal(proposal_id: str, body: ProposalApproval, request: Request,
                     user: dict = Depends(requires('proposals.manage'))):
    """Approbation explicite par le PROPRIÉTAIRE (aucun contournement administrateur) de la révision relue, puis
    création par l'outil MCP create_ticket (contenu lu dans la base par le serveur). Le compte et son rôle sont
    revérifiés juste avant l'exécution. Rejouable sans doublon. Réponse perdue ou outil injoignable : issue
    « uncertain » tant que la base ne confirme pas ; l'utilisateur relance la MÊME approbation."""
    uid = user['user_id']
    t0 = time.time()
    try:
        prop = maintenance_db.approve_proposal(proposal_id, uid, body.expected_revision)
    except (maintenance_db.ProposalError, maintenance_db.DatabaseUnavailable) as exc:
        log.info('brouillon %s : approbation refusée (%s, utilisateur %s)', proposal_id,
                 getattr(exc, 'code', 'database'), uid)
        raise _proposal_error(exc) from exc
    log.info('brouillon %s : approuvé (révision %d) par %s', proposal_id, prop['revision'], uid)
    try:   # compte désactivé, session révoquée ou rôle abaissé entre-temps : aucune exécution
        auth.require(request.state.token, 'proposals.manage')
    except auth.AuthError as exc:
        log.info('brouillon %s : exécution refusée (%s, utilisateur %s)', proposal_id, exc.code, uid)
        raise _auth_http(exc) from None
    error_kind = error = None
    try:
        out = RES.mcp_call('create_ticket', {'proposal_id': proposal_id})
        execution = {'outcome': out['outcome'], 'confirmed': True, 'ticket': out['ticket']}
    except MaintenanceMCPError as exc:
        if exc.kind == 'refused':   # refus du serveur (ex. modifié entre-temps) : rien n'a été créé
            log.info('brouillon %s : création refusée par le serveur (%s)', proposal_id, exc)
            code = str(exc).split(' :', 1)[0].strip()
            raise HTTPException(409, {'code': code if code in PROPOSAL_HTTP else 'refused', 'message': str(exc)})
        error_kind, error, execution = exc.kind, str(exc)[:500], None
    if execution is None:   # issue inconnue : la base de confiance tranche, sinon « incertain » (jamais « créé »)
        try:
            cur = maintenance_db.get_proposal(proposal_id, uid)
        except (maintenance_db.ProposalError, maintenance_db.DatabaseUnavailable):
            cur = None
        if cur and cur['status'] == 'executed':
            execution = {'outcome': 'created', 'confirmed': True, 'ticket': cur['ticket']}
        else:
            execution = {'outcome': 'uncertain', 'confirmed': False, 'ticket': None}
    log.info('brouillon %s : exécution → %s%s (utilisateur %s)', proposal_id, execution['outcome'],
             f" {execution['ticket']['ticket_id']}" if execution['ticket'] else f' ({error_kind})', uid)
    try:
        final = maintenance_db.get_proposal(proposal_id, uid)
    except (maintenance_db.ProposalError, maintenance_db.DatabaseUnavailable):
        final = prop   # état relu impossible : l'issue d'exécution ci-dessus reste la seule information
    return ApprovalResponse(proposal=final, execution=Execution(**execution, error_kind=error_kind, error=error,
                                                                seconds=round(time.time() - t0, 3)))


def _ops_record(request: Request, http_status: int, *, failure=None, user=None, req=None, box=None, t0=None):
    """Tâche 7.2 : un enregistrement opérationnel par requête /query terminée (comptes, types, durées ; aucun
    texte). Ne lève jamais : un échec est compté par le moniteur et signalé."""
    try:
        box = box or {}
        started = bool(box.get('workflow_started'))
        d = ops.from_final(box.get('final')) or {
            'workflow_ran': started, 'provider_calls': None if started else 0,
            'provider_call_errors': None if started else 0, 'mcp_calls': None if started else 0,
            'rate_limited': None if started else False, 'degraded': None if started else False}
        if http_status != 200:
            d.update(status=None, failure=failure or f'http_{http_status}')
        d.update(request_id=getattr(request.state, 'request_id', None) or ops.new_request_id(), ts=ops.now(),
                 endpoint='query', http_status=http_status, role=(user or {}).get('role'),
                 document_scoped=bool(req.document_id) if req is not None else None,
                 handler_s=round(time.time() - t0, 3) if t0 else None)
        d['outcome'] = ops.outcome_of(http_status, d.get('status'), d.get('failure'))
        ops.MONITOR.record(d)
        request.state.ops_recorded = True
    except Exception as exc:   # jamais d'échec de la question à cause du journal
        ops.MONITOR._failed(exc)


EARLY_FAILURES = {401: 'unauthenticated', 403: 'forbidden', 404: 'unknown_document', 422: 'request_validation',
                  503: 'unavailable', 500: 'internal_error'}


@app.post('/query', response_model=QueryResponse)
def query(req: QueryRequest, request: Request, user: dict = Depends(requires('query'))):
    """Exécute le graphe existant. Synchrone (pool de threads) ; une seule exécution à la fois : sinon 503 busy.
    Tâche 5.2 : document refusé → 404 uniforme AVANT tout appel (planification, embedding, Qdrant, fournisseur).
    Tâche 7.2 : chaque issue (réponse, refus, échec) produit un enregistrement opérationnel sans contenu."""
    t0, box = time.time(), {}
    try:
        resp = _query(req, request, user, box)
    except HTTPException as exc:
        code = exc.detail.get('code') if isinstance(exc.detail, dict) else None
        _ops_record(request, exc.status_code, failure=code, user=user, req=req, box=box, t0=t0)
        raise
    _ops_record(request, 200, user=user, req=req, box=box, t0=t0)
    return resp


def _query(req: QueryRequest, request: Request, user: dict, box: dict) -> QueryResponse:
    token = request.state.token
    if req.document_id and not document_allowed(user, req.document_id):
        log.info('document refusé avant exécution (utilisateur %s)', user['user_id'])
        raise no_document(req.document_id)
    if not RES.workflow_lock.acquire(blocking=False):
        raise HTTPException(503, {'code': 'busy', 'message': 'Une question est déjà en cours de traitement : '
                                                             'réessayez quand elle sera terminée.'})
    try:
        uid, perms = user['user_id'], set(user['permissions'])
        # Identité de confiance liée HORS des arguments du modèle ; aucun jeton dans l'état du graphe.
        propose = (lambda equipment_id, title, description: maintenance_db.create_proposal(
            uid, equipment_id, title, description, origin='planner')) if 'proposals.manage' in perms else None
        denied = None if propose else (f"Votre rôle ({user['role']}) ne permet pas de créer de brouillon de "
                                       f"ticket : action réservée aux comptes technicien. Aucun brouillon créé.")
        if req.document_id:   # garde existante (version courante, réindexation) ; sinon question opérationnelle
            _resolve(req.document_id, req.document_sha256)
        question = req.question
        if req.followup:
            question = workflow.followup_question({'original': req.question,
                                                   'clarification': req.followup.clarification_question},
                                                  req.followup.reply)
            if len(question) > workflow.MAX_QUESTION_CHARS:
                raise HTTPException(422, {'code': 'question_too_long', 'message': 'Question + précision trop longues.'})
        settings = generation.load_settings()   # clé lue côté serveur, jamais renvoyée
        box['workflow_started'] = True
        final = workflow.run_workflow(
            question, req.visual_query, document_id=req.document_id, document_sha256=req.document_sha256,
            client=RES.client() if req.document_id else None, text_encoder=RES.text_encoder,
            image_encoder=RES.image_encoder,
            reranker=RES.reranker, top_pages=req.top_pages, max_images=req.max_images, rerank=req.rerank,
            provider=req.provider, groq_model=req.groq_model, ollama_model=req.ollama_model, num_ctx=req.num_ctx,
            settings=settings, followup=req.followup is not None,
            mcp_call=RES.mcp_read_call if 'maintenance.read' in perms else None,
            propose_ticket=propose, ticket_denied=denied,
            access_check=(lambda: still_allowed(token, req.document_id)) if req.document_id else None,
            mcp_unavailable=None if RES.mcp and RES.mcp.connected else (RES.mcp.error if RES.mcp else None))
    except HTTPException:
        raise
    except Exception as exc:   # jamais une réponse vide « réussie »
        raise HTTPException(500, {'code': 'internal_error', 'message': f'{type(exc).__name__}: {exc}'}) from exc
    finally:
        RES.workflow_lock.release()
    box['final'] = final
    if req.document_id and final.get('route') not in ('maintenance', 'ticket'):
        try:   # tâche 5.2 : dernière vérification avant de rendre tout contenu documentaire
            require_document(token, req.document_id)
        except HTTPException:
            log.info('résultat documentaire retenu : accès retiré pendant l’exécution (utilisateur %s)', user['user_id'])
            raise
    if final['status'] == 'access_denied':
        log.info('exécution interrompue : accès au document retiré (utilisateur %s)', user['user_id'])
    if final.get('proposal'):
        pr = final['proposal']
        log.info('brouillon %s : créé (pending, révision %d, équipement %s) par %s — aucun ticket créé',
                 pr['proposal_id'], pr['revision'], pr['equipment_id'], user['user_id'])
    elif final['status'] == 'permission_denied':
        log.info('brouillon refusé : rôle %s sans droit (utilisateur %s)', user['role'], user['user_id'])
    pend = workflow.pending_clarification(final)
    clean = _sanitize(final)
    return QueryResponse(
        status=final['status'], failed=final['status'] not in OUTCOMES, errors=list(final.get('errors') or []),
        question=final['question'], followup=bool(final.get('followup')), document_id=final['document_id'],
        document_sha256=final['document_sha256'],
        document_revision=(final.get('doc_state') or [None, None])[1], route=final.get('route'),
        mcp_calls=clean.get('mcp_calls') or [], mcp_results=clean.get('mcp_results') or [],
        limitations=list(final.get('limitations') or []), proposal=clean.get('proposal'),
        result=clean.get('result'), retrieval=clean.get('retrieval'),
        figures=_figures(final, req.document_id, req.document_sha256),
        plan=clean.get('plan'), plan_info=clean.get('plan_info'), selected_tool=final.get('selected_tool'),
        round=final.get('round') or 0, rounds=clean.get('rounds') or [], calls=clean.get('calls') or [],
        call_budget=final['call_budget'], budget_exhausted=bool(final.get('budget_exhausted')),
        trace=clean.get('trace') or [], timings=final['timings'],
        pending_clarification=PendingClarification(original_question=pend['original'],
                                                   clarification_question=pend['clarification']) if pend else None,
        degraded=clean.get('degraded'))


# --- Téléversement administrateur (tâche 5.3) ---

UPLOAD_PARAMS = {'mode', 'document_id', 'expected_sha256', 'confirm_replace', 'filename'}


def upload_dir() -> Path:
    """Dossier GÉRÉ des fichiers temporaires (MAINTIDOC_UPLOAD_DIR, sinon data/uploads/tmp)."""
    return Path(os.environ.get('MAINTIDOC_UPLOAD_DIR') or PROJECT_DIR / 'data' / 'uploads' / 'tmp').resolve()


def upload_limits() -> tuple[int, int]:
    def env_int(name, default):
        try:
            return max(1, int(os.environ.get(name, default)))
        except ValueError:
            return default
    return env_int('MAINTIDOC_UPLOAD_MAX_MB', 25) * 1024 * 1024, env_int('MAINTIDOC_UPLOAD_MAX_PAGES', 100)


def display_filename(name: str | None) -> str:
    """Nom d'origine réduit à une métadonnée d'AFFICHAGE : dernier composant, caractères imprimables, 120 max.
    Jamais utilisé comme chemin de stockage."""
    name = unicodedata.normalize('NFC', (name or '').replace('\\', '/').split('/')[-1])
    name = ''.join(ch for ch in name if ch.isprintable()).strip(' .')[:120]
    return name or 'document.pdf'


def _remove_temp(tmp: Path) -> None:
    """Suppression du fichier temporaire, quelques essais (Windows : descripteur encore ouvert) ; jamais d'exception."""
    for attempt in range(5):
        try:
            tmp.unlink(missing_ok=True)
            return
        except OSError:
            time.sleep(0.2 * (attempt + 1))
    log.error('fichier temporaire non supprimé : %s', tmp.name)


def _upload_error(status: int, code: str, message: str) -> HTTPException:
    return HTTPException(status, {'code': code, 'message': message})


def inspect_pdf(path: Path, max_pages: int) -> int:
    """Contenu PDF vérifié par le parseur existant (PyMuPDF) : vide, non-PDF, illisible, chiffré, trop long.
    Ouverture depuis la mémoire (taille déjà bornée) : aucun descripteur laissé ouvert sur le fichier temporaire."""
    data = path.read_bytes()
    head = data[:1024]
    if not head:
        raise _upload_error(422, 'empty_file', 'Fichier vide.')
    if b'%PDF-' not in head:
        raise _upload_error(415, 'not_pdf', 'Le contenu n’est pas un PDF (en-tête %PDF- absent).')
    try:
        doc = pymupdf.open(stream=data, filetype='pdf')
    except Exception as exc:
        raise _upload_error(422, 'malformed_pdf', f'PDF illisible ({type(exc).__name__}).') from None
    with doc:
        if doc.needs_pass or doc.is_encrypted:
            raise _upload_error(422, 'encrypted_pdf', 'PDF protégé par mot de passe ou chiffré : refusé.')
        pages = doc.page_count
    if pages < 1:
        raise _upload_error(422, 'malformed_pdf', 'PDF sans page.')
    if pages > max_pages:
        raise _upload_error(422, 'too_many_pages', f'{pages} pages : limite {max_pages} (MAINTIDOC_UPLOAD_MAX_PAGES).')
    return pages


class UploadResult(BaseModel):
    outcome: Literal['created', 'replaced', 'already_current', 'repaired']
    document_id: str
    document_sha256: str
    revision: int | None
    source_filename: str
    previous_sha256: str | None
    pages: int
    text_points: int | None = None
    image_points: int | None = None
    text_embeddings_computed: int | None = None
    text_embeddings_reused: int | None = None
    image_embeddings_computed: int | None = None
    image_embeddings_reused: int | None = None
    page_extraction: dict | None = None
    cleanup: dict | None = None
    access: str = Field(description='Politique d’accès après l’opération.')
    seconds: float


def _check_upload_params(request: Request) -> dict:
    items = request.query_params.multi_items()
    keys = [k for k, _ in items]
    if set(keys) - UPLOAD_PARAMS or len(keys) != len(set(keys)):
        raise _upload_error(422, 'unsupported_parameter',
                            f"Paramètres acceptés : {', '.join(sorted(UPLOAD_PARAMS))} (une fois chacun).")
    p = dict(items)
    mode, doc_id = p.get('mode'), p.get('document_id') or ''
    if mode not in ('new', 'replace'):
        raise _upload_error(422, 'invalid_mode', 'mode : new ou replace.')
    if not re.fullmatch(ID_PATTERN, doc_id):
        raise _upload_error(422, 'invalid_document_id', 'document_id : 1 à 64 caractères (lettres, chiffres, . _ -).')
    if len(p.get('filename') or '') > 255:
        raise _upload_error(422, 'invalid_filename', 'Nom de fichier trop long.')
    if mode == 'replace':
        if p.get('confirm_replace') != 'true':
            raise _upload_error(422, 'confirmation_required', 'Remplacement : confirmation explicite requise '
                                                              '(confirm_replace=true).')
        if not re.fullmatch(SHA_PATTERN, p.get('expected_sha256') or ''):
            raise _upload_error(422, 'expected_version_required', 'Remplacement : expected_sha256 (version courante '
                                                                  'affichée, 64 hex) requis.')
    elif 'confirm_replace' in p or 'expected_sha256' in p:
        raise _upload_error(422, 'unsupported_parameter', 'Nouveau document : ni confirm_replace ni expected_sha256.')
    return {'mode': mode, 'document_id': doc_id, 'expected': p.get('expected_sha256'),
            'filename': display_filename(p.get('filename'))}


def _run_ingestion(tmp: Path, params: dict, pages: int, token: str, user: dict) -> UploadResult:
    """Pipeline existant (ingest.ingest) ; s'exécute dans un fil, sous le verrou des tâches lourdes."""
    t0, doc_id, uid = time.time(), params['document_id'], user['user_id']
    doc_access.check_store()   # politiques utilisables avant toute écriture (nouveau document : admin seulement)
    data_sha = hashlib.sha256(tmp.read_bytes()).hexdigest()
    cur = read_current(doc_id) if (DOCUMENTS_DIR / doc_id / 'current.json').is_file() else None
    if cur and cur['document_sha256'] == data_sha and cur.get('state') != 'reindexing' \
            and cur.get('ingest_config') == ingest_pipeline.INGEST_CONFIG_ID:
        # Même contenu déjà courant et validé (ex. nouvel essai après un délai dépassé) : aucune écriture.
        return UploadResult(outcome='already_current', document_id=doc_id, document_sha256=data_sha,
                            revision=cur.get('revision'), source_filename=cur.get('source_filename') or '',
                            previous_sha256=data_sha, pages=pages, access='inchangée',
                            text_embeddings_computed=0, image_embeddings_computed=0,
                            seconds=round(time.time() - t0, 2))
    if params['mode'] == 'replace' and cur is None:
        raise _upload_error(404, 'unknown_document', f'Document non enregistré : {doc_id} (utilisez « nouveau »).')

    def checkpoint(stage, is_new):
        try:   # compte toujours ACTIF et ADMINISTRATEUR (relu en base) : sinon rien n'est activé
            auth.require(token, 'documents.ingest')
        except auth.AuthError as exc:
            raise ingest_pipeline.IngestAborted(f'{exc.code}: {exc}') from None
        if stage == 'activate' and is_new and doc_access.get_roles(doc_id) is not None:
            doc_access.set_roles(uid, doc_id, [])   # politique orpheline : nouveau document réservé aux admins

    report = ingest_pipeline.ingest(
        tmp, doc_id, client=RES.client(), replace=params['mode'] == 'replace', source_filename=params['filename'],
        expected_current=params['expected'], require_new=params['mode'] == 'new', checkpoint=checkpoint,
        text_encoder=RES.text_encoder, image_encoder=RES.image_encoder)
    final = read_current(doc_id) or {}
    prev = report.get('previous_current')
    roles = doc_access.get_roles(doc_id)
    return UploadResult(
        outcome='created' if prev is None else ('repaired' if prev == data_sha else 'replaced'),
        document_id=doc_id, document_sha256=report['current'], revision=final.get('revision'),
        source_filename=report['source_filename'], previous_sha256=prev, pages=report['pages'],
        text_points=report['stored_text_vectors'], image_points=report['stored_image_vectors'],
        text_embeddings_computed=report.get('maintidoc_text_computed'),
        text_embeddings_reused=report.get('maintidoc_text_reused'),
        image_embeddings_computed=report.get('maintidoc_images_computed'),
        image_embeddings_reused=report.get('maintidoc_images_reused'),
        page_extraction=report.get('page_extraction'), cleanup=report.get('cleanup'),
        access=('administrateurs seulement' if not roles else ', '.join(roles) + ' + admin'),
        seconds=round(time.time() - t0, 2))


@app.post('/admin/documents/upload', response_model=UploadResult)
async def upload_document(request: Request, user: dict = Depends(requires('documents.ingest'))):
    """Ajout ou remplacement d'un PDF (administrateurs). Le rôle est vérifié AVANT la lecture du corps."""
    params = _check_upload_params(request)
    max_bytes, max_pages = upload_limits()
    try:
        declared = int(request.headers.get('content-length') or 0)
    except ValueError:
        raise _upload_error(400, 'invalid_length', 'Content-Length invalide.') from None
    if declared > max_bytes:
        raise _upload_error(413, 'too_large', f'Fichier trop volumineux : limite {max_bytes // (1024 * 1024)} Mo.')
    if not RES.workflow_lock.acquire(blocking=False):   # même garde que les questions : une tâche lourde à la fois
        raise HTTPException(503, {'code': 'busy', 'message': 'Une question ou une ingestion est en cours : réessayez '
                                                             'quand elle sera terminée.'})
    tdir = upload_dir()
    tmp = tdir / f'upload-{uuid.uuid4().hex}.pdf'   # nom généré par le serveur, jamais celui du client
    uid, doc_id = user['user_id'], params['document_id']
    try:
        tdir.mkdir(parents=True, exist_ok=True)
        size = 0
        with open(tmp, 'xb') as f:
            async for chunk in request.stream():
                size += len(chunk)
                if size > max_bytes:   # limite appliquée PENDANT la réception
                    raise _upload_error(413, 'too_large', f'Fichier trop volumineux : limite '
                                                          f'{max_bytes // (1024 * 1024)} Mo.')
                f.write(chunk)
        pages = await anyio.to_thread.run_sync(inspect_pdf, tmp, max_pages)
        log.info('ingestion demandée : document %s (%s, %d octets, %d pages) par %s', doc_id, params['mode'], size,
                 pages, uid)
        out = await anyio.to_thread.run_sync(_run_ingestion, tmp, params, pages, request.state.token, user)
    except HTTPException as exc:
        log.info('ingestion refusée : document %s (%s) par %s', doc_id, (exc.detail or {}).get('code'), uid)
        raise
    except ingest_pipeline.IngestAborted as exc:
        log.info('ingestion interrompue avant activation : document %s par %s (%s)', doc_id, uid, str(exc)[:60])
        raise HTTPException(403, {'code': 'not_authorized_at_activation',
                                  'message': 'Compte non administrateur ou session invalide au moment de l’activation : '
                                             'aucune version publiée.'}) from None
    except ingest_pipeline.VersionError as exc:
        log.info('ingestion refusée : document %s (version) par %s', doc_id, uid)
        code = 'stale_version' if 'périmée' in str(exc) else ('busy' if 'déjà en cours' in str(exc)
                                                               else 'document_exists')
        raise HTTPException(409, {'code': code, 'message': str(exc)[:600]}) from None
    except ExtractionError as exc:
        log.info('ingestion refusée : document %s (extraction) par %s', doc_id, uid)
        raise HTTPException(422, {'code': 'extraction_failed', 'message': str(exc)[:600]}) from None
    except doc_access.PolicyStoreError:
        raise
    except Exception as exc:   # Qdrant, validation… : l'ancienne version reste la version courante
        log.error('ingestion échouée : document %s par %s (%s)', doc_id, uid, type(exc).__name__)
        raise HTTPException(500, {'code': 'ingestion_failed', 'message': f'{type(exc).__name__}: {str(exc)[:400]} — '
                                  f'aucune nouvelle version activée.'}) from None
    finally:
        RES.workflow_lock.release()   # d'abord : un échec de nettoyage ne doit jamais bloquer le verrou
        _remove_temp(tmp)
    log.info('ingestion : document %s → %s (version %s…, révision %s) par %s', doc_id, out.outcome,
             out.document_sha256[:16], out.revision, uid)
    return out


@app.get('/documents/{document_id}/{document_sha256}/figures/{element_id}')
def figure(document_id: str, document_sha256: str, element_id: str,
           user: dict = Depends(requires('documents.read'))):
    """Sert le fichier d'une image ENREGISTRÉE (payload Qdrant) de la version courante ; aucun chemin client."""
    if not (re.fullmatch(ID_PATTERN, document_id) and re.fullmatch(SHA_PATTERN, document_sha256)
            and re.fullmatch(ID_PATTERN, element_id)):
        raise HTTPException(422, {'code': 'invalid_identifier', 'message': 'Identifiant invalide.'})
    if not document_allowed(user, document_id):   # tâche 5.2 : même réponse qu'un document inconnu
        raise no_document(document_id)
    cur = read_current(document_id) if (DOCUMENTS_DIR / document_id / 'current.json').is_file() else None
    if not cur:
        raise no_document(document_id)
    if cur['document_sha256'] != document_sha256 or cur.get('state') == 'reindexing':
        raise HTTPException(409, {'code': 'stale_version', 'message': 'Version non courante ou en réindexation.'})
    flt = retrieval.document_filter(document_id, document_sha256)
    flt.must.append(FieldCondition(key='element_id', match=MatchValue(value=element_id)))
    try:
        points, _ = RES.client().scroll(IMAGE_COLLECTION, scroll_filter=flt, limit=2, with_payload=['image_path'])
    except Exception as exc:
        raise HTTPException(503, {'code': 'qdrant_unavailable', 'message': type(exc).__name__}) from exc
    if len(points) != 1:
        raise HTTPException(404, {'code': 'unknown_figure', 'message': f'Figure inconnue : {element_id}.'})
    base = (DOCUMENTS_DIR / document_id / document_sha256[:16]).resolve()
    path = (PROJECT_DIR / points[0].payload['image_path']).resolve()
    if base not in path.parents or not path.is_file():   # seulement un fichier du dossier de cette version
        raise HTTPException(404, {'code': 'figure_file_missing', 'message': f'Fichier de {element_id} indisponible.'})
    return FileResponse(path, media_type=mimetypes.guess_type(path.name)[0] or 'application/octet-stream')


@app.middleware('http')
async def no_store(request, call_next):
    t0 = time.time()
    is_query = request.method == 'POST' and request.url.path == '/query'
    if is_query:   # tâche 7.2 : identifiant généré par le serveur (jamais repris du client)
        request.state.request_id = ops.new_request_id()
    resp = await call_next(request)
    resp.headers['Cache-Control'] = 'no-store'
    resp.headers['X-Elapsed-Seconds'] = f'{time.time() - t0:.2f}'
    if is_query:
        resp.headers['X-Request-ID'] = request.state.request_id
        if not getattr(request.state, 'ops_recorded', False):   # refus AVANT le gestionnaire (401, 403, 422…)
            _ops_record(request, resp.status_code,
                        failure=EARLY_FAILURES.get(resp.status_code, f'http_{resp.status_code}'))
    return resp
