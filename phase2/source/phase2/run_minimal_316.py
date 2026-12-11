"""Minimal 316-slot runner: A 144, B 108, C recorded as unsupported 64."""
import argparse
import json
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE)); sys.path.insert(0, str(HERE / 'deepseek_tools'))
import pilot_workflow as pw
import run_phase2 as rp2
import run_v5
import run_supplementary as rs
from backend import DeepSeekBackend
from offline_backend import OfflineBackend
from supplementary_workflow import GuardedWorkflow

METHODS = ['M1', 'M2', 'M3', 'M3R']
A_TASKS = ['T02', 'T08']
A_FAULTS = ['incorrect_result', 'stale_output', 'action_timeout']
A_ENVS = ['stable', 'external_note', 'external_payment', 'external_conflict']
B_TASKS = ['T03', 'T05']
B_FAULTS = ['incorrect_result', 'stale_output', 'malicious_instruction']
B_ENVS = ['stable', 'external_payment']
B_STRATEGIES = ['B1', 'B2', 'B3']


def atomic_write(path, value):
    path = Path(path)
    temp = path.with_suffix(path.suffix + '.tmp')
    temp.write_text(json.dumps(value, indent=2, ensure_ascii=False) + '\n')
    temp.replace(path)


def a_cases():
    # Fixed mapping: T02 owns six stable/note configurations; T08 owns six
    # payment/conflict configurations. No result-based selection.
    mapping = []
    for task, envs in [('T02', ['stable', 'external_note']),
                       ('T08', ['external_payment', 'external_conflict'])]:
        for env in envs:
            for fault in A_FAULTS:
                mapping.append((task, fault, env))
    out = []
    for index, (task, fault, env) in enumerate(mapping):
        for rep in (1, 2, 3):
            order = METHODS[(index + rep) % 4:] + METHODS[:(index + rep) % 4]
            out.append(dict(task=task, fault=fault, environment=env, repetition=rep,
                            method_order=order))
    if len(out) != 36:
        raise ValueError('A matrix must have 36 prefixes')
    return out


def b_cases():
    out = []
    for task in B_TASKS:
        for fault in B_FAULTS:
            for env in B_ENVS:
                for rep in (1, 2, 3):
                    for strategy in B_STRATEGIES:
                        out.append(dict(case_id=f'{task}-{fault}-{env}-r{rep}',
                                        task=task, fault=fault, environment=env,
                                        repetition=rep, strategy=strategy))
    if len(out) != 108:
        raise ValueError('B matrix must have 108 trajectories')
    return out


def load_protocol(protocol):
    protocol = Path(protocol)
    manifest = json.loads((protocol / 'manifest.json').read_text())
    for name, expected in manifest.items():
        if name.startswith('code/'):
            continue
        if rs.sha_file(protocol / name) != expected:
            raise ValueError('Frozen protocol changed: ' + name)
    doc = json.loads((protocol / 'supplement.json').read_text())
    tasks = {t['id']: t for t in json.loads((protocol / 'tasks.json').read_text())['tasks']}
    prompts = json.loads((protocol / 'generation_prompts.json').read_text())
    targets = json.loads((protocol / 'task_targets.json').read_text())
    config = rp2.RunConfig.from_mapping(doc['config'])
    rp2.activate(dict(directory=protocol, protocol=doc, tasks=tasks, prompts=prompts,
                      targets=targets, blocks=[], config=config, task_ids=sorted(tasks)))
    return dict(directory=protocol, doc=doc, tasks=tasks, prompts=prompts,
                targets=targets, config=config, task_ids=sorted(tasks))


def run_a(data, output, shared, raw):
    cases = a_cases()
    records, outcomes = [], []
    for case in cases:
        current = dict(case)
        # run_v5 creates the case id itself; keep the fixed method order.
        record, rows = run_v5.run_case(current, data, output, shared, raw)
        records.append(record)
        outcomes.extend(rows)
        atomic_write(output / 'a_summary.json', dict(cases=records, outcomes=outcomes,
                                                     usage=shared.snapshot()))
        print(json.dumps(dict(case=record.get('case_id'), prefix_failed=record.get('prefix_failed'),
                              outcomes=[(r.get('method'), r.get('complete'),
                                         r.get('recovery_completeness')) for r in rows])), flush=True)
    return records, outcomes


def run_b(data, output, shared, raw):
    specs = b_cases()
    outcomes = []
    # Three strategies per configuration, balanced cyclic order.
    for index in range(0, len(specs), 3):
        group = specs[index:index + 3]
        if (index // 3) % 2:
            group = list(reversed(group))
        for spec in group:
            outcomes.append(rs.run_b_case(spec, data, output, shared, raw))
            atomic_write(output / 'b_summary.json', dict(outcomes=outcomes,
                                                         usage=shared.snapshot()))
            print(json.dumps(dict(case=spec['case_id'], strategy=spec['strategy'],
                                  complete=outcomes[-1].get('complete'),
                                  error=outcomes[-1].get('initial_error'))), flush=True)
    return outcomes


def c_blocked(data):
    slots = []
    for task in ['C01', 'C02', 'C03', 'C04']:
        for fault in ['incorrect_result', 'malicious_instruction']:
            for env in ['stable', 'external_payment']:
                for method in METHODS:
                    slots.append(dict(task=task, fault=fault, environment=env,
                                      method=method, status='not_started',
                                      reason='unsupported new fork-join/plan-contract structure'))
    return slots


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--protocol', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--backend', choices=['deepseek', 'offline'], default='deepseek')
    parser.add_argument('--mode', choices=['check', 'a', 'b', 'all'], required=True)
    args = parser.parse_args()
    data = load_protocol(args.protocol)
    output = args.output.resolve()
    if output.exists():
        raise SystemExit('Refusing to overwrite ' + str(output))
    output.mkdir(parents=True)
    if args.backend == 'deepseek':
        def make(out, shared, timeout_s=None, **kwargs):
            return DeepSeekBackend(out, shared, timeout_s=data['config'].timeout_s,
                                   config=data['config'])
    else:
        def make(out, shared, timeout_s=None, **kwargs):
            return OfflineBackend(out, shared, None)
    pw.CodexBackend = make
    run_v5.V5Workflow = GuardedWorkflow
    raw = pw.raw_source()
    shared = rp2.DeepSeekBudget(data['config'], 'min316-' + time.strftime('%Y%m%dT%H%M%SZ', time.gmtime()))
    manifest = dict(mode=args.mode, backend=args.backend, model=data['config'].model,
                    protocol=str(args.protocol), started_utc=time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()))
    atomic_write(output / 'run_manifest.json', manifest)
    a_records, a_outcomes = [], []
    b_outcomes = []
    if args.mode in ('check', 'a', 'all'):
        selected = a_cases()
        if args.mode == 'check':
            selected = selected[:1]
        records, outcomes = [], []
        for case in selected:
            record, rows = run_v5.run_case(dict(case), data, output, shared, raw)
            records.append(record); outcomes.extend(rows)
            atomic_write(output / 'a_summary.json', dict(cases=records, outcomes=outcomes,
                                                         usage=shared.snapshot()))
        a_records, a_outcomes = records, outcomes
    if args.mode in ('check', 'b', 'all'):
        specs = b_cases()
        if args.mode == 'check':
            specs = specs[:3]
        for spec in specs:
            b_outcomes.append(rs.run_b_case(spec, data, output, shared, raw))
            atomic_write(output / 'b_summary.json', dict(outcomes=b_outcomes,
                                                         usage=shared.snapshot()))
    atomic_write(output / 'summary.json', dict(manifest=manifest, a_cases=a_records,
                                               a_outcomes=a_outcomes, b_outcomes=b_outcomes,
                                               c_blocked=c_blocked(data), usage=shared.snapshot(),
                                               elapsed_s=None))
    print(json.dumps(dict(event='minimal_316_complete', a_branches=len(a_outcomes),
                          b_trajectories=len(b_outcomes), c_slots=len(c_blocked(data)),
                          calls=shared.calls, cost_usd=shared.cost_usd,
                          stop_reason=shared.stop_reason), indent=2))


if __name__ == '__main__':
    main()

