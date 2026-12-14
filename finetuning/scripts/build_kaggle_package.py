"""Task 8.2: builds the Kaggle ZIP from an explicit allowlist. Nothing is uploaded.

Only the files in ALLOWLIST can enter the archive: no folder is ever scanned."""
import hashlib
import json
import zipfile
from pathlib import Path

FT = Path(__file__).resolve().parents[1]
KAGGLE, BUILD = FT / 'kaggle', FT / 'pilot/build_v3'
ZIP = KAGGLE / 'dist/maintidoc_pilot_v3_kaggle.zip'
ALLOWLIST = {   # name in the ZIP: source file
    'README.md': KAGGLE / 'README.md',
    'pilot_support.py': KAGGLE / 'pilot_support.py',
    'requirements-kaggle.txt': KAGGLE / 'requirements-kaggle.txt',
    'data/train.jsonl': BUILD / 'sft/train.jsonl',
    'data/validation.jsonl': BUILD / 'sft/validation.jsonl',
    'data/test.jsonl': BUILD / 'sft/test.jsonl',
    'data/split_manifest.json': BUILD / 'split_manifest.json',
}


def main():
    contents = {name: path.read_bytes() for name, path in ALLOWLIST.items()}
    manifest = {'package': 'maintidoc-pilot-v3-kaggle', 'label': 'PILOT',
                'warning': 'Contains manual excerpts: keep private. Upload permission unresolved at packaging time.',
                'files': {name: hashlib.sha256(data).hexdigest() for name, data in contents.items()}}
    contents['package_manifest.json'] = (json.dumps(manifest, ensure_ascii=False, indent=2) + '\n').encode()
    ZIP.parent.mkdir(exist_ok=True)
    with zipfile.ZipFile(ZIP, 'w', zipfile.ZIP_DEFLATED) as z:
        for name, data in sorted(contents.items()):   # fixed dates: same inputs, same ZIP
            info = zipfile.ZipInfo(name, (2026, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            z.writestr(info, data)
    print(ZIP, ZIP.stat().st_size, 'bytes', hashlib.sha256(ZIP.read_bytes()).hexdigest())


if __name__ == '__main__':
    main()
