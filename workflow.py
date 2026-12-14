"""MaintiDoc — orchestration LangGraph (tâches 3.1, 3.2, 4.2 et 4.3), indépendante de Streamlit.

validate_input → plan ─(clarification | erreur fournisseur)→ END
                   ├→ draft (brouillon de ticket enregistré « pending », AUCUNE création) → END
                   ├→ maintenance (outils MCP, ≤ 2 appels distincts) ─(échec | équipement inconnu)→ END
                   │       └→ generate (unités opérationnelles) → END
                   └→ retrieve …
                   └→ retrieve ─(aucune preuve, rattrapage permis)→ retrieve (2e tour, requête alternative)
                         ├→ no_evidence → END                     (0 appel de génération)
                         ├→ same_evidence → END                   (2e tour : mêmes preuves, pas de nouvelle réponse)
                         └→ generate ─(insufficient_evidence, rattrapage permis)→ retrieve (2e tour)
                               └→ END

- Planification : UN appel structuré (planner.make_plan) ; plan invalide ou Groq indisponible en mode auto →
  recherche texte déterministe ÉTIQUETÉE. Le plan ne choisit qu'une action, un outil parmi deux et des requêtes :
  document, version et réglages viennent du contexte de confiance.
- Au plus 2 tours de recherche par soumission. Rattrapage seulement si aucune preuve utilisable ou génération
  insufficient_evidence, ET requête alternative réellement différente, ET budget d'appels restant.
- Budget PARTAGÉ : au plus generation.MAX_SUBMISSION_CALLS (3) tentatives d'inférence par soumission
  (planification, génération, réparation, repli). La génération reçoit le budget restant ; aucune relance de nœud.
- La génération reçoit toujours la question d'origine ; les requêtes reformulées ne servent qu'à la recherche.

- Tâche 4.2 : consultation de la base de maintenance par MCP (lecture seule). Appels MCP comptés à part
  (mcp_calls, au plus MAX_MCP_CALLS, jamais deux fois le même outil) ; budget fournisseur inchangé (3). Document
  facultatif pour ces questions : aucun modèle d'embedding chargé. Un échec MCP n'est jamais présenté comme
  « aucun ticket » ou « aucun historique ». Demande mixte (manuel + base) : partie documentaire NON traitée,
  limitation signalée explicitement.

- Tâche 5.1 : identité de confiance liée HORS des arguments du modèle : propose_ticket est lié par le backend à
  l'utilisateur authentifié ; un rôle sans droit de brouillon reçoit permission_denied (aucun brouillon, aucun outil).
- Tâche 5.2 : droit d'accès au document revérifié DANS le graphe (ctx.access_check, fourni par le backend :
  compte, rôle et politique relus) avant chaque recherche, avant de transmettre des preuves documentaires à un
  fournisseur et après la génération ; refus → access_denied, preuves et résultat écartés. Une requête déjà
  partie chez un fournisseur externe ne peut pas être annulée par une révocation ultérieure.
- Tâche 6.2 : le planificateur reçoit un contexte de confiance des sources (document autorisé sélectionné ou non,
  base de maintenance disponible ou non ; aucun contenu ni identifiant), après revérification du droit d'accès.
  Garde déterministe (planner.guard_sources) : avec un document sélectionné, une consultation de la base exige une
  demande explicite de la base dans la question de l'utilisateur ; sinon, avec un identifiant écrit par
  l'utilisateur, la consultation a lieu et un équipement inconnu déclenche une recherche ÉTIQUETÉE dans le document
  (sans identifiant : recherche directe). Une demande explicite pour un équipement inconnu reste unknown_equipment.
  Une clarification n'est gardée que pour un identifiant manquant d'une demande opérationnelle explicite ou une
  référence non résolue recopiée de la question. Aucun appel fournisseur ajouté (budget 3, MCP ≤ 2 inchangés).
- Tâche 6.3 : si le 2e tour facultatif (déclenché par un insufficient_evidence VALIDÉ du 1er tour) échoue chez le
  fournisseur pour une raison temporaire typée (rate_limit, unavailable), le résultat du 1er tour est rendu tel quel
  (preuves et recherche du 1er tour), après revérification du droit d'accès et de la version, avec une limitation
  visible et l'état « degraded » tracé. Jamais pour auth/config/request ni pour un échec du 1er tour.
- Tâche 4.3 : demande explicite de création de ticket → brouillon « pending » enregistré dans la base (fonction
  de confiance ctx.propose_ticket, liée à la session applicative par le backend ; la capacité de session n'entre
  jamais dans l'état ni dans le contexte du modèle). Le graphe ne crée JAMAIS de ticket et ne peut rien approuver :
  l'approbation et la création passent uniquement par l'action explicite de l'API (/proposals/…/approve).
  Aucun appel fournisseur en plus du plan (budget de 3 inchangé).

L'état est sérialisable (aucune clé, aucun client, aucun modèle chargé, aucune connexion MCP, aucun octet
d'image) ; ces objets vivent dans WorkflowContext, créé pour une seule exécution.
"""
from __future__ import annotations

import operator
import time
from datetime import datetime, timezone
from dataclasses import dataclass, field
from typing import Annotated, Any, Callable, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime

import generation
import planner
import retrieval
from maintidoc_tools import MULTIMODAL_TOOL, TEXT_TOOL, RetrievalBinding, make_retrieval_tools

MAX_QUESTION_CHARS = 2000
MAX_ROUNDS = 2
RECURSION_LIMIT = 12   # chemin le plus long : validate, plan, maintenance, retrieve, generate, retrieve, generate (+ marge)
TOOL_NAMES = {'text': TEXT_TOOL, 'multimodal': MULTIMODAL_TOOL}
MAX_MCP_CALLS = planner.MAX_MAINTENANCE_CALLS   # par exécution, outils distincts
FAILURES = ('invalid_input', 'document_error', 'document_required', 'retrieval_error', 'version_changed',
            'generation_error', 'tool_error', 'draft_error', 'permission_denied', 'access_denied')
ACCESS_DENIED = 'Accès à ce document retiré pendant la demande : preuves et résultats écartés.'


class WorkflowState(TypedDict, total=False):
    question: str                  # question d'origine (avec la réponse de clarification éventuelle) → génération
    visual_query: str              # requête visuelle saisie par l'utilisateur : remplacement facultatif du plan
    followup: bool                 # réponse à une clarification déjà posée
    document_id: str
    document_sha256: str
    doc_state: tuple | None        # (sha, révision, état) lu à la validation ; chaque tour doit le retrouver
    retrieval_settings: dict       # top_pages, max_images, rerank
    generation_settings: dict      # provider, groq_model, ollama_model, num_ctx, num_predict (jamais la clé)
    plan: dict | None              # plan validé (ou plan déterministe de repli)
    plan_info: dict | None         # source (planner | fallback), note, erreurs
    selected_tool: str | None
    search: dict | None            # tour courant : tool, query, visual_query
    round: int
    retrieval: dict | None         # résultat de retrieval.retrieve du DERNIER tour, octets d'image retirés
    evidence: list                 # preuves du dernier tour seulement (contexte reconstruit à chaque tour)
    result: dict | None
    status: str
    errors: list
    next: str | None               # décision de routage écrite par le nœud
    call_budget: int
    calls: Annotated[list, operator.add]     # toutes les tentatives d'inférence (planification + génération)
    budget_exhausted: bool
    rounds: Annotated[list, operator.add]    # résumé de chaque tour
    trace: Annotated[list, operator.add]
    route: str | None                        # 'document' | 'maintenance'
    mcp_calls: Annotated[list, operator.add] # appels d'outils MCP (séparés des appels fournisseur)
    mcp_results: list                        # résultats structurés renvoyés (bornés à 50 enregistrements)
    limitations: list                        # parties de la demande non traitées, signalées
    proposal: dict | None                    # tâche 4.3 : brouillon de ticket enregistré (vue publique, sans session)
    previous_round: dict | None              # tâche 6.3 : recherche du 1er tour (retrieval, evidence, search) au 2e tour
    degraded: dict | None                    # tâche 6.3 : 2e tour en échec fournisseur, résultat du 1er tour conservé


@dataclass
class WorkflowContext:
    """Contexte de confiance d'UNE exécution : identité du document, clients, modèles, réglages fournisseur."""
    document_id: str | None
    document_sha256: str | None
    client: Any
    text_encoder: Callable[[], Any] | None                # chargeur BGE-M3 sans argument (appelé seulement si recherche)
    image_encoder: Any = None
    reranker: Any = None
    settings: dict = field(default_factory=dict)            # generation.load_settings() (contient la clé)
    answer_fn: Callable = generation.answer
    plan_fn: Callable = planner.make_plan
    image_bytes: dict = field(default_factory=dict)         # octets des images transmises (hors état)
    mcp_call: Callable | None = None                        # (outil, arguments) → résultat ; None : MCP indisponible
    mcp_unavailable: str | None = None                      # raison connue de l'indisponibilité
    propose_ticket: Callable | None = None                  # (équipement, titre, description) → brouillon pending
    ticket_denied: str | None = None                        # tâche 5.1 : rôle sans droit de brouillon (raison affichée)
    access_check: Callable[[], bool] | None = None          # tâche 5.2 : vrai si l'utilisateur peut ENCORE lire le document


def _step(node, status, t0, **detail):
    return [{'node': node, 'status': status, 'seconds': round(time.time() - t0, 2), **detail}]


def _fail(node, status, t0, errors, **detail):
    return {'status': status, 'errors': errors, 'next': None, 'trace': _step(node, status, t0, errors=errors, **detail)}


def _used(state):
    return len(state.get('calls') or [])


def _remaining(state):
    return state['call_budget'] - _used(state)


def _synthetic(state, status, *, answer=None, errors=(), error_kind=None, calls=()):
    """Résultat au format de generation.answer pour une issue sans génération (clarification, aucune preuve…)."""
    gs = state['generation_settings']
    return {'status': status, 'answer': answer, 'errors': list(errors), 'error_kind': error_kind, 'calls': list(calls),
            'drafts': [], 'provider_requested': gs['provider'], 'provider': None, 'model': None, 'fallback': None,
            'units_sent': [], 'budget': None, 'evidence_ids': [e['id'] for e in state.get('evidence') or []],
            'seconds': 0.0}


def _tag(calls, node, rnd):
    return [{'node': node, 'round': rnd, 'provider': c.get('provider'), 'model': c.get('model'),
             'attempt': c.get('attempt', 'échec'), 'seconds': c.get('seconds'),
             **({'error_kind': c['kind']} if c.get('kind') else {})} for c in calls]


def _access_lost(ctx) -> bool:
    """Tâche 5.2 : contrôle de confiance du backend (compte actif, rôle et politique relus) ; toute erreur = refus."""
    if ctx.access_check is None or not ctx.document_id:
        return False
    try:
        return not ctx.access_check()
    except Exception:
        return True


def _denied(node, t0, **extra):
    """Issue access_denied : aucune preuve, aucun diagnostic de recherche, aucun résultat conservés."""
    return {**_fail(node, 'access_denied', t0, [ACCESS_DENIED]), 'result': None, 'retrieval': None, 'evidence': [],
            **extra}


def _retry_decision(state, reason):
    """('retrieve', détail) si un 2e tour est permis, sinon (None, raison du refus)."""
    plan, info = state['plan'], state['plan_info']
    alt = plan.get('alternative_query', '')
    if state['round'] >= MAX_ROUNDS:
        return None, f'{reason} ; 2 tours déjà faits'
    if info['source'] != 'planner' or not alt:
        return None, f'{reason} ; aucune requête alternative'
    if not planner.meaningfully_different(alt, state['search']['query']):
        return None, f'{reason} ; requête alternative trop proche de la première (pas de boucle identique)'
    if _remaining(state) < 1:
        return 'exhausted', f'{reason} ; budget d’appels épuisé ({_used(state)}/{state["call_budget"]})'
    return 'retrieve', f'{reason} ; 2e tour avec la requête alternative'


# --- Nœuds ---

def validate_input(state: WorkflowState, runtime: Runtime[WorkflowContext]):
    t0, ctx = time.time(), runtime.context
    q = (state.get('question') or '').strip()
    rs, gs = state.get('retrieval_settings') or {}, state.get('generation_settings') or {}
    errors = []
    if not q:
        errors.append('Question vide.')
    elif len(q) > MAX_QUESTION_CHARS:
        errors.append(f'Question trop longue ({len(q)} > {MAX_QUESTION_CHARS} caractères).')
    if (state.get('document_id'), state.get('document_sha256')) != (ctx.document_id, ctx.document_sha256):
        errors.append('Identité du document différente du contexte applicatif : refusé.')
    if bool(ctx.document_id) != bool(ctx.document_sha256):
        errors.append('Document incomplet : identifiant et empreinte vont ensemble.')
    if gs.get('provider') not in generation.PROVIDERS:
        errors.append(f"Fournisseur inconnu : {gs.get('provider')}")
    if not (isinstance(rs.get('top_pages'), int) and 1 <= rs['top_pages'] <= 5
            and isinstance(rs.get('max_images'), int) and 0 <= rs['max_images'] <= 2):
        errors.append('Réglages de recherche hors limites (top_pages 1–5, max_images 0–2).')
    if errors:
        return _fail('validate_input', 'invalid_input', t0, errors)
    if not ctx.document_id:   # tâche 4.2 : aucun document sélectionné (questions opérationnelles seulement)
        return {'status': 'validated', 'errors': [], 'doc_state': None,
                'trace': _step('validate_input', 'ok', t0, document='aucun')}
    try:
        retrieval.document_filter(ctx.document_id, ctx.document_sha256)        # format de l'identité
        snap = retrieval.read_state(ctx.document_id)                            # refus si réindexation
        current = retrieval.current_version(ctx.document_id)
        if current != ctx.document_sha256:
            raise retrieval.RetrievalError(f'{ctx.document_id} : la version demandée (sha256 '
                                           f'{ctx.document_sha256[:16]}…) n’est pas la version courante.')
    except (retrieval.RetrievalError, ValueError) as exc:
        return _fail('validate_input', 'document_error', t0, [str(exc)])
    return {'status': 'validated', 'errors': [], 'doc_state': snap, 'trace': _step('validate_input', 'ok', t0)}


def plan(state: WorkflowState, runtime: Runtime[WorkflowContext]):
    t0, ctx, gs = time.time(), runtime.context, state['generation_settings']
    if _access_lost(ctx):   # tâche 6.2 : droit revérifié AVANT de signaler au planificateur qu'un document existe
        return _denied('plan', t0)
    # Tâche 6.2 : contexte de confiance des sources (booléens seulement : ni contenu, ni identifiant de document,
    # ni identité). Le document n'est déclaré qu'après validation de l'identité/version et du droit de lecture.
    sources = {'document_selected': bool(ctx.document_id), 'operational_tools': ctx.mcp_call is not None}
    pl = ctx.plan_fn(state['question'], provider=gs['provider'], groq_model=gs['groq_model'],
                     ollama_model=gs['ollama_model'], settings=ctx.settings, max_calls=min(1, _remaining(state)),
                     source_context=sources)
    calls = _tag(pl['calls'], 'plan', 0)
    info = {'source': pl['source'], 'note': pl.get('note'), 'errors': pl['errors'],
            'source_context': sources, 'source_guard': pl.get('source_guard')}
    if pl['source'] == 'provider_error':
        st = {**state, 'calls': (state.get('calls') or []) + calls}
        return {'status': 'provider_error', 'errors': pl['errors'], 'plan_info': info, 'calls': calls, 'next': None,
                'result': _synthetic(st, 'provider_error', errors=pl['errors'], error_kind=pl['error_kind'],
                                     calls=pl['calls']),
                'trace': _step('plan', 'provider_error', t0, provider_calls=len(calls), calls=calls,
                               errors=pl['errors'])}
    p = dict(pl['plan'])
    if p['action'] == 'ask_clarification' and state.get('followup') and not p.get('grounding'):
        # Une seule clarification par demande : la réponse de l'utilisateur est déjà dans la question.
        p = {**planner.fallback_plan(state['question']), 'search_query': p['search_query'] or state['question'],
             'alternative_query': p['alternative_query'], 'tool': p['tool'], 'visual_query': p['visual_query']}
        if p['tool'] == 'multimodal' and not p['visual_query']:
            p['tool'] = 'text'
        info['note'] = (info['note'] or '') + ' clarification déjà posée une fois : recherche directe'
    if p['action'] == 'ask_clarification':
        answer = {'status': 'needs_clarification', 'claims': [], 'clarification_question': p['clarification_question'],
                  'missing_information': '', 'ocr_warnings': []}
        st = {**state, 'calls': (state.get('calls') or []) + calls}
        return {'status': 'needs_clarification', 'plan': p, 'plan_info': info, 'calls': calls, 'next': None,
                'result': _synthetic(st, 'needs_clarification', answer=answer, calls=pl['calls']),
                'trace': _step('plan', 'needs_clarification', t0, source=info['source'], action=p['action'],
                               provider_calls=len(calls), calls=calls, note=info['note'])}
    if p['action'] == 'maintenance_lookup':
        limits = ['Partie documentaire NON traitée : MaintiDoc ne combine pas encore le manuel et la base de '
                  'maintenance dans une même réponse. Posez la question sur le manuel séparément.'] \
            if p['also_needs_manual'] else []
        return {'status': 'planned', 'plan': p, 'plan_info': info, 'route': 'maintenance', 'limitations': limits,
                'selected_tool': ' + '.join(p['maintenance_tools']), 'calls': calls, 'next': 'maintenance',
                'trace': _step('plan', 'ok', t0, source=info['source'], action=p['action'],
                               tool=' + '.join(p['maintenance_tools']), equipment_id=p['equipment_id'],
                               ticket_status=p['ticket_status'], also_needs_manual=p['also_needs_manual'],
                               provider_calls=len(calls), calls=calls, note=info['note'])}
    if p['action'] == 'ticket_draft' and ctx.ticket_denied:   # tâche 5.1 : refus AVANT tout brouillon ou outil
        return {**_fail('plan', 'permission_denied', t0, [ctx.ticket_denied], source=info['source'],
                        action=p['action'], provider_calls=len(calls), calls=calls),
                'plan': p, 'plan_info': info, 'calls': calls, 'route': 'ticket', 'result': None, 'proposal': None}
    if p['action'] == 'ticket_draft':
        return {'status': 'planned', 'plan': p, 'plan_info': info, 'route': 'ticket', 'calls': calls,
                'selected_tool': 'brouillon de ticket', 'next': 'draft',
                'trace': _step('plan', 'ok', t0, source=info['source'], action=p['action'],
                               equipment_id=p['equipment_id'], provider_calls=len(calls), calls=calls,
                               note=info['note'])}
    if not ctx.document_id:   # recherche documentaire demandée sans document sélectionné
        return {**_fail('plan', 'document_required', t0,
                        ['Question documentaire : aucun document indexé sélectionné. Choisissez un document.'],
                        source=info['source'], action=p['action'], provider_calls=len(calls), calls=calls),
                'plan': p, 'plan_info': info, 'calls': calls, 'route': 'document'}
    override = (state.get('visual_query') or '').strip()
    if override:   # requête visuelle saisie : remplace celle du plan et impose l'outil multimodal
        p['tool'], p['visual_query'] = 'multimodal', override
        info['note'] = ((info['note'] or '') + ' requête visuelle de l’utilisateur (remplacement)').strip()
    search = {'tool': TOOL_NAMES[p['tool']], 'query': p['search_query'], 'visual_query': p['visual_query']}
    guard = info.get('source_guard') or {}
    limits = [planner.SOURCE_NOTE_DOCUMENT] if guard.get('from') == 'maintenance_lookup' else []
    return {'status': 'planned', 'plan': p, 'plan_info': info, 'search': search, 'selected_tool': search['tool'],
            'round': 0, 'calls': calls, 'next': 'retrieve', 'route': 'document', 'limitations': limits,
            'trace': _step('plan', 'ok' if info['source'] == 'planner' else 'fallback', t0, source=info['source'],
                           action=p['action'], tool=search['tool'], query=p['search_query'],
                           visual_query=p['visual_query'], alternative_query=p['alternative_query'],
                           provider_calls=len(calls), calls=calls, note=info['note'], errors=info['errors'])}


def retrieve(state: WorkflowState, runtime: Runtime[WorkflowContext]):
    t0, ctx = time.time(), runtime.context
    rs, rnd = state['retrieval_settings'], state['round'] + 1
    if _access_lost(ctx):   # tâche 5.2 : avant toute recherche (aucun embedding, aucune lecture Qdrant)
        return _denied('retrieve', t0, round=rnd)
    search = dict(state['search'])
    if rnd > 1:
        search['query'] = state['plan']['alternative_query']
    tools = make_retrieval_tools(RetrievalBinding(
        client=ctx.client, document_id=ctx.document_id, document_sha256=ctx.document_sha256,
        text_encoder=ctx.text_encoder, image_encoder=ctx.image_encoder, reranker=ctx.reranker,
        top_pages=rs['top_pages'], max_images=rs['max_images'], config={'rerank': bool(rs.get('rerank'))}))
    args = {'question': search['query']}
    if search['tool'] == MULTIMODAL_TOOL:
        args['visual_query'] = search['visual_query']
    detail = {'round': rnd, 'tool': search['tool'], 'query': search['query'], 'visual_query': search['visual_query']}
    try:
        res = tools[search['tool']].invoke(args)
        if tuple(res['state']) != tuple(state['doc_state']):
            raise retrieval.RetrievalError(f'{ctx.document_id} a changé depuis le début de la demande '
                                           f'(réindexation ou remplacement) : résultats écartés.')
    except retrieval.RetrievalError as exc:
        if 'changé' in str(exc) or 'modifié' in str(exc) or 'réindexation' in str(exc):
            return {**_fail('retrieve', 'version_changed', t0, [str(exc)], **detail), 'result': None, 'round': rnd}
        if rnd > 1 and state.get('result'):   # le 1er tour a déjà une issue honnête : on la garde
            return {'round': rnd, 'next': None, 'status': state['result']['status'],
                    'errors': [f'Recherche de rattrapage impossible : {exc}'],
                    'rounds': [{**detail, 'status': 'retrieval_error'}],
                    'trace': _step('retrieve', 'retrieval_error', t0, errors=[str(exc)], **detail)}
        return {**_fail('retrieve', 'retrieval_error', t0, [str(exc)], **detail), 'round': rnd}
    except ValueError as exc:
        return {**_fail('retrieve', 'retrieval_error', t0, [str(exc)], **detail), 'round': rnd}
    images = []
    for img in res['images']:   # octets gardés hors de l'état sérialisable
        ctx.image_bytes[img['element_id']] = img['bytes']
        images.append({k: v for k, v in img.items() if k != 'bytes'})
    res = {**res, 'images': images}
    ids = [e['id'] for e in res['evidence']]
    usable = bool(generation.build_units(res['evidence']))
    out = {'retrieval': res, 'evidence': res['evidence'], 'round': rnd, 'search': search, 'status': 'retrieved',
           'rounds': [{**detail, 'evidence_ids': ids, 'usable': usable}]}
    if rnd > 1:   # tâche 6.3 : preuves du 1er tour gardées intactes, seulement pour un éventuel repli du 2e tour
        out['previous_round'] = {'round': rnd - 1, 'retrieval': state.get('retrieval'),
                                 'evidence': state.get('evidence') or [], 'search': state.get('search')}
    nxt, why = 'generate', None
    prev = (state.get('rounds') or [{}])[-1] if rnd > 1 else {}
    if not usable:
        nxt, why = _retry_decision({**state, 'round': rnd, 'search': search if rnd == 1 else state['search']},
                                   'aucune preuve utilisable')
        nxt = nxt if nxt == 'retrieve' else 'no_evidence'
    elif rnd > 1 and prev.get('generated') and set(ids) == set(prev.get('evidence_ids', [])):
        nxt, why = 'same_evidence', 'mêmes preuves qu’au 1er tour : pas de nouvelle génération'
    budget_exhausted = why is not None and 'budget' in why
    return {**out, 'next': nxt, 'budget_exhausted': budget_exhausted or state.get('budget_exhausted', False),
            'trace': _step('retrieve', 'ok', t0, **detail, text_segments=sum(1 for e in res['evidence']
                                                                             if e['type'] != 'image'),
                           images_sent=len(images), visual_branch=res['visual_branch'],
                           rerank=res['rerank']['status'], decision=nxt, reason=why)}


_TOOL_FAILURE_TEXT = {'database_unavailable': 'base de maintenance indisponible', 'timeout': 'délai dépassé',
                      'connection': 'serveur MCP injoignable', 'unavailable': 'serveur MCP indisponible'}


def _record_unit(rec, kind, result, call):
    rid = rec['event_id'] if kind == 'event' else rec['ticket_id']
    text = (f"{rid} | date {rec['event_date']} | description : {rec['description']} | action de suivi : "
            f"{rec['follow_up_action']}" if kind == 'event' else
            f"{rid} | statut {rec['status']} | titre : {rec['title']} | description : {rec['description']}")
    unit = _unit(rid, text, call, kind, record_id=rid, data_label=rec['data_label'],
                 demonstration_data=rec['data_label'] == 'DEMONSTRATION DATA')
    # Tâche 6.4 : champs structurés renvoyés par l'outil (rendu déterministe des listes, sans paraphrase)
    keys = (('event_date', 'description', 'follow_up_action') if kind == 'event' else ('status', 'title', 'description'))
    unit['fields'] = {k: rec.get(k) for k in keys}
    return unit


def _unit(unit_id, text, call, record_type, *, record_id=None, data_label=None, demonstration_data=False):
    """Unité citable d'origine opérationnelle : métadonnées de confiance (outil, équipement, enregistrement, heure),
    jamais de page ni d'empreinte de document."""
    return {'unit_id': unit_id, 'chunk_id': f"{call['tool']}:{call['arguments']['equipment_id']}",
            'source_kind': 'maintenance', 'tool': call['tool'], 'equipment_id': call['arguments']['equipment_id'],
            'record_id': record_id, 'record_type': record_type, 'retrieved_at': call.get('retrieved_at'),
            'data_label': data_label, 'demonstration_data': demonstration_data, 'text': text, 'header': None,
            'type': 'maintenance', 'page': None, 'element_id': None, 'document_id': None, 'document_sha256': None,
            'extraction_method': None, 'text_rank': None}


def _summary_text(call, result):
    eid, tool = call['arguments']['equipment_id'], call['tool']
    what = 'événement(s) d’historique' if tool == 'get_equipment_history' else \
        f"ticket(s) au statut {call['arguments'].get('status', 'open')}"
    if call['status'] in ('tool_error', 'tool_unavailable'):
        return (f"ÉCHEC de l’outil {tool} pour {eid} ({_TOOL_FAILURE_TEXT.get(call.get('error_kind'), call.get('error_kind'))}) : "
                f"aucune donnée disponible ; ce n’est PAS une absence d’enregistrement.")
    if call['status'] == 'unknown_equipment':
        return f"Équipement {eid} inconnu de la base de maintenance : aucun enregistrement à ce nom."
    eq = result['equipment']
    head = f"Équipement connu {eid} ({eq['name']}, {eq['equipment_type']})"
    if call['status'] == 'no_records':
        return f"{head} : 0 {what} dans la base de maintenance (résultat complet de la requête)."
    tail = (f"TRONQUÉ : seuls les {result['limit']} premiers ont été renvoyés, la liste est INCOMPLÈTE"
            if result['truncated'] else 'liste complète renvoyée par la base')
    return f"{head} : {result['count']} {what} renvoyé(s) ; {tail}."


def maintenance(state: WorkflowState, runtime: Runtime[WorkflowContext]):
    """Exécute au plus MAX_MCP_CALLS appels d'outils MCP distincts (lecture seule) et construit les unités citables.
    Aucun appel fournisseur ici ; les appels MCP sont comptés à part."""
    t0, ctx, p = time.time(), runtime.context, state['plan']
    eid = p['equipment_id']
    calls, results, units, lost = [], [], [], None
    for tool in list(dict.fromkeys(p['maintenance_tools']))[:MAX_MCP_CALLS]:
        args = {'equipment_id': eid, **({'status': p['ticket_status']} if tool == 'list_equipment_tickets' else {})}
        call = {'tool': tool, 'arguments': args, 'attempted': False}
        t = time.time()
        if ctx.mcp_call is None or lost is not None:   # indisponible : pas de tentative (ni boucle)
            call.update(status='tool_unavailable', error_kind=lost.kind if lost else 'unavailable',
                        error=str(lost) if lost else (ctx.mcp_unavailable or 'Serveur MCP non configuré.'), seconds=0.0)
            result = None
        else:
            call['attempted'] = True
            try:
                result = ctx.mcp_call(tool, args)
                call.update(status=result['status'], count=result['count'], truncated=result['truncated'],
                            limit=result['limit'], demonstration_data=result['data_source']['demonstration_data'],
                            data_labels=result['data_source']['labels'])
            except Exception as exc:   # MaintenanceMCPError ou autre : JAMAIS converti en liste vide
                kind = getattr(exc, 'kind', 'tool_failure')
                call.update(status='tool_error', error_kind=kind, error=str(exc)[:500])
                result = None
                if kind in ('connection', 'timeout'):
                    lost = exc   # serveur perdu : l'outil suivant n'est pas tenté
            call.update(seconds=round(time.time() - t, 3),
                        retrieved_at=datetime.now(timezone.utc).isoformat(timespec='seconds'))
        calls.append(call)
        results.append({'tool': tool, 'arguments': args, 'result': result})
        if result and result['status'] == 'ok':
            kind = 'event' if tool == 'get_equipment_history' else 'ticket'
            units += [_record_unit(rec, kind, result, call) for rec in result['records']]
        units.append(_unit(f"{tool}:{eid}", _summary_text(call, result), call, 'result',
                           data_label=(result or {}).get('data_source', {}).get('labels', [None])[0]
                           if result and result['data_source']['labels'] else None,
                           demonstration_data=bool(result and result['data_source']['demonstration_data'])))
    evidence = [{'id': u['unit_id'], 'type': 'maintenance', 'content': u['text'], 'unit': u} for u in units]
    statuses = [c['status'] for c in calls]
    detail = {'equipment_id': eid, 'mcp_calls': len([c for c in calls if c['attempted']]),
              'outcomes': {c['tool']: c['status'] for c in calls}}
    base = {'mcp_calls': calls, 'mcp_results': results, 'evidence': evidence}
    if 'unknown_equipment' in statuses and p.get('unknown_equipment_fallback') and ctx.document_id:
        # Tâche 6.2 : source ambiguë (aucune demande explicite de la base) et identifiant inconnu de la base →
        # recherche ÉTIQUETÉE dans le document sélectionné (droit d'accès revérifié par retrieve). Appels MCP gardés
        # dans la trace ; aucun appel fournisseur ici ; budgets inchangés.
        sp = planner.document_search_plan(p, state['question'])
        search = {'tool': TOOL_NAMES[sp['tool']], 'query': sp['search_query'], 'visual_query': sp['visual_query']}
        info = {**(state.get('plan_info') or {})}
        info['source_guard'] = {**(info.get('source_guard') or {}), 'decision': 'document_search_after_unknown_equipment'}
        info['note'] = ((info.get('note') or '') + f' ; {eid} inconnu de la base : recherche dans le document').strip(' ;')
        return {**base, 'evidence': [], 'plan': sp, 'plan_info': info, 'search': search, 'round': 0,
                'route': 'document', 'selected_tool': search['tool'], 'status': 'planned', 'next': 'retrieve',
                'errors': [], 'limitations': [planner.SOURCE_NOTE_UNKNOWN.format(eid=eid)],
                'trace': _step('maintenance', 'unknown_equipment_fallback', t0, **detail, provider_calls=0,
                               decision='retrieve')}
    if 'unknown_equipment' in statuses:   # fait établi par la base : aucune génération nécessaire
        answer = {'status': 'insufficient_evidence', 'claims': [], 'clarification_question': '',
                  'missing_information': f'Équipement {eid} inconnu de la base de maintenance (aucun enregistrement '
                                         f'à ce nom). Vérifiez l’identifiant.', 'ocr_warnings': []}
        st = {**state, **base}
        return {**base, 'status': 'unknown_equipment', 'next': None, 'errors': [],
                'result': _synthetic(st, 'insufficient_evidence', answer=answer),
                'trace': _step('maintenance', 'unknown_equipment', t0, **detail, provider_calls=0)}
    if not any(s in ('ok', 'no_records') for s in statuses):   # tous en échec : erreur explicite, aucune réponse
        errors = [f"{c['tool']} : {c.get('error')}" for c in calls]
        return {**base, 'status': 'tool_error', 'errors': errors, 'next': None, 'result': None,
                'trace': _step('maintenance', 'tool_error', t0, **detail, errors=errors, provider_calls=0)}
    return {**base, 'status': 'retrieved', 'next': 'generate',
            'errors': [f"{c['tool']} : {c.get('error')}" for c in calls if c['status'].startswith('tool_')],
            'trace': _step('maintenance', 'ok', t0, **detail, decision='generate')}


def draft(state: WorkflowState, runtime: Runtime[WorkflowContext]):
    """Enregistre le brouillon (pending) — jamais de création de ticket, aucun appel fournisseur ni outil MCP."""
    t0, ctx, p = time.time(), runtime.context, state['plan']
    content = {'equipment_id': p['equipment_id'], 'title': p['ticket_title'], 'description': p['ticket_description']}
    if ctx.propose_ticket is None:
        return {**_fail('draft', 'draft_error', t0, ['Brouillons de tickets indisponibles (session applicative ou '
                                                     'base de maintenance non configurée).']), 'result': None}
    try:
        prop = ctx.propose_ticket(**content)
    except Exception as exc:   # ProposalError (équipement inconnu, schéma…) ou base indisponible
        code = getattr(exc, 'code', None)
        if code == 'unknown_equipment':
            answer = {'status': 'insufficient_evidence', 'claims': [], 'clarification_question': '',
                      'missing_information': f"Équipement {p['equipment_id']} inconnu de la base de maintenance : "
                                             f"aucun brouillon créé. Vérifiez l’identifiant.", 'ocr_warnings': []}
            return {'status': 'unknown_equipment', 'errors': [], 'next': None, 'proposal': None,
                    'result': _synthetic(state, 'insufficient_evidence', answer=answer),
                    'trace': _step('draft', 'unknown_equipment', t0, equipment_id=p['equipment_id'])}
        return {**_fail('draft', 'draft_error', t0, [str(exc)[:500]], equipment_id=p['equipment_id']),
                'result': None, 'proposal': None}
    return {'status': 'draft_ready', 'errors': [], 'next': None, 'proposal': prop, 'result': None,
            'trace': _step('draft', 'pending', t0, proposal_id=prop['proposal_id'], equipment_id=prop['equipment_id'],
                           revision=prop['revision'], demonstration_data=prop['demonstration_data'],
                           ticket_created=False)}


def no_evidence(state: WorkflowState):
    t0 = time.time()
    answer = {'status': 'insufficient_evidence', 'claims': [], 'clarification_question': '',
              'missing_information': f"aucune preuve texte/tableau récupérée après {state['round']} recherche(s) "
                                     f"(modèle non appelé)", 'ocr_warnings': []}
    return {'result': _synthetic(state, 'insufficient_evidence', answer=answer), 'status': 'insufficient_evidence',
            'next': None, 'trace': _step('no_evidence', 'insufficient_evidence', t0, provider_calls=0)}


def same_evidence(state: WorkflowState):
    """2e tour sans preuve nouvelle : la réponse du 1er tour (mêmes unités) reste l'issue, sans nouvel appel."""
    t0 = time.time()
    return {'status': state['result']['status'], 'next': None,
            'trace': _step('same_evidence', state['result']['status'], t0, provider_calls=0)}


def generate(state: WorkflowState, runtime: Runtime[WorkflowContext]):
    """Un appel à generation.answer par tour, avec le budget restant de la soumission, encadré par les contrôles
    de version. Le contexte et les unités citables sont reconstruits à partir des preuves du tour courant."""
    t0, ctx = time.time(), runtime.context
    operational = state.get('route') == 'maintenance'
    snap = None if operational else tuple(state['retrieval']['state'])
    gs, rnd = state['generation_settings'], state['round']
    allowed = min(generation.MAX_ATTEMPTS, _remaining(state))
    if allowed < 1:
        return {**_fail('generate', 'budget_exhausted', t0, ['Budget d’appels épuisé avant la génération.']),
                'budget_exhausted': True}
    try:   # réindexation ou remplacement depuis la recherche : aucun appel fournisseur
        if snap is not None:
            retrieval.check_unchanged(ctx.document_id, snap)
    except retrieval.RetrievalError as exc:
        return {**_fail('generate', 'version_changed', t0, [f'{exc} Génération refusée.']), 'result': None}
    if not operational and _access_lost(ctx):   # tâche 5.2 : aucune preuve documentaire transmise au fournisseur
        return _denied('generate', t0)
    images = [] if operational else [{**i, 'bytes': ctx.image_bytes[i['element_id']]}
                                     for i in state['retrieval']['images']]
    try:
        out = ctx.answer_fn(state['question'], state['evidence'], images, ctx.document_id, ctx.document_sha256,
                            provider=gs['provider'], model=gs['ollama_model'], groq_model=gs['groq_model'],
                            num_ctx=gs['num_ctx'], num_predict=gs['num_predict'], settings=ctx.settings,
                            max_attempts=allowed,
                            **({'equipment_id': state['plan']['equipment_id']} if operational else {}))
    except Exception as exc:   # erreur inattendue : rapportée, jamais relancée
        return {**_fail('generate', 'generation_error', t0, [f'{type(exc).__name__}: {exc}']), 'result': None}
    calls = _tag(out['calls'], 'generate', rnd)
    if not operational and _access_lost(ctx):   # révoqué pendant la génération : rien n'est rendu (appels comptés)
        return _denied('generate', t0, calls=calls, next=None)
    try:   # le document a pu changer pendant la génération : réponse écartée
        if snap is not None:
            retrieval.check_unchanged(ctx.document_id, snap)
    except retrieval.RetrievalError as exc:
        return {'status': 'version_changed', 'errors': [f'{exc} Réponse écartée.'], 'result': None, 'next': None,
                'calls': calls, 'trace': _step('generate', 'version_changed', t0, round=rnd,
                                               provider_calls=len(calls), calls=calls)}
    if _round1_preservable(state, out, operational):
        return _keep_round1(state, out, calls, ctx, t0)
    nxt, why = None, None
    st = {**state, 'calls': (state.get('calls') or []) + calls}
    if out['status'] == 'insufficient_evidence' and not operational:   # jamais après une erreur fournisseur…
        nxt, why = _retry_decision(st, 'génération : preuves insuffisantes')
        nxt = nxt if nxt == 'retrieve' else None
    # Budget épuisé : un rattrapage était justifié mais impossible, ou la réparation a consommé le dernier appel.
    exhausted = (why is not None and 'budget' in why) or (out['status'] == 'validation_failed' and _remaining(st) == 0)
    mcp_errors = [f"{c['tool']} : {c.get('error')}" for c in state.get('mcp_calls') or []
                  if c['status'] in ('tool_error', 'tool_unavailable')] if operational else []
    return {'result': out, 'status': out['status'], 'errors': mcp_errors + list(out.get('errors') or []), 'calls': calls,
            'next': nxt, 'budget_exhausted': exhausted or state.get('budget_exhausted', False),
            'rounds': [{'round': rnd, 'generated': True, 'status': out['status'],
                        'evidence_ids': [e['id'] for e in state['evidence']]}],
            'trace': _step('generate', out['status'], t0, round=rnd, provider=out.get('provider'),
                           model=out.get('model'), allowed_attempts=allowed, provider_calls=len(calls), calls=calls,
                           fallback=out.get('fallback'), decision=nxt or 'fin', reason=why)}


# --- Tâche 6.3 : échec fournisseur du 2e tour facultatif → résultat VALIDÉ du 1er tour conservé ---

DEGRADABLE_KINDS = {'rate_limit': 'limite du fournisseur', 'unavailable': 'fournisseur temporairement indisponible'}


def _round1_preservable(state, out, operational):
    """Vrai seulement si : 2e tour documentaire, échec fournisseur TYPÉ temporaire (rate_limit / unavailable), et un
    résultat du 1er tour existe, issu du nœud de génération, VALIDÉ, au statut insufficient_evidence (seul motif
    qui déclenche ce 2e tour après génération). Jamais pour auth/config/request, une sortie invalide, un 1er tour
    en échec ou un 2e tour déclenché sans génération préalable (aucune preuve au 1er tour)."""
    prev, r1 = state.get('previous_round') or {}, state.get('result') or {}
    gen1 = [r for r in state.get('rounds') or [] if r.get('generated') and r.get('round') == prev.get('round')]
    return (not operational and state['round'] > 1 and out.get('status') == 'provider_error'
            and out.get('error_kind') in DEGRADABLE_KINDS and prev.get('retrieval') is not None
            and bool(gen1) and gen1[-1].get('status') == 'insufficient_evidence'
            and r1.get('status') == 'insufficient_evidence'
            and (r1.get('answer') or {}).get('status') == 'insufficient_evidence'
            and set(r1.get('evidence_ids') or []) == {e['id'] for e in prev.get('evidence') or []})


def _keep_round1(state, out, calls, ctx, t0):
    """Rend le résultat du 1er tour TEL QUEL (statut, affirmations, citations, unités transmises, filtrage,
    provenance) avec les preuves et la recherche du 1er tour — jamais celles du 2e. Droit d'accès et version
    revérifiés juste avant. Mode dégradé visible (limitation) et tracé (étape, erreur typée, appels tentés)."""
    prev, rnd, kind = state['previous_round'], state['round'], out['error_kind']
    if _access_lost(ctx):
        return _denied('generate', t0, calls=calls, next=None)
    try:
        retrieval.check_unchanged(ctx.document_id, tuple(prev['retrieval']['state']))
    except retrieval.RetrievalError as exc:
        return {'status': 'version_changed', 'errors': [f'{exc} Résultat du 1er tour écarté.'], 'result': None,
                'next': None, 'calls': calls, 'trace': _step('generate', 'version_changed', t0, round=rnd,
                                                             provider_calls=len(calls), calls=calls)}
    degraded = {'mode': 'degraded', 'stage': 'generate', 'failed_round': rnd, 'error_kind': kind,
                'errors': list(out.get('errors') or []), 'attempted_provider_calls': len(out.get('calls') or []),
                'final_result_round': prev['round'], 'second_round_successful': False, 'answer_complete': False}
    note = (f'Recherche complémentaire indisponible : {DEGRADABLE_KINDS[kind]}. Résultat du premier tour conservé.')
    return {'result': state['result'], 'status': state['result']['status'], 'retrieval': prev['retrieval'],
            'evidence': prev['evidence'], 'search': prev['search'], 'errors': [], 'calls': calls, 'next': None,
            'degraded': degraded, 'limitations': list(state.get('limitations') or []) + [note],
            'rounds': [{'round': rnd, 'generated': False, 'status': 'provider_error', 'error_kind': kind,
                        'evidence_ids': [e['id'] for e in state['evidence']], 'result_kept_from_round': prev['round']}],
            'trace': _step('generate', 'degraded', t0, round=rnd, provider_calls=len(calls), calls=calls,
                           error_kind=kind, errors=degraded['errors'], decision='fin',
                           reason=f'2e tour en échec ({kind}) : résultat validé du tour {prev["round"]} conservé')}


def _route(state):
    return state.get('next') or END


def build_graph():
    g = StateGraph(WorkflowState, context_schema=WorkflowContext)
    for name, fn in (('validate_input', validate_input), ('plan', plan), ('retrieve', retrieve),
                     ('maintenance', maintenance), ('draft', draft),
                     ('no_evidence', no_evidence), ('same_evidence', same_evidence), ('generate', generate)):
        g.add_node(name, fn)
    g.add_edge(START, 'validate_input')
    g.add_conditional_edges('validate_input', lambda s: 'plan' if s['status'] == 'validated' else END, ['plan', END])
    g.add_conditional_edges('plan', _route, ['retrieve', 'maintenance', 'draft', END])
    g.add_edge('draft', END)
    g.add_conditional_edges('maintenance', _route, ['generate', 'retrieve', END])   # 6.2 : repli étiqueté
    g.add_conditional_edges('retrieve', _route, ['generate', 'retrieve', 'no_evidence', 'same_evidence', END])
    g.add_conditional_edges('generate', _route, ['retrieve', END])
    g.add_edge('no_evidence', END)
    g.add_edge('same_evidence', END)
    return g.compile()   # sans checkpointer : aucun état conservé entre deux exécutions


GRAPH = build_graph()


def run_workflow(question: str, visual_query: str = '', *, document_id: str | None, document_sha256: str | None,
                 client=None, text_encoder=None, image_encoder=None, reranker=None, top_pages: int = 3, max_images: int = 0,
                 rerank: bool = False, provider: str = 'auto', groq_model: str | None = None,
                 ollama_model: str = generation.DEFAULT_MODEL, num_ctx: int = generation.DEFAULT_NUM_CTX,
                 num_predict: int = generation.DEFAULT_NUM_PREDICT, settings: dict | None = None,
                 followup: bool = False, answer_fn: Callable = generation.answer,
                 plan_fn: Callable = planner.make_plan, mcp_call: Callable | None = None,
                 mcp_unavailable: str | None = None, propose_ticket: Callable | None = None,
                 ticket_denied: str | None = None, access_check: Callable[[], bool] | None = None) -> dict:
    """Point d'entrée réutilisable (Streamlit, futur endpoint FastAPI). Une soumission utilisateur = une exécution.
    Renvoie l'état final sérialisable, avec timings (planification, recherche, génération) et appels consommés."""
    settings = settings if settings is not None else generation.load_settings()
    ctx = WorkflowContext(document_id=document_id, document_sha256=document_sha256, client=client,
                          text_encoder=text_encoder, image_encoder=image_encoder, reranker=reranker,
                          settings=settings, answer_fn=answer_fn, plan_fn=plan_fn, mcp_call=mcp_call,
                          mcp_unavailable=mcp_unavailable, propose_ticket=propose_ticket,
                          ticket_denied=ticket_denied, access_check=access_check)
    state = {'question': question, 'visual_query': visual_query or '', 'followup': bool(followup),
             'document_id': document_id, 'document_sha256': document_sha256, 'doc_state': None,
             'plan': None, 'plan_info': None, 'selected_tool': None, 'search': None, 'round': 0, 'retrieval': None,
             'evidence': [], 'result': None, 'status': 'pending', 'errors': [], 'next': None,
             'call_budget': generation.MAX_SUBMISSION_CALLS, 'calls': [], 'budget_exhausted': False,
             'rounds': [], 'trace': [], 'route': None, 'mcp_calls': [], 'mcp_results': [], 'limitations': [], 'proposal': None,
             'previous_round': None, 'degraded': None,
             'retrieval_settings': {'top_pages': top_pages, 'max_images': max_images, 'rerank': bool(rerank)},
             'generation_settings': {'provider': provider, 'groq_model': groq_model or settings.get('groq_model'),
                                     'ollama_model': ollama_model, 'num_ctx': num_ctx, 'num_predict': num_predict}}
    t0 = time.time()
    final = GRAPH.invoke(state, context=ctx, config={'recursion_limit': RECURSION_LIMIT})

    def total(node):
        vals = [t['seconds'] for t in final['trace'] if t['node'] == node]
        return round(sum(vals), 2) if vals else None
    final['timings'] = {'planning_s': total('plan'), 'retrieval_s': total('retrieve'),
                        'maintenance_s': total('maintenance'), 'generation_s': total('generate'),
                        'total_s': round(time.time() - t0, 2)}
    return final


# --- Clarification : seule information gardée entre deux soumissions (par session, jamais persistée) ---

def pending_clarification(final: dict) -> dict | None:
    """Demande d'origine + question de clarification en attente, ou None si l'exécution n'en demande pas."""
    ans = (final.get('result') or {}).get('answer') or {}
    if final.get('status') != 'needs_clarification' or not ans.get('clarification_question'):
        return None
    return {'original': final['question'], 'clarification': ans['clarification_question'],
            'document_id': final['document_id'], 'document_sha256': final['document_sha256']}


def followup_question(pending: dict, reply: str) -> str:
    """Nouvelle soumission : demande d'origine + clarification + réponse de l'utilisateur (aucun autre historique)."""
    return (f"{pending['original'].strip()}\nPrécision demandée par MaintiDoc : {pending['clarification'].strip()}\n"
            f"Réponse de l'utilisateur : {reply.strip()}")
