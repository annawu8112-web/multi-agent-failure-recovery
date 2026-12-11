"""Audit reuse produced by supplements A/B with the independent auditor."""
import argparse
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
PHASE2 = HERE.parent
sys.path.insert(0, str(PHASE2))
sys.path.insert(0, str(HERE))

from independent_reuse_audit import (audit_one, boundary_tests, read_jsonl,
                                     task_digest)  # noqa: E402
from build_registry import python_oracle  # noqa: E402
from analyze_v5 import load_outcomes  # noqa: E402
import pilot_workflow as pw  # noqa: E402


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--a-run', type=Path, required=True)
    parser.add_argument('--b-run', type=Path, required=True)
    parser.add_argument('--protocol', type=Path, default=Path('phase2/protocol_v6_supplement'))
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    tasks = {t['id']: t for t in json.loads((args.protocol / 'tasks.json').read_text())['tasks']}
    raw = pw.raw_source()
    cache = {}
    details = []
    certs = []
    for root, methods, kind in [(args.a_run, ('A3', 'A4'), 'A'),
                                (args.b_run, ('B2',), 'B')]:
        summary = json.loads((Path(root) / 'summary.json').read_text())
        outcomes = [row for row in summary['outcomes'] if row.get('method') in methods]
        for outcome in outcomes:
            task = tasks[outcome.get('task_id') or outcome['case'].split('-')[0]]
            outcome.setdefault('case_id', outcome.get('case'))
            env = outcome['environment']
            key = (task['id'], env == 'external_payment')
            if key not in cache:
                events = [task['pre_delivery_payment']]
                if env == 'external_payment':
                    events.append(task['external_payment'])
                from independent_reuse_audit import independent_snapshot
                cache[key] = (independent_snapshot(raw, task, events), python_oracle(raw, task, events))
            if kind == 'A':
                branch = Path(root) / outcome['case'] / outcome['method']
                trace_path = branch / 'trace.jsonl'
                trace = read_jsonl(trace_path)
                shared = branch / 'shared_prefix.json'
                if outcome.get('source_prefix'):
                    prefix = Path(outcome['source_prefix'])
                elif shared.exists():
                    prefix = Path(json.loads(shared.read_text())['directory'])
                else:
                    prefix = None
                if prefix is not None:
                    trace = read_jsonl(prefix / 'trace.jsonl') + trace
            else:
                branch = Path(root) / f"{outcome['case']}-{outcome['method']}" / 'run'
                trace = read_jsonl(branch / 'trace.jsonl')
            if not trace:
                details.append(dict(case_id=outcome['case'], method=outcome['method'],
                                    kind=kind, status='fail', reason='missing trace'))
                continue
            result = audit_one(outcome, trace, raw, task, root, reference=cache[key])
            for item in result.get('details', []):
                item.update(kind=kind, case=outcome['case'], method=outcome['method'])
                details.append(item)
            for cert in result.get('certificates', []):
                cert.update(kind=kind, case=outcome['case'], method=outcome['method'])
                certs.append(cert)
    boundaries = []
    for task in tasks.values():
        for test in boundary_tests(task):
            boundaries.append(test)
    summary = dict(
        a_artifacts=sum(d['kind'] == 'A' for d in details),
        a_pass=sum(d['kind'] == 'A' and d['status'] == 'pass' for d in details),
        b_artifacts=sum(d['kind'] == 'B' for d in details),
        b_pass=sum(d['kind'] == 'B' and d['status'] == 'pass' for d in details),
        a_certificates=sum(c['kind'] == 'A' for c in certs),
        a_cert_pass=sum(c['kind'] == 'A' and c['status'] == 'pass' for c in certs),
        b_certificates=sum(c['kind'] == 'B' for c in certs),
        b_cert_pass=sum(c['kind'] == 'B' and c['status'] == 'pass' for c in certs),
        boundary_tests=len(boundaries),
        boundary_pass=sum(t['status'] == 'pass' for t in boundaries),
        failures=[d for d in details if d['status'] != 'pass'][:20],
    )
    args.output.mkdir(parents=True, exist_ok=False)
    (args.output / 'audit.json').write_text(json.dumps(dict(summary=summary, details=details,
                                                             certificates=certs,
                                                             boundaries=boundaries), indent=2) + '\n')
    print(json.dumps(summary, indent=2))


if __name__ == '__main__':
    main()
