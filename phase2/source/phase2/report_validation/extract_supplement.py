"""Verify and losslessly extract the supplemental evidence archives; no network."""
import hashlib
import json
import tarfile
from pathlib import Path
ROOT=Path(__file__).resolve().parents[2]
manifest=json.loads((ROOT/'supplement_artifacts/MANIFEST.json').read_text())
count=0
for item in manifest['archives']:
    path=ROOT/item['path']
    assert hashlib.sha256(path.read_bytes()).hexdigest()==item['sha256'],path
    with tarfile.open(path,'r:xz') as archive:
        for member in archive:
            relative=Path(member.name)
            assert member.isfile() and not relative.is_absolute() and '..' not in relative.parts
            assert relative.parts[:2]==('phase2','results')
            data=archive.extractfile(member).read();target=ROOT/relative
            if target.exists():assert target.read_bytes()==data, f'Changed existing evidence: {relative}'
            else:
                target.parent.mkdir(parents=True,exist_ok=True);target.write_bytes(data)
            count+=1
print(f'Verified and extracted {len(manifest["archives"])} supplement archives / {count} original files.')
