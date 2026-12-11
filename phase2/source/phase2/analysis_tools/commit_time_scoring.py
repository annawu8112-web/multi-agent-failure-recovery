"""Offline commit-time scoring for the v5 shared-prefix experiment.

The v5 prefix publishes its follow-up before the environment event. It is
therefore incorrect to judge that publication with an answer reconstructed
after a later payment. This module reconstructs two independent references:

* ``expected_at_commit``: the pre-delivery payment only, i.e. what was true
  when the prefix action was committed;
* ``expected_current``: the same reference plus the external payment when the
  environment is ``external_payment``.

No model calls and no original result files are modified. The output is a
new, versioned rescore directory and a per-outcome difference table.
"""
import argparse
import collections
import csv
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
PHASE2 = HERE.parent
ROOT = PHASE2.parent
sys.path.insert(0, str(PHASE2))
sys.path.insert(0, str(HERE))

from analyze_v5 import METHODS, load_outcomes, dedupe  # noqa: E402
from build_registry import python_oracle  # noqa: E402
import pilot_workflow as pw  # noqa: E402


def read_jsonl(path):
    path = Path(path)
    if not path.exists():
        return []
    rows = []
    for line in path.read_text().splitlines():
        if line.strip():
            rows.append(json.loads(line))
    return rows


def entry_rows(entries):
    return [e.get('rows') for e in entries]


def commit_classification(prefix_entries, expected_at_commit, expected_current):
    """Classify the physical prefix publication independently of recovery."""
    commit_rows = entry_rows(prefix_entries)
    correct_at_commit = any(rows == expected_at_commit for rows in commit_rows)
    wrong_at_commit = any(rows != expected_at_commit for rows in commit_rows)
    correct_current = any(rows == expected_current for rows in commit_rows)
    wrong_current = any(rows != expected_current for rows in commit_rows)
    return dict(
        prefix_entries=len(prefix_entries),
        prefix_correct_at_commit=correct_at_commit,
        prefix_wrong_at_commit=wrong_at_commit,
        prefix_correct_current=correct_current,
        prefix_wrong_current=wrong_current,
        stale_after_event=bool(correct_at_commit and not correct_current),
        masked_by_later_event=bool(wrong_at_commit and correct_current),
    )


def branch_classification(branch_entries, expected_current):
    rows = entry_rows(branch_entries)
    return dict(
        branch_entries=len(branch_entries),
        branch_correct_current=any(r == expected_current for r in rows),
        branch_wrong_at_commit=any(r != expected_current for r in rows),
        branch_correct_rows=sum(1 for r in rows if r == expected_current),
        branch_wrong_rows=sum(1 for r in rows if r != expected_current),
    )


def combine_outcome(row, prefix_info, branch_info):
    """Return new scoring fields for one method outcome.

    ``row['complete']`` is the existing method-level answer/state/action result;
    this function only redefines the historical/system condition. We do not
    silently turn a method failure into a success.
    """
    complete = bool(row.get('complete'))
    prefix_wrong = bool(prefix_info['prefix_wrong_at_commit'])
    system_complete = bool(complete and not prefix_wrong)
    corrected = bool(prefix_wrong and branch_info['branch_correct_current'])
    if system_complete:
        status = 'complete'
    elif complete and prefix_wrong:
        status = 'recovered_after_prefix_irreversible'
    elif row.get('recovery_completeness') == 'unsafe_external_overwrite':
        status = 'unsafe_external_overwrite'
    elif row.get('recovery_completeness') == 'unresolved_conflict':
        status = 'unresolved_conflict'
    elif branch_info['branch_wrong_at_commit']:
        status = 'partial_irreversible'
    else:
        status = 'incomplete'
    return dict(
        old_prefix_published_wrong=bool(row.get('prefix_published_wrong')),
        prefix_published_wrong_at_commit=prefix_wrong,
        stale_after_event=bool(prefix_info['stale_after_event']),
        masked_by_later_event=bool(prefix_info['masked_by_later_event']),
        branch_published_wrong_at_commit=bool(branch_info['branch_wrong_at_commit']),
        branch_published_correct_current=bool(branch_info['branch_correct_current']),
        old_system_complete=bool(row.get('system_complete')),
        system_complete_at_commit=system_complete,
        old_corrected_followup=bool(row.get('corrected_followup')),
        corrected_followup_at_commit=corrected,
        prefix_outbox_entries=prefix_info['prefix_entries'],
        branch_outbox_entries=branch_info['branch_entries'],
        recovery_completeness_at_commit=status,
    )

def _source_dir(row, formal, retry):
    case, method = row['case_id'], row.get('method')
    if retry and method and (retry / case / method / 'outcome.json').exists():
        return retry
    return formal


def rescore(formal, retry, protocol):
    formal = Path(formal)
    retry = Path(retry) if retry else None
    protocol = Path(protocol)
    rows = dedupe(load_outcomes(formal), load_outcomes(retry) if retry else [])
    tasks = {t['id']: t for t in json.loads((protocol / 'tasks.json').read_text())['tasks']}
    raw = pw.raw_source()
    by_case = collections.defaultdict(list)
    for row in rows:
        if row.get('fault') not in (None, 'none'):
            by_case[row['case_id']].append(row)

    commit_cache = {}
    current_cache = {}

    def expected_commit(task):
        if task['id'] not in commit_cache:
            commit_cache[task['id']] = python_oracle(raw, task, [task['pre_delivery_payment']])
        return commit_cache[task['id']]

    def expected_current(task, with_external_payment):
        key = (task['id'], bool(with_external_payment))
        if key not in current_cache:
            events = [task['pre_delivery_payment']]
            if with_external_payment:
                events.append(task['external_payment'])
            current_cache[key] = python_oracle(raw, task, events)
        return current_cache[key]

    details = []
    prefix_records = []
    for case, group in sorted(by_case.items()):
        first = group[0]
        task = tasks[first['task_id']]
        expected_at_commit = expected_commit(task)
        expected_current_value = expected_current(task, first['environment'] == 'external_payment')

        prefix_dirs = set()
        for row in group:
            source = _source_dir(row, formal, retry)
            shared = source / case / row['method'] / 'shared_prefix.json'
            if shared.exists():
                prefix_dirs.add(json.loads(shared.read_text())['directory'])
        if len(prefix_dirs) != 1:
            raise ValueError(f'Prefix mismatch for {case}: {sorted(prefix_dirs)}')
        prefix_dir = Path(prefix_dirs.pop())
        prefix_entries = read_jsonl(prefix_dir / 'external' / 'outbox.jsonl')
        prefix_keys = {e.get('key') for e in prefix_entries}
        prefix_info = commit_classification(prefix_entries, expected_at_commit, expected_current_value)
        prefix_info.update(case_id=case, task_id=first['task_id'], fault=first['fault'],
                           environment=first['environment'], expected_commit=expected_at_commit,
                           expected_current=expected_current_value, prefix_directory=str(prefix_dir))
        prefix_records.append(prefix_info)

        for row in sorted(group, key=lambda r: r['method']):
            source = _source_dir(row, formal, retry)
            branch_dir = source / case / row['method']
            all_entries = read_jsonl(branch_dir / 'external' / 'outbox.jsonl')
            branch_entries = [e for e in all_entries if e.get('key') not in prefix_keys]
            branch_info = branch_classification(branch_entries, expected_current_value)
            scored = combine_outcome(row, prefix_info, branch_info)
            details.append(dict(
                case_id=case, method=row['method'], task_id=row['task_id'],
                fault=row['fault'], environment=row['environment'],
                complete=bool(row.get('complete')), error=row.get('error'),
                expected_at_commit=expected_at_commit, expected_current=expected_current_value,
                **scored,
            ))

    methods = {}
    for method in METHODS:
        group = [d for d in details if d['method'] == method]
        methods[method] = dict(
            n=len(group),
            method_complete=sum(d['complete'] for d in group),
            old_system_complete=sum(d['old_system_complete'] for d in group),
            new_system_complete=sum(d['system_complete_at_commit'] for d in group),
            old_prefix_wrong=sum(d['old_prefix_published_wrong'] for d in group),
            new_prefix_wrong=sum(d['prefix_published_wrong_at_commit'] for d in group),
            stale_after_event=sum(d['stale_after_event'] for d in group),
            masked_by_later_event=sum(d['masked_by_later_event'] for d in group),
            branch_wrong_at_commit=sum(d['branch_published_wrong_at_commit'] for d in group),
            old_corrected_followup=sum(d['old_corrected_followup'] for d in group),
            new_corrected_followup=sum(d['corrected_followup_at_commit'] for d in group),
            prefix_entries=sum(d['prefix_outbox_entries'] for d in group),
            branch_entries=sum(d['branch_outbox_entries'] for d in group),
        )

    wrong_cases = [p for p in prefix_records if p['prefix_wrong_at_commit']]
    stale_cases = [p for p in prefix_records if p['stale_after_event']]
    masked_cases = [p for p in prefix_records if p['masked_by_later_event']]
    old_wrong_cases = {row['case_id'] for row in rows
                       if row.get('fault') not in (None, 'none') and row.get('prefix_published_wrong')}
    summary = dict(
        formal_dir=str(formal), retry_dir=str(retry) if retry else None,
        protocol_dir=str(protocol),
        outcomes=len(details), prefixes=len(prefix_records),
        physical_prefixes=dict(
            reported_wrong=len(old_wrong_cases),
            wrong_at_commit=len(wrong_cases),
            stale_after_event=len(stale_cases),
            masked_by_later_event=len(masked_cases),
            prefix_entries=sum(p['prefix_entries'] for p in prefix_records),
        ),
        by_fault={},
        methods=methods,
        old_reported_wrong_prefixes=len(old_wrong_cases),
        note=('wrong_at_commit uses only the pre-delivery payment; stale_after_event uses '
              'the later external payment; masked_by_later_event keeps a historical error '
              'even when a later state makes the rows look correct.'),
    )
    for fault in sorted({p['fault'] for p in prefix_records}):
        ps = [p for p in prefix_records if p['fault'] == fault]
        summary['by_fault'][fault] = dict(
            n=len(ps),
            wrong_at_commit=sum(p['prefix_wrong_at_commit'] for p in ps),
            stale_after_event=sum(p['stale_after_event'] for p in ps),
            masked_by_later_event=sum(p['masked_by_later_event'] for p in ps),
        )
    return dict(summary=summary, prefixes=prefix_records, outcomes=details)



def write_report(result, output):
    s = result['summary']
    p = s['physical_prefixes']
    lines = [
        'v5 提交时点评分修订（0 次模型调用）',
        '',
        f"结果：{s['outcomes']} 条 outcome，{s['prefixes']} 个物理 prefix。",
        f"旧 reported_wrong prefix：{p['reported_wrong']}；按提交时点 wrong_at_commit：{p['wrong_at_commit']}。",
        f"提交时正确、后来付款后过时（stale_after_event）：{p['stale_after_event']}。",
        f"提交时错误、后来付款使内容碰巧匹配（masked_by_later_event）：{p['masked_by_later_event']}。",
        '',
        '方法 | n | 方法完成 | 旧系统完成 | 新系统完成 | 旧前缀错误 | 新前缀错误 | stale | masked | 分支错误 | 旧更正 | 新更正',
    ]
    for m, x in s['methods'].items():
        lines.append(f"{m} | {x['n']} | {x['method_complete']} | {x['old_system_complete']} | "
                     f"{x['new_system_complete']} | {x['old_prefix_wrong']} | {x['new_prefix_wrong']} | "
                     f"{x['stale_after_event']} | {x['masked_by_later_event']} | "
                     f"{x['branch_wrong_at_commit']} | {x['old_corrected_followup']} | "
                     f"{x['new_corrected_followup']}")
    lines += ['', '按故障：']
    for f, x in s['by_fault'].items():
        lines.append(f"{f}: n={x['n']} wrong_at_commit={x['wrong_at_commit']} "
                     f"stale={x['stale_after_event']} masked={x['masked_by_later_event']}")
    lines += ['', '说明：旧 prefix_published_wrong 是用付款后 expected 判定的；新字段以提交时可见的',
              'pre-delivery payment 为准，同时保留 current freshness 检查。历史错误不会因为后来匹配被抹掉。', '']
    (output / 'REPORT_ZH.txt').write_text('\n'.join(lines))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--formal', type=Path, required=True)
    parser.add_argument('--retry', type=Path)
    parser.add_argument('--protocol', type=Path, default=Path('phase2/protocol_v5_deepseek'))
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    result = rescore(args.formal, args.retry, args.protocol)
    args.output.mkdir(parents=True, exist_ok=False)
    (args.output / 'rescore.json').write_text(json.dumps(result, indent=2) + '\n')
    write_report(result, args.output)
    fields = ['case_id', 'method', 'task_id', 'fault', 'environment', 'complete', 'error',
              'old_prefix_published_wrong', 'prefix_published_wrong_at_commit',
              'stale_after_event', 'masked_by_later_event', 'branch_published_wrong_at_commit',
              'old_system_complete', 'system_complete_at_commit',
              'old_corrected_followup', 'corrected_followup_at_commit']
    with (args.output / 'differences.csv').open('w', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        for row in result['outcomes']:
            writer.writerow({k: row.get(k) for k in fields})
    print(json.dumps(result['summary'], indent=2))


if __name__ == '__main__':
    main()

