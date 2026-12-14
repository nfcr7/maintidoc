"""Task 8.2: local checks of the Kaggle notebook and ZIP. No training, no GPU, no download, no training package.

Usage: .venv/Scripts/python.exe finetuning/scripts/verify_kaggle_package.py"""
import ast
import json
import os
import re
import sys
import tempfile
import zipfile
from pathlib import Path

os.environ['HF_HUB_OFFLINE'] = '1'
FT = Path(__file__).resolve().parents[1]
ROOT = FT.parent
sys.path[:0] = [str(FT / 'kaggle'), str(ROOT), str(FT / 'scripts')]
import nbformat
import build_kaggle_package as package
import generation
import pilot_support as ps

passed = failed = 0


def check(name, ok, detail=''):
    global passed, failed
    passed, failed = passed + bool(ok), failed + (not ok)
    print(('OK  ' if ok else 'FAIL'), name, detail)


def refused(fn):
    try:
        fn()
    except ps.PilotError as exc:
        return str(exc)
    return None


# --- Notebook ---
nb_path = FT / 'kaggle/train_pilot.ipynb'
nb = nbformat.read(nb_path, as_version=4)
nbformat.validate(nb)
code = [c.source for c in nb.cells if c.cell_type == 'code']
trees = [ast.parse(c) for c in code]
text = '\n'.join(code)
check('notebook: valid format, every code cell parses', len(code) == 13, f'{len(code)} code cells')
check('notebook: no saved output', all(not c.outputs and c.execution_count is None for c in nb.cells if c.cell_type == 'code'))
heads = [re.match(r'## (\d+)\.', c.source) for c in nb.cells[1:] if c.cell_type == 'markdown']
check('notebook: sections numbered 1 to 13, one explanation per code cell', [int(h[1]) for h in heads] == list(range(1, 14)))
imports = {(n.module if isinstance(n, ast.ImportFrom) else a.name).split('.')[0] for t in trees for n in ast.walk(t)
           if isinstance(n, (ast.Import, ast.ImportFrom)) for a in n.names}
allowed = {'os', 'sys', 'hashlib', 'json', 'zipfile', 'pathlib', 'pilot_support', 'subprocess', 'importlib', 'gc', 'math',
           'platform', 'time', 'torch', 'transformers', 'datasets', 'peft', 'trl', 'shutil'}
check('notebook: only allowed imports (no MaintiDoc backend or service)', imports <= allowed, str(sorted(imports - allowed)))
support = ast.parse((FT / 'kaggle/pilot_support.py').read_text(encoding='utf-8'))
support_imports = {(n.module if isinstance(n, ast.ImportFrom) else a.name) for n in ast.walk(support)
                   if isinstance(n, (ast.Import, ast.ImportFrom)) for a in n.names}
check('support file: standard library only', support_imports <= set(sys.stdlib_module_names), str(sorted(support_imports)))
check('notebook: default = smoke only, final test off', 'RUN_SMOKE = True' in code[0] and 'RUN_FULL = False' in code[0]
      and 'RUN_FINAL_TEST = False' in code[0])
md = '\n'.join(c.source for c in nb.cells if c.cell_type == 'markdown')
readme = (FT / 'kaggle/README.md').read_text(encoding='utf-8')
check('instructions: full pilot in the same session, new cell before section 10',
      'same session' in md and 'Do not run section 1 again' in md and 'Do **not** run section 1 again' in readme
      and 'again from the top' not in text + md + readme)
check('version: notebook, support file, README and data all say v3, none says v2',
      not re.search(r'pilot[-_ ]v2', text + md + readme + (FT / 'kaggle/pilot_support.py').read_text(encoding='utf-8'))
      and json.loads((package.BUILD / 'split_manifest.json').read_text(encoding='utf-8'))['version'] == 'pilot-v3')
check('notebook: test split loaded only in the guarded final cell', [i for i, c in enumerate(code) if '"test", splits' in c] == [11]
      and code[11].startswith('if RUN_FINAL_TEST:'))
check('notebook: no external reporting or push', 'report_to="none"' in text and 'push_to_hub=False' in text)
names = {'smoke': (4, 2, 1, 2), 'full': (18, 4, 3, 15)}
check('optimizer updates: smoke 2, full 15', all(ps.expected_updates(n, 1, a, e) == u for n, a, e, u in names.values()))

# --- ZIP ---
with zipfile.ZipFile(package.ZIP) as z:
    files = {i.filename: z.read(i) for i in z.infolist()}
check('ZIP: exactly the allowlist + manifest', set(files) == set(package.ALLOWLIST) | {'package_manifest.json'}, str(sorted(files)))
check('ZIP: contents equal the current source files', all(files[n] == p.read_bytes() for n, p in package.ALLOWLIST.items()))
check('ZIP: no PDF, database, executable, archive or .env (names and file signatures)',
      not any(re.search(r'\.(pdf|exe|db|sqlite3?|env|zip|bak|pyc|gguf|safetensors)$|roblox|backup|__pycache__', n, re.I) for n in files)
      and not any(d.startswith((b'%PDF', b'MZ', b'SQLite format', b'PK')) for d in files.values()))
blob = b'\n'.join(files.values()) + nb_path.read_bytes()
leaks = re.findall(rb'gsk_\w{8,}|hf_[A-Za-z0-9]{20,}|[A-Z_]*API_KEY|[Cc]:[\\/]+Users|[\w.+-]+@[\w-]+\.(?:com|fr|org)', blob)
check('ZIP and notebook: no key, e-mail or personal path', not leaks, str(leaks[:5]))

# --- Data, as the notebook reads them ---
expected = next(ast.literal_eval(n.value) for n in trees[1].body if isinstance(n, ast.Assign) and getattr(n.targets[0], 'id', '') == 'EXPECTED_HASHES')
with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    with zipfile.ZipFile(package.ZIP) as z:
        z.extractall(root)
    splits = ps.verify_package(root, expected)
    rows = {s: ps.load_split(root, s, splits) for s in ('train', 'validation')}
    check('data: hashes, splits and references accepted', [len(r) for r in rows.values()] == [18, 4])

    def tampered(name, change, rehash):
        path, original = root / name, (root / name).read_bytes()
        manifest = (root / 'package_manifest.json').read_bytes()
        path.write_bytes(change(original))
        if rehash:
            m = json.loads(manifest)
            m['files'][name] = ps.sha256_file(path)
            (root / 'package_manifest.json').write_text(json.dumps(m), encoding='utf-8')
        message = refused(lambda: ps.verify_package(root, expected))
        path.write_bytes(original)
        (root / 'package_manifest.json').write_bytes(manifest)
        return message

    for name, rehash in (('data/train.jsonl', False), ('data/train.jsonl', True), ('data/test.jsonl', True)):
        m = tampered(name, lambda b: b.replace(b'moteur', b'm0teur', 1), rehash)
        check(f"data: altered {name}{' with a forged manifest' if rehash else ''} refused", m, m or '')
    m = tampered('data/split_manifest.json', lambda b: b.replace(b'"KSB-JEUX"', b'"KSB-COUPLES"'), True)
    check('data: source group shared by train and test refused', m, m or '')

# --- Tokens and labels, with the tokenizer already in the local cache ---
tok = generation.load_tokenizer('qwen3:1.7b')
encoded = [(r, ps.encode_example(tok, r, 4096)) for s in rows.values() for r in s]
for r, e in encoded:
    ps.check_labels(tok, e['input_ids'] + [151643] * 5, e['labels'] + [-100] * 5, [1] * len(e['input_ids']) + [0] * 5,
                    r['messages'][2]['content'])
longest = max(encoded, key=lambda x: len(x[1]['input_ids']))
check('tokens: 22 examples encoded, labels cover only the answer and <|im_end|>', len(encoded) == 22,
      f"longest {longest[0]['id']} = {len(longest[1]['input_ids'])}")
check('tokens: prompt = production prompt + " /no_think"', all(
    e['prompt_tokens'] == generation.count_tokens(tok, [r['messages'][0], {**r['messages'][1], 'content': r['messages'][1]['content'] + ' /no_think'}])
    for r, e in encoded))
row, enc = longest
m = refused(lambda: ps.encode_example(tok, row, 3072))
check('tokens: too long is refused, not cut', m and 'Refusing' in m, m or '')
double = {**row, 'messages': [row['messages'][0], {'role': 'user', 'content': ps.render_prompt(tok, row['messages'])}, row['messages'][2]]}
m = refused(lambda: ps.encode_example(tok, double, 9999))
check('tokens: template applied twice is refused', m, m or '')
ids, lab, att, target = enc['input_ids'], enc['labels'], [1] * len(enc['input_ids']), row['messages'][2]['content']
bad = {'everything trained': (ids, ids, att), 'everything masked': (ids, [-100] * len(ids), att),
       'end token masked': (ids, lab[:-1] + [-100], att), 'padding trained': (ids + [151643], lab + [151643], att + [0])}
check('labels: 4 wrong maskings refused', all(refused(lambda: ps.check_labels(tok, i, l, a, target)) for i, l, a in bad.values()))

# --- Answer checks: same verdict as MaintiDoc's validator ---
units = lambda user: [{'unit_id': i, 'document_id': 'D', 'document_sha256': 'S', 'page': 1, 'extraction_method': 'native'} for i in ps.evidence_ids(user)]


def variants(ref):
    out = json.loads(ref)
    edit = lambda **k: json.dumps({**out, **k}, ensure_ascii=False)
    one = lambda **k: edit(claims=[{'text': 'Fait.', 'sources': ['X'], **k}])
    return [ref, ref[:-5], f'```json\n{ref}\n```', '[]', 'null', edit(status='ok'), edit(claims=None), edit(claims=[]),
            edit(claims=['x']), edit(missing_information=None), one(), one(sources=[]), one(sources='X'), one(sources=[1]),
            one(text='Fait ?'), one(text=''), edit(status='needs_clarification', clarification_question=' '),
            edit(status='insufficient_evidence', missing_information='')]


cases = differences = 0
for r, _ in encoded:
    user = r['messages'][1]['content']
    for answer in variants(r['messages'][2]['content']):
        s = ps.score_answer(answer, user)
        mine = s['structure_valid'] and s['citation_ids_valid'] is not False
        cases, differences = cases + 1, differences + (mine != (not generation.validate(answer, units(user), 'D', 'S')[1]))
check('answers: same verdict as generation.validate', not differences, f'{cases} answers, {differences} differences')
r = rows['train'][0]
s = ps.score_answer(json.dumps({'status': 'answered', 'claims': [{'text': 'Faux.', 'sources': ['P99-X']}],
                                'clarification_question': '', 'missing_information': ''}), r['messages'][1]['content'])
check('answers: JSON validity reported separately from citation validity', s['json_valid'] and s['structure_valid'] and s['citation_ids_valid'] is False)

print(f'\n{passed} passed, {failed} failed')
sys.exit(bool(failed))
