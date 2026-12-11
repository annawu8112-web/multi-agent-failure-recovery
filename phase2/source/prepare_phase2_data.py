"""Verify an authorized BookSQL download and link it to the frozen runner path."""
import argparse
import hashlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--database', type=Path, required=True)
args = parser.parse_args()
source = args.database.resolve(strict=True)
expected = '89f890e3d55db08fe7f32fcfead6f56e22a3ab2615f9fc382f30e29ce9b94763'
assert hashlib.sha256(source.read_bytes()).hexdigest() == expected, 'Source database checksum mismatch'
target = ROOT / 'usage_pilot_10/data/accounting.sqlite'
target.parent.mkdir(parents=True, exist_ok=True)
if target.exists() or target.is_symlink():
    assert target.resolve() == source, 'An existing different database path will not be overwritten'
else:
    target.symlink_to(source)
print('Verified pinned database; frozen Phase 2 path ready. No inference started.')
