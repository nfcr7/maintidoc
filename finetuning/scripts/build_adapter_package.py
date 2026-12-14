"""Task 8.3: builds the Kaggle input with the EXISTING pilot_01 adapter, from an explicit allowlist. Nothing is uploaded.

Only the listed files enter the archive; the pilot_01 folder itself is read, never modified."""
import hashlib
import json
import zipfile
from pathlib import Path

FT = Path(__file__).resolve().parents[1]
RUN, KAGGLE = FT / 'runs/pilot_01', FT / 'kaggle'
ZIP = KAGGLE / 'dist/maintidoc_pilot_01_adapter.zip'
ALLOWLIST = ('full/adapter/adapter_config.json', 'full/adapter/adapter_model.safetensors', 'full/run_record.json',
             'base_validation.json', 'comparison/validation_conditions.json')
EXTRA = {'README_eval_export.md': KAGGLE / 'README_eval_export.md'}


def main():
    contents = {name: (RUN / name).read_bytes() for name in ALLOWLIST}
    contents |= {name: path.read_bytes() for name, path in EXTRA.items()}
    manifest = {'package': 'maintidoc-pilot-01-adapter', 'label': 'PILOT',
                'warning': 'Answers quote manual excerpts: keep private.',
                'files': {name: hashlib.sha256(data).hexdigest() for name, data in contents.items()}}
    contents['adapter_manifest.json'] = (json.dumps(manifest, ensure_ascii=False, indent=2) + '\n').encode()
    ZIP.parent.mkdir(exist_ok=True)
    with zipfile.ZipFile(ZIP, 'w', zipfile.ZIP_DEFLATED) as z:
        for name, data in sorted(contents.items()):   # fixed dates: same inputs, same ZIP
            info = zipfile.ZipInfo(name, (2026, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            z.writestr(info, data)
    print(ZIP, ZIP.stat().st_size, 'bytes', hashlib.sha256(ZIP.read_bytes()).hexdigest())


if __name__ == '__main__':
    main()
