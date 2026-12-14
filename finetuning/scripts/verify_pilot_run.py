"""Task 8.3: checks the Kaggle results of pilot_01 WITHOUT changing them.

Reads finetuning/runs/pilot_01 (read only) and writes its findings to finetuning/runs/pilot_01_review/.
No torch, no model weights, no network. Run: .venv\\Scripts\\python finetuning\\scripts\\verify_pilot_run.py
"""
import hashlib
import json
import struct
import sys
from pathlib import Path

FT = Path(__file__).resolve().parents[1]
RUN, OUT = FT / 'runs/pilot_01', FT / 'runs/pilot_01_review'
BUILD = FT / 'pilot/build_v3'
sys.path.insert(0, str(FT / 'kaggle'))
import pilot_support as ps  # noqa: E402  (stdlib only)

EXPECTED = {'dataset': 'pilot-v3', 'base_model': 'Qwen/Qwen3-1.7B',
            'base_revision': '70d244cc86ccca08cf5af4e1e306ecf908b1ad5e', 'examples': 18, 'epochs': 3,
            'updates': 15, 'runtime_seconds': 492.3, 'peak_gpu_memory_gb': 9.92}
LORA_TARGETS = {'q_proj', 'k_proj', 'v_proj', 'o_proj', 'gate_proj', 'up_proj', 'down_proj'}
results = []


def check(name, ok, detail=''):
    results.append({'check': name, 'ok': bool(ok), 'detail': detail})
    print(('PASS ' if ok else 'FAIL ') + name + (f'  ({detail})' if detail else ''))


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def safetensors_header(path):
    with open(path, 'rb') as f:
        n = struct.unpack('<Q', f.read(8))[0]
        return json.loads(f.read(n))


def main():
    files = sorted(p for p in RUN.rglob('*') if p.is_file())
    hashes = {p.relative_to(RUN).as_posix(): sha(p) for p in files}
    rec = json.loads((RUN / 'full/run_record.json').read_text(encoding='utf-8'))
    s = rec['settings']

    # 1. Run record against the expected values
    check('dataset is pilot-v3', rec['dataset'] == EXPECTED['dataset'], rec['dataset'])
    check('base model and exact revision', rec['base_model'] == EXPECTED['base_model']
          and rec['base_revision'] == EXPECTED['base_revision'], f"{rec['base_model']}@{rec['base_revision'][:12]}")
    check('18 examples, 3 epochs, 15 updates', (s['examples'], s['epochs'], s['updates'], rec['optimizer_updates'])
          == (18, 3, 15, 15), f"{s['examples']} / {s['epochs']} / {rec['optimizer_updates']}")
    check('15 training losses, all finite', len(rec['train_losses']) == 15
          and all(x == x and abs(x) < 1e9 for x in rec['train_losses']))
    check('runtime 492.3 s', rec['runtime_seconds'] == EXPECTED['runtime_seconds'], str(rec['runtime_seconds']))
    check('peak GPU memory 9.92 GB', rec['peak_gpu_memory_gb'] == EXPECTED['peak_gpu_memory_gb'],
          str(rec['peak_gpu_memory_gb']))
    check('settings: batch 1 x 4, lr 1e-4, seed 42, float32', (s['batch_size'], s['accumulation'], s['learning_rate'],
          s['seed'], s['dtype']) == (1, 4, 1e-4, 42, 'torch.float32'))
    check('notebook execution checks recorded', rec['execution_checks'].get('changed_adapter_tensors') == '392/392'
          and rec['execution_checks'].get('base_weights_unchanged') is True
          and rec['execution_checks'].get('adapter_reloaded_identically') is True)

    # 2. Dataset hashes: record = local build_v3 = Kaggle package, and the split IDs
    local = {k: sha(BUILD / f'sft/{k}.jsonl') for k in ('train', 'validation', 'test')}
    check('dataset hashes match the local pilot-v3 build', rec['dataset_sha256'] == local)
    manifest = json.loads((BUILD / 'split_manifest.json').read_text(encoding='utf-8'))
    check('train and validation IDs match the split manifest',
          rec['train_ids'] == manifest['splits']['train']['ids']
          and rec['validation_ids'] == manifest['splits']['validation']['ids'],
          f"train {len(rec['train_ids'])}, validation {rec['validation_ids']}")

    # 3. Adapter files
    cfg = json.loads((RUN / 'full/adapter/adapter_config.json').read_text(encoding='utf-8'))
    check('adapter config = recorded LoRA settings and revision',
          (cfg['r'], cfg['lora_alpha'], cfg['lora_dropout'], set(cfg['target_modules']), cfg['revision'],
           cfg['base_model_name_or_path'], cfg['peft_type'], cfg['use_dora'])
          == (16, 32, 0.05, LORA_TARGETS, EXPECTED['base_revision'], 'Qwen/Qwen3-1.7B', 'LORA', False))
    header = safetensors_header(RUN / 'full/adapter/adapter_model.safetensors')
    tensors = {k: v for k, v in header.items() if k != '__metadata__'}
    shapes_ok = all(16 in v['shape'] and v['dtype'] == 'F32' for v in tensors.values())
    layers = {int(k.split('.layers.')[1].split('.')[0]) for k in tensors}
    check('adapter has 392 float32 LoRA tensors of rank 16 over 28 layers',
          len(tensors) == 392 and shapes_ok and layers == set(range(28))
          and all(('lora_A' in k or 'lora_B' in k) for k in tensors), f'{len(tensors)} tensors')
    params = sum(v['shape'][0] * v['shape'][1] for v in tensors.values())
    size = (RUN / 'full/adapter/adapter_model.safetensors').stat().st_size
    check('adapter file size consistent with its tensors', abs(size - params * 4) < 100_000, f'{params:,} parameters')

    # 4. Saved tokenizer: same chat template behaviour as the one used in training (rendered with pilot_support)
    tk = json.loads((RUN / 'full/tokenizer/tokenizer_config.json').read_text(encoding='utf-8'))
    template = (RUN / 'full/tokenizer/chat_template.jinja').read_text(encoding='utf-8')
    check('tokenizer: Qwen special tokens and non-thinking switch in the template',
          tk.get('eos_token') == '<|im_end|>' and tk.get('pad_token') == '<|endoftext|>'
          and 'enable_thinking' in template and '<think>\\n\\n</think>\\n\\n' in template)

    # 5. Comparison files: same prompts, same answers everywhere, automatic scores reproducible
    val = {r['id']: r for r in ps.load_jsonl(BUILD / 'sft/validation.jsonl')}
    base = json.loads((RUN / 'base_validation.json').read_text(encoding='utf-8'))
    cond = json.loads((RUN / 'comparison/validation_conditions.json').read_text(encoding='utf-8'))
    table = ps.load_jsonl(RUN / 'comparison/validation_comparison.jsonl')
    check('same conditions for base (section 8) and comparison (section 11)', base['conditions'] == cond['conditions'])
    check('conditions: exact revision, float32, greedy, 1,024 new tokens',
          cond['conditions']['revision'] == EXPECTED['base_revision'] and cond['conditions']['dtype'] == 'torch.float32'
          and cond['conditions']['generation']['do_sample'] is False
          and cond['conditions']['generation']['max_new_tokens'] == 1024)
    check('base fingerprint identical in run record and comparison',
          rec['base_fingerprint'] == cond['conditions']['base_fingerprint'] == base['conditions']['base_fingerprint'])
    check('control: base answers reproduced with the adapter switched off', cond['control_identical_answers'] == '4/4'
          and [a['text'] for a in cond['control']] == [a['text'] for a in base['answers']])
    check('base and adapter got identical prompts', [(a['id'], a['prompt_sha256']) for a in base['answers']]
          == [(a['id'], a['prompt_sha256']) for a in cond['adapter']])
    answers = {('base', a['id']): a['text'] for a in base['answers']}
    answers |= {('adapter', a['id']): a['text'] for a in cond['adapter']}
    same_text = all(answers[(t['model'], t['id'])] == t['answer'] for t in table)
    same_io = all(t['prompt'] == val[t['id']]['messages'][1]['content']
                  and t['reference'] == val[t['id']]['messages'][2]['content'] for t in table)
    check('comparison table = raw answers, validation prompts and references', same_text and same_io and len(table) == 8)
    rescored = []
    for t in table:
        r = ps.score_answer(t['answer'], t['prompt'])
        rescored.append((r['json_valid'], r['structure_valid'], r['citation_ids_valid'], r['status'])
                        == (t['json_valid'], t['structure_valid'], t['citation_ids_valid'], t['status']))
    check('automatic scores recomputed locally give the same values', all(rescored))
    summary = {m: {k: sum(1 for t in table if t['model'] == m and t[k]) for k in
                   ('json_valid', 'structure_valid', 'citation_ids_valid')} for m in ('base', 'adapter')}
    check('automatic summary as reported (base 4/3/3, adapter 4/4/3)',
          summary == {'base': {'json_valid': 4, 'structure_valid': 3, 'citation_ids_valid': 3},
                      'adapter': {'json_valid': 4, 'structure_valid': 4, 'citation_ids_valid': 3}}, json.dumps(summary))
    check('no final test in these results', not any(k.startswith('final_test') for k in hashes))
    check('no smoke-test folder in these results', not any(k.startswith('smoke/') for k in hashes),
          'smoke results were not included in the download')

    OUT.mkdir(exist_ok=True)
    (OUT / 'pilot_01_sha256.json').write_text(json.dumps(hashes, indent=2) + '\n', encoding='utf-8')
    failed = [r for r in results if not r['ok']]
    (OUT / 'verification.json').write_text(json.dumps(
        {'run_folder': 'finetuning/runs/pilot_01', 'passed': len(results) - len(failed), 'failed': len(failed),
         'checks': results, 'note': 'Execution and consistency checks only; they say nothing about answer quality.'},
        ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print(f'\n{len(results) - len(failed)} passed, {len(failed)} failed')
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(main())
