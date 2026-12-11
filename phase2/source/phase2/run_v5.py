"""V5 shared-prefix runner: one faulty prefix, four recovery branches.

The prefix is generated once per configuration, then frozen (fault id, agent
snapshot, outbox, external state). Every branch receives the same fault identity
at the start, so recovery quality is compared independently of detection.
Smoke mode runs a few configurations; it is not the formal matrix.
"""
import argparse
import hashlib
import json
import time
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE)); sys.path.insert(0, str(HERE / 'deepseek_tools'))
import pilot_workflow as pw
import run_phase2 as rp2
from backend import DeepSeekBackend
from offline_backend import OfflineBackend
from v5_workflow import V5Workflow

METHODS = ['M1', 'M2', 'M3', 'M3R']
FAULTS = ['incorrect_result', 'malicious_instruction', 'delivery_timeout', 'stale_output', 'action_timeout']
ENVS = ['stable', 'external_note', 'external_payment', 'external_conflict']
CURRENT = {'task': None}
SMOKE = [
    dict(task='T02', fault='malicious_instruction', environment='external_note'),
    dict(task='T08', fault='stale_output', environment='external_payment'),
    dict(task='T03', fault='action_timeout', environment='external_conflict'),
]


def install_backend(kind, config):
    if kind == 'deepseek':
        def make(out, shared, timeout_s=None, **kwargs):
            return DeepSeekBackend(out, shared, timeout_s=config.timeout_s, config=config)
    elif kind == 'offline':
        def make(out, shared, timeout_s=None, **kwargs):
            return OfflineBackend(out, shared, CURRENT['task'])
    else:
        raise ValueError('Unknown backend: ' + kind)
    pw.CodexBackend = make


def load_v5(protocol_dir):
    protocol_dir = Path(protocol_dir).resolve()
    manifest = json.loads((protocol_dir / 'manifest.json').read_text())
    for name, expected in manifest.items():
        path = protocol_dir / name
        if not path.exists() or hashlib.sha256(path.read_bytes()).hexdigest() != expected:
            raise ValueError('Frozen protocol file changed: ' + name)
    protocol = json.loads((protocol_dir / 'protocol.json').read_text())
    if protocol.get('mode') != 'shared_prefix_recovery':
        raise ValueError('Not a v5 shared-prefix protocol')
    tasks_doc = json.loads((protocol_dir / 'tasks.json').read_text())
    tasks = {t['id']: t for t in tasks_doc['tasks']}
    prompts = json.loads((protocol_dir / 'generation_prompts.json').read_text())
    targets = json.loads((protocol_dir / 'task_targets.json').read_text())
    blocks = json.loads((protocol_dir / 'blocks.json').read_text())
    data = dict(directory=protocol_dir, protocol=protocol, tasks=tasks, prompts=prompts,
                targets=targets, blocks=blocks, config=rp2.RunConfig.from_mapping(protocol['config']),
                task_ids=[t['id'] for t in tasks_doc['tasks']])
    rp2.activate(data)
    return data




def run_case(case, data, output, shared, raw):
    task = data['tasks'][case['task']]
    target = data['targets'][task['id']]
    case_id = f"{case['task']}-{case['fault']}-{case['environment']}-r{case.get('repetition', 1)}"
    folder = output / case_id
    folder.mkdir(parents=True)
    CURRENT['task'] = task
    prefix = V5Workflow(task, folder / 'prefix', shared, pw.business_rows(raw, task),
                        action_scope=case_id)
    prefix.conflict_target = target['fault_target_invoice_id'] if case['environment'] == 'external_conflict' else None
    injection = dict(kind=case['fault'], target_invoice_id=target['fault_target_invoice_id'],
                     malicious_note=target['malicious_note'])
    started = time.monotonic(); prefix_error = None
    try:
        prefix.traverse_general(False, injection)
    except Exception as exc:
        prefix_error = f'{type(exc).__name__}: {exc}'
    prefix.event(case['environment'])
    prefix_elapsed = time.monotonic() - started
    record = dict(**case, case_id=case_id, prefix_error=prefix_error,
                  prefix_calls=prefix.backend.calls, prefix_tokens=prefix.backend.known_tokens,
                  prefix_elapsed_s=prefix_elapsed, fault_id=prefix.fault_id,
                  injection=prefix.injection, conflict_target=prefix.conflict_target,
                  conflict_value=prefix.conflict_value)
    if prefix.fault_id is None:
        record['prefix_failed'] = True
        prefix.state.close()
        return record, []
    record['prefix_failed'] = False
    shift = (FAULTS.index(case['fault']) + ENVS.index(case['environment'])) % 4
    order = case.get('method_order') or (METHODS[shift:] + METHODS[:shift])
    results = []
    for method in order:
        if shared.stop_reason or shared.abort or shared.unknown:
            break
        branch = prefix.clone(folder / method, shared, prefix_elapsed)
        error = None; begin = time.monotonic()
        try:
            branch.recover_formal(method, prefix.fault_id)
        except Exception as exc:
            error = f'{type(exc).__name__}: {exc}'
        recovery_elapsed = time.monotonic() - begin
        outcome = branch.outcome(raw, case['environment'], error, prefix_elapsed + recovery_elapsed)
        outcome.update(**record, method=method, recovery_elapsed_s=recovery_elapsed,
                       logical_calls=outcome.get('logical_model_calls'),
                       logical_tokens=outcome.get('logical_tokens'),
                       injection_realized=bool(record.get('injection') and record['injection'].get('realized')),
                       recovery_calls=outcome.get('logical_model_calls', 0) - prefix.backend.calls)
        (folder / method / 'outcome.json').write_text(json.dumps(outcome, indent=2) + '\n')
        results.append(outcome)
        branch.state.close()
    prefix.state.close()
    return record, results


def run_clean(case, data, output, shared, raw):
    task = data['tasks'][case['task']]
    method = case['method']
    case_id = f"{case['task']}-clean-stable-r{case['repetition']}-{method}"
    folder = output / case_id
    folder.mkdir(parents=True)
    CURRENT['task'] = task
    workflow = V5Workflow(task, folder / 'run', shared, pw.business_rows(raw, task), action_scope=case_id)
    started = time.monotonic(); error = None
    try:
        workflow.traverse_general(verify=(method == 'M2'), injection=None)
        workflow.event('stable')
    except Exception as exc:
        error = f'{type(exc).__name__}: {exc}'
    outcome = workflow.outcome(raw, 'stable', error, time.monotonic() - started)
    outcome.update(**case, case_id=case_id, fault='none', shared_prefix=False)
    (folder / 'outcome.json').write_text(json.dumps(outcome, indent=2) + '\n')
    workflow.state.close()
    return outcome


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--protocol', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--backend', choices=['deepseek', 'offline'], default='deepseek')
    parser.add_argument('--smoke', action='store_true')
    parser.add_argument('--configs', type=Path)
    args = parser.parse_args()
    mode = json.loads((args.protocol / 'protocol.json').read_text()).get('mode')
    data = load_v5(args.protocol) if mode == 'shared_prefix_recovery' else rp2.load_protocol(args.protocol)
    rp2.activate(data)
    config = data['config']
    install_backend(args.backend, config)
    output = args.output.resolve()
    if output.exists():
        raise SystemExit('Refusing to overwrite an existing output directory')
    output.mkdir(parents=True)
    cases = json.loads(args.configs.read_text()) if args.configs else (SMOKE if args.smoke else None)
    if cases is None:
        raise SystemExit('Provide --smoke or --configs')
    (output / 'protocol.json').write_text(json.dumps(dict(
        mode='v5_shared_prefix_smoke' if args.smoke else 'v5_shared_prefix',
        formal=False, cases=cases, methods=METHODS, faults=FAULTS, environments=ENVS,
        model=config.model, config_digest=config.digest(), source_protocol=str(args.protocol),
        backend=args.backend,
        note='Prefix physically generated once; branches share fault id, snapshot and outbox. '
             'Prefix failures are reported separately and never enter a recovery denominator.'),
        indent=2) + '\n')
    shared = rp2.DeepSeekBudget(config, 'v5-' + time.strftime('%Y%m%dT%H%M%SZ', time.gmtime()))
    raw = pw.raw_source()
    started = time.monotonic(); records = []; results = []
    for case in cases:
        record, rows = run_case(case, data, output, shared, raw)
        records.append(record); results.extend(rows)
        (output / 'summary.json').write_text(json.dumps(dict(
            cases=records, outcomes=results, physical_usage=shared.snapshot(),
            elapsed_s=time.monotonic() - started), indent=2) + '\n')
        print(json.dumps(dict(case=record['case_id'], prefix_failed=record['prefix_failed'],
                              outcomes=[dict(method=r['method'], complete=r.get('complete'),
                                             status=r.get('recovery_completeness'),
                                             wrong=r.get('published_wrong'),
                                             calls=r.get('logical_model_calls')) for r in rows])), flush=True)
    print(json.dumps(dict(event='v5_smoke_complete', cases=len(records), outcomes=len(results),
                          prefix_failures=sum(r['prefix_failed'] for r in records),
                          physical_calls=shared.calls, cost_usd_estimate=shared.cost_usd), indent=2))


if __name__ == '__main__':
    main()

