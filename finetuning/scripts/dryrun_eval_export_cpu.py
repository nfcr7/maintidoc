"""Task 8.3: runs the cells of eval_export_pilot.ipynb on CPU with a tiny RANDOM Qwen3 model and a random adapter.

What is real here: package and hash checks, adapter loading, generation code, merge and its checks, saving with the
original tokenizer files, the pinned llama.cpp converter (F16 GGUF) and the GGUF metadata reader.
What is NOT tested: Kaggle, GPU, real weights, pip installation (section 3), git/download of the tools (section 4),
llama-quantize (the F16 file is copied instead) and llama-server (its HTTP answers are simulated).
The frozen test is never opened: validation rows plus 3 training rows stand in for the 7 test rows.

Usage: python dryrun_eval_export_cpu.py <peft packages> <empty work folder> <Qwen3 tokenizer folder>
                                        <converter deps folder> <llama.cpp checkout at b13171>
"""
import hashlib
import io
import json
import re
import shutil
import sys
import zipfile
from pathlib import Path

packages, work, tok_dir, conv_deps, repo = (Path(a).resolve() for a in sys.argv[1:6])
sys.path.insert(0, str(packages))
FT = Path(__file__).resolve().parents[1]
for d in ('input', 'working', 'temp', 'tmp'):
    (work / d).mkdir(parents=True, exist_ok=True)
with zipfile.ZipFile(FT / 'kaggle/dist/maintidoc_pilot_v3_kaggle.zip') as z:
    z.extractall(work / 'input/pilot')

nb = json.loads((FT / 'kaggle/eval_export_pilot.ipynb').read_text(encoding='utf-8'))
cells = [''.join(c['source']) for c in nb['cells'] if c['cell_type'] == 'code']
assert len(cells) == 14, len(cells)
w = work.as_posix()
ns = {'__name__': 'notebook'}


def run(code):
    code = (code.replace('/kaggle/input', f'{w}/input').replace('/kaggle/working', f'{w}/working')
            .replace('/kaggle/temp', f'{w}/temp').replace('"/tmp/', f'"{w}/tmp/'))
    exec(compile(code, 'cell', 'exec'), ns)


run(cells[0])

import torch
from peft import LoraConfig, get_peft_model
from transformers import AutoTokenizer, Qwen3Config, Qwen3ForCausalLM

# Tiny random model (k-quant friendly sizes) and a random, non-zero adapter with the run's LoRA settings.
RUN = FT / 'runs/pilot_01'
record = json.loads((RUN / 'full/run_record.json').read_text(encoding='utf-8'))
tiny, fake = work / 'tiny', work / 'input/adapter'
torch.manual_seed(0)
Qwen3ForCausalLM(Qwen3Config(vocab_size=151936, hidden_size=256, intermediate_size=512, num_hidden_layers=2,
                             num_attention_heads=4, num_key_value_heads=2, head_dim=64, max_position_embeddings=40960,
                             tie_word_embeddings=True, eos_token_id=151645, bos_token_id=151643)).save_pretrained(tiny)
peft_model = get_peft_model(Qwen3ForCausalLM.from_pretrained(tiny), LoraConfig(**record['lora']))
with torch.no_grad():
    for n, p in peft_model.named_parameters():
        if 'lora_B' in n:
            p.add_(torch.randn_like(p) * 0.05)
peft_model.save_pretrained(fake / 'full/adapter')
for name in ('base_validation.json', 'comparison/validation_conditions.json'):
    (fake / name).parent.mkdir(parents=True, exist_ok=True)
    shutil.copy(RUN / name, fake / name)
(fake / 'adapter_manifest.json').write_text('{}', encoding='utf-8')

# The run record needs the tiny model's fingerprint: computed with the notebook's own function (cell 7) below.
fp_src = cells[6][cells[6].index('def fingerprint'):cells[6].index('def load_fresh_base')]
scope = {'hashlib': hashlib}
exec(fp_src, scope)
record['base_fingerprint'] = scope['fingerprint'](Qwen3ForCausalLM.from_pretrained(tiny, dtype=torch.float32))
(fake / 'full/run_record.json').write_text(json.dumps(record), encoding='utf-8')
hashes = {n: hashlib.sha256((fake / n).read_bytes()).hexdigest() for n in
          ('full/adapter/adapter_config.json', 'full/adapter/adapter_model.safetensors', 'full/run_record.json',
           'base_validation.json', 'comparison/validation_conditions.json')}
cell2 = re.sub(r'ADAPTER_HASHES = \{.*?\n\}', 'ADAPTER_HASHES = ' + repr(hashes), cells[1], flags=re.S)
assert cell2 != cells[1]
run(cell2)
print('OK   section 2: packages found, hashes checked')
try:                                   # a second session in the same working folder must be refused
    run(cell2)
    raise SystemExit('FAIL: section 2 accepted an existing output folder')
except ns['ps'].PilotError as exc:
    print('OK   section 2 refuses to reuse an output folder:', exc)
    shutil.rmtree(work / 'working/maintidoc_eval')
    run(cell2)

# Section 3 (pip) not run. Section 4: tools already prepared locally; the converter itself runs for real.
from importlib.metadata import version
ns.update(version=lambda p: 'dry-run', pins={}, training_env=record['environment'])
# Section 4 REAL up to the converter environment: commit check, Qwen3 registration check, isolated venv built
# from the release's pinned requirements. Not run: git clone (local checkout of the same commit used instead),
# binary download and binaries (llama-quantize / llama-server are never executed on this laptop).
cell4 = cells[3][:cells[3].index('archive = TOOLS / "llama-bin.tar.gz"')]
cell4 = cell4.replace('REPO, CONV_DEPS = TOOLS / "llama.cpp", TOOLS / "convert-venv"',
                      f'REPO, CONV_DEPS = Path({repo.as_posix()!r}), Path({conv_deps.as_posix()!r})')
assert 'Path(' in cell4   # an existing venv folder is reused: pip then only confirms the pinned versions
run(cell4)
ns.update(BIN=Path('NOT-RUN'), BIN_ENV={}, BINARY_SOURCE='dry run: not executed')
print('OK   section 4 (venv part): isolated converter environment built and checked')

try:
    run(cells[4])
    raise SystemExit('FAIL: the GPU cell accepted a machine without GPU')
except RuntimeError as exc:
    assert 'No GPU' in str(exc), exc
    print('OK   section 5 refuses the CPU:', exc)
import gc, math, time
ns.update(gc=gc, math=math, time=time, torch=torch, DEVICE='cpu', DTYPE=torch.float32,
          ENVIRONMENT={'gpu': 'NONE (dry run)'})

run(cells[5].replace('AutoTokenizer.from_pretrained(MODEL_ID, revision=REVISION)',
                     f'AutoTokenizer.from_pretrained({tok_dir.as_posix()!r})'))
ns.update(MODEL_ID=tiny.as_posix(), REVISION=None)
run(cells[6])
ns['GENERATION']['max_new_tokens'] = 12
ns['generate_answers'].__defaults__ = (12,)
ns['MAX_NEW_TOKENS'] = 12

print('=== section 8')
run(cells[7])
rep = json.loads((work / 'working/maintidoc_eval/validation_checks/reproduction.json').read_text(encoding='utf-8'))
assert len(rep['adapter']) == 4

print('=== section 9 (validation + 3 train rows stand in for the frozen test)')
real_load = ns['ps'].load_split
ns['ps'].load_split = lambda root, split, splits: (real_load(root, 'validation', splits)
                                                    + real_load(root, 'train', splits)[:3]) if split == 'test' \
    else real_load(root, split, splits)
run(cells[8])
final = work / 'working/maintidoc_eval/final_test'
assert {p.name for p in final.iterdir()} == {'raw_outputs.json', 'test_comparison.jsonl', 'test_comparison.csv',
                                             'test_comparison.md', 'test_review_template.md'}
try:
    run(cells[8])
    raise SystemExit('FAIL: the final test ran twice')
except ns['ps'].PilotError as exc:
    print('OK   final test refuses a second run:', exc)

print('=== section 10 (merge)')
run(cells[9])
mc = json.loads((work / 'working/maintidoc_eval/validation_checks/merge_check.json').read_text(encoding='utf-8'))
print('    merge check:', mc['identical_answers'], '/', mc['examples'], 'identical,',
      {k: f"{v['max_abs_difference']:.1e}" for k, v in mc['next_token_logits'].items()})

print('=== section 11 (save with original tokenizer files)')
stub = work / 'hf_snapshot'
stub.mkdir(exist_ok=True)
for name in ('tokenizer.json', 'tokenizer_config.json', 'vocab.json', 'merges.txt', 'generation_config.json'):
    shutil.copy(tok_dir / name, stub / name)
import huggingface_hub
huggingface_hub.snapshot_download = lambda *a, **k: str(stub)
run(cells[10].replace('num_hidden_layers"] == 28', 'num_hidden_layers"] == 2'))

print('=== section 12 (REAL converter to F16; quantization replaced by a copy)')
real_sh = ns['sh']


def sh_dry(*cmd, **kw):
    if Path(str(cmd[0])).name == 'llama-quantize':
        shutil.copy(cmd[1], cmd[2])
        print('    [dry run] llama-quantize NOT run: F16 copied as the Q4 file')
        return None
    return real_sh(*cmd, **kw)


ns['sh'] = sh_dry
cell12 = (cells[11].replace('"qwen3.block_count") == 28', '"qwen3.block_count") == 2')
          .replace('"general.file_type") == 15', '"general.file_type") == 1')
          .replace('tensor_types"].get("Q4_K", 0) > 0', 'tensor_types"].get("F16", 0) > 0')
          .replace('"28 blocks"', '"2 blocks (DRY RUN value)"').replace('"file type Q4_K_M (15)"', '"file type F16 (DRY RUN: not quantized)"')
          .replace('"Q4_K weights present"', '"F16 weights present (DRY RUN: not quantized)"'))
run(cell12)
print('    (dry run: block count 2, file type F16 and F16 tensors expected instead of 28 / Q4_K_M / Q4_K)')

print('=== section 13 (llama-server simulated)')
import subprocess, types, urllib.request


class FakeServer:
    def terminate(self):
        pass

    def wait(self, timeout=None):
        return 0


ns['subprocess'] = types.SimpleNamespace(Popen=lambda *a, **k: FakeServer(), DEVNULL=None, STDOUT=None,
                                         run=subprocess.run)
replies = iter([json.dumps({'content': '{"status": "answered"}', 'stop_type': 'eos',
                                                   'tokens_predicted': 5, 'tokens_evaluated': 100}).encode()] * 4)
fake_urlopen = lambda *a, **k: types.SimpleNamespace(status=200, read=lambda: next(replies))
real_urlopen = urllib.request.urlopen
urllib.request.urlopen = fake_urlopen
try:
    run(cells[12])
finally:
    urllib.request.urlopen = real_urlopen
ns['subprocess'] = subprocess

print('=== section 14')
run(cells[13])
out = work / 'working'
assert (out / 'maintidoc_eval_results.zip').exists()
with zipfile.ZipFile(out / 'maintidoc_eval_results.zip') as z:
    names = z.namelist()
assert not any(n.endswith('.gguf') for n in names) and 'export/SHA256SUMS' in names, names
meta = json.loads((out / 'maintidoc_eval/export/model_metadata.json').read_text(encoding='utf-8'))
print('    GGUF checks:', meta['gguf_checks'])
print('DRY RUN OK (CPU, tiny random model; no Kaggle, GPU, real weights, quantization or llama-server)')
