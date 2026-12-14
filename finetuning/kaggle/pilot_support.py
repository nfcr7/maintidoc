"""Support functions for train_pilot.ipynb (MaintiDoc pilot v3).

Standard library only: no torch, no MaintiDoc backend import, no network. The training and generation code is
in the notebook itself, where it can be read cell by cell.
"""
import csv
import hashlib
import json
import re
from pathlib import Path

IGNORE = -100                       # label value ignored by the loss
NO_THINK = ' /no_think'             # added by Ollama's template to the last user turn when think=False
STATUSES = ('answered', 'needs_clarification', 'insufficient_evidence')


class PilotError(RuntimeError):
    """Stops the notebook: the problem must be fixed, not skipped."""


def require(condition, message):
    if not condition:
        raise PilotError(message)


# --- Package and dataset checks ---

def sha256_file(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def load_jsonl(path):
    return [json.loads(line) for line in Path(path).read_text(encoding='utf-8').splitlines() if line.strip()]


def verify_package(root, expected_hashes):
    """Checks every packaged file and the split assignments. The frozen test file is only hashed, never parsed."""
    root = Path(root)
    manifest = json.loads((root / 'package_manifest.json').read_text(encoding='utf-8'))
    for name, digest in manifest['files'].items():
        require((root / name).is_file(), f'Missing file in the package: {name}')
        require(sha256_file(root / name) == digest, f'File altered since packaging: {name}')
    splits = json.loads((root / 'data/split_manifest.json').read_text(encoding='utf-8'))
    require(splits['version'] == 'pilot-v3' and splits['label'] == 'PILOT', 'This is not the PILOT v3 dataset.')
    for split, digest in expected_hashes.items():
        require(sha256_file(root / f'data/{split}.jsonl') == digest == splits['splits'][split]['file_sha256'],
                f'Hash mismatch for the {split} split.')
    ids = {s: set(v['ids']) for s, v in splits['splits'].items()}
    groups = {s: set(v['groups']) for s, v in splits['splits'].items()}
    for a, b in (('train', 'validation'), ('train', 'test'), ('validation', 'test')):
        require(not ids[a] & ids[b], f'The same example is in {a} and {b}.')
        require(not groups[a] & groups[b], f'The same source group is in {a} and {b}.')
    return splits


def load_split(root, split, splits):
    rows = load_jsonl(Path(root) / f'data/{split}.jsonl')
    require([r['id'] for r in rows] == splits['splits'][split]['ids'], f'Unexpected example IDs in {split}.')
    for r in rows:
        require([m['role'] for m in r['messages']] == ['system', 'user', 'assistant'], f"{r['id']}: unexpected roles")
        result = score_answer(r['messages'][2]['content'], r['messages'][1]['content'])
        require(result['structure_valid'] and result['citation_ids_valid'] is not False,
                f"{r['id']}: invalid reference answer: {result['errors']}")
    return rows


# --- Chat template, tokens and labels ---

def render_prompt(tokenizer, messages):
    """Prompt text in non-thinking mode, as Ollama builds it with think=False. The template is applied once."""
    system, user = messages[0], messages[1]
    chat = [{'role': 'system', 'content': system['content']},
            {'role': 'user', 'content': user['content'] + NO_THINK}]
    return tokenizer.apply_chat_template(chat, tokenize=False, add_generation_prompt=True, enable_thinking=False)


def encode_prompt(tokenizer, messages):
    return tokenizer(render_prompt(tokenizer, messages), add_special_tokens=False)['input_ids']


def encode_example(tokenizer, row, max_length):
    """Token IDs and labels of a full example. Only the JSON answer and <|im_end|> have a label."""
    messages, target = row['messages'], row['messages'][2]['content']
    prompt = render_prompt(tokenizer, messages)
    full = prompt + target + '<|im_end|>'
    chat = [messages[0], {'role': 'user', 'content': messages[1]['content'] + NO_THINK}, messages[2]]
    official = tokenizer.apply_chat_template(chat, tokenize=False, enable_thinking=False)
    require(official == full + '\n', f"{row['id']}: the text differs from the official Qwen chat template.")
    prompt_ids = tokenizer(prompt, add_special_tokens=False)['input_ids']
    input_ids = tokenizer(full, add_special_tokens=False)['input_ids']
    require(input_ids[:len(prompt_ids)] == prompt_ids, f"{row['id']}: the prompt is not an exact token prefix.")
    for token, count in (('<|im_start|>', 3), ('<|im_end|>', 3), ('<think>', 1), ('</think>', 1)):
        found = input_ids.count(tokenizer.convert_tokens_to_ids(token))
        require(found == count, f"{row['id']}: {found} × {token} instead of {count} (template applied twice?)")
    require(len(input_ids) <= max_length,
            f"{row['id']}: {len(input_ids)} tokens > {max_length}. Refusing to cut the answer.")
    labels = [IGNORE] * len(prompt_ids) + input_ids[len(prompt_ids):]
    return {'id': row['id'], 'input_ids': input_ids, 'labels': labels, 'prompt_tokens': len(prompt_ids)}


def check_labels(tokenizer, input_ids, labels, attention_mask, target):
    """Checks one row of a REAL batch: prompt and padding masked, complete answer + <|im_end|> trained."""
    used = [i for i, a in enumerate(attention_mask) if a]
    trained = [i for i, l in enumerate(labels) if l != IGNORE]
    require(trained, 'All labels are masked: nothing would be learned.')
    require(all(labels[i] == IGNORE for i, a in enumerate(attention_mask) if not a), 'Padding is not masked.')
    require(all(labels[i] == input_ids[i] for i in trained), 'A label differs from its input token.')
    require(trained == list(range(trained[0], used[-1] + 1)), 'Trained tokens are not one final block.')
    text = tokenizer.decode([input_ids[i] for i in trained])
    require(text == target + '<|im_end|>', 'Trained tokens are not exactly the answer and <|im_end|>.')
    masked = tokenizer.decode([input_ids[i] for i in used if i < trained[0]])
    require(masked.startswith('<|im_start|>system') and masked.endswith('<think>\n\n</think>\n\n'),
            'The masked part is not the whole prompt.')
    return {'tokens': len(used), 'masked_prompt': trained[0], 'trained': len(trained),
            'padding': len(attention_mask) - len(used), 'masked_end': masked[-60:], 'trained_start': text[:60],
            'trained_end': text[-40:]}


def expected_updates(examples, batch_size, accumulation, epochs):
    """Optimizer updates: the last, smaller group of an epoch also makes one update."""
    batches = -(-examples // batch_size)
    return -(-batches // accumulation) * epochs


# --- Automatic checks of an answer (same rules as generation.validate in MaintiDoc) ---

def evidence_ids(user_content):
    """IDs of the evidence units really given to the model, read from the prompt's envelope."""
    block = re.search(r'<donnees_non_fiables id="([0-9a-f]+)">\n(.*?)\n</donnees_non_fiables id="\1">',
                      user_content, re.S)
    require(block, 'Evidence envelope not found in the prompt.')
    units = [json.loads(line) for line in block.group(2).splitlines()]
    return [u['id'] for u in units if 'id' in u]


def score_answer(text, user_content):
    """Automatic checks ONLY. A valid citation ID does not show that the evidence supports the claim."""
    r = {'json_valid': False, 'structure_valid': False, 'citation_ids_valid': None, 'status': None, 'claims': None,
         'errors': []}
    try:
        out = json.loads(text)
    except json.JSONDecodeError as exc:
        r['errors'].append(f'invalid JSON: {exc}')
        return r
    r['json_valid'] = True
    if not isinstance(out, dict):
        r['errors'].append('structure: JSON object expected')
        return r
    r['status'] = out.get('status')
    claims, errors = out.get('claims'), []
    clar, missing = out.get('clarification_question', ''), out.get('missing_information', '')
    if r['status'] not in STATUSES:
        errors.append(f"structure: unknown status {r['status']!r}")
    if not isinstance(clar, str) or not isinstance(missing, str):
        errors.append('structure: clarification_question / missing_information must be text')
        clar = missing = 'x'
    if not isinstance(claims, list):
        r['errors'] = errors + ['structure: "claims" must be a list']
        return r
    r['claims'] = len(claims)
    if r['status'] == 'answered' and not claims:
        errors.append('structure: answered without any claim')
    if r['status'] == 'needs_clarification' and not clar.strip():
        errors.append('structure: needs_clarification without a question')
    if r['status'] == 'insufficient_evidence' and not missing.strip():
        errors.append('structure: insufficient_evidence without the missing information')
    known, citation_errors = set(evidence_ids(user_content)), []
    for n, c in enumerate(claims, 1):
        if not isinstance(c, dict) or not isinstance(c.get('text'), str) or not c['text'].strip():
            errors.append(f'structure: claim {n} has no text')
            continue
        if c['text'].strip().endswith('?'):
            errors.append(f'structure: claim {n} is a question')
        sources = c.get('sources')
        if not isinstance(sources, list) or not all(isinstance(s, str) for s in sources):
            errors.append(f'structure: claim {n} has malformed sources')
            continue
        if not sources:
            citation_errors.append(f'citation: claim {n} has no source')
        unknown = [s for s in sources if s not in known]
        if unknown:
            citation_errors.append(f'citation: claim {n} uses unknown IDs {unknown}')
    r['structure_valid'] = not errors
    if claims:                      # no claim: nothing to check, so "not applicable", not "valid"
        r['citation_ids_valid'] = not citation_errors and not any('sources' in e or 'no text' in e for e in errors)
    r['errors'] = errors + citation_errors
    return r


# --- Comparison exports ---

HUMAN_COLUMNS = ('human_factual_support', 'human_completeness', 'human_clarification_or_abstention', 'human_notes')


def compare(rows, outputs):
    """outputs: {'base': [...], 'adapter': [...]}, each a list of {'id', 'text', 'finish', 'new_tokens'}."""
    table = []
    for row in rows:
        user = row['messages'][1]['content']
        reference = row['messages'][2]['content']
        for model, answers in outputs.items():
            a = next(x for x in answers if x['id'] == row['id'])
            s = score_answer(a['text'], user)
            table.append({'id': row['id'], 'model': model, 'finish': a['finish'], 'new_tokens': a['new_tokens'],
                          'json_valid': s['json_valid'], 'structure_valid': s['structure_valid'],
                          'citation_ids_valid': s['citation_ids_valid'], 'status': s['status'],
                          'reference_status': json.loads(reference)['status'], 'errors': ' | '.join(s['errors']),
                          **dict.fromkeys(HUMAN_COLUMNS, ''), 'answer': a['text'], 'reference': reference,
                          'prompt': user})
    return table


def summary_lines(table):
    lines = []
    for model in dict.fromkeys(t['model'] for t in table):
        rows = [t for t in table if t['model'] == model]
        cited = [t for t in rows if t['citation_ids_valid'] is not None]
        lines += [f'[{model}] {len(rows)} answers',
                  f"  valid JSON ................ {sum(t['json_valid'] for t in rows)}/{len(rows)}",
                  f"  valid answer structure .... {sum(t['structure_valid'] for t in rows)}/{len(rows)}",
                  f"  valid citation IDs ........ {sum(t['citation_ids_valid'] for t in cited)}/{len(cited)}"
                  ' (answers with at least one claim)',
                  f"  stopped at token limit .... {sum(t['finish'] != 'stop' for t in rows)}/{len(rows)}",
                  f"  same status as reference .. {sum(t['status'] == t['reference_status'] for t in rows)}/{len(rows)}"
                  ' (a hint, not a judgement)',
                  '  factual support, completeness, appropriate clarification/abstention: HUMAN REVIEW NEEDED']
    return lines


def export(table, folder, name):
    """Writes <name>.jsonl, <name>.csv (to fill in) and <name>.md (to read side by side)."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f'{name}.jsonl').write_text(''.join(json.dumps(t, ensure_ascii=False) + '\n' for t in table),
                                          encoding='utf-8')
    with open(folder / f'{name}.csv', 'w', encoding='utf-8-sig', newline='') as f:
        writer = csv.DictWriter(f, fieldnames=list(table[0]))
        writer.writeheader()
        writer.writerows(table)
    md = [f'# {name}: answers for human review', '', '```text', *summary_lines(table), '```', '',
          'Automatic checks do not judge the facts. Compare each answer with the evidence below.', '']
    for ident in dict.fromkeys(t['id'] for t in table):
        rows = [t for t in table if t['id'] == ident]
        md += [f'## {ident}', '', '~~~~text', rows[0]['prompt'], '~~~~', '', '**Reference**', '', '~~~~json',
               rows[0]['reference'], '~~~~', '']
        for t in rows:
            md += [f"**{t['model']}** (JSON {t['json_valid']}, citation IDs {t['citation_ids_valid']}, "
                   f"finish {t['finish']})", '', '~~~~json', t['answer'], '~~~~', '',
                   '- Factual support: ', '- Completeness: ', '- Clarification / abstention: ', '']
    (folder / f'{name}.md').write_text('\n'.join(md), encoding='utf-8')
