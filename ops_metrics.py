"""MaintiDoc — tâche 7.2 : journal opérationnel structuré des requêtes POST /query et agrégats d'administration.

Un enregistrement JSON par requête TERMINÉE (réponse rendue, refus ou échec), construit à partir de l'état final
existant du graphe (traces, appels typés, timings, mode dégradé) : aucune nouvelle mesure dans le graphe.

Champs (liste BLANCHE, FIELDS) : identifiant de requête généré par le serveur, horodatage, code HTTP, classe d'issue,
statut final, raison d'échec typée, route, mode dégradé, durées totale et par étape, fournisseur/modèle, appels
fournisseur et MCP, jetons SEULEMENT s'ils sont réellement rapportés (sinon null), rôle du compte.
Jamais : question, réponse, texte source, identifiant ou nom de fichier de document, identifiant d'utilisateur, mot de
passe, jeton porteur, clé d'API. Le journal d'audit de sécurité (maintidoc.api, stderr) reste séparé.

Stockage : MAINTIDOC_OPS_LOG_DIR/requests.jsonl, rotation par taille (MAINTIDOC_OPS_LOG_MAX_BYTES, 1 Mo par défaut)
avec MAINTIDOC_OPS_LOG_BACKUPS fichiers conservés (5 par défaut). Sans dossier configuré : mémoire seulement.
Fenêtre d'agrégation : les MAINTIDOC_OPS_WINDOW dernières requêtes (500 par défaut), rechargées depuis le journal au
démarrage (elles survivent donc à un redémarrage si le journal est persistant).
Un échec d'écriture n'interrompt JAMAIS une question : il est compté et signalé (warnings / statut « degraded »).
"""
from __future__ import annotations

import collections
import json
import logging
import logging.handlers
import os
import statistics
import sys
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path

SCHEMA = 1
LOG_NAME = 'requests.jsonl'
SUCCESS_STATUSES = {'answered', 'needs_clarification', 'insufficient_evidence', 'unknown_equipment', 'draft_ready'}
REFUSAL_STATUSES = {'permission_denied', 'access_denied'}
PROVIDER_KINDS = {'config', 'auth', 'rate_limit', 'unavailable', 'request'}
FIELDS = ('schema', 'request_id', 'ts', 'endpoint', 'http_status', 'outcome', 'status', 'failure', 'route',
          'document_scoped', 'role', 'degraded', 'degraded_error_kind', 'deterministic', 'workflow_ran',
          'total_s', 'handler_s', 'planning_s', 'retrieval_s', 'maintenance_s', 'generation_s', 'provider', 'model',
          'provider_calls', 'provider_call_errors', 'rate_limited', 'mcp_calls', 'prompt_tokens', 'completion_tokens',
          'tokens_scope')
STAGES = ('planning_s', 'retrieval_s', 'maintenance_s', 'generation_s')


def _env_int(name, default, low):
    try:
        return max(low, int(os.environ.get(name, default)))
    except ValueError:
        return default


class _Handler(logging.handlers.RotatingFileHandler):
    """Rotation par taille ; une erreur d'écriture est mémorisée (jamais levée vers la requête)."""

    def __init__(self, path, monitor, **kw):
        super().__init__(path, encoding='utf-8', delay=True, **kw)
        self.monitor = monitor

    def handleError(self, record):
        exc = sys.exc_info()[1]
        self.monitor._failed(exc)


class OpsMonitor:
    def __init__(self, log_dir: str | None = None, *, max_bytes: int | None = None, backups: int | None = None,
                 window: int | None = None):
        self.lock = threading.Lock()
        self.window = window or _env_int('MAINTIDOC_OPS_WINDOW', 500, 10)
        self.max_bytes = max_bytes or _env_int('MAINTIDOC_OPS_LOG_MAX_BYTES', 1_000_000, 4096)
        self.backups = backups if backups is not None else _env_int('MAINTIDOC_OPS_LOG_BACKUPS', 5, 1)
        self.records: collections.deque = collections.deque(maxlen=self.window)
        self.write_errors = 0
        self.last_error: dict | None = None
        self.started_at = now()
        self.loaded_from_log = 0
        self.logger = logging.getLogger(f'maintidoc.ops.{id(self)}')
        self.logger.propagate = False   # jamais mélangé au journal d'audit
        self.logger.setLevel(logging.INFO)
        self.path: Path | None = None
        log_dir = log_dir if log_dir is not None else os.environ.get('MAINTIDOC_OPS_LOG_DIR')
        if log_dir:
            try:
                Path(log_dir).mkdir(parents=True, exist_ok=True)
                self.path = Path(log_dir) / LOG_NAME
                h = _Handler(self.path, self, maxBytes=self.max_bytes, backupCount=self.backups)
                h.setFormatter(logging.Formatter('%(message)s'))
                self.logger.addHandler(h)
                self._reload()
            except Exception as exc:   # dossier inutilisable : mémoire seulement, signalé
                self.path = None
                self._failed(exc)

    # --- écriture ---

    def _failed(self, exc):
        with self.lock:
            self.write_errors += 1
            self.last_error = {'at': now(), 'error': type(exc).__name__ if exc else 'unknown'}
        if self.write_errors == 1:   # une seule ligne d'avertissement (type d'erreur seulement)
            print(f'maintidoc.ops WARNING journal opérationnel inutilisable ({self.last_error["error"]}) : '
                  f'métriques en mémoire seulement', file=sys.stderr, flush=True)

    def record(self, entry: dict) -> None:
        """N'échoue jamais : toute erreur est comptée et signalée, la requête continue."""
        try:
            rec = {k: entry.get(k) for k in FIELDS}
            rec['schema'] = SCHEMA
            with self.lock:
                self.records.append(rec)
            if self.logger.handlers:
                self.logger.info(json.dumps(rec, ensure_ascii=False, separators=(',', ':')))
        except Exception as exc:
            self._failed(exc)

    def _reload(self):
        files = [self.path.with_name(f'{LOG_NAME}.{i}') for i in range(self.backups, 0, -1)] + [self.path]
        tail: collections.deque = collections.deque(maxlen=self.window)
        for f in files:
            if f.is_file():
                for line in f.read_text(encoding='utf-8', errors='replace').splitlines():
                    try:
                        rec = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(rec, dict) and rec.get('schema') == SCHEMA:
                        tail.append({k: rec.get(k) for k in FIELDS})
        self.records.extend(tail)
        self.loaded_from_log = len(tail)

    # --- lecture ---

    def health(self) -> dict:
        return {'state': 'ok' if not self.write_errors and self.path else 'degraded',
                'persisted': self.path is not None, 'write_errors': self.write_errors,
                'last_error': self.last_error}

    def summary(self) -> dict:
        with self.lock:
            recs = list(self.records)
        return summarize(recs, self.window) | {
            'storage': {
                'persisted': self.path is not None,
                'location': str(self.path) if self.path else None,
                'rotation': {'max_bytes': self.max_bytes, 'backups': self.backups} if self.path else None,
                'survives_restart': self.path is not None,
                'explanation': ('Fenêtre rechargée depuis le journal rotatif au démarrage : les métriques survivent à '
                                'un redémarrage ou une recréation du conteneur tant que le volume est conservé ; les '
                                'requêtes au-delà de la fenêtre ou des fichiers conservés sont perdues.'
                                if self.path else 'Aucun journal configuré : métriques en mémoire, perdues au '
                                                  'redémarrage.'),
                'process_started_at': self.started_at, 'records_reloaded_at_start': self.loaded_from_log},
            'logging': self.health(),
            'warnings': ([f'Journal opérationnel : {self.write_errors} échec(s) d’écriture '
                          f'(dernier : {self.last_error["error"]}) ; métriques incomplètes sur disque.']
                         if self.write_errors else [])
                        + ([] if self.path else ['Journal opérationnel non configuré (MAINTIDOC_OPS_LOG_DIR).'])}


def now():
    return datetime.now(timezone.utc).isoformat(timespec='milliseconds')


def new_request_id() -> str:
    return uuid.uuid4().hex


def _dist(values):
    """Distribution des valeurs MESURÉES ; n_missing compte les requêtes sans mesure (jamais remplacées par 0)."""
    vals = sorted(v for v in values if isinstance(v, (int, float)) and not isinstance(v, bool))
    missing = sum(1 for v in values if not (isinstance(v, (int, float)) and not isinstance(v, bool)))
    if not vals:
        return {'n': 0, 'n_missing': missing, 'median': None, 'p90': None, 'max': None, 'total': None}
    p90 = vals[min(len(vals) - 1, int(round(0.9 * (len(vals) - 1))))]
    return {'n': len(vals), 'n_missing': missing, 'median': round(statistics.median(vals), 3), 'p90': round(p90, 3),
            'max': round(vals[-1], 3), 'total': round(sum(vals), 3)}


def summarize(recs: list[dict], window: int) -> dict:
    count = collections.Counter
    return {
        'window': {'max_requests': window, 'requests': len(recs),
                   'from': recs[0]['ts'] if recs else None, 'to': recs[-1]['ts'] if recs else None},
        'by_outcome': dict(count(r['outcome'] for r in recs)),
        'by_status': dict(count(r['status'] or f"http_{r['http_status']}" for r in recs)),
        'by_failure': dict(count(r['failure'] for r in recs if r['failure'])),
        'by_route': dict(count(r['route'] or 'none' for r in recs)),
        'provider_errors': {
            'requests_failed_by_provider': sum(1 for r in recs if r['status'] == 'provider_error'),
            'requests_with_provider_call_errors': sum(1 for r in recs if (r['provider_call_errors'] or 0) > 0),
            'provider_call_errors_total': sum(r['provider_call_errors'] or 0 for r in recs),
            'requests_rate_limited': sum(1 for r in recs if r['rate_limited']),
            'requests_with_unknown_call_errors': sum(1 for r in recs if r['provider_call_errors'] is None)},
        'degraded': {'requests': sum(1 for r in recs if r['degraded']),
                     'by_error_kind': dict(count(r['degraded_error_kind'] for r in recs if r['degraded']))},
        'latency_s': {'total': _dist([r['total_s'] for r in recs]),
                      'handler': _dist([r['handler_s'] for r in recs]),
                      **{k: _dist([r[k] for r in recs if r['workflow_ran']]) for k in STAGES}},
        'provider_calls': _dist([r['provider_calls'] for r in recs]),
        'mcp_calls': _dist([r['mcp_calls'] for r in recs]),
        'tokens': {'prompt': _dist([r['prompt_tokens'] for r in recs]),
                   'completion': _dist([r['completion_tokens'] for r in recs]),
                   'scope': 'last generation round only (provider-reported usage); planner usage is not recorded'},
        'definitions': DEFINITIONS,
    }


DEFINITIONS = {
    'outcome': 'ok = valid result (answered, clarification, insufficient evidence, draft, unknown equipment); '
               'refused = 401/403/404 or role/access refusal; rejected = invalid or not processable request '
               '(422, 409 stale version, 503 busy); failed = no valid result (provider/validation/retrieval errors, '
               '5xx).',
    'failure': 'typed reason: provider error kind (rate_limit, unavailable, auth, config, request), final status, or '
               'the API error code (unauthenticated, forbidden, unknown_document, busy, ...). Never message text.',
    'provider_calls': 'provider inference calls of the whole request (planner + every generation attempt, failed '
                      'attempts included); 0 when the request was refused before the workflow; missing when a '
                      'request failed inside the workflow without a final state.',
    'latency': 'total = workflow wall time; handler = whole /query handler (auth excluded); stages from the workflow '
               'trace, only for requests that ran the workflow; n_missing = requests without that measurement.',
    'tokens': 'only provider-reported usage of the final generation round; missing when not reported '
              '(deterministic answers, planner-only requests, refusals, providers without usage).',
    'degraded': 'Task 6.3 mode: optional 2nd round failed (rate_limit/unavailable), round-1 result kept.',
}


def outcome_of(http_status: int, status: str | None, failure: str | None = None) -> str:
    if http_status in (401, 403, 404) or status in REFUSAL_STATUSES:
        return 'refused'
    if http_status in (409, 422) or (http_status == 503 and failure == 'busy'):
        return 'rejected'
    if http_status >= 400:
        return 'failed'
    return 'ok' if status in SUCCESS_STATUSES else 'failed'


def from_final(final: dict | None) -> dict:
    """Champs dérivés de l'état final du graphe (sans texte : comptes, types, durées)."""
    if not final:
        return {}
    calls = list(final.get('calls') or [])
    res = final.get('result') or {}
    gen_calls = [c for c in res.get('calls') or [] if 'error' not in c]
    prompt = [c.get('prompt_tokens') for c in gen_calls]
    completion = [c.get('completion_tokens') for c in gen_calls]

    def tok(values):   # rapporté par le fournisseur pour TOUS les appels réussis du dernier tour, sinon inconnu
        return sum(values) if values and all(isinstance(v, int) for v in values) else None
    t = final.get('timings') or {}
    deg = final.get('degraded') or None
    last = next((c for c in reversed(calls) if c.get('provider')), {})
    errors = [c for c in calls if c.get('error_kind')]
    return {'status': final.get('status'), 'route': final.get('route'),
            'degraded': bool(deg), 'degraded_error_kind': (deg or {}).get('error_kind'),
            'deterministic': res.get('deterministic'), 'workflow_ran': True,
            'total_s': t.get('total_s'), **{k: t.get(k) for k in STAGES},
            'provider': res.get('provider') or last.get('provider'), 'model': res.get('model') or last.get('model'),
            'provider_calls': len(calls), 'provider_call_errors': len(errors),
            'rate_limited': any(c.get('error_kind') == 'rate_limit' for c in calls)
                            or res.get('error_kind') == 'rate_limit',
            'mcp_calls': len(final.get('mcp_calls') or []),
            'prompt_tokens': tok(prompt), 'completion_tokens': tok(completion),
            'tokens_scope': 'final_generation_round' if tok(prompt) is not None else None,
            'failure': None if final.get('status') in SUCCESS_STATUSES
            else (res.get('error_kind') or final.get('status'))}


MONITOR = OpsMonitor()
