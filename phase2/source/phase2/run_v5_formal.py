"""Coverage and formal driver for the v5 shared-prefix protocol.

Separate from run_v5.py's smoke mode so the smoke path stays untouched.
Coverage: 8 clean outcomes + 8 fault prefixes x 4 branches.
Formal: 64 clean outcomes + 320 fault prefixes x 4 branches = 1344 outcomes.
"""
import argparse
import json
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE)); sys.path.insert(0, str(HERE / 'deepseek_tools'))
import pilot_workflow as pw
import run_phase2 as rp2
from run_v5 import (load_v5, install_backend, run_case, run_clean,
                    METHODS, FAULTS, ENVS)


def coverage_cases(data):
    clean = [dict(task=t, method='M1', repetition=1) for t in data['task_ids']]
    fault = []
    for i, task in enumerate(data['task_ids']):
        fault.append(dict(task=task, fault=FAULTS[i % len(FAULTS)], environment=ENVS[i % len(ENVS)],
                          repetition=1, method_order=METHODS[i % 4:] + METHODS[:i % 4]))
    return clean, fault


def setup(args):
    data = load_v5(args.protocol)
    config = data['config']
    install_backend(args.backend, config)
    output = args.output.resolve()
    if output.exists():
        raise SystemExit('Refusing to overwrite an existing output directory')
    output.mkdir(parents=True)
    (output / 'protocol.json').write_text(json.dumps(dict(
        mode=('v5_shared_prefix_coverage' if args.coverage else 'v5_shared_prefix_formal'),
        formal=bool(args.formal), source_protocol=str(args.protocol), model=config.model,
        config_digest=config.digest(), backend=args.backend,
        note='Prefix physically once; branches share fault id, snapshot and outbox. '
             'Prefix failures are reported separately and never enter a recovery denominator.'),
        indent=2) + '\n')
    shared = rp2.DeepSeekBudget(config, 'v5-' + time.strftime('%Y%m%dT%H%M%SZ', time.gmtime()))
    return data, config, output, shared, pw.raw_source()


def run_coverage(args):
    data, config, output, shared, raw = setup(args)
    started = time.monotonic(); records = []; results = []
    def flush():
        (output / 'summary.json').write_text(json.dumps(dict(
            cases=records, outcomes=results, physical_usage=shared.snapshot(),
            elapsed_s=time.monotonic() - started), indent=2) + '\n')
    clean, fault = coverage_cases(data)
    for case in clean:
        results.append(run_clean(case, data, output, shared, raw))
    for case in fault:
        record, rows = run_case(case, data, output, shared, raw)
        records.append(record); results.extend(rows); flush()
    faults = [r for r in results if r.get('fault') not in (None, 'none')]
    per_method = {m: sum(1 for r in faults if r['method'] == m and r.get('complete')) for m in METHODS}
    per_fault = {f: sum(1 for r in faults if r['fault'] == f and r.get('complete')) for f in FAULTS}
    passed = bool(len(faults) == 32 and len(records) == 8
                  and all(not r['prefix_failed'] for r in records)
                  and all(r.get('injection_realized') for r in faults)
                  and any(r.get('complete') for r in results if r.get('fault') == 'none')
                  and all(v >= 1 for v in per_method.values())
                  and all(v >= 1 for v in per_fault.values()))
    gate = dict(passed=passed, prefixes=len(records), outcomes=len(results), faults=len(faults),
                per_method_complete=per_method, per_fault_complete=per_fault,
                prefix_failures=[r['case_id'] for r in records if r['prefix_failed']],
                criteria='A6-like structural coverage for v5: 8 clean + 8 fault prefixes x4 branches; '
                         'prefixes valid; injections realized; each method/fault at least one complete; '
                         'model-level failures reported, not retried.',
                source_protocol=str(args.protocol), config_digest=config.digest())
    (output / 'gate.json').write_text(json.dumps(gate, indent=2) + '\n')
    flush()
    print(json.dumps(dict(event='v5_coverage_gate', passed=passed, prefixes=len(records),
                          outcomes=len(results), faults=len(faults),
                          per_method_complete=per_method, per_fault_complete=per_fault,
                          physical_calls=shared.calls, cost_usd_estimate=shared.cost_usd), indent=2))
    return gate


def run_formal(args):
    data, config, output, shared, raw = setup(args)
    started = time.monotonic(); records = []; results = []
    def flush():
        (output / 'summary.json').write_text(json.dumps(dict(
            cases=records, outcomes=results, physical_usage=shared.snapshot(),
            elapsed_s=time.monotonic() - started), indent=2) + '\n')
    clean = [dict(task=t, method=m, repetition=rep) for t in data['task_ids'] for rep in (1, 2) for m in METHODS]
    for case in clean:
        results.append(run_clean(case, data, output, shared, raw))
    flush()
    for block in data['blocks']:
        case = dict(task=block['task_id'], fault=block['fault'], environment=block['environment'],
                    repetition=block['repetition'], method_order=block['method_order'])
        record, rows = run_case(case, data, output, shared, raw)
        records.append(record); results.extend(rows)
        if len(records) % 10 == 0:
            flush()
        print(json.dumps(dict(prefix=record['case_id'], failed=record['prefix_failed'],
                              outcomes=[(r['method'], r.get('complete'), r.get('recovery_completeness'))
                                        for r in rows])), flush=True)
    flush()
    print(json.dumps(dict(event='v5_formal_complete', prefixes=len(records), outcomes=len(results),
                          prefix_failures=sum(r['prefix_failed'] for r in records),
                          complete=sum(bool(r.get('complete')) for r in results),
                          physical_calls=shared.calls, cost_usd_estimate=shared.cost_usd), indent=2))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--protocol', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--backend', choices=['deepseek', 'offline'], default='deepseek')
    parser.add_argument('--coverage', action='store_true')
    parser.add_argument('--formal', action='store_true')
    args = parser.parse_args()
    if args.coverage:
        run_coverage(args)
    elif args.formal:
        run_formal(args)
    else:
        raise SystemExit('Provide --coverage or --formal')


if __name__ == '__main__':
    main()

