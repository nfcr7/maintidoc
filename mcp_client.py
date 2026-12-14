"""MaintiDoc — tâche 4.1 : client MCP réutilisable (indépendant du backend) pour le serveur de maintenance.

Lance le serveur local (mcp_server.py) en sous-processus avec l'interpréteur Python courant, communique en stdio
(protocole MCP réel), découvre les outils, n'appelle que les deux outils autorisés et ferme proprement la session
et le sous-processus. Commande du serveur et chemin de la base : configuration de confiance (MCPServerConfig),
jamais des arguments d'outil.

    async with MaintenanceMCPClient() as mc:
        history = await mc.get_equipment_history('DEMO-EQ-ARRAY-01')
        tickets = await mc.list_equipment_tickets('DEMO-EQ-ARRAY-01', status='open')

    call_maintenance_tool('get_equipment_history', {'equipment_id': '…'})   # version synchrone, une session par appel

Erreurs : MaintenanceMCPError(kind, message), kind ∈ ERROR_KINDS. Aucun nouvel essai automatique.
"""
from __future__ import annotations

import os
import sys
import threading
import time
from contextlib import AsyncExitStack
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TextIO

import anyio
import anyio.from_thread
from mcp import ClientSession, MCPError, StdioServerParameters, stdio_client
from mcp_types import CONNECTION_CLOSED, REQUEST_TIMEOUT

import maintenance_db

PROJECT_DIR = Path(__file__).resolve().parent
READ_TOOLS = ('get_equipment_history', 'list_equipment_tickets')
WRITE_TOOLS = ('create_ticket',)   # tâche 4.3 : appelé seulement par le backend après approbation
ALLOWED_TOOLS = READ_TOOLS + WRITE_TOOLS
SERVER_ERROR_CODES = {'invalid_arguments': 'invalid_arguments', 'database_unavailable': 'database_unavailable',
                      'tool_failure': 'tool_failure', 'unknown_tool': 'server_error',
                      'proposal_refused': 'refused'}
ERROR_KINDS = ('refused', 'not_allowed', 'connection', 'timeout', 'protocol', 'invalid_arguments', 'database_unavailable',
               'tool_failure', 'server_error')


class MaintenanceMCPError(RuntimeError):
    def __init__(self, kind: str, message: str):
        assert kind in ERROR_KINDS, kind
        super().__init__(f'[{kind}] {message}')
        self.kind = kind


@dataclass(frozen=True)
class MCPServerConfig:
    """Configuration de confiance (code/environnement), jamais issue d'une requête utilisateur ou d'un modèle."""
    command: str = sys.executable
    args: tuple[str, ...] = (str(PROJECT_DIR / 'mcp_server.py'),)
    db_path: Path = field(default_factory=maintenance_db.db_path)
    startup_timeout: float = 30.0   # lancement de l'interpréteur + initialisation MCP
    call_timeout: float = 15.0      # par appel d'outil

    def parameters(self) -> StdioServerParameters:
        env = {'MAINTIDOC_MAINTENANCE_DB': str(self.db_path), 'PYTHONIOENCODING': 'utf-8', 'PYTHONUNBUFFERED': '1'}
        return StdioServerParameters(command=self.command, args=list(self.args), env=env, cwd=str(PROJECT_DIR))


class MaintenanceMCPClient:
    """Session MCP stdio vers le serveur de maintenance (contexte asynchrone)."""

    def __init__(self, config: MCPServerConfig | None = None, *, errlog: TextIO = sys.stderr):
        self.config = config or MCPServerConfig()
        self.errlog = errlog   # journaux stderr du serveur (fichier réel requis sous Windows)
        self.tools: dict[str, Any] = {}
        self._stack: AsyncExitStack | None = None
        self._session: ClientSession | None = None

    async def __aenter__(self) -> MaintenanceMCPClient:
        stack = AsyncExitStack()
        try:
            read, write = await stack.enter_async_context(stdio_client(self.config.parameters(), errlog=self.errlog))
            session = await stack.enter_async_context(ClientSession(read, write))   # délai d'appel passé à chaque appel
            with anyio.fail_after(self.config.startup_timeout):   # portée limitée à la poignée de main
                await session.initialize()
                listed = await session.list_tools()
        except BaseException as exc:
            await stack.aclose()
            if isinstance(exc, TimeoutError) or (isinstance(exc, MCPError) and exc.code == REQUEST_TIMEOUT):
                raise MaintenanceMCPError('timeout', f'Le serveur MCP n’a pas répondu en '
                                                     f'{self.config.startup_timeout:g} s au démarrage.') from exc
            if isinstance(exc, (OSError, MCPError)) or type(exc).__name__ in ('ExceptionGroup', 'BrokenResourceError',
                                                                               'ClosedResourceError', 'EndOfStream'):
                raise MaintenanceMCPError('connection', f'Démarrage ou connexion au serveur MCP impossible '
                                                        f'({type(exc).__name__}).') from exc
            raise
        self.tools = {t.name: t for t in listed.tools}
        missing = [n for n in READ_TOOLS if n not in self.tools]   # écriture : vérifiée à l'appel (lectures intactes)
        if missing:
            await stack.aclose()
            raise MaintenanceMCPError('protocol', f'Outils attendus absents du serveur : {", ".join(missing)}.')
        self._stack, self._session = stack, session
        return self

    async def __aexit__(self, *exc_info) -> None:
        stack, self._stack, self._session = self._stack, None, None
        if stack is not None:
            await stack.aclose()   # ferme stdin du serveur, attend sa sortie, sinon termine l'arbre de processus

    async def call(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        """Appelle un outil autorisé ; renvoie son résultat structuré ou lève MaintenanceMCPError."""
        if name not in ALLOWED_TOOLS:
            raise MaintenanceMCPError('not_allowed', f'Outil non autorisé : {name!r}.')
        if self._session is None:
            raise MaintenanceMCPError('connection', 'Session MCP non ouverte (utiliser « async with »).')
        if name not in self.tools:
            raise MaintenanceMCPError('protocol', f'Outil {name!r} absent du serveur MCP.')
        try:
            result = await self._session.call_tool(name, arguments, read_timeout_seconds=self.config.call_timeout)
        except MCPError as exc:
            if exc.code == REQUEST_TIMEOUT:
                raise MaintenanceMCPError('timeout', f'{name} : pas de réponse en {self.config.call_timeout:g} s.') from exc
            if exc.code == CONNECTION_CLOSED:
                raise MaintenanceMCPError('connection', f'{name} : connexion au serveur MCP fermée.') from exc
            raise MaintenanceMCPError('server_error', f'{name} : erreur MCP {exc.code} — {exc.error.message}') from exc
        except TimeoutError as exc:
            raise MaintenanceMCPError('timeout', f'{name} : pas de réponse en {self.config.call_timeout:g} s.') from exc
        except (anyio.BrokenResourceError, anyio.ClosedResourceError, anyio.EndOfStream, OSError) as exc:
            raise MaintenanceMCPError('connection', f'{name} : serveur MCP injoignable ({type(exc).__name__}).') from exc
        if result.is_error:
            text = ' '.join(getattr(c, 'text', '') for c in result.content).strip()
            prefix = text[1:text.index(']')] if text.startswith('[') and ']' in text else ''
            kind = SERVER_ERROR_CODES.get(prefix, 'server_error')   # préfixe stable posé par mcp_server.py
            message = text[len(prefix) + 2:].strip() if prefix else text
            raise MaintenanceMCPError(kind, message[:800] or f'{name} : erreur sans message.')
        if not isinstance(result.structured_content, dict):
            raise MaintenanceMCPError('protocol', f'{name} : résultat structuré absent.')
        return result.structured_content

    async def get_equipment_history(self, equipment_id: str) -> dict[str, Any]:
        return await self.call('get_equipment_history', {'equipment_id': equipment_id})

    async def list_equipment_tickets(self, equipment_id: str, status: str = 'open') -> dict[str, Any]:
        return await self.call('list_equipment_tickets', {'equipment_id': equipment_id, 'status': status})


def call_maintenance_tool(name: str, arguments: dict[str, Any], config: MCPServerConfig | None = None,
                          *, errlog: TextIO = sys.stderr) -> dict[str, Any]:
    """Version synchrone : ouvre une session, appelle un outil autorisé, ferme la session et le sous-processus."""
    async def go():
        async with MaintenanceMCPClient(config, errlog=errlog) as client:
            return await client.call(name, arguments)
    return anyio.run(go)


class MaintenanceMCPConnection:
    """Connexion PERSISTANTE et synchrone (un sous-processus serveur, une session) réutilisée entre requêtes.

    Un portail anyio (fil dédié avec sa propre boucle) possède la session : son entrée et sa sortie s'exécutent dans
    la même tâche, comme l'exigent les contextes asynchrones du SDK. Utilisable depuis n'importe quel fil
    (backend FastAPI, tests). Appels sérialisés par un verrou. Pas de boucle de nouvel essai : si la connexion est
    absente ou perdue, UNE tentative de reconnexion au plus par appel de reconnect(), décidée par l'appelant.
    """

    def __init__(self, config: MCPServerConfig | None = None, *, errlog: TextIO = sys.stderr):
        self.config = config or MCPServerConfig()
        self.errlog = errlog
        self._lock = threading.Lock()
        self._portal_cm = self._portal = self._client_cm = self._client = None
        self.error: str | None = None
        self.error_kind: str | None = None
        self.connects = 0          # nombre de démarrages de serveur réussis (réutilisation vérifiable)
        self.tool_names: list[str] = []

    @property
    def connected(self) -> bool:
        return self._client is not None

    def open(self) -> bool:
        """Démarre le serveur et ouvre la session si nécessaire. Faux (avec error/error_kind) en cas d'échec."""
        with self._lock:
            return self._open()

    def _open(self) -> bool:
        if self._client is not None:
            return True
        self._close()
        t0 = time.time()
        try:
            self._portal_cm = anyio.from_thread.start_blocking_portal()
            self._portal = self._portal_cm.__enter__()
            self._client_cm = self._portal.wrap_async_context_manager(
                MaintenanceMCPClient(self.config, errlog=self.errlog))
            self._client = self._client_cm.__enter__()
        except Exception as exc:   # MaintenanceMCPError ou échec du portail : connexion indisponible
            self.error_kind = exc.kind if isinstance(exc, MaintenanceMCPError) else 'connection'
            self.error = str(exc) if isinstance(exc, MaintenanceMCPError) else f'{type(exc).__name__}: {exc}'
            self._client_cm = self._client = None
            self._close()
            return False
        self.error = self.error_kind = None
        self.connects += 1
        self.tool_names = sorted(self._client.tools)
        self.open_seconds = round(time.time() - t0, 2)
        return True

    def reconnect(self) -> bool:
        """Une seule tentative si la connexion est absente (aucune boucle)."""
        return self.open()

    def call(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        """Appel d'un outil autorisé sur la session persistante. Lève MaintenanceMCPError."""
        if name not in ALLOWED_TOOLS:
            raise MaintenanceMCPError('not_allowed', f'Outil non autorisé : {name!r}.')
        with self._lock:
            if self._client is None:
                raise MaintenanceMCPError(self.error_kind if self.error_kind in ERROR_KINDS else 'connection',
                                          f'Serveur MCP indisponible : {self.error or "connexion non ouverte"}')
            try:
                return self._portal.call(self._client.call, name, arguments)
            except MaintenanceMCPError as exc:
                if exc.kind == 'connection':   # session perdue : fermée proprement, état signalé
                    self.error, self.error_kind = str(exc), exc.kind
                    self._close()
                raise

    def close(self) -> None:
        with self._lock:
            self._close()

    def _close(self) -> None:
        client_cm, portal_cm = self._client_cm, self._portal_cm
        self._client = self._client_cm = self._portal = self._portal_cm = None
        try:
            if client_cm is not None:
                client_cm.__exit__(None, None, None)   # ferme la session et le sous-processus
        except Exception as exc:   # noqa: BLE001 — fermeture au mieux, jamais bloquante
            print(f'MCP : fermeture incomplète ({type(exc).__name__}: {exc})', file=sys.stderr)
        finally:
            if portal_cm is not None:
                portal_cm.__exit__(None, None, None)


if __name__ == '__main__':   # démonstration manuelle : python mcp_client.py DEMO-EQ-ARRAY-01
    import json
    eid = sys.argv[1] if len(sys.argv) > 1 else 'DEMO-EQ-ARRAY-01'
    for tool in READ_TOOLS:
        try:
            print(tool, json.dumps(call_maintenance_tool(tool, {'equipment_id': eid}), ensure_ascii=False, indent=1))
        except MaintenanceMCPError as exc:
            print(tool, exc, file=sys.stderr)
