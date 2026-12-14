"""Task 8.2: runs the notebook's own cells on CPU with a tiny RANDOM model, to catch code errors before Kaggle.

NO training: trainer.train() is replaced by a stub (no optimizer, no gradient step), so this does not test the
training loop, the GPU, the memory, the real weights or the installation cell.

Usage: python dryrun_notebook_cpu.py <folder with trl/peft/accelerate/datasets> <empty work folder> <tokenizer folder>
"""
import json
import re
import sys
import types
import zipfile
from pathlib import Path

packages, work, tokenizer_dir = (Path(a).resolve() for a in sys.argv[1:4])
sys.path.insert(0, str(packages))
FT = Path(__file__).resolve().parents[1]
for d in ('input', 'working', 'temp', 'tmp'):
    (work / d).mkdir(parents=True, exist_ok=True)
with zipfile.ZipFile(FT / 'kaggle/dist/maintidoc_pilot_v3_kaggle.zip') as z:
    z.extractall(work / 'input/pilot')

nb = json.loads((FT / 'kaggle/train_pilot.ipynb').read_text(encoding='utf-8'))
cells = [''.join(c['source']) for c in nb['cells'] if c['cell_type'] == 'code']
w = work.as_posix()


def localise(code):
    return (code.replace('/kaggle/input', f'{w}/input').replace('/kaggle/working', f'{w}/working')
            .replace('/kaggle/temp', f'{w}/temp').replace('"/tmp/', f'"{w}/tmp/').replace('f"/tmp/', f'f"{w}/tmp/'))


ns = {'__name__': 'notebook'}
run = lambda code: exec(compile(localise(code), 'cell', 'exec'), ns)
run(cells[0])          # defaults: smoke test only
run(cells[1])

# Cell 3 (pip) is not run. Cell 4 must REFUSE to continue without a GPU.
import torch
ns.update(pins={}, kept=[], version=lambda p: 'n/a', subprocess=__import__('subprocess'))
try:
    run(cells[3])
    raise SystemExit('FAIL: the GPU cell accepted a machine without GPU')
except RuntimeError as exc:
    assert 'No GPU' in str(exc), exc
    print('OK   GPU cell refuses the CPU:', exc)
import gc, math, time
ns.update(gc=gc, math=math, time=time, torch=torch, DEVICE='cpu', DTYPE=torch.float32, ENVIRONMENT={'gpu': 'NONE (dry run)'})

# Tiny random model with the real tokenizer.
from transformers import AutoTokenizer, Qwen3Config, Qwen3ForCausalLM
tiny = work / 'tiny'
if not (tiny / 'config.json').exists():
    torch.manual_seed(0)
    Qwen3ForCausalLM(Qwen3Config(vocab_size=151936, hidden_size=32, intermediate_size=64, num_hidden_layers=2,
                                 num_attention_heads=2, num_key_value_heads=1, head_dim=16,
                                 tie_word_embeddings=True)).save_pretrained(tiny)
    AutoTokenizer.from_pretrained(tokenizer_dir).save_pretrained(tiny)
run(re.sub(r'MODEL_ID = .*', f'MODEL_ID = {tiny.as_posix()!r}', cells[4]))
run(cells[5])
run(cells[6])
ns['GENERATION']['max_new_tokens'] = 12
ns['generate_answers'].__defaults__ = (12,)


def fake_train(self):
    """Stub: fires the callbacks and adds noise to the adapter. No optimizer, no gradient."""
    print('    real loss of the tiny random model:', {k: round(v, 3) for k, v in self.evaluate().items() if 'loss' in k})
    n = ns['ps'].expected_updates(len(self.train_dataset), 1, self.args.gradient_accumulation_steps,
                                  int(self.args.num_train_epochs))
    planned = self.set_initial_training_values(self.args, self.get_train_dataloader())
    assert n in planned, f'the trainer plans {planned}, not {n} updates'
    for _ in range(n):
        for cb in self.callback_handler.callbacks:
            if type(cb).__name__ == 'UpdateCounter':
                cb.on_optimizer_step(self.args, self.state, self.control)
    self.state.global_step = n
    self.state.log_history = [{'loss': 1.0}] * n + [{'eval_loss': 1.0}]
    with torch.no_grad():
        for name, p in self.model.named_parameters():
            if p.requires_grad:
                p.add_(torch.randn_like(p) * 0.01)


ns['SFTTrainer'].train = fake_train
for i in range(7, 11):
    print(f'=== section {i + 1}')
    run(cells[i])
assert not (work / 'working/maintidoc_pilot/full').exists()
# Same session, as the instructions say: new cell, then sections 10 and 11. Section 1 must refuse a second run.
try:
    run(cells[0])
    raise SystemExit('FAIL: section 1 accepted a second run')
except AssertionError as exc:
    print('OK   section 1 cannot be run twice:', exc)
run('RUN_FULL = True')
for i in (9, 10):
    print(f'=== same session, RUN_FULL = True: section {i + 1}')
    run(cells[i])
assert (work / 'working/maintidoc_pilot/full/run_record.json').exists() and ns['adapter_folder'].name == 'full'
# Final test: off by default and test rows never loaded. The tiny model is not the pilot, so the path is tried
# with validation rows in place of the test rows: the frozen examples stay unused.
run(cells[11])
assert 'test_rows' not in ns and not (work / 'working/maintidoc_pilot/final_test').exists()
real = ns['ps'].load_split
ns['ps'].load_split = lambda root, split, splits: real(root, 'validation', splits)
ns['RUN_FINAL_TEST'] = True
run(cells[11])
try:
    run(cells[11])
    raise SystemExit('FAIL: the final test ran twice')
except ns['ps'].PilotError as exc:
    print('OK  ', exc)
ns['subprocess'] = types.SimpleNamespace(run=lambda *a, **k: types.SimpleNamespace(stdout='dry run\n'))
run(cells[12].replace('import shutil', 'import shutil; real_sp = subprocess'))
print('DRY RUN OK (no training was done)')
