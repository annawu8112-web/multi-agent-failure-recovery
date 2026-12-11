"""Offline reproduction from distributed evidence; no API calls or source DB."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tarfile
import zipfile

HERE = Path(__file__).resolve().parent

def put(root, name, data):
    path = Path(name)
    if path.is_absolute() or '..' in path.parts:
        raise ValueError(f'Unsafe archive path: {name}')
    target = root / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)

def unzip(name, root):
    with zipfile.ZipFile(HERE / name) as archive:
        for item in archive.infolist():
            if not item.is_dir():
                put(root, item.filename, archive.read(item))

def run(root, *args):
    subprocess.run([sys.executable, *args], cwd=root, check=True)

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True, help='New empty reproduction directory')
    args = parser.parse_args()
    root = args.output.resolve()
    if root.exists():
        parser.error('Output already exists; choose a new directory to preserve prior results.')
    hashes = dict(line.strip().split('  ', 1)[::-1] for line in (HERE / 'SHA256SUMS.txt').read_text().splitlines() if line.strip())
    for name in ['phase2_submission.zip', 'phase2_supplement.zip', 'deadline_extension_evidence.tar.xz']:
        if hashlib.sha256((HERE / name).read_bytes()).hexdigest() != hashes[name]:
            raise ValueError(f'Checksum mismatch: {name}')
    root.mkdir(parents=True)
    # The original source manifest must be checked before applying later snapshots.
    unzip('phase2_submission.zip', root)
    run(root, 'reproduce_phase2.py', '--extract', '--analyze')
    unzip('phase2_supplement.zip', root)
    run(root, 'phase2/report_validation/extract_supplement.py')
    run(root, 'phase2/report_validation/reproduce_report.py')
    with tarfile.open(HERE / 'deadline_extension_evidence.tar.xz') as archive:
        for item in archive:
            if item.isfile():
                put(root, item.name, archive.extractfile(item).read())
            elif not item.isdir():
                raise ValueError(f'Unsupported archive member: {item.name}')
    # Portable runtime adapter: same validator, without development-only imports.
    for name in ['backend.py', 'schema_validation.py']:
        put(root, 'phase2/deepseek_tools/' + name, (HERE/'source/phase2/deepseek_tools'/name).read_bytes())
    summary = json.loads((root / 'deadline_extension/priority84_results/summary.json').read_text())
    a, b = summary['a_outcomes'], summary['b_outcomes']
    assert len(a) == 48 and len(b) == 36
    assert len({(r['case_id'],r['method']) for r in a}) == 48
    assert len({(r['case'],r['method']) for r in b}) == 36
    counts = {m:sum(bool(r['complete']) for r in a if r['method']==m) for m in ['M1','M2','M3','M3R']}
    assert counts == {'M1':12,'M2':12,'M3':12,'M3R':11}
    assert all(sum(bool(r['complete']) for r in b if r['method']==m)==12 for m in ['B1','B2','B3'])
    result = dict(a_outcomes=len(a), b_outcomes=len(b), a_complete=counts,
                  scope='Outcome aggregation only. Historical safety and semantic audit labels require the archived oracle or authorized raw data for independent rescoring.')
    (root/'controlled_counts.json').write_text(json.dumps(result,indent=2)+'\n')
    print(json.dumps(result,indent=2))
    print('Offline reproduction completed:',root)
    print('Main/supplement metrics: phase2/report_validation/reproduced_report.json')
    print('Controlled batches: controlled_counts.json; archived detailed analysis: deadline_extension/analysis.json')

if __name__ == '__main__':
    main()
