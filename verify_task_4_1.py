"""MaintiDoc — tâche 4.1 : vérification du serveur MCP de maintenance via une VRAIE connexion MCP stdio.

Tout passe par mcp_client.MaintenanceMCPClient → sous-processus mcp_server.py (protocole MCP réel), sur une base
SQLite JETABLE (dossier temporaire). Les seuls « faux » éléments sont des serveurs de test délibérément défaillants
(commande inexistante, processus muet, processus qui s'arrête, serveur MCP lent ou incomplet) pour exercer les
erreurs. Aucun accès à SAN-MAN-001, Qdrant, Ollama ou Groq ; la base par défaut du projet n'est pas touchée.

Usage : .venv\\Scripts\\python verify_task_4_1.py
"""
from __future__ import annotations

import hashlib
import re
import sqlite3
import subprocess
import sys
import tempfile
import time
from contextlib import closing
from pathlib import Path

import anyio
import psutil

import maintenance_db
from mcp_client import ALLOWED_TOOLS, MaintenanceMCPClient, MaintenanceMCPError, MCPServerConfig

TMP = Path(tempfile.mkdtemp(prefix='maintidoc_mcp_'))
DB = TMP / 'maintenance_test.db'
SERVER_LOG = TMP / 'server_stderr.log'
results = []


def check(name, ok, detail=''):
    results.append(bool(ok))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f' — {detail}' if detail else ''))


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def ids(result, key):
    return [r[key] for r in result['records']]


async def expect_error(coro_factory):
    try:
        await coro_factory()
    except MaintenanceMCPError as exc:
        return exc
    return None


def cfg(**kw) -> MCPServerConfig:
    return MCPServerConfig(db_path=kw.pop('db_path', DB), **kw)


STUB = TMP / 'stub_server.py'
STUB.write_text('''import sys, time
from mcp.server.mcpserver import MCPServer
s = MCPServer("stub")
@s.tool()
def get_equipment_history(equipment_id: str) -> dict:
    time.sleep(5)          # serveur de test volontairement lent
    return {}
if sys.argv[1] == "complete":
    @s.tool()
    def list_equipment_tickets(equipment_id: str, status: str = "open") -> dict:
        return {}
s.run("stdio")
''', encoding='utf-8')


async def run_checks(log) -> None:
    project_db = maintenance_db.DEFAULT_DB
    project_db_state = project_db.exists() and digest(project_db)

    # --- Base jetable : initialisation et chargement explicites, répétables ---
    first = maintenance_db.seed_demo(DB)
    second = maintenance_db.seed_demo(DB)
    with closing(sqlite3.connect(DB)) as con, con:
        con.execute("UPDATE tickets SET title = 'Titre modifié localement' WHERE ticket_id = 'DEMO-TCK-0002'")
        con.execute("INSERT INTO equipment VALUES ('DEMO-EQ-BULK-01', 'Équipement de test volumineux', 'test', ?)",
                    (maintenance_db.DEMO_LABEL,))
        con.executemany('INSERT INTO maintenance_events VALUES (?, ?, ?, ?, ?, ?)',
                        [(f'DEMO-EVT-B{i:03d}', 'DEMO-EQ-BULK-01', f'2025-{1 + i % 12:02d}-{1 + i % 28:02d}',
                          'Événement de test', 'Aucune', maintenance_db.DEMO_LABEL) for i in range(60)])
    third = maintenance_db.seed_demo(DB)
    with closing(sqlite3.connect(DB)) as con:
        kept = con.execute("SELECT title FROM tickets WHERE ticket_id = 'DEMO-TCK-0002'").fetchone()[0]
        non_demo = con.execute("SELECT COUNT(*) FROM tickets WHERE data_label = ? AND ticket_id NOT LIKE 'DEMO-%'",
                               (maintenance_db.DEMO_LABEL,)).fetchone()[0]
        try:
            con.execute("INSERT INTO tickets (ticket_id, equipment_id, status, title, description, data_label) "
                        "VALUES ('TCK-1', 'DEMO-EQ-ARRAY-01', 'open', 't', 'd', ?)",
                        (maintenance_db.DEMO_LABEL,))
            refused = False
        except sqlite3.IntegrityError:
            refused = True
    check('Chargement répétable : 2e et 3e exécution n’ajoutent rien ; un enregistrement modifié n’est pas écrasé '
          '(signalé « différent ») ; données de démonstration identifiées DEMO-* imposées par le schéma',
          first['tickets']['inserted'] == 4 and second['tickets']['inserted'] == 0
          and third['tickets']['differing_left_unchanged'] == 1 and kept == 'Titre modifié localement'
          and non_demo == 0 and refused)

    before = digest(DB)
    mtime = DB.stat().st_mtime_ns

    # --- Connexion MCP réelle : découverte, lectures, validation ---
    async with MaintenanceMCPClient(cfg(), errlog=log) as mc:
        tools = mc.tools
        h, t = tools.get('get_equipment_history'), tools.get('list_equipment_tickets')
        # tâche 4.3 : create_ticket ajouté (seul outil d'écriture) ; les deux outils de lecture restent en lecture seule
        check('Découverte : les outils autorisés ; lecture seule pour les deux outils de lecture, create_ticket seul '
              'outil d’écriture (non destructif, idempotent)',
              sorted(tools) == sorted(ALLOWED_TOOLS)
              and all(tools[n].annotations.read_only_hint and not tools[n].annotations.destructive_hint
                      for n in ('get_equipment_history', 'list_equipment_tickets'))
              and not tools['create_ticket'].annotations.read_only_hint
              and not tools['create_ticket'].annotations.destructive_hint
              and tools['create_ticket'].annotations.idempotent_hint)
        check('Schémas d’entrée : equipment_id requis (motif), status ∈ open/in_progress/closed/all (défaut open), '
              'champs inconnus refusés (additionalProperties=false) ; schéma de sortie publié',
              h.input_schema['required'] == ['equipment_id'] and 'pattern' in h.input_schema['properties']['equipment_id']
              and t.input_schema['properties']['status']['enum'] == ['open', 'in_progress', 'closed', 'all']
              and t.input_schema['properties']['status']['default'] == 'open'
              and h.input_schema.get('additionalProperties') is False and t.input_schema.get('additionalProperties') is False
              and h.output_schema and t.output_schema)

        hist = await mc.get_equipment_history('DEMO-EQ-ARRAY-01')
        check('Historique : 3 événements, du plus récent au plus ancien, identifiants stables, date/description/suivi',
              hist['status'] == 'ok' and ids(hist, 'event_id') == ['DEMO-EVT-0003', 'DEMO-EVT-0002', 'DEMO-EVT-0001']
              and hist['records'][0]['event_date'] == '2026-05-21' and hist['records'][0]['follow_up_action']
              and hist['equipment']['equipment_id'] == 'DEMO-EQ-ARRAY-01')
        check('Étiquette de source : base locale, DEMONSTRATION DATA signalé sur la réponse et chaque enregistrement',
              hist['data_source']['demonstration_data'] and hist['data_source']['labels'] == ['DEMONSTRATION DATA']
              and 'SAN-MAN-001' in hist['data_source']['note']
              and all(r['data_label'] == 'DEMONSTRATION DATA' for r in hist['records']))
        open_t = await mc.list_equipment_tickets('DEMO-EQ-ARRAY-01')
        all_t = await mc.list_equipment_tickets('DEMO-EQ-ARRAY-01', 'all')
        closed_t = await mc.list_equipment_tickets('DEMO-EQ-ARRAY-01', 'closed')
        check('Tickets : ouverts par défaut = DEMO-TCK-0001 ; filtre all = 3 ; closed = DEMO-TCK-0003',
              ids(open_t, 'ticket_id') == ['DEMO-TCK-0001'] and open_t['status_filter'] == 'open'
              and ids(all_t, 'ticket_id') == ['DEMO-TCK-0001', 'DEMO-TCK-0002', 'DEMO-TCK-0003']
              and ids(closed_t, 'ticket_id') == ['DEMO-TCK-0003'])

        unk_h = await mc.get_equipment_history('DEMO-EQ-NOPE-99')
        unk_t = await mc.list_equipment_tickets('SAN-LAB-2000')
        empty_h = await mc.get_equipment_history('DEMO-EQ-HOST-01')
        empty_t = await mc.list_equipment_tickets('DEMO-EQ-SWITCH-01')
        check('Équipement inconnu → status unknown_equipment (equipment absent) ; équipement connu sans résultat → '
              'no_records (equipment présent) : deux cas distincts, pas des erreurs',
              unk_h['status'] == unk_t['status'] == 'unknown_equipment' and unk_h['equipment'] is None
              and empty_h['status'] == empty_t['status'] == 'no_records' and empty_h['equipment'] is not None
              and empty_h['records'] == empty_t['records'] == [])
        bulk = await mc.get_equipment_history('DEMO-EQ-BULK-01')
        check('Résultat borné : 60 événements → 50 renvoyés, truncated=true', bulk['count'] == 50
              and len(bulk['records']) == 50 and bulk['truncated'] and bulk['limit'] == 50)

        bad = {'champ inconnu': ('get_equipment_history', {'equipment_id': 'DEMO-EQ-ARRAY-01', 'db_path': 'C:/x.db'}),
               'commande serveur': ('list_equipment_tickets', {'equipment_id': 'DEMO-EQ-ARRAY-01', 'sql': 'DROP'}),
               'identifiant absent': ('get_equipment_history', {}),
               'type invalide': ('get_equipment_history', {'equipment_id': 12}),
               'injection SQL': ('get_equipment_history', {'equipment_id': "X' OR '1'='1"}),
               'chemin': ('get_equipment_history', {'equipment_id': '../../.env'}),
               'trop long': ('get_equipment_history', {'equipment_id': 'A' * 65}),
               'statut inconnu': ('list_equipment_tickets', {'equipment_id': 'DEMO-EQ-ARRAY-01', 'status': 'deleted'})}
        kinds = {}
        for label, (name, args) in bad.items():
            err = await expect_error(lambda: mc.call(name, args))
            kinds[label] = err and err.kind
        check(f'{len(bad)} appels invalides refusés par le serveur (validation MCP) : invalid_arguments',
              all(k == 'invalid_arguments' for k in kinds.values()), str(kinds))
        na = await expect_error(lambda: mc.call('delete_ticket', {'ticket_id': 'DEMO-TCK-0001'}))
        raw = await mc._session.call_tool('drop_tables', {})   # contourne la liste blanche : refus côté serveur
        check('Outil hors liste blanche refusé par le client (not_allowed) ; outil inexistant refusé par le serveur',
              na and na.kind == 'not_allowed' and raw.is_error)
        log.flush()

    check('Base inchangée après toutes les lectures : empreinte et date de modification identiques, aucun journal '
          'SQLite créé', digest(DB) == before and DB.stat().st_mtime_ns == mtime
          and not list(TMP.glob('maintenance_test.db-*')))

    # --- Base indisponible / échec d'exécution ---
    missing = TMP / 'absente.db'
    err_missing = await expect_error(lambda: _one(cfg(db_path=missing), log))
    empty_db = TMP / 'sans_schema.db'
    sqlite3.connect(empty_db).close()
    err_schema = await expect_error(lambda: _one(cfg(db_path=empty_db), log))
    garbage = TMP / 'corrompue.db'
    garbage.write_bytes(b'ceci n est pas une base SQLite' * 50)
    err_garbage = await expect_error(lambda: _one(cfg(db_path=garbage), log))
    check('Base absente / sans schéma / corrompue → database_unavailable (jamais un résultat vide) ; le serveur ne crée '
          'pas la base absente', all(e and e.kind == 'database_unavailable' for e in (err_missing, err_schema, err_garbage))
          and not missing.exists(), f'{err_missing}')
    broken = TMP / 'statut_invalide.db'
    with closing(sqlite3.connect(broken)) as con, con:   # schéma sans contrainte : statut inattendu en base
        schema = maintenance_db.SCHEMA.replace('title        TEXT NOT NULL', 'title TEXT')
        assert schema != maintenance_db.SCHEMA
        con.executescript(schema)
        con.execute(f'PRAGMA user_version = {maintenance_db.SCHEMA_VERSION}')
        con.execute("INSERT INTO equipment VALUES ('EQ-1', 'n', 't', 'test')")
        con.execute("INSERT INTO tickets VALUES ('T-1', 'EQ-1', 'open', 't', 'd', 'test')")
        con.execute("UPDATE tickets SET title = NULL, description = 'weird'")
    err_fail = await expect_error(lambda: _tickets(cfg(db_path=broken), 'all', log))
    check('Échec d’exécution de l’outil (donnée hors schéma) → tool_failure, distinct de database_unavailable, sans '
          'détail interne', err_fail and err_fail.kind == 'tool_failure' and 'weird' not in str(err_fail), str(err_fail))

    # --- Défaillances du serveur ---
    t0 = time.monotonic()
    e_cmd = await expect_error(lambda: _one(cfg(command=str(TMP / 'introuvable.exe'), args=()), log))
    e_exit = await expect_error(lambda: _one(cfg(args=('-c', 'import sys; sys.exit(3)')), log))
    e_mute = await expect_error(lambda: _one(cfg(args=('-c', 'import time; time.sleep(60)'), startup_timeout=3), log))
    elapsed = time.monotonic() - t0
    e_slow = await expect_error(lambda: _one(cfg(args=(str(STUB), 'complete'), call_timeout=1.5), log))
    e_incomplete = await expect_error(lambda: _one(cfg(args=(str(STUB), 'partial')), log))
    check('Commande inexistante → connection ; serveur qui s’arrête → connection ; serveur muet → timeout au '
          'démarrage (3 s) ; outil lent → timeout d’appel (1,5 s) ; outil attendu absent → protocol',
          [e and e.kind for e in (e_cmd, e_exit, e_mute, e_slow, e_incomplete)]
          == ['connection', 'connection', 'timeout', 'timeout', 'protocol'] and elapsed < 40,
          f'{[e and e.kind for e in (e_cmd, e_exit, e_mute, e_slow, e_incomplete)]}, {elapsed:.1f} s')

    project_after = project_db.exists() and digest(project_db)
    check('Base par défaut du projet non créée ni modifiée par la vérification', project_after == project_db_state)
    import mcp_server
    src = Path(mcp_server.__file__).read_text(encoding='utf-8')
    published = {t.name: t for t in mcp_server.tool_definitions()}
    check('Tâche 4.2 : aucun correctif interne du SDK (API publique bas niveau) ; schémas publiés = modèles qui '
          'valident réellement (entrée et sortie)', '_tool_manager' not in src and 'fn_metadata' not in src
          and 'mcp.server.lowlevel' in src
          and all(published[n].input_schema == a.model_json_schema() and published[n].output_schema == o.model_json_schema()
                  for n, (a, o, *_) in mcp_server.TOOLS.items()))


async def _one(config, log):
    async with MaintenanceMCPClient(config, errlog=log) as mc:
        return await mc.get_equipment_history('DEMO-EQ-ARRAY-01')


async def _tickets(config, status, log):
    async with MaintenanceMCPClient(config, errlog=log) as mc:
        return await mc.list_equipment_tickets('EQ-1', status)


def main() -> int:
    print(f'[RÉEL] client/serveur MCP stdio ; base jetable {DB}')
    with open(SERVER_LOG, 'w+', encoding='utf-8') as log:
        anyio.run(run_checks, log)
    text = SERVER_LOG.read_text(encoding='utf-8')
    started = set(re.findall(r'démarrage pid=(\d+)', text))
    stopped = set(re.findall(r'arrêt propre pid=(\d+)', text))
    alive = [p for p in started if psutil.pid_exists(int(p))]
    children = psutil.Process().children(recursive=True)
    check('Arrêt propre : chaque serveur démarré a journalisé « arrêt propre », aucun processus serveur ni enfant '
          'restant', started and started == stopped and not alive and not children,
          f'{len(started)} démarrés, {len(stopped)} arrêts propres, vivants {alive}, enfants {children}')
    check('Journaux du serveur sur stderr (le canal stdio MCP n’a pas été corrompu : tous les appels ont abouti)',
          'maintidoc.mcp_server INFO' in text)
    probe = subprocess.run([sys.executable, '-c', 'import sys, mcp_server, mcp_client; heavy = [m for m in '
                            '("torch", "qdrant_client", "sentence_transformers", "FlagEmbedding", "ollama", "groq", '
                            '"retrieval", "generation", "workflow") if m in sys.modules]; print(heavy)'],
                           capture_output=True, text=True, cwd=Path(__file__).parent)
    check('Serveur et client n’importent ni modèle, ni Qdrant, ni Ollama, ni Groq, ni le workflow RAG',
          probe.returncode == 0 and probe.stdout.strip() == '[]', probe.stdout.strip() or probe.stderr[-300:])
    print(f'\n{sum(results)} réussis, {len(results) - sum(results)} échoués')
    return 0 if all(results) else 1


if __name__ == '__main__':
    sys.exit(main())
