"""Analyze supplementary A/B outcomes with commit-time historical scoring."""
import argparse
import collections
import json
import statistics
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
PHASE2 = HERE.parent
sys.path.insert(0, str(PHASE2))
sys.path.insert(0, str(HERE))

from analyze_v5 import mean  # noqa: E402
from build_registry import python_oracle  # noqa: E402
from commit_time_scoring import (branch_classification, combine_outcome,
                                 commit_classification)  # noqa: E402
import pilot_workflow as pw  # noqa: E402

A_METHODS = ['A1', 'A2', 'A3', 'A4']
B_METHODS = ['B1', 'B2']


def read_jsonl(path):
    path = Path(path)
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def expected_answers(raw, task, environment):
    base = python_oracle(raw, task, [task['pre_delivery_payment']])
    current = base
    if environment == 'external_payment':
        current = python_oracle(raw, task, [task['pre_delivery_payment'], task['external_payment']])
    return base, current


def initial_outbox_count(run_dir):
    """Count X publications before the environment event in a B trace."""
    count = 0
    trace = run_dir / 'trace.jsonl'
    if not trace.exists():
        return 0
    for line in trace.read_text().splitlines():
        event = json.loads(line)
        if event.get('event') == 'environment_event':
            break
        if event.get('event') == 'artifact' and event.get('stage') == 'X':
            count += 1
    return count


def _trim(rows):
    if not rows:
        return rows
    return [dict(invoice_id=r.get('invoice_id'), outstanding_cents=r.get('outstanding_cents'))
            for r in rows]


def _case_parts(case):
    parts = case.split('-')
    return parts[0], parts[1] if len(parts) > 1 else None


def score_a(outcome, output, raw, task):
    base, current = expected_answers(raw, task, outcome['environment'])
    task_id, fault = _case_parts(outcome['case'])
    outcome = dict(outcome)
    outcome.setdefault('task_id', task_id)
    outcome.setdefault('fault', fault)
    outcome.setdefault('environment', 'external_conflict')
    prefix_dir = Path(outcome['source_prefix'])
    prefix_entries = read_jsonl(prefix_dir / 'external' / 'outbox.jsonl')
    branch_entries = read_jsonl(output / outcome['case'] / outcome['method'] /
                                'external' / 'outbox.jsonl')
    prefix_keys = {e.get('key') for e in prefix_entries}
    branch_entries = [e for e in branch_entries if e.get('key') not in prefix_keys]
    prefix = commit_classification(prefix_entries, base, current)
    branch = branch_classification(branch_entries, current)
    scored = combine_outcome(outcome, prefix, branch)
    scored.update(case=outcome['case'], method=outcome['method'], task_id=outcome['task_id'],
                  fault=outcome['fault'], environment=outcome['environment'],
                  complete=bool(outcome.get('complete')),
                  new_physical_tokens=outcome.get('new_physical_tokens'),
                  new_physical_calls=outcome.get('new_physical_calls'),
                  total_tokens=outcome.get('logical_tokens'),
                  recovery_seconds=(outcome.get('recovery_elapsed_s')
                                    if outcome.get('recovery_elapsed_s') is not None
                                    else (outcome.get('recovery') or {}).get('latency_s')),
                  guard_events=outcome.get('guard_events') or [])
    return scored


def score_b(outcome, output, raw, task):
    base, current = expected_answers(raw, task, outcome['environment'])
    run_dir = output / f"{outcome['case']}-{outcome['strategy']}" / 'run'
    all_entries = read_jsonl(run_dir / 'external' / 'outbox.jsonl')
    n_initial = initial_outbox_count(run_dir)
    prefix_entries = all_entries[:n_initial]
    branch_entries = all_entries[n_initial:]
    prefix = commit_classification(prefix_entries, base, current)
    branch = branch_classification(branch_entries, current)
    scored = combine_outcome(outcome, prefix, branch)
    initial_final = outcome.get('initial_final') or {}
    initial_rows = _trim(initial_final.get('rows'))
    scored.update(case=outcome['case'], method=outcome['strategy'], strategy=outcome['strategy'],
                  task_id=outcome['task_id'], fault=outcome['fault'],
                  environment=outcome['environment'], complete=bool(outcome.get('complete')),
                  initial_correct_at_commit=bool(initial_rows == base),
                  initial_calls=outcome.get('initial_calls'),
                  initial_tokens=outcome.get('initial_tokens'),
                  recovery_calls=outcome.get('recovery_calls'),
                  recovery_tokens=outcome.get('recovery_tokens'),
                  recovery_seconds=outcome.get('recovery_seconds'),
                  total_calls=outcome.get('logical_model_calls'),
                  total_tokens=outcome.get('logical_tokens'),
                  injection_realized=bool((outcome.get('injection') or {}).get('realized')),
                  verification_rejections=outcome.get('verification_rejections', 0),
                  fault_prevented=bool(outcome.get('fault_prevented')),
                  initial_error=outcome.get('initial_error'),
                  recovery_error=outcome.get('recovery_error'),
                  guard_events=outcome.get('guard_events') or [])
    return scored


def summarize(items, methods, kind):
    out = {}
    for method in methods:
        group = [x for x in items if x['method'] == method]
        out[method] = dict(
            n=len(group), complete=sum(x['complete'] for x in group),
            system_complete=sum(x['system_complete_at_commit'] for x in group),
            prefix_wrong=sum(x['prefix_published_wrong_at_commit'] for x in group),
            branch_wrong=sum(x['branch_published_wrong_at_commit'] for x in group),
            stale=sum(x['stale_after_event'] for x in group),
            masked=sum(x['masked_by_later_event'] for x in group),
            corrected=sum(x['corrected_followup_at_commit'] for x in group),
            tokens_mean=mean([x.get('new_physical_tokens') for x in group if x.get('new_physical_tokens') is not None])
            if kind == 'A' else mean([x.get('total_tokens') for x in group]),
            calls_mean=mean([x.get('new_physical_calls') for x in group if x.get('new_physical_calls') is not None])
            if kind == 'A' else mean([x.get('total_calls') for x in group]),
            recovery_seconds_mean=mean([x.get('recovery_seconds') for x in group
                                        if x.get('recovery_seconds') is not None]),
            guard_outcomes=sum(bool(x.get('guard_events')) for x in group),
            status=dict(collections.Counter(x['recovery_completeness_at_commit'] for x in group)),
        )
        if kind == 'B':
            out[method].update(
                initial_calls_mean=mean([x.get('initial_calls') for x in group]),
                initial_tokens_mean=mean([x.get('initial_tokens') for x in group]),
                recovery_calls_mean=mean([x.get('recovery_calls') for x in group]),
                recovery_tokens_mean=mean([x.get('recovery_tokens') for x in group]),
                injection_realized=sum(x.get('injection_realized') for x in group),
                verification_rejections=sum(x.get('verification_rejections') or 0 for x in group),
                fault_prevented=sum(x.get('fault_prevented') for x in group),
                initial_correct_at_commit=sum(x.get('initial_correct_at_commit') for x in group),
                initial_error=sum(bool(x.get('initial_error')) for x in group),
                recovery_error=sum(bool(x.get('recovery_error')) for x in group),
            )
    return out


def pair_a(items):
    by_case = collections.defaultdict(dict)
    for x in items:
        by_case[x['case']][x['method']] = x
    out = {}
    for base in ('A1', 'A2', 'A3'):
        rows = []
        for case, group in by_case.items():
            if base not in group or 'A4' not in group:
                continue
            a, b = group[base], group['A4']
            rows.append(dict(case=case, base=base,
                             base_tokens=a.get('new_physical_tokens'),
                             a4_tokens=b.get('new_physical_tokens'),
                             base_seconds=a.get('recovery_seconds'),
                             a4_seconds=b.get('recovery_seconds'),
                             both_complete=bool(a['complete'] and b['complete']),
                             both_system=bool(a['system_complete_at_commit'] and b['system_complete_at_commit'])))
        both = [r for r in rows if r['both_complete']]
        base_tokens = sum(r['base_tokens'] for r in rows if r['base_tokens'] is not None)
        a4_tokens = sum(r['a4_tokens'] for r in rows if r['a4_tokens'] is not None)
        out[base] = dict(pairs=len(rows), both_complete=len(both),
                         base_tokens=base_tokens, a4_tokens=a4_tokens,
                         token_saving_percent=100 * (1 - a4_tokens / base_tokens) if base_tokens else None,
                         mean_seconds_difference=mean([r['a4_seconds'] - r['base_seconds'] for r in both
                                                       if r['a4_seconds'] is not None and r['base_seconds'] is not None]),
                         both_system=sum(r['both_system'] for r in rows))
    return out


def pair_b(items):
    by_case = collections.defaultdict(dict)
    for x in items:
        by_case[x['case']][x['method']] = x
    out = {}
    rows = []
    for case, group in by_case.items():
        if set(group) != set(B_METHODS):
            continue
        b1, b2 = group['B1'], group['B2']
        rows.append(dict(case=case, b1=b1, b2=b2))
    for method in B_METHODS:
        key = 'b1' if method == 'B1' else 'b2'
        group = [r[key] for r in rows]
        out[method] = dict(
            n=len(group), complete=sum(x['complete'] for x in group),
            system_complete=sum(x['system_complete_at_commit'] for x in group),
            tokens_mean=mean([x.get('total_tokens') for x in group]),
            calls_mean=mean([x.get('total_calls') for x in group]),
            initial_tokens_mean=mean([x.get('initial_tokens') for x in group]),
            recovery_tokens_mean=mean([x.get('recovery_tokens') for x in group]),
            recovery_seconds_mean=mean([x.get('recovery_seconds') for x in group]),
            injection_realized=sum(x.get('injection_realized') for x in group),
            verification_rejections=sum(x.get('verification_rejections') or 0 for x in group),
            fault_prevented=sum(x.get('fault_prevented') for x in group),
        )
    pairs = []
    for r in rows:
        b1, b2 = r['b1'], r['b2']
        pairs.append(dict(case=r['case'],
                          b1_complete=b1['complete'], b2_complete=b2['complete'],
                          b1_system=b1['system_complete_at_commit'], b2_system=b2['system_complete_at_commit'],
                          b1_tokens=b1.get('total_tokens'), b2_tokens=b2.get('total_tokens'),
                          b1_seconds=b1.get('recovery_seconds'), b2_seconds=b2.get('recovery_seconds')))
    return dict(by_strategy=out, pairs=pairs)



def analyze(run_dir, protocol):
    run_dir = Path(run_dir)
    summary = json.loads((run_dir / 'summary.json').read_text())
    outcomes = summary['outcomes']
    protocol = Path(protocol)
    tasks = {t['id']: t for t in json.loads((protocol / 'tasks.json').read_text())['tasks']}
    raw = pw.raw_source()
    a_items = [score_a(o, run_dir, raw, tasks[o.get('task_id') or o['case'].split('-')[0]])
               for o in outcomes if o.get('method') in A_METHODS]
    b_items = [score_b(o, run_dir, raw, tasks[o.get('task_id') or o['case'].split('-')[0]])
               for o in outcomes if o.get('method') in B_METHODS]
    result = dict(
        run_dir=str(run_dir), protocol=str(protocol),
        a=dict(n=len(a_items), summary=summarize(a_items, A_METHODS, 'A'),
               by_fault={f: summarize([x for x in a_items if x['fault'] == f], A_METHODS, 'A')
                         for f in sorted({x['fault'] for x in a_items})},
               pairs=pair_a(a_items)),
        b=dict(n=len(b_items), summary=summarize(b_items, B_METHODS, 'B'),
               by_fault={f: summarize([x for x in b_items if x['fault'] == f], B_METHODS, 'B')
                         for f in sorted({x['fault'] for x in b_items})},
               by_environment={e: summarize([x for x in b_items if x['environment'] == e], B_METHODS, 'B')
                               for e in sorted({x['environment'] for x in b_items})},
               pairs=pair_b(b_items)),
    )
    return result


def report(result):
    a, b = result['a'], result['b']
    lines = ['补充实验 A/B 分析（commit-time 评分；0 次额外模型调用）', '',
             f"A outcomes: {a['n']}；B outcomes: {b['n']}", '',
             'A 方法 | n | complete | system | prefix_wrong | branch_wrong | new tokens | calls | recovery s']
    for m in A_METHODS:
        x = a['summary'][m]
        lines.append(f"{m} | {x['n']} | {x['complete']} | {x['system_complete']} | {x['prefix_wrong']} | "
                     f"{x['branch_wrong']} | {x['tokens_mean']} | {x['calls_mean']} | {x['recovery_seconds_mean']}")
    lines += ['', 'A 配对（A4 vs 基线；tokens 只计新物理分支）：']
    for base, x in a['pairs'].items():
        lines.append(f"A4 vs {base}: pairs={x['pairs']}, both_complete={x['both_complete']}, "
                     f"tokens={x['a4_tokens']} vs {x['base_tokens']}, saving={x['token_saving_percent']}%, "
                     f"mean recovery seconds diff={x['mean_seconds_difference']}")
    lines += ['', 'B 策略 | n | complete | system | total tokens | total calls | initial tokens | recovery tokens | recovery s']
    for m in B_METHODS:
        x = b['summary'][m]
        lines.append(f"{m} | {x['n']} | {x['complete']} | {x['system_complete']} | {x['tokens_mean']} | "
                     f"{x['calls_mean']} | {x['initial_tokens_mean']} | {x['recovery_tokens_mean']} | "
                     f"{x['recovery_seconds_mean']}")
    for m in B_METHODS:
        x = b['summary'][m]
        lines.append(f"{m}: injection_realized={x['injection_realized']}, verification_rejections="
                     f"{x['verification_rejections']}, fault_prevented={x['fault_prevented']}, "
                     f"initial_correct={x['initial_correct_at_commit']}, errors={x['initial_error']}/{x['recovery_error']}")
    lines += ['', 'B 配对：']
    for p in b['pairs']['pairs']:
        lines.append(f"{p['case']}: B1 complete/system={p['b1_complete']}/{p['b1_system']}, "
                     f"B2={p['b2_complete']}/{p['b2_system']}, tokens={p['b1_tokens']}/{p['b2_tokens']}, "
                     f"recovery s={p['b1_seconds']}/{p['b2_seconds']}")
    lines += ['', '注意：A 的 old prefix 物理调用为 0；tokens 为新增分支。B 的 initial/recovery 分开，',
              'system complete 使用提交时点历史，不把后来 payment 造成的 stale 追溯为错误。', '']
    return '\n'.join(lines)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--run', type=Path, required=True)
    parser.add_argument('--protocol', type=Path, default=Path('phase2/protocol_v6_supplement'))
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    result = analyze(args.run, args.protocol)
    args.output.mkdir(parents=True, exist_ok=False)
    (args.output / 'analysis_supp.json').write_text(json.dumps(result, indent=2) + '\n')
    (args.output / 'REPORT_ZH.txt').write_text(report(result) + '\n')
    print(json.dumps(dict(a_n=result['a']['n'], b_n=result['b']['n'],
                          a_methods={m: result['a']['summary'][m]['complete'] for m in A_METHODS},
                          b_methods={m: result['b']['summary'][m]['complete'] for m in B_METHODS}), indent=2))


if __name__ == '__main__':
    main()

