"""MaintiDoc — tâches 8.1/8.1b : construction du jeu pilote SFT (version 3) à partir de finetuning/pilot/pilot_spec_v3.py.

Réutilise le code de PRODUCTION sans le modifier : generation.build_units (unités citables), generation.build_messages
(prompt système + message utilisateur exacts), generation.validate (schéma, ID, provenance), generation.count_tokens
(tokenizer Qwen3 local, gabarit de chat sans réflexion). Seul l'identifiant aléatoire des balises de données est
rendu déterministe (dérivé de l'ID d'exemple) pour un jeu reproductible.

Texte : exactement celui de extraction.extract_pdf (partagé avec l'ingestion), sans nettoyage propre au pilote ; un pied de
page injecté reste donc visible, comme en production.
Versions 1 (build/, extracted/, pilot_spec.py) et 2 (build_v2/, pilot_spec_v2.py) : conservées, jamais réécrites par ce
script. La version 3 utilise les mêmes extractions que la version 2 (extracted_v2/).
Sorties (finetuning/pilot/build_v3/) : pilot_examples.jsonl (enregistrements complets), sft/<split>.jsonl
(format conversationnel TRL {"messages": [...]}) et split_manifest.json (test gelé : empreinte SHA-256).

Usage : .venv\\Scripts\\python finetuning\\scripts\\build_pilot.py
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'finetuning' / 'pilot'))
os.environ.setdefault('HF_HUB_OFFLINE', '1')
import generation  # noqa: E402
import pilot_spec_v3 as pilot_spec  # noqa: E402

EXTRACTED = ROOT / 'finetuning' / 'extracted_v2'
OUT = ROOT / 'finetuning' / 'pilot' / 'build_v3'
V1 = ROOT / 'finetuning' / 'pilot' / 'build'      # version 1 : lecture seule
V2 = ROOT / 'finetuning' / 'pilot' / 'build_v2'   # version 2 : lecture seule
OLLAMA_MODEL = 'qwen3:1.7b'      # modèle local configuré (generation.DEFAULT_MODEL)
PROMPT_BUDGET = generation.DEFAULT_NUM_CTX - generation.DEFAULT_NUM_PREDICT - generation.TEMPLATE_MARGIN
APOS = str.maketrans({'’': "'", ' ': ' ', ' ': ' '})
NUM = re.compile(r'\d+(?:[.,]\d+)*')


def norm(text: str) -> str:
    return ' '.join(str(text).translate(APOS).split())


def load_doc(key: str) -> dict:
    d = EXTRACTED / key
    summary = json.loads((d / 'summary.json').read_text(encoding='utf-8'))
    pages = {json.loads(l)['page']: json.loads(l) for l in open(d / 'pages.jsonl', encoding='utf-8')}
    tables = {json.loads(l)['id']: json.loads(l) for l in open(d / 'tables.jsonl', encoding='utf-8')}
    return {'summary': summary, 'pages': pages, 'tables': tables}


def source_text(doc: dict, page: int) -> str:
    return doc['pages'][page]['text']


def anchor_re(anchor: str) -> str:
    return r'\s*'.join(re.escape(w.translate(APOS)) for w in anchor.split())


def slice_text(text: str, start: str, end: str) -> tuple[str, int]:
    t = text.translate(APOS)    # même longueur que le texte d'origine (remplacements 1 → 1 caractère)
    m = re.search(anchor_re(start), t)
    if not m:
        raise ValueError(f'ancre de début introuvable : {start!r}')
    e = re.search(anchor_re(end), t[m.start():])
    if not e:
        raise ValueError(f'ancre de fin introuvable : {end!r}')
    return text[m.start(): m.start() + e.end()], m.start()


def build_example(ex: dict, docs: dict, chunk_registry: dict, tokenizer) -> dict:
    doc = docs[ex['doc']]
    sha = doc['summary']['sha256']
    evidence, provenance = [], []
    for seg in ex['segments']:
        if 'table' in seg:
            t = doc['tables'][seg['table']]
            idx = list(range(len(t['data_rows']))) if seg['rows'] is None else seg['rows']
            rows = [t['data_rows'][i] for i in idx]
            content = '\n'.join(' | '.join(r) for r in [t['header']] + rows)
            cid = f"{t['id']}-C00"
            evidence.append({'id': cid, 'page': t['page'], 'type': 'tableau', 'content': content,
                             'element_id': t['id'], 'table_has_header': t['header'] is not None})
            provenance.append({'chunk_id': cid, 'page': t['page'], 'kind': 'table', 'table_id': t['id'],
                               'row_indices': idx, 'extraction': 'pymupdf find_tables (extraction.extract_pdf)'})
        else:
            text, offset = slice_text(source_text(doc, seg['page']), seg['start'], seg['end'])
            key = (ex['doc'], seg['page'], offset)
            if key not in chunk_registry:
                n = sum(1 for k in chunk_registry if k[:2] == key[:2])
                chunk_registry[key] = f"P{seg['page']:02d}-TEXT-C{n:02d}"
            cid = chunk_registry[key]
            evidence.append({'id': cid, 'page': seg['page'], 'type': 'texte', 'content': text,
                             'element_id': f"P{seg['page']:02d}-TEXT"})
            provenance.append({'chunk_id': cid, 'page': seg['page'], 'kind': 'text',
                               'char_start': offset, 'char_end': offset + len(text),
                               'extraction': 'extraction.extract_pdf (page_text)',
                               'text_layout': doc['pages'][seg['page']]['text_layout']})
    for e in evidence:
        e.update(document_id=ex['doc'], document_sha256=sha, extraction_method='native', text_rank=None)
    units = generation.build_units(evidence)
    by_text = [(u['unit_id'], norm(u['text']) + ' ' + norm(u.get('header') or '')) for u in units]
    claims, checks = [], []
    for c in ex['target']['claims']:
        sources = []
        for q in c['cite']:
            hits = [uid for uid, txt in by_text if norm(q) in txt]
            if len(hits) != 1:
                raise ValueError(f"{ex['id']} : citation {q!r} trouvée dans {len(hits)} unité(s) : {hits}")
            sources += [h for h in hits if h not in sources]
        cited = ' '.join(txt for uid, txt in by_text if uid in sources)
        missing_nums = [n for n in NUM.findall(c['text']) if n not in cited]
        checks.append({'claim': c['text'][:60], 'numbers_not_in_cited_units': missing_nums})
        claims.append({'text': c['text'], 'sources': sources})
    target = {'status': ex['target']['status'], 'claims': claims,
              'clarification_question': ex['target']['clarification_question'],
              'missing_information': ex['target']['missing_information']}
    raw = json.dumps(target, ensure_ascii=False)
    validated, errors = generation.validate(raw, units, ex['doc'], sha)
    if errors:
        raise ValueError(f"{ex['id']} : validation de production : {errors}")
    nonce = hashlib.sha256(ex['id'].encode()).hexdigest()[:16]
    generation.secrets.token_hex = lambda n=8: nonce[:2 * n]
    messages = generation.build_messages(ex['question'], units)
    prompt_tokens = generation.count_tokens(tokenizer, messages)
    target_tokens = len(tokenizer(raw, add_special_tokens=False)['input_ids'])
    return {
        'id': ex['id'], 'family': doc['summary']['family'], 'document_id': ex['doc'], 'document_sha256': sha,
        'group': ex['group'], 'kind': ex['kind'], 'question': ex['question'],
        'evidence_units': [{'unit_id': u['unit_id'], 'page': u['page'], 'type': u['type'], 'text': u['text'],
                            'table_header': u.get('header')} for u in units],
        'target': target,
        'messages': messages + [{'role': 'assistant', 'content': raw}],
        'provenance': provenance,
        'auto_checks': {'production_validate': 'ok', 'claim_number_check': checks,
                        'prompt_tokens': prompt_tokens, 'prompt_budget': PROMPT_BUDGET,
                        'target_tokens': target_tokens, 'num_predict': generation.DEFAULT_NUM_PREDICT},
    }


def main() -> int:
    from transformers import AutoTokenizer  # noqa: F401  (chargé par generation.load_tokenizer, cache local)
    tokenizer = generation.load_tokenizer(OLLAMA_MODEL)
    docs = {k: load_doc(k) for k in {e['doc'] for e in pilot_spec.EXAMPLES}}
    registry, records = {}, []
    for ex in pilot_spec.EXAMPLES:
        records.append(build_example(ex, docs, registry, tokenizer))
    split_of = {g: s for s, groups in pilot_spec.SPLITS.items() for g in groups}
    for r in records:
        r['split'] = split_of[r['group']]
    (OUT / 'sft').mkdir(parents=True, exist_ok=True)
    with open(OUT / 'pilot_examples.jsonl', 'w', encoding='utf-8') as f:
        for r in records:
            f.write(json.dumps(r, ensure_ascii=False) + '\n')
    manifest = {'version': 'pilot-v3', 'label': 'PILOT',
                'changes_from_v2': 'M02 (train) : sources complétées pour deux affirmations ; textes, validation, test et '
                                   'partitions inchangés',
                'purpose': 'essai technique de l’entraînement (smoke test), pas une preuve de gain de qualité',
                'built_from': 'finetuning/pilot/pilot_spec_v3.py', 'system_prompt_sha256':
                hashlib.sha256(generation.SYSTEM_PROMPT.encode()).hexdigest(),
                'tokenizer': generation.TOKENIZERS['qwen3:'], 'ollama_model': OLLAMA_MODEL,
                'extractor': {k: d['summary']['extractor'] + ' ' + d['summary']['text_layout_rule']
                              for k, d in sorted(docs.items())}, 'splits': {}}
    for split in ('train', 'validation', 'test'):
        rows = [r for r in records if r['split'] == split]
        lines = [json.dumps({'id': r['id'], 'messages': r['messages']}, ensure_ascii=False) for r in rows]
        data = ('\n'.join(lines) + '\n').encode('utf-8')
        (OUT / 'sft' / f'{split}.jsonl').write_bytes(data)
        manifest['splits'][split] = {
            'groups': pilot_spec.SPLITS[split], 'ids': [r['id'] for r in rows], 'examples': len(rows),
            'by_family': {f: sum(1 for r in rows if r['family'] == f) for f in sorted({r['family'] for r in records})},
            'by_kind': {k: sum(1 for r in rows if r['kind'] == k) for k in sorted({r['kind'] for r in records})},
            'by_status': {s: sum(1 for r in rows if r['target']['status'] == s) for s in generation.STATUSES},
            'file_sha256': hashlib.sha256(data).hexdigest()}
    manifest['splits']['test']['frozen'] = True
    v1_hash = json.loads((V1 / 'split_manifest.json').read_text(encoding='utf-8'))['splits']['test']['file_sha256']
    manifest['splits']['test']['supersedes'] = {
        'version': 'pilot-v1', 'file': 'finetuning/pilot/build/sft/test.jsonl', 'file_sha256': v1_hash,
        'reason': 'prompt de production et extraction partagée modifiés (tâche 8.1b) ; P10 : contexte source rétabli. '
                  'Aucun modèle exécuté sur le test ; mêmes groupes et mêmes ID.'}
    manifest['splits']['test']['note'] = ('Gelé : ne pas utiliser pour choisir hyperparamètres, prompts ou exemples ; '
                                          'évaluation finale seulement.')
    (OUT / 'split_manifest.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=1), encoding='utf-8')
    for r in records:
        bad = [c for c in r['auto_checks']['claim_number_check'] if c['numbers_not_in_cited_units']]
        print(f"{r['id']} {r['split']:<10} {r['kind']:<13} {r['target']['status']:<22} units={len(r['evidence_units']):>2} "
              f"prompt={r['auto_checks']['prompt_tokens']:>4} target={r['auto_checks']['target_tokens']:>3}"
              + (f'  NOMBRES À VÉRIFIER {bad}' if bad else ''))
    print(json.dumps({s: {k: v for k, v in m.items() if k in ('examples', 'by_family', 'by_status')}
                      for s, m in manifest['splits'].items()}, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    sys.exit(main())
