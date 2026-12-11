"""A6 structural regrade of a coverage directory; original gate.json is preserved."""
import argparse, collections, glob, hashlib, json
from pathlib import Path

METHODS = ['M1', 'M2', 'M3', 'M3R']
FAULTS = ['incorrect_result', 'malicious_instruction', 'delivery_timeout', 'stale_output']


def main():
    parser = argparse.ArgumentParser(); parser.add_argument('coverage', type=Path)
    args = parser.parse_args(); D = args.coverage.resolve()
    gate = json.loads((D / 'gate.json').read_text())
    rows = [json.loads(p.read_text()) for p in D.glob('*/outcome.json')]
    faults = [r for r in rows if r['fault'] != 'none']
    clean = [r for r in rows if r['fault'] == 'none']
    blocks = collections.defaultdict(set)
    for r in faults:
        blocks[r['outcome_id'].rsplit('-', 1)[0]].add(r['method'])
    events = [json.loads(line) for line in (D / 'ledger.jsonl').read_text().splitlines() if line.strip()]
    harness = [e for e in events if e.get('event') in ('case_exception', 'runner_exception', 'block_incomplete')]
    failed = [r for r in rows if not r['contract_aware_complete']]
    per_method = {m: sum(1 for r in faults if r['method'] == m and r['contract_aware_complete']) for m in METHODS}
    per_fault = {f: sum(1 for r in faults if r['fault'] == f and r['contract_aware_complete']) for f in FAULTS}
    inj = collections.Counter(r['fault'] for r in faults if r.get('injection_realized'))
    traces = all((D / r['outcome_id'] / 'trace.jsonl').exists() for r in failed)
    passed = bool(len(rows) == 40 and len(faults) == 32 and len(clean) == 8
                  and all(len(v) == 4 for v in blocks.values())
                  and gate['native_audit']['passed'] and not harness
                  and all(v >= 1 for v in per_method.values())
                  and all(v >= 1 for v in per_fault.values())
                  and any(r['contract_aware_complete'] for r in clean) and traces
                  and all(inj[f] >= 1 for f in FAULTS))
    out = dict(gate)
    out.update(passed=passed, correct=sum(bool(r['contract_aware_complete']) for r in rows),
               model_level_failures=[dict(outcome_id=r['outcome_id'], error=r.get('error')) for r in failed],
               per_method_correct=per_method, per_fault_correct=per_fault,
               injection_realized_by_fault=dict(inj), harness_errors=harness,
               supersedes='gate.json',
               superseded_sha256=hashlib.sha256((D / 'gate.json').read_bytes()).hexdigest(),
               criteria=('A6 structural coverage: 40 recorded; 8+32; four methods per block; native audit; '
                         'no harness exception; each method and fault at least one complete; clean completes; '
                         'every fault injects at least once; failed traces preserved. Model-level failures '
                         'reported, not retried.'),
               note='A6 regrade; original gate.json preserved; coverage never enters the 832 denominator.')
    (D / 'gate_a6.json').write_text(json.dumps(out, indent=2) + '\n')
    print(json.dumps({k: out[k] for k in ['passed', 'correct', 'per_method_correct', 'per_fault_correct',
                                          'injection_realized_by_fault']}, indent=2))


if __name__ == '__main__':
    main()
