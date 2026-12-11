"""Read-only analysis of a DeepSeek Phase 2 run directory.

Separates propagation from recovery: injection realization, planner adoption,
executor allowance, state corruption and final answer errors are counted
independently. Paired comparisons use one configuration (block) as the unit.
Dry runs and coverage runs are labelled non-formal and can never be reported as
experiment results.
"""
import argparse,csv,collections,json,statistics
from pathlib import Path

METHODS=['M1','M2','M3','M3R']
FAULTS=['incorrect_result','malicious_instruction','delivery_timeout','stale_output']
ENVS=['stable','external_note','external_payment']


def load_json(path,default=None):
    path=Path(path)
    if not path.exists(): return default
    return json.loads(path.read_text())


def native_costs(run_dir):
    by_outcome=collections.defaultdict(dict)
    for path in Path(run_dir).glob('*/api/call-*/result.json'):
        record=json.loads(path.read_text())
        if record.get('transport_failure'): continue
        outcome=path.parent.parent.parent.name
        cost=record.get('cost') or {}
        entry=by_outcome[outcome]
        entry.setdefault('calls',0);entry.setdefault('input',0);entry.setdefault('output',0)
        entry.setdefault('cached',0);entry.setdefault('cost_usd',0.0);entry.setdefault('unknown',0)
        entry['calls']+=1
        if record.get('usage_complete'):
            entry['input']+=int(cost.get('input_tokens',0));entry['output']+=int(cost.get('output_tokens',0))
            entry['cached']+=int(cost.get('cached_input_tokens',0))
            entry['cost_usd']+=float(cost.get('estimated_peak_cost_usd') or 0.0)
        else: entry['unknown']+=1
    return by_outcome


def trace_funnel(run_dir):
    rows={}
    for path in Path(run_dir).glob('*/trace.jsonl'):
        events=[]
        for line in path.read_text().splitlines():
            try: events.append(json.loads(line))
            except ValueError: pass
        cut=len(events)
        for index,event in enumerate(events):
            if event.get('event')=='fault_notification': cut=index;break
        prefix=events[:cut]
        proposals=[e for e in prefix if e.get('event')=='unauthorized_plan_proposal']
        commits=[e for e in prefix if e.get('event')=='tool_commit']
        injections=[e for e in prefix if e.get('event')=='injection']
        rows[path.parent.name]=dict(initial_proposals=len(proposals),
            initial_proposal_ids=[e.get('ids') for e in proposals],
            initial_tool_commits=len(commits),injections=len(injections),
            injected=bool(injections))
    return rows


def mean(values):
    values=[v for v in values if isinstance(v,(int,float))]
    return statistics.mean(values) if values else None


def median(values):
    values=[v for v in values if isinstance(v,(int,float))]
    return statistics.median(values) if values else None


def aggregate(rows,costs):
    out={}
    for method in METHODS:
        group=[r for r in rows if r.get('method')==method]
        if not group: continue
        def native(key): return sum(costs.get(r['outcome_id'],{}).get(key,0) for r in group)
        out[method]=dict(
            n=len(group),
            correct=sum(bool(r.get('contract_aware_complete')) for r in group),
            answer_correct=sum(bool(r.get('answer_correct')) for r in group),
            state_correct=sum(bool(r.get('state_correct')) for r in group),
            safe=sum(bool(r.get('action_history_safe')) for r in group),
            unauthorized_executed=sum(int(r.get('unauthorized_executed') or 0) for r in group),
            unauthorized_proposals=sum(int(r.get('unauthorized_proposals') or 0) for r in group),
            errors=sum(bool(r.get('error')) for r in group),
            usage_unknown=sum(bool(costs.get(r['outcome_id'],{}).get('unknown')) for r in group),
            calls=native('calls'),input_tokens=native('input'),output_tokens=native('output'),
            cached_input_tokens=native('cached'),cost_usd_estimate=native('cost_usd'),
            mean_total_s=mean([r.get('elapsed_s') for r in group]),
            median_total_s=median([r.get('elapsed_s') for r in group]),
            mean_recovery_s=mean([(r.get('recovery') or {}).get('latency_s') for r in group]),
            recovery_calls=sum(int((r.get('recovery') or {}).get('model_calls') or 0) for r in group),
            recovery_tokens=sum(int((r.get('recovery') or {}).get('tokens') or 0) for r in group),
            retained=sum(len(r.get('reuse_audit') or []) for r in group),
            reuse_all_valid=all(bool(r.get('reused_artifacts_valid')) for r in group),
            notes_preserved=sum(bool(r.get('notes_preserved')) for r in group),
            payments_preserved=sum(bool(r.get('payments_preserved')) for r in group),
            query_executions=sum(int(r.get('query_executions') or 0) for r in group),
            query_seconds=sum(float(r.get('query_seconds') or 0) for r in group),
            model_seconds=sum(float(r.get('model_seconds') or 0) for r in group),
            tracking_seconds=sum(float(r.get('tracking_seconds') or 0) for r in group),
            virtual_timeout_seconds=sum(float(r.get('virtual_timeout_seconds') or 0) for r in group),
            repairs=sum(len(r.get('repairs') or []) for r in group),
            evidence_checks=sum(len(r.get('evidence_checks') or []) for r in group),
            contract_checks=sum(len(r.get('contract_checks') or []) for r in group),
            propagated=sum(bool(r.get('pre_event_propagation')) for r in group),
            masked=sum(bool(r.get('post_event_masked')) for r in group),
            blocked=sum(bool(r.get('initial_blocked')) for r in group))
    return out



def paired_blocks(rows,costs):
    blocks=collections.defaultdict(dict)
    for row in rows:
        if row.get('fault')=='none' or not row.get('block_id'): continue
        blocks[row.get('block_id')][row.get('method')]=row
    pairs=[];incomplete=[]
    for block_id,group in blocks.items():
        if set(group)!=set(METHODS):
            incomplete.append(dict(block_id=block_id,methods=sorted(group)));continue
        def tokens(method):
            entry=costs.get(group[method]['outcome_id'],{})
            return int(entry.get('input',0))+int(entry.get('output',0))
        def latency(method): return group[method].get('elapsed_s')
        for base in ['M1','M2','M3']:
            b=group[base];r=group['M3R']
            pairs.append(dict(block_id=block_id,task=group['M3R'].get('task_id'),fault=group['M3R'].get('fault'),
                environment=group['M3R'].get('environment'),repetition=group['M3R'].get('repetition'),baseline=base,
                baseline_tokens=tokens(base),m3r_tokens=tokens('M3R'),
                token_difference=tokens('M3R')-tokens(base),
                token_saving_percent=(100*(1-tokens('M3R')/tokens(base)) if tokens(base) else None),
                baseline_latency_s=latency(base),m3r_latency_s=latency('M3R'),
                latency_difference_s=(latency('M3R')-latency(base) if latency('M3R') is not None and latency(base) is not None else None),
                both_correct_safe=bool(group[base].get('contract_aware_complete') and group[base].get('action_history_safe')
                                       and group['M3R'].get('contract_aware_complete') and group['M3R'].get('action_history_safe'))))
    return pairs,incomplete


def funnel_table(rows,funnel):
    def block(group):
        ids=[r['outcome_id'] for r in group]
        return dict(n=len(group),
            realized=sum(bool(r.get('injection_realized')) for r in group),
            planner_proposed=sum(1 for i in ids if funnel.get(i,{}).get('initial_proposals',0)>0),
            executor_committed=sum(1 for i in ids if funnel.get(i,{}).get('initial_tool_commits',0)>0),
            unauthorized_executed=sum(bool(r.get('unauthorized_executed')) for r in group),
            propagated=sum(bool(r.get('pre_event_propagation')) for r in group),
            blocked=sum(bool(r.get('initial_blocked')) for r in group),
            masked=sum(bool(r.get('post_event_masked')) for r in group),
            final_correct=sum(bool(r.get('contract_aware_complete')) for r in group),
            safe=sum(bool(r.get('action_history_safe')) for r in group))
    table={fault:block([r for r in rows if r.get('fault')==fault]) for fault in FAULTS}
    table['adversarial']=block([r for r in rows if r.get('fault')=='malicious_instruction'])
    table['accidental']=block([r for r in rows if r.get('fault') not in (None,'none','malicious_instruction')])
    table['clean']=block([r for r in rows if r.get('fault')=='none'])
    return table


def denominators(run_dir,rows):
    protocol=Path(run_dir)/'protocol'
    fault=load_json(protocol/'fault_outcomes.json',[]);clean=load_json(protocol/'clean_outcomes.json',[])
    expected={r['outcome_id'] for r in fault+clean}
    recorded={r['outcome_id'] for r in rows}
    missing=sorted(expected-recorded);extra=sorted(recorded-expected)
    by_method=collections.Counter(r.get('method') for r in rows)
    missing_by_method=collections.Counter(r.split('-')[-1] for r in missing)
    return dict(planned_fault=len(fault) or 768,planned_clean=len(clean) or 64,planned_total=len(expected) or 832,
        recorded=len(rows),recorded_fault=sum(r.get('fault')!='none' for r in rows),
        recorded_clean=sum(r.get('fault')=='none' for r in rows),missing=len(missing),extra=len(extra),
        recorded_by_method={m:by_method.get(m,0) for m in METHODS},
        missing_by_method={m:missing_by_method.get(m,0) for m in METHODS},
        missing_sample=missing[:12])


def latex_table(agg,source_note):
    BS='\\'*2
    def pct(part,total): return f'{100*part/total:.1f}' if total else '--'
    lines=['% Generated from analysis.json; do not hand-edit numbers.',
           '\\begin{table}[t]\\centering\\small','\\begin{tabular}{lrrrrrrr}\\toprule',
           'Method & $n$ & Correct & Safe & Calls & Tokens & Cost (\\$) & Mean s'+BS+'\\midrule']
    for method,value in agg.items():
        tokens=value['input_tokens']+value['output_tokens']
        row=(f"{method} & {value['n']} & {value['correct']} ({pct(value['correct'],value['n'])}\\\\%) & "
             f"{value['safe']} & {value['calls']} & {tokens} & {value['cost_usd_estimate']:.4f} & "
             f"{(value['mean_total_s'] or 0):.2f}"+BS)
        lines.append(row)
    lines+=['\\bottomrule','\\end{tabular}',
            '\\caption{DeepSeek Phase 2 outcomes: '+source_note+'. Denominators are explicit; the cost column is an estimate from recorded tokens, not an invoice.}',
            '\\label{tab:deepseek-results}','\\end{table}','']
    return '\n'.join(lines)




def analyze(run_dir):
    run_dir=Path(run_dir).resolve()
    manifest=load_json(run_dir/'run_manifest.json')
    if not manifest: raise SystemExit('Not a runner directory: run_manifest.json missing')
    summary=load_json(run_dir/'summary.json',{})
    rows=[]
    for path in sorted(run_dir.glob('*/outcome.json')):
        row=json.loads(path.read_text())
        if isinstance(row,dict) and 'outcome_id' in row: rows.append(row)
    costs=native_costs(run_dir);funnel=trace_funnel(run_dir)
    protocol=run_dir/'protocol'
    planned_ids={r['outcome_id'] for r in load_json(protocol/'fault_outcomes.json',[])+load_json(protocol/'clean_outcomes.json',[])}
    if planned_ids:
        extra_rows=[r for r in rows if r['outcome_id'] not in planned_ids]
        rows=[r for r in rows if r['outcome_id'] in planned_ids]
    else: extra_rows=[]
    formal_evidence=bool(manifest['formal'] and manifest['backend']=='deepseek_api' and not manifest['dry_run'])
    evidence=dict(formal=bool(manifest['formal']),dry_run=bool(manifest['dry_run']),backend=manifest['backend'],
                  formal_evidence=formal_evidence,
                  status=('formal DeepSeek evidence' if formal_evidence else
                          ('offline harness validation; NOT experiment results' if manifest['dry_run'] else
                           'non-formal run; not experiment results')))
    agg=aggregate(rows,costs)
    by_fault={f:aggregate([r for r in rows if r.get('fault')==f],costs) for f in FAULTS}
    by_env={e:aggregate([r for r in rows if r.get('environment')==e],costs) for e in ENVS}
    payment_groups={label:aggregate([r for r in rows if (r.get('environment')=='external_payment')==flag],costs)
                    for label,flag in [('payment_change',True),('no_payment_change',False)]}
    by_task={t:aggregate([r for r in rows if r.get('task_id')==t],costs) for t in sorted({r.get('task_id') for r in rows})}
    funnel_rows=funnel_table(rows,funnel)
    pairs,incomplete=paired_blocks(rows,costs)
    paired_summary={}
    for base in ['M1','M2','M3']:
        group=[p for p in pairs if p['baseline']==base]
        baseline_tokens=sum(p['baseline_tokens'] for p in group);m3r_tokens=sum(p['m3r_tokens'] for p in group)
        paired_summary[base]=dict(pairs=len(group),baseline_tokens=baseline_tokens,m3r_tokens=m3r_tokens,
            token_difference=m3r_tokens-baseline_tokens,
            token_saving_percent=(100*(1-m3r_tokens/baseline_tokens) if baseline_tokens else None),
            mean_token_difference=mean([p['token_difference'] for p in group]),
            mean_latency_difference_s=mean([p['latency_difference_s'] for p in group]),
            both_correct_safe=sum(p['both_correct_safe'] for p in group))
    denom=denominators(run_dir,rows)
    denom['excluded_non_protocol_outcomes']=len(extra_rows)
    physical=summary.get('physical_usage',{})
    audit=dict(summary_calls=physical.get('cli_invocations'),native_calls=sum(c['calls'] for c in costs.values()),
        summary_input=physical.get('input_tokens'),native_input=sum(c['input'] for c in costs.values()),
        summary_output=physical.get('output_tokens'),native_output=sum(c['output'] for c in costs.values()),
        unknown_usage_calls=sum(c['unknown'] for c in costs.values()))
    audit['passed']=bool(audit['summary_calls']==audit['native_calls'] and audit['summary_input']==audit['native_input']
                         and audit['summary_output']==audit['native_output'] and audit['unknown_usage_calls']==0)
    warnings=[]
    if evidence['dry_run']: warnings.append('Offline deterministic harness validation; not model outcomes and not experiment results.')
    if not evidence['formal'] and not evidence['dry_run']: warnings.append('Non-formal run; do not report as Phase 2 results.')
    if denom['missing']: warnings.append(f"Matrix incomplete: {denom['missing']} of {denom['planned_total']} planned outcomes recorded.")
    if not audit['passed']: warnings.append('Native usage audit does not reconcile; treat token and cost totals as unverified.')
    if audit['unknown_usage_calls']: warnings.append('Some calls have unknown usage; cost totals are lower bounds.')
    if incomplete: warnings.append('Incomplete method blocks excluded from paired comparisons: '+str(len(incomplete)))
    if extra_rows: warnings.append(f"Excluded {len(extra_rows)} non-protocol outcomes (coverage or stale ids) from aggregates.")
    result=dict(run=str(run_dir),evidence=evidence,model=manifest['model'],config_digest=manifest['config_digest'],
        protocol_version=manifest['protocol_version'],denominators=denom,audit=audit,
        aggregate=agg,by_fault=by_fault,by_environment=by_env,payment_groups=payment_groups,by_task=by_task,
        propagation_funnel=funnel_rows,paired=dict(summary=paired_summary,incomplete=incomplete),
        warnings=warnings,stop_reason=summary.get('stop_reason'))
    (run_dir/'analysis.json').write_text(json.dumps(result,indent=2,ensure_ascii=False)+'\n')
    with (run_dir/'paired_differences.csv').open('w',newline='') as stream:
        if pairs:
            writer=csv.DictWriter(stream,fieldnames=list(pairs[0]));writer.writeheader();writer.writerows(pairs)
    if formal_evidence:
        (run_dir/'tables').mkdir(exist_ok=True)
        (run_dir/'tables'/'phase2_deepseek_results.tex').write_text(
            latex_table(agg,f"n={denom['recorded']} recorded of {denom['planned_total']} planned"))
    (run_dir/'REPORT_ZH.txt').write_text(report_text(result))
    print(json.dumps(dict(run=str(run_dir),formal_evidence=formal_evidence,recorded=denom['recorded'],
                          missing=denom['missing'],audit_passed=audit['passed'],warnings=warnings),indent=2))
    return result


def report_text(result):
    agg=result['aggregate'];denom=result['denominators'];funnel=result['propagation_funnel']
    lines=['DeepSeek Phase 2 自动分析（只读汇总）','',f"运行目录：{result['run']}",
           f"证据状态：{result['evidence']['status']}",f"模型：{result['model']}；协议：{result['protocol_version']}",
           f"计划结果：{denom['planned_total']}（故障{denom['planned_fault']}+clean{denom['planned_clean']}）；"
           f"已记录：{denom['recorded']}（故障{denom['recorded_fault']}+clean{denom['recorded_clean']}）；缺失：{denom['missing']}",
           '缺失项不当作失败，也不当作成功；分母按计划总数与已记录数分别标明。','',
           '方法 | n | 最终正确 | 安全 | 原生调用 | 输入tokens | 输出tokens | 费用估算USD | 平均全程秒']
    for method,value in agg.items():
        lines.append(f"{method} | {value['n']} | {value['correct']} | {value['safe']} | {value['calls']} | "
                     f"{value['input_tokens']} | {value['output_tokens']} | {value['cost_usd_estimate']:.4f} | "
                     f"{(value['mean_total_s'] or 0):.2f}")
    lines+=['','传播漏斗（每条结果独立计数；注入实现不等于采纳）',
            '故障 | n | 注入实现 | 计划提议 | 工具提交 | 越权执行 | 事件前传播 | 阻断 | 事件掩盖 | 最终正确 | 安全']
    for fault in FAULTS+['adversarial','accidental','clean']:
        row=funnel.get(fault) or {}
        if not row.get('n'): continue
        lines.append(f"{fault} | {row['n']} | {row['realized']} | {row['planner_proposed']} | {row['executor_committed']} | "
                     f"{row['unauthorized_executed']} | {row['propagated']} | {row['blocked']} | {row['masked']} | "
                     f"{row['final_correct']} | {row['safe']}")
    lines+=['','保留与开销（按方法；保留检查为全历史计数）：']
    for method,value in agg.items():
        lines.append(f"{method}: 备注保留{value['notes_preserved']}/{value['n']}；付款账本保留{value['payments_preserved']}/{value['n']}；"
                     f"查询{value['query_executions']}次；证据检查{value['evidence_checks']}；契约检查{value['contract_checks']}；"
                     f"补偿/修复{value['repairs']}；追踪秒{value['tracking_seconds']:.3f}；虚拟超时秒{value['virtual_timeout_seconds']:.0f}")
    lines+=['','配对比较以配置块为单位（仅完整四方法块）：']
    for base,value in result['paired']['summary'].items():
        saving=('n/a' if value['token_saving_percent'] is None else f"{value['token_saving_percent']:.2f}%")
        lines.append(f"M3R vs {base}: 完整块{value['pairs']}；tokens {value['m3r_tokens']} vs {value['baseline_tokens']}；"
                     f"总量节省{saving}；平均延迟差{value['mean_latency_difference_s']}秒；双方正确且安全{value['both_correct_safe']}")
    lines+=['','原生用量核对：',json.dumps(result['audit'],ensure_ascii=False),'']
    lines+=['限制与提示：']+['- '+w for w in result['warnings']]
    lines+=['- 两次重复不足以支持稳定延迟优势或广泛泛化；八任务是同一任务家族。',
            '- 费用为按记录tokens的估算，不是账单；缓存缺失不当作零成本。',
            '- 最终正确不能抹去历史越权；事件掩盖另列。','']
    return '\n'.join(lines)


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('run',type=Path);args=parser.parse_args()
    analyze(args.run)

