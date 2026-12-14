"""SYNTHÉTIQUE — hors banc d'essai figé (jamais mélangé au score des 16 cas).

Contrôle unique de la garde d'ambiguïté de tableau avec un tableau FICTIF (valeurs et identifiants absents du
manuel), à travers la vraie generation.answer et les VRAIS réglages (Groq configuré). Si la garde se déclenche,
aucun appel fournisseur n'a lieu ; sinon l'appel éventuel est compté et enregistré.
Usage : .venv\Scripts\python eval\task_6_4\synthetic_ambiguity.py
"""
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
import generation as g  # noqa: E402

TABLE = ('Repère | Couleur du témoin | Interprétation | Action prévue\n'
         'PX-7 | Bleu clignotant | Filtre colmaté | Remplacer la cartouche F3\n'
         'PX-9 | Bleu clignotant | Pression basse | Contrôler la vanne V12\n'
         'QZ-11 | Vert | Fonctionnement nominal | Aucune\n'
         'QZ-14 | Bleu clignotant | Sonde déconnectée | Rebrancher la sonde S4')
EVIDENCE = [{'id': 'P04-TAB01-C00', 'page': 4, 'type': 'tableau', 'content': TABLE, 'element_id': 'P04-TAB01',
             'document_id': 'SYNTH-PUMP-DOC', 'document_sha256': '0' * 64, 'text_rank': 1,
             'extraction_method': 'native', 'table_has_header': True}]
QUESTION = 'Que veut dire le témoin bleu clignotant de la pompe ? Quelle interprétation ?'

res = g.answer(QUESTION, EVIDENCE, [], 'SYNTH-PUMP-DOC', '0' * 64, provider='groq')
out = {'label': 'SYNTHETIC — not part of the frozen benchmark', 'run_at': datetime.now(timezone.utc).isoformat(
    timespec='seconds'), 'question': QUESTION, 'status': res['status'], 'deterministic': res['deterministic'],
    'provider_calls': len(res['calls']),
    'clarification_question': (res['answer'] or {}).get('clarification_question'),
    'claims': [{'text': c['text'], 'sources': [s['unit_id'] for s in c['sources']]}
               for c in (res['answer'] or {}).get('claims', [])]}
path = Path(__file__).with_name('synthetic_ambiguity_result.json')
path.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding='utf-8')
print(json.dumps(out, ensure_ascii=False, indent=1))
