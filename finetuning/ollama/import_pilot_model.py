"""Task 8.3: imports the Kaggle Q4_K_M export into Ollama as a SEPARATE experimental model.

- Model name: maintidoc-qwen3-pilot. The default model qwen3:1.7b is never changed (its digest is checked before
  and after).
- Prompt format: the Modelfile copies the TEMPLATE and PARAMETERs of the installed qwen3:1.7b, so MaintiDoc's
  think=false gives the same " /no_think" + empty <think></think> prompt as in training and as for qwen3:1.7b.
- Inputs (from Kaggle): finetuning/runs/pilot_01_export/{maintidoc-qwen3-pilot-Q4_K_M.gguf, SHA256SUMS,
  model_metadata.json}. Every hash is checked first.

Usage (PowerShell, from the project folder; Ollama running):
  .venv\\Scripts\\python finetuning\\ollama\\import_pilot_model.py --check     # checks only, creates nothing
  .venv\\Scripts\\python finetuning\\ollama\\import_pilot_model.py             # import, then verify
  .venv\\Scripts\\python finetuning\\ollama\\import_pilot_model.py --smoke     # + one validation question (P11)
"""
import argparse
import hashlib
import json
import shutil
import subprocess
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
EXPORT = ROOT / 'finetuning/runs/pilot_01_export'
GGUF = 'maintidoc-qwen3-pilot-Q4_K_M.gguf'
NAME, DEFAULT = 'maintidoc-qwen3-pilot', 'qwen3:1.7b'
SAVED_TEMPLATE = ROOT / 'finetuning/ollama/qwen3_1.7b_template.txt'
OLLAMA = 'http://127.0.0.1:11434'


def fail(msg):
    print('REFUSED:', msg)
    sys.exit(2)


def ollama(*args):
    r = subprocess.run(['ollama', *args], capture_output=True, text=True, encoding='utf-8')
    if r.returncode:
        fail(f'ollama {" ".join(args)}: {r.stderr.strip()}')
    return r.stdout


def api(path, body=None):
    req = urllib.request.Request(OLLAMA + path, json.dumps(body).encode() if body else None,
                                 {'Content-Type': 'application/json'})
    return json.loads(urllib.request.urlopen(req, timeout=1800).read())


def models():
    return {m['name']: m['digest'] for m in api('/api/tags')['models']}


def sha(path):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for block in iter(lambda: f.read(1 << 20), b''):
            h.update(block)
    return h.hexdigest()


def check_inputs():
    for name in (GGUF, 'SHA256SUMS', 'model_metadata.json'):
        if not (EXPORT / name).is_file():
            fail(f'{EXPORT / name} is missing. Download it from the Kaggle version (README_eval_export.md, step 7).')
    sums = dict(reversed(line.split('  ', 1)) for line in (EXPORT / 'SHA256SUMS').read_text().splitlines() if line)
    for name, digest in sums.items():
        if sha(EXPORT / name) != digest:
            fail(f'{name}: SHA-256 differs from SHA256SUMS (incomplete download?).')
    meta = json.loads((EXPORT / 'model_metadata.json').read_text(encoding='utf-8'))
    if not (meta.get('name') == NAME and meta.get('quantization') == 'llama-quantize Q4_K_M'
            and meta.get('gguf_checks') and all(meta['gguf_checks'].values())):
        fail('model_metadata.json does not describe a checked Q4_K_M export of maintidoc-qwen3-pilot.')
    print(f'OK   inputs: {GGUF} ({(EXPORT / GGUF).stat().st_size / 1e9:.2f} GB) and metadata match SHA256SUMS')
    return meta


def default_template():
    live = ollama('show', DEFAULT, '--template')
    if live != SAVED_TEMPLATE.read_text(encoding='utf-8'):
        fail(f'the template of {DEFAULT} differs from the one saved in Task 8.3; check before importing.')
    return live


def modelfile(template):
    params = [line.split(None, 1) for line in ollama('show', DEFAULT, '--parameters').splitlines() if line.strip()]
    lines = [f'FROM ./{GGUF}', f'TEMPLATE """{template.rstrip(chr(10))}"""']
    lines += [f'PARAMETER {k} {v}' for k, v in params]
    return '\n'.join(lines) + '\n'


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--check', action='store_true', help='check the inputs only')
    p.add_argument('--smoke', action='store_true', help='also ask one validation question (P11)')
    a = p.parse_args()
    meta = check_inputs()
    before = models()
    if DEFAULT not in before:
        fail(f'{DEFAULT} is not installed: nothing to copy the prompt template from.')
    template = default_template()
    free = shutil.disk_usage(Path.home()).free / 1e9
    need = (EXPORT / GGUF).stat().st_size / 1e9
    print(f'OK   {DEFAULT} present ({before[DEFAULT][:12]}), template identical to the saved copy; '
          f'free disk {free:.1f} GB, Ollama copies {need:.1f} GB')
    if free < need + 1:
        fail('not enough free disk space for Ollama to copy the model.')
    if a.check:
        print('Check only: nothing created.')
        return
    if any(n.split(':')[0] == NAME for n in before):
        fail(f'{NAME} already exists. Remove it yourself first if you really want to replace it (ollama rm {NAME}).')
    (EXPORT / 'Modelfile').write_text(modelfile(template), encoding='utf-8')
    subprocess.run(['ollama', 'create', NAME, '-f', str(EXPORT / 'Modelfile')], check=True, cwd=EXPORT)

    after = models()
    checks = {
        f'{DEFAULT} unchanged': after.get(DEFAULT) == before[DEFAULT],
        f'{NAME} created': any(n.split(':')[0] == NAME for n in after),
        'same template as qwen3:1.7b': ollama('show', NAME, '--template') == template,
        'same parameters as qwen3:1.7b': ollama('show', NAME, '--parameters') == ollama('show', DEFAULT, '--parameters'),
        'architecture qwen3': 'qwen3' in ollama('show', NAME),
    }
    for k, ok in checks.items():
        print(('PASS ' if ok else 'FAIL ') + k)
    if not all(checks.values()):
        sys.exit(1)
    if a.smoke:
        smoke(meta)


def smoke(meta):
    """One validation question through Ollama with MaintiDoc's own settings (think=false, JSON schema, T=0)."""
    sys.path[:0] = [str(ROOT), str(ROOT / 'finetuning/kaggle')]
    import generation
    import pilot_support as ps
    row = next(r for r in ps.load_jsonl(ROOT / 'finetuning/pilot/build_v3/sft/validation.jsonl') if r['id'] == 'P11')
    messages = [{'role': m['role'], 'content': m['content']} for m in row['messages'][:2]]
    schema = generation.output_schema(ps.evidence_ids(messages[1]['content']))
    r = api('/api/chat', {'model': NAME, 'messages': messages, 'format': schema, 'think': False, 'stream': False,
                          'options': {'num_ctx': generation.DEFAULT_NUM_CTX, 'num_predict': generation.DEFAULT_NUM_PREDICT,
                                      'temperature': 0}, 'keep_alive': '0s'})
    expected = generation.count_tokens(generation.load_tokenizer(NAME), messages)
    text = r['message']['content']
    score = ps.score_answer(text, messages[1]['content'])
    print(f"prompt tokens: Ollama {r.get('prompt_eval_count')} / local tokenizer {expected}")
    print('thinking text returned:', bool(r['message'].get('thinking')), '| answer:', text)
    print('automatic checks:', {k: score[k] for k in ('json_valid', 'structure_valid', 'citation_ids_valid', 'status')})
    print('This is one plumbing check, not a quality result.')


if __name__ == '__main__':
    main()
