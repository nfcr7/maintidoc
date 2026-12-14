"""[TEST UNIQUEMENT — tâche 7.2] Backend avec transport Groq SIMULÉ + injection de pannes + encodeurs SIMULÉS.

Jamais dans l'image (exclu par .dockerignore), jamais dans le lancement normal : monté seulement par
docker-compose.test72.yml (projet isolé maintidoc_t72). Réutilise le transport simulé de la tâche 7.1
(mock_launch.py) et ajoute, pour vérifier les MÉTRIQUES opérationnelles (pas la qualité des réponses) :
- marqueurs de question (test) : [T72-PLAN-UNAVAILABLE] → planification en échec « unavailable » ;
  [T72-DEGRADE] → 1er tour insufficient_evidence puis 2e tour en échec « rate_limit » (mode dégradé 6.3) ;
  [T72-TOKENS] → usage fournisseur rapporté (1234 / 56) ; sinon usage NON rapporté (None) ;
- encodeurs texte/image simulés (sac de mots haché, 1024 / 512 dimensions) : aucun modèle chargé, mémoire réduite.
  La recherche Qdrant, le graphe, la validation des citations, l'authentification et les politiques restent réels.
"""
import hashlib
import json
import math
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))   # /app
sys.path.insert(0, str(Path(__file__).resolve().parent))

import mock_launch as base  # noqa: E402  (applique d'abord le transport simulé 7.1)
import generation  # noqa: E402
import planner  # noqa: E402
import retrieval  # noqa: E402

NO_USAGE = {'seconds': 0.0, 'prompt_tokens': None, 'completion_tokens': None, 'finish': 'stop'}
STATE = {'degrade_pending': False}


def _has(messages, marker):
    return any(marker in str(m.get('content', '')) for m in messages)


def fake_groq_72(messages, model, schema, **kw):
    if 'action' in schema['properties']:
        if _has(messages, '[T72-PLAN-UNAVAILABLE]'):
            raise generation.ProviderError('unavailable', '[TEST] fournisseur simulé indisponible')
        STATE['degrade_pending'] = False   # chaque requête commence par la planification
        raw, _ = base.fake_groq(messages, model, schema, **kw)
        if _has(messages, '[T72-DEGRADE]'):
            plan = json.loads(raw)
            plan['alternative_query'] = 'procédure secours contrôleur redondant basculement'
            raw = json.dumps(plan)
        return raw, dict(NO_USAGE)
    if _has(messages, '[T72-DEGRADE]'):
        # 1re génération de la requête → insufficient_evidence ; 2e (2e tour) → rate_limit
        if not STATE['degrade_pending']:
            STATE['degrade_pending'] = True
            return json.dumps({'status': 'insufficient_evidence', 'claims': [], 'clarification_question': '',
                               'missing_information': '[SIMULATION DE TEST] preuve insuffisante au 1er tour'}), dict(NO_USAGE)
        STATE['degrade_pending'] = False
        raise generation.ProviderError('rate_limit', '[TEST] limite de débit simulée (429)')
    raw, _ = base.fake_groq(messages, model, schema, **kw)
    if _has(messages, '[T72-TOKENS]'):
        return raw, {**NO_USAGE, 'prompt_tokens': 1234, 'completion_tokens': 56}
    return raw, dict(NO_USAGE)


class FakeTextEncoder:
    """[TEST] Sac de mots haché, normalisé (aucun modèle)."""

    @staticmethod
    def _v(text):
        v = [0.0] * 1024
        v[0] = 1e-3
        for w in re.findall(r'\w+', text.lower()):
            v[int(hashlib.md5(w.encode()).hexdigest(), 16) % 1024] += 1.0
        n = math.sqrt(sum(x * x for x in v))
        return [x / n for x in v]

    def get_query_embedding(self, q):
        return self._v(q)

    def get_text_embedding_batch(self, texts, **kw):
        return [self._v(t) for t in texts]


class FakeImageEncoder:
    def encode(self, items, normalize_embeddings=True, show_progress_bar=False, **kw):
        import numpy as np
        n = len(items) if isinstance(items, list) else 1
        out = np.full((n, 512), 1 / math.sqrt(512), dtype='float32')
        return out if isinstance(items, list) else out[0]


retrieval.load_text_encoder = FakeTextEncoder
retrieval.load_image_encoder = FakeImageEncoder
generation.answer.__kwdefaults__.update(call_groq=fake_groq_72)
planner.make_plan.__kwdefaults__.update(call_groq=fake_groq_72)

if __name__ == '__main__':
    print('[TEST UNIQUEMENT] Groq SIMULÉ avec pannes injectées ; encodeurs SIMULÉS ; aucun appel réseau Groq.',
          file=sys.stderr, flush=True)
    import uvicorn
    uvicorn.run('api:app', host='0.0.0.0', port=8000, workers=1)
