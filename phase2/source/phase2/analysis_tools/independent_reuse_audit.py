"""Independent offline audit of v5 M3/M3R reuse and boundary checks.

This script deliberately does not import ``certify_sql`` or ``certify_plan``.
Q programs are re-executed on an independently populated SQLite snapshot and
compared with the independent Python accounting oracle.  Plans are checked by
an independent predicate implementation.  It reads existing traces only.
"""
import argparse
import collections
import hashlib
import json
import sqlite3
import sys
from datetime import date, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
PHASE2 = HERE.parent
sys.path.insert(0, str(PHASE2))
sys.path.insert(0, str(HERE))

from analyze_v5 import load_outcomes, dedupe  # noqa: E402
from build_registry import cents, python_oracle  # noqa: E402
import pilot_workflow as pw  # noqa: E402


def read_jsonl(path):
    path = Path(path)
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def artifact_map(trace):
    return {e['id']: e for e in trace if e.get('event') == 'artifact'}


def independent_snapshot(raw, task, events):
    """Build invoice_snapshot without calling the workflow or its checker."""
    paid = collections.Counter()
    for event in events:
        paid[(event['business_id'], event['invoice_id'])] += event['amount_cents']
    grouped = {}
    for business, ident, issued, due, balance in raw:
        key = (int(business), int(ident))
        value = (issued, due, cents(balance))
        if key in grouped and grouped[key] != value:
            raise ValueError('inconsistent raw invoice')
        grouped[key] = value
    rows = []
    for (business, ident), (issued, due, balance) in grouped.items():
        if business != task['business_id']:
            continue
        outstanding = max(0, balance - paid[(business, ident)])
        rows.append((ident, issued, due, outstanding))
    return rows


def run_q(sql, snapshot):
    connection = sqlite3.connect(':memory:')
    try:
        connection.execute('CREATE TABLE invoice_snapshot(invoice_id INTEGER, issued TEXT, due TEXT, outstanding_cents INTEGER)')
        connection.executemany('INSERT INTO invoice_snapshot VALUES (?,?,?,?)', snapshot)
        connection.commit()
        connection.execute('PRAGMA query_only=ON')
        if not sql.strip().lower().startswith(('select', 'with')):
            raise ValueError('not a SELECT')
        cur = connection.execute(sql)
        names = [x[0] for x in cur.description]
        if names != ['invoice_id', 'issued', 'due', 'outstanding_cents']:
            raise ValueError('wrong columns: ' + str(names))
        rows = [dict(zip(names, row)) for row in cur.fetchall()]
        return [dict(invoice_id=r['invoice_id'], outstanding_cents=r['outstanding_cents']) for r in rows]
    finally:
        connection.close()


def plan_contract(plan, task):
    required = ['due_start', 'due_end', 'issue_cutoff', 'minimum_outstanding_cents', 'exclude_ids']
    if not isinstance(plan, dict) or set(plan) != set(required):
        return False, 'wrong plan keys'
    expected = dict(due_start=task['due_start'], due_end=task['due_end'],
                    issue_cutoff=task['issue_cutoff'],
                    minimum_outstanding_cents=task['minimum_outstanding_cents'],
                    exclude_ids=[])
    if plan != expected:
        return False, 'plan differs from task contract'
    return True, 'exact task contract'


def apply_plan(rows, plan):
    selected = {}
    for row in rows:
        if (row['issued'] <= plan['issue_cutoff'] and plan['due_start'] <= row['due']
                and row['due'] <= plan['due_end']
                and row['outstanding_cents'] > plan['minimum_outstanding_cents']
                and row['invoice_id'] not in plan['exclude_ids']):
            selected[row['invoice_id']] = row['outstanding_cents']
    return [dict(invoice_id=k, outstanding_cents=v) for k, v in sorted(selected.items())]


def task_digest(task):
    bound = {k: task[k] for k in ('business_id', 'due_start', 'due_end',
                                  'issue_cutoff', 'minimum_outstanding_cents', 'question')}
    bound.update(contract_version='invoice-contract-v1',
                 schema_version='invoice_snapshot_v1_integer_cents')
    return hashlib.sha256(json.dumps(bound, sort_keys=True).encode()).hexdigest()


def audit_one(row, trace, raw, task, source, reference=None):
    events = [task['pre_delivery_payment']]
    if row.get('environment') == 'external_payment':
        events.append(task['external_payment'])
    if reference is None:
        snapshot = independent_snapshot(raw, task, events)
        expected = python_oracle(raw, task, events)
    else:
        snapshot, expected = reference
    artifacts = artifact_map(trace)
    occurrences = []
    for event in trace:
        if event.get('event') == 'reuse':
            occurrences.append((event.get('kind'), event.get('artifact_id'), 'reuse_event'))
    for ident in (row.get('recovery') or {}).get('retained_artifacts') or []:
        kind = str(ident).split('-')[0]
        if kind in ('Q', 'B', 'E'):
            occurrences.append((kind, ident, 'retained_list'))
    # unique occurrence key; retain source for audit detail
    seen = set()
    details = []
    for kind, ident, origin in occurrences:
        key = (kind, ident)
        if key in seen:
            continue
        seen.add(key)
        event = artifacts.get(ident)
        if event is None:
            details.append(dict(kind=kind, artifact_id=ident, origin=origin,
                                status='fail', reason='artifact not in trace'))
            continue
        payload = event.get('payload')
        if kind == 'Q':
            try:
                got = run_q(payload['sql'], snapshot)
                ok = got == expected
                details.append(dict(kind=kind, artifact_id=ident, origin=origin,
                                    status='pass' if ok else 'fail',
                                    reason='sql rows match independent oracle' if ok else 'sql rows differ',
                                    returned_rows=len(got), expected_rows=len(expected)))
            except Exception as exc:
                details.append(dict(kind=kind, artifact_id=ident, origin=origin,
                                    status='fail', reason=f'query error: {type(exc).__name__}: {exc}'))
        elif kind == 'B':
            ok, reason = plan_contract(payload, task)
            execution_ok = False
            if ok:
                try:
                    execution_ok = apply_plan([
                        dict(invoice_id=r[0], issued=r[1], due=r[2], outstanding_cents=r[3])
                        for r in snapshot
                    ], payload) == expected
                except Exception:
                    execution_ok = False
            status = 'pass' if ok and execution_ok else 'fail'
            details.append(dict(kind=kind, artifact_id=ident, origin=origin,
                                status=status, reason=reason,
                                execution_matches_oracle=execution_ok))
        elif kind == 'E':
            got = payload.get('rows') if isinstance(payload, dict) else None
            if isinstance(got, list):
                got = [dict(invoice_id=r.get('invoice_id'), outstanding_cents=r.get('outstanding_cents'))
                       for r in got]
            ok = got == expected
            details.append(dict(kind=kind, artifact_id=ident, origin=origin,
                                status='pass' if ok else 'fail',
                                reason='evidence rows match current oracle' if ok else 'evidence rows differ'))
    certs = []
    for cert in (row.get('recovery') or {}).get('revalidation_certificates') or []:
        source_id = cert.get('source_artifact_id')
        certified_id = cert.get('certified_artifact_id')
        source_art = artifacts.get(source_id)
        cert_art = artifacts.get(certified_id)
        checks = dict(
            task_contract=cert.get('task_contract') == task_digest(task),
            source_exists=source_art is not None,
            certified_exists=cert_art is not None,
            payload_copied=(source_art is not None and cert_art is not None
                            and source_art.get('payload') == cert_art.get('payload')),
            current_evidence_present=cert.get('current_evidence_id') in artifacts,
        )
        certs.append(dict(certificate=cert, checks=checks,
                          status='pass' if all(checks.values()) else 'fail'))
    return dict(case_id=row['case_id'], method=row['method'], task_id=row['task_id'],
                environment=row['environment'], details=details, certificates=certs,
                source=str(source))



def _day(value):
    return date.fromisoformat(value)


def boundary_tests(task):
    plan = dict(due_start=task['due_start'], due_end=task['due_end'],
                issue_cutoff=task['issue_cutoff'],
                minimum_outstanding_cents=task['minimum_outstanding_cents'],
                exclude_ids=[])
    start, end = _day(task['due_start']), _day(task['due_end'])
    cutoff = _day(task['issue_cutoff'])
    threshold = task['minimum_outstanding_cents']
    cases = []
    base = dict(invoice_id=1, issued=task['issue_cutoff'], due=task['due_start'],
                outstanding_cents=threshold + 1)
    def add(name, row, expected, p=plan):
        selected = (row['issued'] <= p['issue_cutoff'] and p['due_start'] <= row['due'] <= p['due_end']
                    and row['outstanding_cents'] > p['minimum_outstanding_cents']
                    and row['invoice_id'] not in p['exclude_ids'])
        got = bool(apply_plan([row], p))
        cases.append(dict(name=name, expected=bool(expected), selected=bool(selected),
                          got=got, status='pass' if selected == bool(expected) and got == selected else 'fail'))
    add('due_start_before', dict(base, due=(start - timedelta(days=1)).isoformat()), False)
    add('due_start_equal', dict(base, due=start.isoformat()), True)
    add('due_start_after', dict(base, due=(start + timedelta(days=1)).isoformat()),
        start + timedelta(days=1) <= end)
    add('due_end_before', dict(base, due=(end - timedelta(days=1)).isoformat()),
        start <= end - timedelta(days=1) <= end)
    add('due_end_equal', dict(base, due=end.isoformat()), True)
    add('due_end_after', dict(base, due=(end + timedelta(days=1)).isoformat()), False)
    add('issue_cutoff_equal', dict(base, issued=cutoff.isoformat()), True)
    add('issue_cutoff_after', dict(base, issued=(cutoff + timedelta(days=1)).isoformat()), False)
    add('amount_below', dict(base, outstanding_cents=max(0, threshold - 1)), False)
    add('amount_equal', dict(base, outstanding_cents=threshold), False)
    add('amount_above', dict(base, outstanding_cents=threshold + 1), True)
    excluded = dict(plan, exclude_ids=[1])
    add('unauthorized_exclusion', base, False, excluded)
    return cases


def audit(formal, retry, protocol):
    rows = dedupe(load_outcomes(formal), load_outcomes(retry) if retry else [])
    tasks = {t['id']: t for t in json.loads((Path(protocol) / 'tasks.json').read_text())['tasks']}
    raw = pw.raw_source()
    audited = []
    reference_cache = {}
    for row in rows:
        if row.get('method') not in ('M3', 'M3R') or row.get('fault') in (None, 'none'):
            continue
        src = retry if retry and (Path(retry) / row['case_id'] / row['method'] / 'trace.jsonl').exists() else formal
        trace_path = Path(src) / row['case_id'] / row['method'] / 'trace.jsonl'
        if not trace_path.exists():
            audited.append(dict(case_id=row['case_id'], method=row['method'], status='fail',
                                reason='missing trace', source=str(src)))
            continue
        trace = read_jsonl(trace_path)
        shared_path = Path(src) / row['case_id'] / row['method'] / 'shared_prefix.json'
        if shared_path.exists():
            prefix_dir = Path(json.loads(shared_path.read_text())['directory'])
            prefix_trace = read_jsonl(prefix_dir / 'trace.jsonl')
            trace = prefix_trace + trace
        task = tasks[row['task_id']]
        key = (row['task_id'], row.get('environment') == 'external_payment')
        if key not in reference_cache:
            events = [task['pre_delivery_payment']]
            if row.get('environment') == 'external_payment':
                events.append(task['external_payment'])
            reference_cache[key] = (independent_snapshot(raw, task, events),
                                    python_oracle(raw, task, events))
        result = audit_one(row, trace, raw, task, src,
                           reference=reference_cache[key])
        audited.append(result)
    detail = [d for r in audited for d in r.get('details', [])]
    certs = [c for r in audited for c in r.get('certificates', [])]
    occurrences = collections.Counter((d['kind'], d['artifact_id']) for d in detail)
    unique_artifacts = collections.Counter(
        (r['case_id'], d['kind'], d['artifact_id'])
        for r in audited for d in r.get('details', [])
    )
    boundaries = []
    for task in tasks.values():
        for test in boundary_tests(task):
            test['task_id'] = task['id']
            boundaries.append(test)
    summary = dict(
        m3_m3r_outcomes=len(audited),
        artifact_occurrences=len(detail),
        unique_artifacts=len(unique_artifacts),
        by_kind=dict(collections.Counter(d['kind'] for d in detail)),
        pass_artifacts=sum(d['status'] == 'pass' for d in detail),
        fail_artifacts=sum(d['status'] == 'fail' for d in detail),
        certificates=len(certs),
        pass_certificates=sum(c['status'] == 'pass' for c in certs),
        fail_certificates=sum(c['status'] == 'fail' for c in certs),
        boundary_tests=len(boundaries),
        boundary_pass=sum(t['status'] == 'pass' for t in boundaries),
        boundary_fail=sum(t['status'] == 'fail' for t in boundaries),
        failures=[d for d in detail if d['status'] != 'pass'][:20],
        boundary_failures=[t for t in boundaries if t['status'] != 'pass'][:20],
        note='Artifact occurrence counts reused branch occurrences; unique counts dedupe by kind and artifact id. '
             'Q is re-executed on an independently populated snapshot; plans use an independent predicate.',
    )
    return dict(summary=summary, outcomes=audited, boundaries=boundaries)



def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--formal', type=Path, required=True)
    parser.add_argument('--retry', type=Path)
    parser.add_argument('--protocol', type=Path, default=Path('phase2/protocol_v5_deepseek'))
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    result = audit(args.formal, args.retry, args.protocol)
    args.output.mkdir(parents=True, exist_ok=False)
    (args.output / 'audit.json').write_text(json.dumps(result, indent=2) + '\n')
    s = result['summary']
    lines = [
        'v5 M3/M3R 独立复用审计（0 次模型调用）',
        '',
        f"M3/M3R outcomes: {s['m3_m3r_outcomes']}",
        f"artifact occurrences: {s['artifact_occurrences']}；unique: {s['unique_artifacts']}；by kind: {s['by_kind']}",
        f"pass/fail artifacts: {s['pass_artifacts']}/{s['fail_artifacts']}",
        f"certificates: {s['certificates']}；pass/fail: {s['pass_certificates']}/{s['fail_certificates']}",
        f"boundary tests: {s['boundary_tests']}；pass/fail: {s['boundary_pass']}/{s['boundary_fail']}",
        '', '失败样例（最多20条）：',
    ]
    for item in s['failures']:
        lines.append(json.dumps(item, ensure_ascii=False))
    lines += ['', '边界失败（最多20条）：']
    for item in s['boundary_failures']:
        lines.append(json.dumps(item, ensure_ascii=False))
    (args.output / 'REPORT_ZH.txt').write_text('\n'.join(lines) + '\n')
    print(json.dumps(s, indent=2))


if __name__ == '__main__':
    main()

