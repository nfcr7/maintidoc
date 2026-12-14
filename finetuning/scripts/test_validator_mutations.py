"""Tests de mutation du validateur (copies temporaires ; le jeu construit n'est jamais modifié).
Usage : .venv\Scripts\python finetuning\scripts\test_validator_mutations.py"""
import contextlib, io, json, shutil, sys, tempfile
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import validate_pilot as V
SRC = V.BUILD


def run_with(mutate):
    with tempfile.TemporaryDirectory() as tmp:
        dst = Path(tmp) / 'build'
        shutil.copytree(SRC, dst)
        mutate(dst)
        V.BUILD, V.results[:] = dst, []
        with contextlib.redirect_stdout(io.StringIO()) as out:
            rc = V.main()
        V.BUILD = SRC
        return rc, [l for l in out.getvalue().splitlines() if l.startswith('[FAIL]')]


def edit_records(fn):
    def m(dst):
        p = dst / 'pilot_examples.jsonl'
        recs = [json.loads(l) for l in open(p, encoding='utf-8')]
        fn(recs)
        p.write_text(''.join(json.dumps(r, ensure_ascii=False) + '\n' for r in recs), encoding='utf-8')
    return m


def fake_id(recs):
    r = recs[0]; t = json.loads(r['messages'][2]['content']); t['claims'][0]['sources'] = ['P99-TEXT-C00/P1']
    r['messages'][2]['content'] = json.dumps(t, ensure_ascii=False); r['target'] = t


def table_value(recs):
    r = next(x for x in recs if x['id'] == 'P02')
    u = next(u for u in r['evidence_units'] if u['text'].startswith('35 |')); u['text'] = u['text'].replace('0,35', '0,53')


def move_group(recs):
    for r in recs:
        if r['id'] == 'M12':
            r['split'] = 'train'


def tamper_test(dst):
    p = dst / 'sft' / 'test.jsonl'; p.write_text(p.read_text(encoding='utf-8').replace('1,5 mm', '1,6 mm'), encoding='utf-8')


def drop_warning(recs):   # extrait amputé d'un avertissement sans trace : le texte ne correspond plus à la page
    r = next(x for x in recs if x['id'] == 'P03')
    u = r['evidence_units'][0]; u['text'] = u['text'].replace('AVERTISSEMENT', '')


def unfreeze(dst):
    p = dst / 'split_manifest.json'; m = json.loads(p.read_text(encoding='utf-8'))
    m['splits']['test']['supersedes']['file_sha256'] = '0' * 64; p.write_text(json.dumps(m), encoding='utf-8')


def secret(recs):
    recs[3]['question'] += ' gsk_ABCDEFGHIJKLMNOP'


ok = True
for name, mut in [('ID cité inventé', edit_records(fake_id)), ('valeur de tableau altérée', edit_records(table_value)),
                  ('exemple d’un groupe déplacé de partition', edit_records(move_group)),
                  ('fichier de test gelé modifié', tamper_test), ('secret injecté', edit_records(secret)),
                  ('avertissement retiré d’une preuve', edit_records(drop_warning)),
                  ('empreinte du test v1 falsifiée', unfreeze)]:
    rc, fails = run_with(mut)
    ok &= rc != 0
    print(f"[{'PASS' if rc else 'FAIL'}] mutation « {name} » détectée — {[f[7:70] for f in fails]}")
rc, fails = run_with(lambda d: None)
ok &= rc == 0
print(f"[{'PASS' if rc == 0 else 'FAIL'}] copie intacte acceptée")
sys.exit(0 if ok else 1)
