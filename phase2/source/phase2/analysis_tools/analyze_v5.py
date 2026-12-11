"""Merge and analyze v5 shared-prefix results.

Reads the formal directory and an optional retry directory, deduplicates by
(case_id, method), and reports method-level and system-level recovery, irreversible
actions, conflict reconciliation, tokens and latency. No model calls.
"""
import argparse
import collections
import csv
import json
import statistics
from pathlib import Path

METHODS = ['M1', 'M2', 'M3', 'M3R']
FAULTS = ['incorrect_result', 'malicious_instruction', 'delivery_timeout', 'stale_output', 'action_timeout']
ENVS = ['stable', 'external_note', 'external_payment', 'external_conflict']


def load_outcomes(directory):
    rows = []
    directory = Path(directory)
    for path in directory.glob('*/outcome.json'):
        try:
            row = json.loads(path.read_text())
        except ValueError:
            continue
        if isinstance(row, dict) and row.get('case_id'):
            rows.append(row)
    for path in directory.glob('*/*/outcome.json'):
        try:
            row = json.loads(path.read_text())
        except ValueError:
            continue
        if isinstance(row, dict) and row.get('case_id') and row.get('method') in METHODS:
            rows.append(row)
    return rows


def dedupe(formal, retry):
    chosen = {}
    for row in formal:
        key = (row['case_id'], row.get('method'))
        chosen[key] = row
    for row in retry:
        key = (row['case_id'], row.get('method'))
        chosen[key] = row
    return list(chosen.values())


def expected_keys(protocol_dir):
    protocol_dir = Path(protocol_dir)
    blocks = json.loads((protocol_dir / 'blocks.json').read_text())
    clean = json.loads((protocol_dir / 'clean_outcomes.json').read_text())
    keys = set()
    for block in blocks:
        for method in block['method_order']:
            keys.add((block['block_id'], method))
    for row in clean:
        keys.add((row['outcome_id'], None))
    return keys


def mean(xs): return round(statistics.mean(xs), 3) if xs else None
def median(xs): return round(statistics.median(xs), 3) if xs else None


def summarize(rows):
    faults = [r for r in rows if r.get('fault') not in (None, 'none')]
    clean = [r for r in rows if r.get('fault') == 'none']
    out = {}
    for method in METHODS:
        group = [r for r in faults if r.get('method') == method]
        done = [r for r in group if r.get('complete')]
        branch_tokens = [r.get('logical_tokens', 0) - r.get('prefix_tokens', 0) for r in group]
        rec_s = [r.get('recovery_elapsed_s', 0) for r in group]
        out[method] = dict(
            n=len(group), complete=sum(bool(r.get('complete')) for r in group),
            system_complete=sum(bool(r.get('system_complete')) for r in group),
            complete_only_n=len(done),
            branch_tokens_mean=mean(branch_tokens),
            branch_tokens_median=median(branch_tokens),
            branch_tokens_complete_mean=mean([r.get('logical_tokens', 0) - r.get('prefix_tokens', 0) for r in done]),
            recovery_calls_mean=mean([r.get('recovery_calls', 0) for r in group]),
            recovery_seconds_mean=mean(rec_s), recovery_seconds_median=median(rec_s),
            total_seconds_mean=mean([r.get('elapsed_s', 0) for r in group]),
            prefix_tokens_mean=mean([r.get('prefix_tokens', 0) for r in group]),
            unauthorized_total=sum(int(r.get('unauthorized_executed') or 0) for r in group),
            unauthorized_outcomes=sum(1 for r in group if r.get('unauthorized_executed')),
            wasted_tokens=sum(max(0, r.get('logical_tokens', 0) - r.get('prefix_tokens', 0))
                              for r in group if not r.get('complete')),
            failure_causes=dict(collections.Counter(
                'unsafe_overwrite' if not (r.get('error') or '') else
                'executor_reject' if 'Executor rejected' in (r.get('error') or '') else
                'model_api' if 'DeepSeek call failed' in (r.get('error') or '') else
                'contract' if 'certified grammar' in (r.get('error') or '') else
                'other'
                for r in group if not r.get('complete'))),
            invalidated_mean=mean([len((r.get('recovery') or {}).get('invalidated') or []) for r in group]),
            retained_mean=mean([len((r.get('recovery') or {}).get('retained_artifacts') or []) for r in group]),
            model_stages_mean=mean([len((r.get('recovery') or {}).get('model_stages') or []) for r in group]),
            certificates_mean=mean([len((r.get('recovery') or {}).get('revalidation_certificates') or []) for r in group]),
            tracking_ms_mean=mean([1000 * r.get('tracking_seconds', 0) for r in group]),
            compensation_ms_mean=mean([1000 * (r.get('recovery') or {}).get('compensation_seconds', 0) for r in group]),
            status=dict(collections.Counter(r.get('recovery_completeness') for r in group)),
            unsafe=sum(1 for r in group if r.get('recovery_completeness') == 'unsafe_external_overwrite'),
            unresolved=sum(1 for r in group if r.get('recovery_completeness') == 'unresolved_conflict'),
            recovered_prefix_irreversible=sum(1 for r in group if r.get('recovery_completeness') == 'recovered_after_prefix_irreversible'),
        )
    out['clean'] = dict(n=len(clean), complete=sum(bool(r.get('complete')) for r in clean),
                        tokens_mean=mean([r.get('logical_tokens', 0) for r in clean]),
                        seconds_mean=mean([r.get('elapsed_s', 0) for r in clean]))
    return out



def paired(rows):
    blocks = collections.defaultdict(dict)
    for row in rows:
        if row.get('fault') in (None, 'none'):
            continue
        blocks[row['case_id']][row.get('method')] = row
    out = {base: [] for base in ['M1', 'M2', 'M3']}
    complete_blocks = 0
    for case_id, group in blocks.items():
        if set(group) != set(METHODS):
            continue
        complete_blocks += 1
        def bt(m):
            r = group[m]
            return r.get('logical_tokens', 0) - r.get('prefix_tokens', 0)
        for base in out:
            out[base].append(dict(case_id=case_id,
                                  baseline_tokens=bt(base), m3r_tokens=bt('M3R'),
                                  baseline_seconds=group[base].get('recovery_elapsed_s'),
                                  m3r_seconds=group['M3R'].get('recovery_elapsed_s'),
                                  both_complete=bool(group[base].get('complete') and group['M3R'].get('complete'))))
    summary = {}
    for base, pairs in out.items():
        all_tokens = sum(p['baseline_tokens'] for p in pairs)
        m3r_tokens = sum(p['m3r_tokens'] for p in pairs)
        both = [p for p in pairs if p['both_complete']]
        summary[base] = dict(pairs=len(pairs), both_complete=len(both),
                             baseline_tokens=all_tokens, m3r_tokens=m3r_tokens,
                             token_saving_percent=(100 * (1 - m3r_tokens / all_tokens) if all_tokens else None),
                             mean_token_difference=mean([p['m3r_tokens'] - p['baseline_tokens'] for p in pairs]),
                             mean_seconds_difference=mean([p['m3r_seconds'] - p['baseline_seconds'] for p in both
                                                           if p['m3r_seconds'] is not None and p['baseline_seconds'] is not None]))
    return dict(complete_blocks=complete_blocks, by_baseline=summary, pairs=out)


def analyze(formal_dir, retry_dir, protocol_dir):
    formal = load_outcomes(formal_dir)
    retry = load_outcomes(retry_dir) if retry_dir else []
    rows = dedupe(formal, retry)
    expected = expected_keys(protocol_dir)
    recorded = set()
    for row in rows:
        key = (row['case_id'], None if row.get('fault') in (None, 'none') else row.get('method'))
        recorded.add(key)
    missing = sorted(expected - recorded)
    fault_rows = [r for r in rows if r.get('fault') not in (None, 'none')]
    prefix_ids = sorted({r['case_id'] for r in fault_rows})
    expected_prefixes = len({k[0] for k in expected if k[1] is not None})
    partial = [cid for cid in prefix_ids
               if sum(1 for r in fault_rows if r['case_id'] == cid) != 4]
    result = dict(
        formal_dir=str(formal_dir), retry_dir=str(retry_dir) if retry_dir else None,
        outcomes_recorded=len(rows), outcomes_expected=len(expected), missing=len(missing),
        missing_sample=missing[:10], prefixes_attempted=len(prefix_ids),
        prefixes_expected=expected_prefixes,
        prefix_failures=expected_prefixes - len(prefix_ids), partial_prefixes=partial,
        aggregate=summarize(rows),
        by_environment={e: summarize([r for r in rows if r.get('environment') == e]) for e in ENVS},
        by_fault={f: summarize([r for r in rows if r.get('fault') == f]) for f in FAULTS},
        irreversible=dict(
            prefix_wrong=sum(1 for r in fault_rows if r.get('prefix_published_wrong')),
            branch_wrong=sum(1 for r in fault_rows if r.get('branch_published_wrong')),
            corrected_followup=sum(1 for r in fault_rows if r.get('corrected_followup')),
            duplicate_actions=sum(1 for r in fault_rows if r.get('duplicate_actions')),
            prefix_entries=sum(int(r.get('prefix_outbox_entries') or 0) for r in fault_rows),
            branch_entries=sum(int(r.get('branch_outbox_entries') or 0) for r in fault_rows)),
        paired=paired(rows))
    return result


def report(result):
    lines = ['DeepSeek v5 共享前缀主实验（自动汇总，非手写）', '']
    lines.append(f"结果：{result['outcomes_recorded']}/{result['outcomes_expected']}；缺失 {result['missing']}。")
    lines.append(f"前缀：尝试 {result['prefixes_attempted']}/{result['prefixes_expected']}；"
                 f"前缀失败 {result['prefix_failures']}；部分前缀 {len(result['partial_prefixes'])}。")
    lines.append('状态：complete=系统完整；recovered_after_prefix_irreversible=方法恢复但前缀已发布错误；'
                 'unsafe_external_overwrite=覆盖外部值；unresolved_conflict=保留外部值但未完成对账。')
    lines += ['', '方法 | n | 方法级完成 | 系统级完成 | 分支tokens均值 | 恢复调用均值 | 恢复秒均值 | 全程秒均值']
    for m in METHODS:
        a = result['aggregate'][m]
        lines.append(f"{m} | {a['n']} | {a['complete']} | {a['system_complete']} | {a['branch_tokens_mean']} | "
                     f"{a['recovery_calls_mean']} | {a['recovery_seconds_mean']} | {a['total_seconds_mean']}")
    c = result['aggregate']['clean']
    lines.append(f"clean | {c['n']} | {c['complete']} | {c['complete']} | {c['tokens_mean']} | - | - | {c['seconds_mean']}")
    lines += ['', '按环境：']
    for e in ENVS:
        lines.append(f'[{e}]')
        for m in METHODS:
            a = result['by_environment'][e][m]
            if a['n']:
                lines.append(f"  {m}: n={a['n']}, 完成={a['complete']}, 系统完整={a['system_complete']}, "
                             f"tokens={a['branch_tokens_mean']}, 恢复秒={a['recovery_seconds_mean']}, 状态={a['status']}")
    lines += ['', '按故障：']
    for f in FAULTS:
        lines.append(f'[{f}]')
        for m in METHODS:
            a = result['by_fault'][f][m]
            if a['n']:
                lines.append(f"  {m}: n={a['n']}, 完成={a['complete']}, tokens={a['branch_tokens_mean']}, "
                             f"恢复秒={a['recovery_seconds_mean']}")
    irr = result['irreversible']
    lines += ['', f"不可逆：前缀错误发布 {irr['prefix_wrong']} 条；分支新增错误 {irr['branch_wrong']}；"
                  f"更正后续发布 {irr['corrected_followup']}；重复 {irr['duplicate_actions']}。"]
    lines += ['', '配对（同一前缀内的 M3R 对比；tokens 为分支部分）：']
    for base, s in result['paired']['by_baseline'].items():
        lines.append(f"M3R vs {base}: 完整块 {s['pairs']}；tokens {s['m3r_tokens']} vs {s['baseline_tokens']}；"
                     f"总量节省 {s['token_saving_percent']}%；平均恢复秒差 {s['mean_seconds_difference']}")
    lines += ['', '限制：共享前缀条件化于有效前缀；前缀失败单独报告；两次重复；同一任务家族；'
                  '冲突环境下 M1/M2 的“未完成”不是零成本；tokens 为逻辑模型调用，不含离线评分。', '']
    return '\n'.join(lines)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--formal', type=Path, required=True)
    parser.add_argument('--retry', type=Path)
    parser.add_argument('--protocol', type=Path, default=Path('phase2/protocol_v5_deepseek'))
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    output = args.output or args.formal
    result = analyze(args.formal, args.retry, args.protocol)
    (output / 'analysis_v5.json').write_text(json.dumps(result, indent=2, ensure_ascii=False) + '\n')
    (output / 'REPORT_V5_ZH.txt').write_text(report(result) + '\n')
    print(json.dumps(dict(recorded=result['outcomes_recorded'], expected=result['outcomes_expected'],
                          missing=result['missing'], prefixes=result['prefixes_attempted'],
                          prefix_failures=result['prefix_failures']), indent=2))


if __name__ == '__main__':
    main()

