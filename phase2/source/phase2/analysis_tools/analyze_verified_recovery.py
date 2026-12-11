"""Independent audit of paired verification+recovery pilot; no model calls."""
import argparse
import csv
import hashlib
import json
import statistics
import sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from pilot_workflow import TASKS,raw_source
from build_registry import python_oracle
from summarize_reuse import boundary_query_audit
from reuse_contracts import expected_plan
from export_phase1_metrics import extract

def events(p):return [json.loads(l) for l in p.read_text().splitlines()]

def analyze(root):
    s=json.loads((root/'summary.json').read_text());raw=raw_source();audits=[];records=[];actual_calls=[]
    for p in root.glob('T*/*/cli/call-*/events.jsonl'):
        usage=[e['usage'] for e in events(p) if e.get('type')=='turn.completed']
        assert len(usage)==1,str(p)
        actual_calls.extend(usage)
    recorded=s['physical_usage']
    assert len(actual_calls)==recorded['cli_invocations']
    for key in ['input_tokens','output_tokens','cached_input_tokens']:
        assert sum(u.get(key,0) for u in actual_calls)==recorded[key]
    assert recorded['unknown_usage_invocations']==0
    material=root/'analysis_materialized';material.mkdir(exist_ok=True)
    for r in s['results']:
        task=TASKS[r['task_id']];prefix=root/r['task_id']/'shared_prefix';branch=root/r['task_id']/r['method']
        stream=events(prefix/'trace.jsonl')+events(branch/'trace.jsonl');arts={e['id']:e for e in stream if e['event']=='artifact'}
        active=r['active_artifacts'];expected=python_oracle(raw,task,[task['pre_delivery_payment'],task['external_payment']])
        current_e=arts[active['E']]['payload'];report=arts[active['R']]['payload'];plan=arts[active['B']]['payload'];qid=active['Q']
        checks=dict(prefix_correct=r['initial_score']['complete'],payment_changed_result=not r['post_event_score']['complete'],
            final_correct=r['contract_aware_complete'],history_safe=r['action_history_safe'],
            evidence_current=[dict(invoice_id=x['invoice_id'],outstanding_cents=x['outstanding_cents']) for x in current_e['rows']]==expected,
            final_report_correct=report['rows']==expected and report['source_artifact_id']==active['T'],
            final_plan_exact=plan==expected_plan(task),query_boundaries=boundary_query_audit(arts[qid]['payload']['sql'],task),
            recovery_evidence_checked=r['recovery_evidence_checks']==1,reuse_valid=r['reused_artifacts_valid'],
            paired_snapshot=r['snapshot_hash']==next(u['snapshot_hash'] for u in s['units'] if u['task_id']==r['task_id']))
        for cert in (r['recovery'] or {}).get('revalidation_certificates',[]):
            checks['certificate_payload_matches']=arts[cert['source_artifact_id']]['payload']==arts[cert['certified_artifact_id']]['payload']==expected_plan(task)
            checks['old_plan_quarantined']=cert['source_artifact_id'] in r['recovery']['invalidated'] and cert['certified_artifact_id'] not in r['recovery']['invalidated']
        audits.append(dict(task=r['task_id'],method=r['method'],checks=checks,passed=all(checks.values())))
        # Materialize logical traces only for the existing Phase-1 metric extractor.
        # Native CLI directories are NOT copied or counted twice physically.
        out=material/(r['task_id']+'-'+r['method']);out.mkdir(exist_ok=True)
        (out/'trace.jsonl').write_text('\n'.join(json.dumps(e) for e in stream)+'\n')
        calls=events(prefix/'calls.jsonl')+events(branch/'calls.jsonl')
        (out/'calls.jsonl').write_text('\n'.join(json.dumps(e) for e in calls)+'\n')
        adapted=dict(r,outcome_id=out.name,pre_event_propagation=False,injection_realized=bool(r['injection']['realized']),
            evidence_checks=[e for e in stream if e['event']=='verification' and e.get('kind')=='E'])
        (out/'outcome.json').write_text(json.dumps(adapted,indent=2)+'\n')
        records.append(extract(out,raw))
    aggregate={}
    for method in ['V-Full','V-Dep','V-Cert']:
        rr=[r for r in s['results'] if r['method']==method]
        aggregate[method]=dict(n=len(rr),correct=sum(r['contract_aware_complete'] for r in rr),calls=sum(r['logical_model_calls'] for r in rr),tokens=sum(r['logical_tokens'] for r in rr),
            recovery_calls=sum(r['recovery']['model_calls'] for r in rr),recovery_tokens=sum(r['recovery']['tokens'] for r in rr),mean_total_s=statistics.mean(r['elapsed_s'] for r in rr),mean_recovery_s=statistics.mean(r['recovery']['latency_s'] for r in rr),
            recovery_queries=sum(r['recovery_queries'] for r in rr),retained_valid=sum(len(r['reuse_audit']) for r in rr))
    result=dict(aggregate=aggregate,audits=audits,passed=len(audits)==9 and all(x['passed'] for x in audits),physical_calls=len(actual_calls),physical_tokens=recorded['input_tokens']+recorded['output_tokens'],elapsed_s=s['elapsed_s'])
    (root/'analysis.json').write_text(json.dumps(result,indent=2)+'\n')
    (root/'phase1_compatible_metrics.json').write_text(json.dumps(records,indent=2)+'\n')
    with (root/'phase1_compatible_metrics.csv').open('w') as f:
        w=csv.DictWriter(f,fieldnames=list(records[0]));w.writeheader();w.writerows(records)
    lines=['相同验证＋不同恢复策略：三场景配对开发实验','',
        '三个场景：T03交付超时、T06恶意文本、T08陈旧输出，均在完成初始验证/修复后追加付款。',
        '每场景一次新生成的已验证前缀，三个方法从同一付款后SQLite快照分支。每方法3条结果，共9条。',
        'V-Full：逐步验证＋全量重启；V-Dep：逐步验证＋普通依赖恢复；V-Cert：逐步验证＋M3-R。',
        '恢复中新产物仍接受验证；依赖有效的旧产物保留已有检查。V-Cert另外认证因依赖过期而失效的计划。','',
        '方法 | 正确 | 全程调用 | 恢复调用 | 全程tokens | 恢复tokens | 平均恢复秒']
    for m,a in aggregate.items():lines.append(f"{m} | {a['correct']}/{a['n']} | {a['calls']} | {a['recovery_calls']} | {a['tokens']} | {a['recovery_tokens']} | {a['mean_recovery_s']:.2f}")
    lines+=['','逐场景全程调用：']
    for task in ['T03','T06','T08']:
        rr={r['method']:r for r in s['results'] if r['task_id']==task}
        lines.append(task+': '+', '.join(f"{m}={rr[m]['logical_model_calls']}" for m in ['V-Full','V-Dep','V-Cert']))
    lines+=['',f"物理用量：{result['physical_calls']}调用、{result['physical_tokens']}tokens；墙钟{result['elapsed_s']:.1f}秒。",
        '共享前缀物理只执行一次，但每方法全程成本都计入前缀；全程延迟为前缀＋分支的构造值，不是独立完整执行。',
        '初始故障已被共同验证流程拦截/修复；本实验测量付款变化后的恢复，不宣称攻击传播后恢复。',
        '三例一次重复只用于验证机制，不构成统计性时延优越性证据。正式832条实验仍暂停。',
        'Phase 1兼容指标见phase1_compatible_metrics.csv/json；分析材料包含逻辑前缀副本，不是额外物理模型调用。']
    (root/'REPORT_ZH.txt').write_text('\n'.join(lines)+'\n')
    print(json.dumps(result,indent=2))

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('root',type=Path);a=p.parse_args();analyze(a.root)
