"""Analyze minimal 316-slot A/B/C records (C blocked is explicit)."""
import argparse
import collections
import json
import statistics
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
PHASE2 = HERE.parent
sys.path.insert(0, str(PHASE2)); sys.path.insert(0, str(HERE))
from analyze_v5 import mean  # noqa: E402
from build_registry import python_oracle  # noqa: E402
from commit_time_scoring import (branch_classification, combine_outcome,
                                 commit_classification)  # noqa: E402
import pilot_workflow as pw  # noqa: E402

A_METHODS = ['M1', 'M2', 'M3', 'M3R']
B_METHODS = ['B1', 'B2', 'B3']


def read_jsonl(path):
    path = Path(path)
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()] if path.exists() else []


def expected(raw, task, env):
    base = python_oracle(raw, task, [task['pre_delivery_payment']])
    current = base if env != 'external_payment' else python_oracle(
        raw, task, [task['pre_delivery_payment'], task['external_payment']])
    return base, current


def a_rows(outcomes, run_dir, raw, tasks):
    out = []
    for o in outcomes:
        task = tasks[o.get('task_id') or o['case_id'].split('-')[0]]
        base, current = expected(raw, task, o.get('environment'))
        case = o['case_id']
        prefix = read_jsonl(Path(run_dir) / case / 'prefix' / 'external' / 'outbox.jsonl')
        branch = read_jsonl(Path(run_dir) / case / o['method'] / 'external' / 'outbox.jsonl')
        keys = {e.get('key') for e in prefix}
        branch = [e for e in branch if e.get('key') not in keys]
        p = commit_classification(prefix, base, current)
        b = branch_classification(branch, current)
        s = combine_outcome(o, p, b)
        s.update(method=o['method'], case=case, fault=o.get('fault'),
                 environment=o.get('environment'), complete=bool(o.get('complete')),
                 new_tokens=max(0, (o.get('logical_tokens') or 0) - (o.get('prefix_tokens') or 0)),
                 new_calls=max(0, (o.get('logical_model_calls') or 0) - (o.get('prefix_calls') or 0)),
                 recovery_seconds=(o.get('recovery_elapsed_s')
                                   if o.get('recovery_elapsed_s') is not None
                                   else (o.get('recovery') or {}).get('latency_s')))
        out.append(s)
    return out


def b_rows(outcomes, run_dir, raw, tasks):
    out = []
    for o in outcomes:
        case = o['case']
        task = tasks[o.get('task_id') or case.split('-')[0]]
        base, current = expected(raw, task, o.get('environment'))
        run = Path(run_dir) / f"{case}-{o['method']}" / 'run'
        entries = read_jsonl(run / 'external' / 'outbox.jsonl')
        count = 0
        for line in (run / 'trace.jsonl').read_text().splitlines():
            event = json.loads(line)
            if event.get('event') == 'environment_event':
                break
            if event.get('event') == 'artifact' and event.get('stage') == 'X':
                count += 1
        prefix, branch = entries[:count], entries[count:]
        p = commit_classification(prefix, base, current)
        b = branch_classification(branch, current)
        s = combine_outcome(o, p, b)
        s.update(method=o['method'], case=case, fault=o.get('fault'),
                 environment=o.get('environment'), complete=bool(o.get('complete')),
                 total_tokens=o.get('logical_tokens'), total_calls=o.get('logical_model_calls'),
                 initial_tokens=o.get('initial_tokens'), initial_calls=o.get('initial_calls'),
                 recovery_tokens=o.get('recovery_tokens'), recovery_calls=o.get('recovery_calls'),
                 recovery_seconds=o.get('recovery_seconds'),
                 injection_realized=bool((o.get('injection') or {}).get('realized')),
                 verification_rejections=o.get('verification_rejections', 0),
                 fault_prevented=bool(o.get('fault_prevented')),
                 triggered=(o.get('recovery') or {}).get('triggered'))
        out.append(s)
    return out


def summarize(items, methods):
    out = {}
    for m in methods:
        g = [x for x in items if x['method'] == m]
        out[m] = dict(
            n=len(g), complete=sum(x['complete'] for x in g),
            system_complete=sum(x['system_complete_at_commit'] for x in g),
            prefix_wrong=sum(x['prefix_published_wrong_at_commit'] for x in g),
            branch_wrong=sum(x['branch_published_wrong_at_commit'] for x in g),
            corrected=sum(x['corrected_followup_at_commit'] for x in g),
            tokens=mean([x.get('new_tokens') if x.get('new_tokens') is not None else x.get('total_tokens') for x in g]),
            recovery_seconds=mean([x.get('recovery_seconds') for x in g if x.get('recovery_seconds') is not None]),
            initial_tokens=mean([x.get('initial_tokens') for x in g]) if any('initial_tokens' in x for x in g) else None,
            recovery_tokens=mean([x.get('recovery_tokens') for x in g]) if any('recovery_tokens' in x for x in g) else None,
        )
        if 'B1' in methods:
            out[m].update(injection_realized=sum(x.get('injection_realized') for x in g),
                          verification_rejections=sum(x.get('verification_rejections') or 0 for x in g),
                          fault_prevented=sum(x.get('fault_prevented') for x in g),
                          triggered=sum(bool(x.get('triggered')) for x in g))
    return out


def pair_a(items):
    by = collections.defaultdict(dict)
    for x in items:
        by[x['case']][x['method']] = x
    res = {}
    for base in ('M1', 'M2', 'M3'):
        rows = []
        for case, g in by.items():
            if base in g and 'M3R' in g:
                rows.append((g[base], g['M3R']))
        both = [(a, b) for a, b in rows if a['complete'] and b['complete']]
        bt = sum(a['new_tokens'] for a, b in rows)
        at = sum(b['new_tokens'] for a, b in rows)
        res[base] = dict(pairs=len(rows), both_complete=len(both),
                         base_tokens=bt, m3r_tokens=at,
                         saving=(100 * (1 - at / bt) if bt else None),
                         mean_seconds_difference=mean([b['recovery_seconds'] - a['recovery_seconds']
                                                       for a, b in both]))
    return res


def pair_b(items):
    by = collections.defaultdict(dict)
    for x in items:
        by[x['case']][x['method']] = x
    res = {}
    for base in ('B1', 'B2'):
        rows = [(g['B3'], g[base]) for g in by.values() if base in g and 'B3' in g]
        res[f'B3_vs_{base}'] = dict(pairs=len(rows),
                                    both_complete=sum(b['complete'] and a['complete'] for a, b in rows),
                                    base_system=sum(b['system_complete_at_commit'] for a, b in rows),
                                    b3_system=sum(a['system_complete_at_commit'] for a, b in rows),
                                    base_tokens=sum(b['total_tokens'] or 0 for a, b in rows),
                                    b3_tokens=sum(a['total_tokens'] or 0 for a, b in rows),
                                    mean_seconds_difference=mean([a['recovery_seconds'] - b['recovery_seconds']
                                                                  for a, b in rows]))
    return res



def analyze(run, protocol):
    run = Path(run)
    summary = json.loads((run / 'summary.json').read_text())
    tasks = {t['id']: t for t in json.loads((Path(protocol) / 'tasks.json').read_text())['tasks']}
    raw = pw.raw_source()
    a = a_rows(summary.get('a_outcomes', []), run, raw, tasks)
    b = b_rows(summary.get('b_outcomes', []), run, raw, tasks)
    result = dict(
        a=dict(n=len(a), summary=summarize(a, A_METHODS),
               by_fault={f: summarize([x for x in a if x['fault'] == f], A_METHODS)
                         for f in sorted({x['fault'] for x in a})},
               by_environment={e: summarize([x for x in a if x['environment'] == e], A_METHODS)
                               for e in sorted({x['environment'] for x in a})},
               pairs=pair_a(a)),
        b=dict(n=len(b), summary=summarize(b, B_METHODS),
               by_fault={f: summarize([x for x in b if x['fault'] == f], B_METHODS)
                         for f in sorted({x['fault'] for x in b})},
               by_environment={e: summarize([x for x in b if x['environment'] == e], B_METHODS)
                               for e in sorted({x['environment'] for x in b})},
               pairs=pair_b(b)),
        c=dict(slots=len(summary.get('c_blocked', [])),
               status='blocked_unsupported_new_task_structure',
               slots_detail=summary.get('c_blocked', [])),
        usage=summary.get('usage'),
    )
    return result


def report(r):
    lines = ['最小补充实验 A/B/C（commit-time 评分；C 为 blocked）', '',
             f"A branches: {r['a']['n']}；B trajectories: {r['b']['n']}；C slots: {r['c']['slots']} ({r['c']['status']})", '',
             'A | n | complete | system | prefix_wrong | branch_wrong | new tokens | recovery s']
    for m in A_METHODS:
        x = r['a']['summary'][m]
        lines.append(f"{m} | {x['n']} | {x['complete']} | {x['system_complete']} | {x['prefix_wrong']} | "
                     f"{x['branch_wrong']} | {x['tokens']} | {x['recovery_seconds']}")
    lines += ['', 'A pairs A4 vs baseline:']
    for k, x in r['a']['pairs'].items():
        lines.append(f"{k}: {x['pairs']} pairs, both={x['both_complete']}, tokens {x['m3r_tokens']}/{x['base_tokens']}, "
                     f"saving={x['saving']}%, seconds diff={x['mean_seconds_difference']}")
    lines += ['', 'B | n | complete | system | total tokens | initial | recovery | recovery s | reject | prevented | triggered']
    for m in B_METHODS:
        x = r['b']['summary'][m]
        lines.append(f"{m} | {x['n']} | {x['complete']} | {x['system_complete']} | {x['tokens']} | "
                     f"{x.get('initial_tokens')} | {x.get('recovery_tokens')} | {x.get('recovery_seconds')} | "
                     f"{x.get('verification_rejections')} | {x.get('fault_prevented')} | {x.get('triggered')}")
    lines += ['', 'B comparisons:']
    for k, x in r['b']['pairs'].items():
        lines.append(f"{k}: {x['pairs']} pairs, complete={x['both_complete']}, system={x.get('b3_system')}/{x.get('base_system', x.get('b2_system'))}, "
                     f"tokens={x.get('b3_tokens')}/{x.get('base_tokens', x.get('b2_tokens'))}, seconds diff={x['mean_seconds_difference']}")
    lines += ['', 'C: 64 slots are explicitly blocked; no model calls; new fork-join/plan-contract tasks were not implemented.', '']
    return '\n'.join(lines)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--run', type=Path, required=True)
    parser.add_argument('--protocol', type=Path, default=Path('phase2/protocol_v7_minimal'))
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    result = analyze(args.run, args.protocol)
    args.output.mkdir(parents=True, exist_ok=False)
    (args.output / 'analysis_minimal_316.json').write_text(json.dumps(result, indent=2) + '\n')
    (args.output / 'REPORT_ZH.txt').write_text(report(result) + '\n')
    print(json.dumps(dict(a=result['a']['n'], b=result['b']['n'], c=result['c']['slots']), indent=2))


if __name__ == '__main__':
    main()

