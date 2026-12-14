"""MaintiDoc — serveur MCP local (stdio) de la base de maintenance (tâches 4.1, 4.2, 4.3).

Outils :
  - get_equipment_history(equipment_id)                 lecture seule
  - list_equipment_tickets(equipment_id, status="open")  lecture seule
  - create_ticket(proposal_id)                          tâche 4.3 : SEUL outil d'écriture. Il ne reçoit qu'un
    identifiant de brouillon : contenu et approbation sont lus dans la base (jamais fournis par l'appelant). Refus
    si le brouillon est absent, en attente, annulé ou modifié depuis l'approbation ; transaction d'écriture dédiée ;
    un ticket par brouillon ; nouvel appel → même ticket.

Tâche 4.2 : serveur construit avec l'API PUBLIQUE bas niveau du SDK (mcp.server.lowlevel.Server, gestionnaires
on_list_tools / on_call_tool). Les arguments BRUTS reçus sont validés par l'application (modèles Pydantic
extra='forbid', types stricts) AVANT tout usage : champs inconnus, types et valeurs invalides refusés. Les schémas
d'entrée et de sortie publiés sont générés à partir de ces mêmes modèles : publication et validation concordent.
Aucun élément interne du SDK n'est modifié.

Transport : stdio uniquement (lancé par le client, voir mcp_client.py). stdout est réservé au protocole MCP :
tous les journaux vont sur stderr. Le chemin de la base vient de la configuration de confiance
(MAINTIDOC_MAINTENANCE_DB, sinon data/maintenance/maintenance.db), jamais d'un argument d'outil.
Le serveur ne crée, ne charge ni ne réinitialise la base. Les outils de lecture utilisent une connexion SQLite
mode=ro + query_only ; seul create_ticket ouvre une transaction d'écriture dédiée (maintenance_db.execute_proposal).
Aucun modèle, aucun accès Qdrant, Ollama ou Groq.

Issues (préfixe stable dans le texte d'erreur, lu par le client) :
  - équipement inconnu        → résultat normal, status="unknown_equipment"
  - équipement sans résultat  → résultat normal, status="no_records"
  - arguments invalides       → erreur d'outil « [invalid_arguments] … »
  - outil inconnu             → erreur d'outil « [unknown_tool] … »
  - base indisponible         → erreur d'outil « [database_unavailable] … »
  - échec interne             → erreur d'outil « [tool_failure] … » (détail seulement dans le journal stderr)
  - brouillon refusé          → erreur d'outil « [proposal_refused] <code> : … » (not_approved, cancelled, …)
"""
from __future__ import annotations

import json
import logging
import os
import sys
from typing import Annotated, Any, Literal

import anyio
import mcp_types as types
from mcp.server.lowlevel import Server
from mcp.server.stdio import stdio_server
from pydantic import BaseModel, ConfigDict, Field, ValidationError

import maintenance_db

SERVER_NAME = 'maintidoc-maintenance'
SERVER_VERSION = '0.3.0'
EQUIPMENT_ID_PATTERN = r'^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$'
EquipmentId = Annotated[str, Field(pattern=EQUIPMENT_ID_PATTERN, min_length=1, max_length=64,
                                   description='Identifiant exact de l’équipement (ex. DEMO-EQ-ARRAY-01).')]
TicketStatus = Literal['open', 'in_progress', 'closed', 'all']
READ_ONLY = types.ToolAnnotations(read_only_hint=True, destructive_hint=False, idempotent_hint=True,
                                  open_world_hint=False)
WRITE_IDEMPOTENT = types.ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=True,
                                         open_world_hint=False)

log = logging.getLogger('maintidoc.mcp_server')


# --- Arguments (validés par l'application, sur les arguments bruts) ---

class HistoryArgs(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    equipment_id: EquipmentId


class CreateTicketArgs(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    proposal_id: str = Field(pattern=maintenance_db.PROPOSAL_ID_RE.pattern,
                             description='Identifiant opaque d’un brouillon APPROUVÉ dans l’application.')


class TicketsArgs(HistoryArgs):
    status: TicketStatus = Field('open', description='Statut des tickets : open (défaut), in_progress, closed ou all.')


# --- Résultats structurés (schéma de sortie publié) ---

class DataSource(BaseModel):
    database: str
    labels: list[str]
    demonstration_data: bool
    note: str


class Equipment(BaseModel):
    equipment_id: str
    name: str
    equipment_type: str
    data_label: str


class HistoryEvent(BaseModel):
    event_id: str
    equipment_id: str
    event_date: str
    description: str
    follow_up_action: str
    data_label: str


class Ticket(BaseModel):
    ticket_id: str
    equipment_id: str
    status: Literal['open', 'in_progress', 'closed']
    title: str
    description: str
    data_label: str


class HistoryResult(BaseModel):
    status: Literal['ok', 'no_records', 'unknown_equipment']
    equipment_id: str
    equipment: Equipment | None
    records: list[HistoryEvent]
    count: int
    truncated: bool
    limit: int
    data_source: DataSource


class TicketsResult(HistoryResult):
    status_filter: TicketStatus
    records: list[Ticket]


class CreatedTicket(BaseModel):
    ticket_id: str
    equipment_id: str
    status: Literal['open', 'in_progress', 'closed']
    title: str
    description: str
    data_label: str
    proposal_id: str


class CreateTicketResult(BaseModel):
    outcome: Literal['created', 'already_executed']
    proposal_id: str
    ticket: CreatedTicket
    demonstration_data: bool


def _create(a):
    out = maintenance_db.execute_proposal(a.proposal_id)
    return {**out, 'demonstration_data': out['ticket']['data_label'] == maintenance_db.DEMO_LABEL}


TOOLS = {   # nom → (arguments, résultat, titre, description, exécution)
    'get_equipment_history': (
        HistoryArgs, HistoryResult, 'Historique de maintenance d’un équipement',
        'Historique de maintenance (événement, date, description, action de suivi) d’un équipement, du plus récent '
        'au plus ancien, borné à 50 enregistrements. status : ok, no_records ou unknown_equipment.',
        lambda a: maintenance_db.equipment_history(a.equipment_id)),
    'list_equipment_tickets': (
        TicketsArgs, TicketsResult, 'Tickets d’un équipement',
        'Tickets d’un équipement filtrés par statut (open par défaut ; in_progress, closed ou all), bornés à 50. '
        'status du résultat : ok, no_records ou unknown_equipment.',
        lambda a: {**maintenance_db.equipment_tickets(a.equipment_id, a.status), 'status_filter': a.status}),
    'create_ticket': (
        CreateTicketArgs, CreateTicketResult, 'Créer le ticket d’un brouillon approuvé',
        'Crée le ticket d’un brouillon APPROUVÉ par l’utilisateur dans l’application (contenu lu dans la base). '
        'Refusé si le brouillon est absent, en attente, annulé ou modifié depuis l’approbation. Idempotent : un '
        'nouvel appel renvoie le ticket déjà créé.', _create),
}
WRITE_TOOLS = ('create_ticket',)


def tool_definitions() -> list[types.Tool]:
    """Schémas publiés générés à partir des modèles qui valident réellement les arguments et les résultats."""
    return [types.Tool(name=name, title=title, description=desc, input_schema=args.model_json_schema(),
                       output_schema=out.model_json_schema(),
                       annotations=WRITE_IDEMPOTENT if name in WRITE_TOOLS else READ_ONLY)
            for name, (args, out, title, desc, _) in TOOLS.items()]


def _error(code: str, message: str) -> types.CallToolResult:
    return types.CallToolResult(content=[types.TextContent(text=f'[{code}] {message}')], is_error=True)


def execute(name: str, raw_arguments: Any) -> types.CallToolResult:
    """Valide les arguments bruts, exécute l'outil, valide le résultat. Seul create_ticket écrit."""
    if name not in TOOLS:
        log.info('outil inconnu refusé : %r', name)
        return _error('unknown_tool', f'Outil inconnu : {name!r}. Outils : {", ".join(TOOLS)}.')
    args_model, out_model, _, _, run = TOOLS[name]
    try:
        args = args_model.model_validate(raw_arguments if raw_arguments is not None else {})
    except ValidationError as exc:
        problems = '; '.join(f"{'.'.join(map(str, e['loc'])) or 'arguments'} : {e['msg']} ({e['type']})"
                             for e in exc.errors(include_url=False, include_input=False))
        log.info('%s : arguments refusés — %s', name, problems)
        return _error('invalid_arguments', f'{name} : {problems}')
    try:
        result = out_model.model_validate(run(args)).model_dump(mode='json')
    except maintenance_db.ProposalError as exc:   # refus attendu (brouillon non approuvé, annulé…)
        log.info('%s : refusé (%s)', name, exc.code)
        return _error('proposal_refused', f'{exc.code} : {exc}')
    except maintenance_db.DatabaseUnavailable as exc:
        log.warning('%s : base indisponible — %s', name, exc)
        return _error('database_unavailable', str(exc))
    except Exception as exc:   # détail seulement dans le journal stderr, jamais dans la réponse
        log.exception('%s : échec interne', name)
        return _error('tool_failure', f'Échec interne de l’outil {name} ({type(exc).__name__}).')
    if name in WRITE_TOOLS:
        log.info('%s(%s) → %s %s', name, args.proposal_id, result['outcome'], result['ticket']['ticket_id'])
    else:
        log.info('%s(%s) → %s, %d enregistrement(s)', name, args.equipment_id, result['status'], result['count'])
    return types.CallToolResult(content=[types.TextContent(text=json.dumps(result, ensure_ascii=False))],
                                structured_content=result)


async def _list_tools(ctx, params) -> types.ListToolsResult:
    return types.ListToolsResult(tools=tool_definitions())


async def _call_tool(ctx, params: types.CallToolRequestParams) -> types.CallToolResult:
    return await anyio.to_thread.run_sync(execute, params.name, params.arguments)


def build_server() -> Server:
    return Server(SERVER_NAME, version=SERVER_VERSION,
                  instructions='Lecture des équipements, de l’historique de maintenance et des tickets MaintiDoc ; '
                               'create_ticket crée uniquement le ticket d’un brouillon approuvé dans l’application. '
                               'Les enregistrements DEMO-* sont des DONNÉES DE DÉMONSTRATION.',
                  on_list_tools=_list_tools, on_call_tool=_call_tool)


async def serve() -> None:
    server = build_server()
    async with stdio_server() as (read, write):
        await server.run(read, write, server.create_initialization_options())


def main() -> None:
    logging.basicConfig(stream=sys.stderr, level=logging.INFO, format='%(asctime)s %(name)s %(levelname)s %(message)s')
    db = maintenance_db.db_path()
    log.info('démarrage pid=%d base=%s (présente=%s) — aucune initialisation ni chargement au démarrage',
             os.getpid(), db.name, db.is_file())
    try:
        anyio.run(serve)
    finally:
        log.info('arrêt propre pid=%d', os.getpid())


if __name__ == '__main__':
    main()
