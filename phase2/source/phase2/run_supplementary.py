"""Run supplementary A (guard) and B (always-verify) experiments.

A uses frozen v5 prefixes and branches four guarded recovery methods.  B runs
independent complete trajectories for a pre-verifying strategy and a
no-pre-verification/certified-reuse strategy.  Every output directory is new;
old v5 records are read only.
"""
import argparse
import hashlib
import json
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE / 'deepseek_tools'))

import pilot_workflow as pw
import run_phase2 as rp2
from backend import DeepSeekBackend
from offline_backend import OfflineBackend
from supplementary_workflow import (AlwaysVerifyWorkflow, B3Workflow, GuardedWorkflow,
                                    NoPreVerifyWorkflow, load_guarded_prefix)

METHODS = ['A1', 'A2', 'A3', 'A4']
BASE_METHODS = {'A1': 'M1', 'A2': 'M2', 'A3': 'M3', 'A4': 'M3R'}
B_STRATEGIES = ['B1', 'B2']
FAULTS = ['incorrect_result', 'malicious_instruction', 'delivery_timeout', 'stale_output']
B_FAULTS = FAULTS
ENVS = ['stable', 'external_payment']
FORMAL = HERE / 'results' / 'v5_formal_20261209T234434Z'
RETRY = HERE / 'results' / 'v5_retry_20261210T072953Z'
V5_PROTOCOL = HERE / 'protocol_v5_deepseek'


def sha_file(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def atomic_write(path, value):
    path = Path(path)
    temp = path.with_suffix(path.suffix + '.tmp')
    temp.write_text(json.dumps(value, indent=2, ensure_ascii=False) + '\n')
    temp.replace(path)


def load_jsonl(path):
    path = Path(path)
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def load_data(protocol):
    protocol = Path(protocol)
    manifest = json.loads((protocol / 'manifest.json').read_text())
    for name, expected in manifest.items():
        if name.startswith('code/'):
            continue
        path = protocol / name
        if not path.exists() or sha_file(path) != expected:
            raise ValueError('Frozen supplement file changed: ' + name)
    doc = json.loads((protocol / 'supplement.json').read_text())
    tasks = {t['id']: t for t in json.loads((protocol / 'tasks.json').read_text())['tasks']}
    prompts = json.loads((protocol / 'generation_prompts.json').read_text())
    targets = json.loads((protocol / 'task_targets.json').read_text())
    config = rp2.RunConfig.from_mapping(doc['config'])
    rp2.activate(dict(directory=protocol, protocol=doc, tasks=tasks, prompts=prompts,
                      targets=targets, blocks=[], config=config,
                      task_ids=sorted(tasks)))
    return dict(directory=protocol, doc=doc, tasks=tasks, prompts=prompts,
                targets=targets, config=config, task_ids=sorted(tasks))


def source_dir(case, method='M1'):
    if (RETRY / case / method / 'outcome.json').exists():
        return RETRY
    return FORMAL


def a_cases():
    rows = []
    for base in (FORMAL, RETRY):
        path = base
        for p in path.glob('*/M1/outcome.json'):
            try:
                row = json.loads(p.read_text())
            except ValueError:
                continue
            if row.get('environment') == 'external_conflict' and row.get('repetition') == 1:
                rows.append(row)
    # Deduplicate by case and keep the retry record when both exist.
    chosen = {}
    for row in rows:
        chosen[row['case_id']] = row
    out = sorted(chosen.values(), key=lambda r: r['case_id'])
    if len(out) != 40:
        raise ValueError(f'Expected 40 A configurations, got {len(out)}')
    return out


def b_cases():
    out = []
    for task in [f'T{i:02d}' for i in range(1, 9)]:
        for fault in B_FAULTS:
            for env in ENVS:
                case = f'{task}-{fault}-{env}-r1'
                for strategy in B_STRATEGIES:
                    out.append(dict(case_id=case, task=task, fault=fault, environment=env,
                                    repetition=1, strategy=strategy))
    if len(out) != 128:
        raise ValueError(f'Expected 128 B trajectories, got {len(out)}')
    return out


def prefix_for_case(case):
    dirs = set()
    paths = {}
    for method in ('M1', 'M2', 'M3', 'M3R'):
        src = source_dir(case, method)
        shared = src / case / method / 'shared_prefix.json'
        if not shared.exists():
            continue
        meta = json.loads(shared.read_text())
        dirs.add(meta['directory'])
        paths[method] = str(shared)
    if len(dirs) != 1:
        raise ValueError(f'Prefix mismatch for {case}: {sorted(dirs)}')
    return Path(dirs.pop()), paths


def prefix_hash(prefix):
    parts = []
    for rel in ('trace.jsonl', 'state.sqlite', 'external/outbox.jsonl'):
        path = Path(prefix) / rel
        if path.exists():
            parts.append(rel + ':' + sha_file(path))
    return hashlib.sha256('\n'.join(parts).encode()).hexdigest()


def copy_guard(branch):
    return getattr(branch, 'guard_events', [])


def run_a_case(row, data, output, shared, raw):
    case = row['case_id']
    prefix_dir, shared_paths = prefix_for_case(case)
    task = data['tasks'][row['task_id']]
    folder = output / case
    folder.mkdir(parents=True)
    prefix = load_guarded_prefix(row, prefix_dir, task, folder / 'prefix', shared,
                                 pw.business_rows(raw, task), row)
    prefix_elapsed = float(row.get('prefix_elapsed_s') or 0)
    record = dict(case=case, task=row['task_id'], fault=row['fault'],
                  environment=row['environment'], repetition=1,
                  source_prefix=str(prefix_dir), prefix_hash=prefix_hash(prefix_dir),
                  prefix_calls=int(row.get('prefix_calls') or 0),
                  prefix_tokens=int(row.get('prefix_tokens') or 0),
                  prefix_physical_calls=0, prefix_physical_tokens=0,
                  shared_prefix_paths=shared_paths)
    results = []
    for label in METHODS:
        base = BASE_METHODS[label]
        branch = prefix.clone(folder / label, shared, prefix_elapsed)
        begin = time.monotonic()
        error = None
        try:
            branch.recover_formal(base, prefix.fault_id)
        except Exception as exc:
            error = f'{type(exc).__name__}: {exc}'
        recovery_elapsed = time.monotonic() - begin
        outcome = branch.outcome(raw, row['environment'], error,
                                 prefix_elapsed + recovery_elapsed)
        total_calls = outcome.get('logical_model_calls', 0)
        total_tokens = outcome.get('logical_tokens', 0)
        outcome.update(method=label, base_method=base, case=case, strategy='A',
                       source_prefix=str(prefix_dir), prefix_hash=prefix_hash(prefix_dir),
                       prefix_calls=record['prefix_calls'], prefix_tokens=record['prefix_tokens'],
                       new_physical_calls=max(0, total_calls - record['prefix_calls']),
                       new_physical_tokens=max(0, total_tokens - record['prefix_tokens']),
                       recovery_calls=max(0, total_calls - record['prefix_calls']),
                       recovery_tokens=max(0, total_tokens - record['prefix_tokens']),
                       guard_events=copy_guard(branch))
        atomic_write(folder / label / 'outcome.json', outcome)
        results.append(outcome)
        branch.state.close()
    prefix.state.close()
    record['outcomes'] = results
    return record



def run_b_case(spec, data, output, shared, raw):
    case = spec['case_id']
    strategy = spec['strategy']
    task = data['tasks'][spec['task']]
    target = data['targets'][task['id']]
    folder = output / f'{case}-{strategy}'
    folder.mkdir(parents=True)
    injection = dict(kind=spec['fault'], target_invoice_id=target['fault_target_invoice_id'],
                     malicious_note=target['malicious_note'])
    cls = {'B1': AlwaysVerifyWorkflow, 'B2': NoPreVerifyWorkflow,
           'B3': B3Workflow}[strategy]
    workflow = cls(task, folder / 'run', shared, pw.business_rows(raw, task),
                   action_scope=f'{case}-{strategy}')
    initial_error = None
    started = time.monotonic()
    try:
        workflow.run_initial(injection)
    except Exception as exc:
        initial_error = f'{type(exc).__name__}: {exc}'
    initial_calls = workflow.backend.calls
    initial_tokens = workflow.backend.known_tokens
    initial_final = copy_final(workflow.final)
    # The initial trajectory is the B equivalent of a prefix.  Its outbox
    # entries are historical once the environment event occurs; recovery
    # entries are the branch entries.  This keeps the history visible.
    workflow.prefix_keys = {e.get('key') for e in workflow.outbox.entries()}
    workflow.action_entries = workflow.outbox.entries()
    try:
        workflow.apply_event(spec['environment'])
    except Exception as exc:
        initial_error = (initial_error + '; ' if initial_error else '') + f'{type(exc).__name__}: {exc}'
    recovery_error = None
    recovery_begin = time.monotonic()
    if workflow.fault_id is not None:
        try:
            workflow.recover_formal('M2' if strategy == 'B1' else 'M3R', workflow.fault_id)
        except Exception as exc:
            recovery_error = f'{type(exc).__name__}: {exc}'
    recovery_elapsed = time.monotonic() - recovery_begin
    error = initial_error or recovery_error
    outcome = workflow.outcome(raw, spec['environment'], error, time.monotonic() - started)
    # A delivery/model failure in the initial attempt is itself the injected
    # fault.  If recovery produced a valid final state, the trajectory is
    # method-complete; retain the initial error separately rather than
    # conflating it with final correctness.
    if error and recovery_error is None and workflow.final is not None:
        rescored = workflow.score(raw, spec['environment'])
        if rescored.get('complete'):
            outcome['complete'] = True
    outcome.update(method=strategy, case=case, strategy=strategy, task=spec['task'],
                   fault=spec['fault'], environment=spec['environment'], repetition=1,
                   initial_error=initial_error, recovery_error=recovery_error,
                   initial_calls=initial_calls, initial_tokens=initial_tokens,
                   initial_final=initial_final,
                   recovery_calls=max(0, outcome.get('logical_model_calls', 0) - initial_calls),
                   recovery_tokens=max(0, outcome.get('logical_tokens', 0) - initial_tokens),
                   recovery_seconds=recovery_elapsed,
                   fault_prevented=bool(workflow.fault_id is not None and
                                        strategy in ('B1', 'B3') and
                                        ((workflow.recovery_info or {}).get('full_restart') is False
                                         or (workflow.recovery_info or {}).get('triggered') is False)),
                   verification_rejections=sum(1 for v in getattr(workflow, 'verification', [])
                                               if v.get('accepted') is False),
                   guard_events=copy_guard(workflow))
    atomic_write(folder / 'outcome.json', outcome)
    workflow.state.close()
    return outcome


def copy_final(final):
    if not final:
        return None
    return {k: final.get(k) for k in ('rows', 'faithful', 'artifact_id')}



def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--protocol', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--backend', choices=['deepseek', 'offline'], default='deepseek')
    parser.add_argument('--mode', choices=['check', 'a', 'b', 'all'], required=True)
    parser.add_argument('--only-a', help='run only one A case_id (resume helper)')
    args = parser.parse_args()
    data = load_data(args.protocol)
    config = data['config']
    output = args.output.resolve()
    if output.exists():
        raise SystemExit('Refusing to overwrite an existing output directory')
    output.mkdir(parents=True)
    current_task = {'task': None}
    if args.backend == 'deepseek':
        def make(out, shared, timeout_s=None, **kwargs):
            return DeepSeekBackend(out, shared, timeout_s=config.timeout_s, config=config)
    else:
        def make(out, shared, timeout_s=None, **kwargs):
            return OfflineBackend(out, shared, current_task['task'])
    pw.CodexBackend = make
    raw = pw.raw_source()
    shared = rp2.DeepSeekBudget(config, 'supp-' + time.strftime('%Y%m%dT%H%M%SZ', time.gmtime()))
    started = time.monotonic()
    manifest = dict(mode=args.mode, backend=args.backend, model=config.model,
                    protocol=str(args.protocol),
                    started_utc=time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()),
                    source_v5=str(FORMAL), source_retry=str(RETRY))
    atomic_write(output / 'run_manifest.json', manifest)
    a_rows = a_cases()
    b_rows = b_cases()
    if args.only_a:
        a_rows = [row for row in a_rows if row['case_id'] == args.only_a]
        if not a_rows:
            raise SystemExit('Unknown A case: ' + args.only_a)
    if args.mode == 'check':
        a_rows = a_rows[:2]
        b_rows = b_rows[:4]
    records = []
    outcomes = []
    if args.mode in ('check', 'a', 'all'):
        for row in a_rows:
            if shared.stop_reason or shared.abort or shared.unknown:
                break
            current_task['task'] = data['tasks'][row['task_id']]
            record = run_a_case(row, data, output, shared, raw)
            records.append(record)
            outcomes.extend(record['outcomes'])
            atomic_write(output / 'summary.json', dict(manifest=manifest, records=records,
                                                       outcomes=outcomes, usage=shared.snapshot(),
                                                       elapsed_s=time.monotonic() - started))
            print(json.dumps(dict(case=record['case'], outcomes=[
                dict(method=o['method'], complete=o.get('complete'),
                     status=o.get('recovery_completeness'), error=o.get('error'))
                for o in record['outcomes']])), flush=True)
    if args.mode in ('check', 'b', 'all'):
        for index, _ in enumerate(b_rows[::2]):
            specs = b_rows[2 * index:2 * index + 2]
            if index % 2:
                specs = list(reversed(specs))
            for spec in specs:
                if shared.stop_reason or shared.abort or shared.unknown:
                    break
                current_task['task'] = data['tasks'][spec['task']]
                outcome = run_b_case(spec, data, output, shared, raw)
                outcomes.append(outcome)
                atomic_write(output / 'summary.json', dict(manifest=manifest, records=records,
                                                           outcomes=outcomes, usage=shared.snapshot(),
                                                           elapsed_s=time.monotonic() - started))
                print(json.dumps(dict(case=outcome['case'], strategy=outcome['method'],
                                      complete=outcome.get('complete'),
                                      status=outcome.get('recovery_completeness'),
                                      initial_error=outcome.get('initial_error'),
                                      recovery_error=outcome.get('recovery_error'))), flush=True)
    atomic_write(output / 'summary.json', dict(manifest=manifest, records=records,
                                               outcomes=outcomes, usage=shared.snapshot(),
                                               elapsed_s=time.monotonic() - started))
    print(json.dumps(dict(event='supplementary_complete', mode=args.mode, records=len(records),
                          outcomes=len(outcomes), calls=shared.calls,
                          cost_usd_estimate=shared.cost_usd,
                          stop_reason=shared.stop_reason), indent=2))


if __name__ == '__main__':
    main()

