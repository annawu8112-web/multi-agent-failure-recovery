"""Inspect or rerun precisely the report's 36 policy trajectories + 48 branches.

Default: print the schedule without importing an inference backend. --execute
starts new paid inference; archived results and the report are never modified.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import sys
import time

HERE = Path(__file__).resolve().parent
SOURCE = HERE / 'source'
PROTOCOL = SOURCE / 'phase2/protocol_v7_minimal'
AMENDMENT = SOURCE / 'deadline_extension/amendment.json'
DB_HASH = '89f890e3d55db08fe7f32fcfead6f56e22a3ab2615f9fc382f30e29ce9b94763'


def plan():
    amendment = json.loads(AMENDMENT.read_text())
    a, b = amendment['a_specs'], amendment['b_specs']
    expected_a = {(t, f, e) for t, es in [('T02', ['stable', 'external_note']),
        ('T08', ['external_payment', 'external_conflict'])] for e in es
        for f in ['incorrect_result', 'stale_output', 'action_timeout']}
    expected_b = {(t, f, e, s) for t in ['T03', 'T05']
        for f in ['incorrect_result', 'stale_output', 'malicious_instruction']
        for e in ['stable', 'external_payment'] for s in ['B1', 'B2', 'B3']}
    assert len(a) == 12 and {(x['task'], x['fault'], x['environment']) for x in a} == expected_a
    assert len(b) == 36 and {(x['task'], x['fault'], x['environment'], x['strategy']) for x in b} == expected_b
    assert all(x['repetition'] == 1 for x in a + b)
    assert all(sorted(x['method_order']) == ['M1', 'M2', 'M3', 'M3R'] for x in a)
    assert all(x['case_id'] == f"{x['task']}-{x['fault']}-{x['environment']}-r1" for x in b)
    return dict(order=['B36', 'A48'], a_prefixes=12, a_planned_branches=48,
        b_planned_trajectories=36, a_specs=a, b_specs=b,
        config=json.loads((PROTOCOL / 'supplement.json').read_text())['config'],
        amendment_sha256=hashlib.sha256(AMENDMENT.read_bytes()).hexdigest(),
        scope='Fresh serial replication of the reported primary subset only. No extra repetitions, prechecks, or unimplemented tasks. Not an exact replay of historical model outputs or timing.')


def execute_schedule(schedule, data, output, shared, raw, runner):
    """Use archived case functions; persist partial results on interruption."""
    result = dict(status='running', a_cases=[], a_outcomes=[], b_outcomes=[],
                  attempted_b=0, attempted_a_prefixes=0, elapsed_s=0)
    started = time.monotonic()
    def save():
        result['usage'] = shared.snapshot()
        result['elapsed_s'] = time.monotonic() - started
        runner.atomic_write(output / 'summary.json', result)
    save()
    try:
        for spec in schedule['b_specs']:
            result['attempted_b'] += 1
            save()
            result['b_outcomes'].append(runner.rs.run_b_case(dict(spec), data, output, shared, raw))
            save()
        for spec in schedule['a_specs']:
            result['attempted_a_prefixes'] += 1
            save()
            record, rows = runner.run_v5.run_case(dict(spec), data, output, shared, raw)
            result['a_cases'].append(record)
            result['a_outcomes'].extend(rows)
            save()
        result['status'] = 'schedule_finished'
    except BaseException as exc:
        result['status'] = 'interrupted'
        # Exceptions may contain provider details; full traces belong to the backend.
        result['interruption_type'] = type(exc).__name__
        raise
    finally:
        save()
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--execute', action='store_true', help='Launch new paid DeepSeek inference')
    parser.add_argument('--database', type=Path, help='Authorized pinned BookSQL accounting.sqlite')
    parser.add_argument('--output', type=Path, help='New directory for new run traces and results')
    args = parser.parse_args()
    schedule = plan()
    if not args.execute:
        print(json.dumps(schedule, indent=2))
        return
    if not args.database or not args.output:
        parser.error('--execute requires --database and --output')
    if not os.environ.get('DEEPSEEK_API_KEY', '').strip():
        parser.error('Set DEEPSEEK_API_KEY locally before execution')
    database = args.database.resolve(strict=True)
    if hashlib.sha256(database.read_bytes()).hexdigest() != DB_HASH:
        parser.error('BookSQL database checksum mismatch')
    output = args.output.resolve()
    if output.exists():
        parser.error('Output already exists; choose a new directory. Existing runs are never overwritten or silently resumed.')
    sys.path[:0] = [str(SOURCE / 'phase2'), str(SOURCE / 'phase2/deepseek_tools')]
    import run_minimal_316 as runner
    data = runner.load_protocol(PROTOCOL)
    # The task scorer reads only this pinned database; no global symlink is needed.
    runner.pw.DB = database
    raw = runner.pw.raw_source()
    def make(out, shared, timeout_s=None, **kwargs):
        return runner.DeepSeekBackend(out, shared, timeout_s=data['config'].timeout_s, config=data['config'])
    runner.pw.CodexBackend = make
    runner.run_v5.V5Workflow = runner.GuardedWorkflow
    shared = runner.rp2.DeepSeekBudget(data['config'], 'report84-' + time.strftime('%Y%m%dT%H%M%SZ', time.gmtime()))
    output.mkdir(parents=True)
    runner.atomic_write(output / 'run_manifest.json', dict(schedule=schedule,
        started_utc=time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()),
        database_sha256=DB_HASH, runner_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        source_sha256={str(p.relative_to(SOURCE)):hashlib.sha256(p.read_bytes()).hexdigest()
                       for p in sorted(SOURCE.rglob('*')) if p.is_file() and p.suffix in ('.py','.json')}))
    result = execute_schedule(schedule, data, output, shared, raw, runner)
    print(json.dumps(dict(status=result['status'], a_recorded=len(result['a_outcomes']),
        b_recorded=len(result['b_outcomes']), output=str(output),
        note='Schedule completion is not task success. Retain failed outcomes and unreached branches.'), indent=2))

if __name__ == '__main__':
    main()
