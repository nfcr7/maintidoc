"""[TEST UNIQUEMENT — tâche 7.1] Lance le backend avec un transport Groq SIMULÉ.

Jamais dans l'image (exclu par .dockerignore), jamais dans le lancement normal : monté seulement par
docker-compose.test.yml (projet isolé maintidoc_test). Le quota Groq étant contraint, la planification et la
génération sont simulées ; TOUT le reste est réel : FastAPI, authentification, politiques, Qdrant, BGE-M3/CLIP,
graphe, validation des citations, figures, MCP, brouillons et approbation, téléversement, OCR.
Les réponses simulées sont étiquetées « [SIMULATION DE TEST] » : elles ne mesurent pas la qualité des réponses.
"""
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))   # /app (code de l'image)

import generation  # noqa: E402
import planner  # noqa: E402

EQ_RE = re.compile(r'DEMO-EQ-[A-Z0-9-]+')
META = {'seconds': 0.0, 'prompt_tokens': 0, 'completion_tokens': 0, 'finish': 'stop'}
CALLS = {'plan': 0, 'generate': 0}


def _plan(question):
    q = planner.user_text(question)
    eq = (EQ_RE.findall(q) or [''])[0]
    base = {'action': 'search', 'tool': 'multimodal' if 'figure' in q.lower() else 'text', 'search_query': q,
            'visual_query': q if 'figure' in q.lower() else '', 'alternative_query': '', 'clarification_question': '',
            'maintenance_tools': [], 'equipment_id': '', 'ticket_status': 'open', 'also_needs_manual': False,
            'ticket_title': '', 'ticket_description': '', 'operational_request': '', 'clarification_reason': 'none',
            'unresolved_reference': ''}
    low = q.lower()
    if eq and 'ticket' in low and ('crée' in low or 'créer' in low):
        words = q.split(':', 1)[-1].strip()   # mots de l'utilisateur (garde d'ancrage réelle du planner)
        base.update(action='ticket_draft', search_query='', equipment_id=eq, operational_request=q,
                    ticket_title=words[:120], ticket_description=words)
    elif eq:
        base.update(action='maintenance_lookup', search_query='', equipment_id=eq, operational_request=q,
                    maintenance_tools=['list_equipment_tickets' if 'ticket' in low else 'get_equipment_history'])
    return base


def fake_groq(messages, model, schema, *, key, transport=None, max_completion=None, schema_name=None):
    if 'action' in schema['properties']:
        CALLS['plan'] += 1
        question = messages[-1]['content']
        m = re.search(r'QUESTION[^:]*:\s*(.*)', question, re.S)
        return json.dumps(_plan(m.group(1).strip() if m else question)), dict(META)
    CALLS['generate'] += 1
    enum = schema['properties']['claims']['items']['properties']['sources']['items']['enum']
    return json.dumps({'status': 'answered', 'claims': [{'text': '[SIMULATION DE TEST] réponse non générée par un '
                                                                 'modèle ; cite la première unité transmise.',
                                                         'sources': [enum[0]]}],
                       'clarification_question': '', 'missing_information': ''}), dict(META)


def no_check(*a, **k):
    return None


generation.answer.__kwdefaults__.update(call_groq=fake_groq, check_groq_model=no_check)
planner.make_plan.__kwdefaults__.update(call_groq=fake_groq, check_groq_model=no_check)

if __name__ == '__main__':
    print('[TEST UNIQUEMENT] transport Groq SIMULÉ (planification et génération) ; aucun appel réseau Groq.',
          file=sys.stderr, flush=True)
    import uvicorn
    uvicorn.run('api:app', host='0.0.0.0', port=8000, workers=1)
