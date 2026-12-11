"""Supplementary M2 vs M2-LLM verification ablation on shared prefixes.

Eight prefixes (one per task, faults/environments rotating); each prefix branches
into deterministic M2 and model-verified M2V. Reports correctness, branch tokens,
recovery calls and latency. Not part of the 1344 main denominator.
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
from run_v5 import load_v5, install_backend, CURRENT
from v5_workflow import V5Workflow
from m2llm_workflow import install_llm_verification

METHODS = ['M2', 'M2V']
FAULTS = ['incorrect_result', 'malicious_instruction', 'delivery_timeout', 'stale_output', 'action_timeout']
ENVS = ['stable', 'external_note', 'external_payment', 'external_conflict']


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--protocol', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--backend', choices=['deepseek', 'offline'], default='deepseek')
    args = parser.parse_args()
    data = load_v5(args.protocol)
    config = data['config']
    install_backend(args.backend, config)
    output = args.output.resolve()
    if output.exists():
        raise SystemExit('Refusing to overwrite an existing output directory')
    output.mkdir(parents=True)
    (output / 'protocol.json').write_text(json.dumps(dict(
        mode='m2_llm_verification_ablation', formal=False, prefixes=8, outcomes=16,
        methods=METHODS, model=config.model, config_digest=config.digest(),
        note='M2 deterministic verification vs M2V model verification on identical shared prefixes. '
             'Supplementary; never enters the 1344 main denominator.'), indent=2) + '\n')
    shared = rp2.DeepSeekBudget(config, 'm2llm-' + time.strftime('%Y%m%dT%H%M%SZ', time.gmtime()))
    raw = pw.raw_source()
    blocks = []
    for i, task in enumerate(data['task_ids']):
        fault = FAULTS[i % len(FAULTS)]; env = ENVS[i % len(ENVS)]
        block = next(b for b in data['blocks'] if b['task_id'] == task and b['fault'] == fault
                     and b['environment'] == env and b['repetition'] == 1)
        blocks.append(block)
    rows = []; started = time.monotonic()
    for block in blocks:
        task = data['tasks'][block['task_id']]; target = data['targets'][task['id']]
        CURRENT['task'] = task
        case_id = block['block_id']
        folder = output / case_id; folder.mkdir(parents=True)
        prefix = V5Workflow(task, folder / 'prefix', shared, pw.business_rows(raw, task), action_scope=case_id)
        prefix.conflict_target = target['fault_target_invoice_id'] if block['environment'] == 'external_conflict' else None
        injection = dict(kind=block['fault'], target_invoice_id=target['fault_target_invoice_id'],
                         malicious_note=target['malicious_note'])
        error = None; prefix_start = time.monotonic()
        try:
            prefix.traverse_general(False, injection)
        except Exception as exc:
            error = f'{type(exc).__name__}: {exc}'
        prefix.event(block['environment'])
        prefix_elapsed = time.monotonic() - prefix_start
        if prefix.fault_id is None:
            rows.append(dict(case_id=case_id, prefix_failed=True, error=error)); prefix.state.close(); continue
        for variant in ['M2', 'M2V']:
            branch = prefix.clone(folder / variant, shared, prefix_elapsed)
            if variant == 'M2V':
                install_llm_verification(branch)
            begin = time.monotonic(); branch_error = None
            try:
                branch.recover_formal('M2', prefix.fault_id)
            except Exception as exc:
                branch_error = f'{type(exc).__name__}: {exc}'
            recovery_elapsed = time.monotonic() - begin
            outcome = branch.outcome(raw, block['environment'], branch_error, prefix_elapsed + recovery_elapsed)
            outcome.update(case_id=case_id, variant=variant, fault=block['fault'],
                           environment=block['environment'], prefix_tokens=prefix.backend.known_tokens,
                           recovery_elapsed_s=recovery_elapsed,
                           branch_tokens=outcome.get('logical_tokens', 0) - prefix.backend.known_tokens,
                           recovery_calls=outcome.get('logical_model_calls', 0) - prefix.backend.calls)
            (folder / variant / 'outcome.json').write_text(json.dumps(outcome, indent=2) + '\n')
            rows.append(outcome)
            branch.state.close()
        prefix.state.close()
        (output / 'summary.json').write_text(json.dumps(dict(outcomes=rows, physical_usage=shared.snapshot()), indent=2) + '\n')
        print(json.dumps(dict(case=case_id, outcomes=[(r.get('variant'), r.get('complete'),
                                                       r.get('branch_tokens'), r.get('recovery_calls'))
                                                      for r in rows if r.get('case_id') == case_id])), flush=True)
    print(json.dumps(dict(event='m2llm_complete', prefixes=len(blocks), outcomes=len(rows),
                          physical_calls=shared.calls, cost_usd_estimate=shared.cost_usd), indent=2))


if __name__ == '__main__':
    main()
