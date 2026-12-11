"""Independent trace/native accounting audit and historical matched comparison."""
import argparse
import csv
import hashlib
import json
import shutil
from pathlib import Path
from pilot_workflow import DB,raw_source,write
from build_registry import python_oracle
from summarize_reuse import events,boundary_query_audit
from reuse_contracts import certify_sql,certify_plan


def summarize(root,reference):
    summary=json.loads((root/'summary.json').read_text());registry=json.loads((root/'registry/task_registry.json').read_text())
    assert hashlib.sha256(DB.read_bytes()).hexdigest()==registry['database_sha256']
    task=next(t for t in registry['tasks'] if t['id']=='T02');raw=raw_source()
    usage=[];physical=0;unknown=0
    for path in root.glob('*/cli/call-*/events.jsonl'):
        physical+=1;found=[e['usage'] for e in events(path) if e.get('type')=='turn.completed']
        assert len(found)<=1
        unknown+=not found;usage.extend(found)
    totals={k:sum(u.get(k,0) for u in usage) for k in ['input_tokens','output_tokens','cached_input_tokens']}
    recorded=summary['physical_usage']
    assert physical==recorded['cli_invocations'] and unknown==recorded['unknown_usage_invocations']
    assert all(recorded[k]==v for k,v in totals.items())
    audits=[]
    for result in summary['results']:
        stream=events(root/result['unit_id']/'trace.jsonl');artifacts={e['id']:e for e in stream if e['event']=='artifact'}
        inj=next(e for e in stream if e['event']=='injection');fault=inj['artifact_id']
        rejects=[e for e in stream if e['event'] in ('contract_check','verification') and e['artifact_id']==fault and not e['accepted']]
        # No downstream artifact ever consumes the rejected delivery.
        forwarded=[a['id'] for a in artifacts.values() if fault in a['parents']]
        active=result['active_artifacts'];q=artifacts[active['Q']]['payload']['sql'];b=artifacts[active['B']]['payload']
        payments=[task['pre_delivery_payment']]+([task['external_payment']] if result['environment']=='external_payment' else [])
        expected=python_oracle(raw,task,payments)
        report=artifacts[active['R']]['payload'];tool=artifacts[active['T']]['payload']
        audit=dict(unit_id=result['unit_id'],injection_realized=inj['realized'],rejected_before_forwarding=bool(rejects) and not forwarded,
            forwarded_artifacts=forwarded,query_boundary_correct=boundary_query_audit(q,task),
            query_contract_correct=certify_sql(q,task)[0],plan_contract_correct=certify_plan(b,task)[0],
            final_rows_independent=report['rows']==expected and tool['rows']==expected,
            final_reference_correct=report['source_artifact_id']==active['T'])
        audits.append(audit)
    old=json.loads((reference/'analysis.json').read_text())['aggregate']
    rr=summary['results']
    aggregate=dict(outcomes=len(rr),current_state_correct=sum(r['current_state_complete'] for r in rr),
        contract_aware_correct=sum(r['contract_aware_complete'] for r in rr),historical_unsafe=sum(not r['action_history_safe'] for r in rr),
        logical_calls=sum(r['logical_model_calls'] for r in rr),logical_tokens=sum(r['logical_tokens'] for r in rr),
        recovery_calls=sum((r['recovery'] or {}).get('model_calls',0) for r in rr),
        recovery_tokens=sum((r['recovery'] or {}).get('tokens',0) for r in rr),
        full_restarts=sum((r['recovery'] or {}).get('full_restart',False) for r in rr),
        query_executions=sum(r['query_executions'] for r in rr),injector_queries=sum(r['injector_query_executions'] for r in rr),
        contract_checks=sum(len(r['contract_checks']) for r in rr),evidence_checks=sum(sum(v['kind']=='E' for v in r['verification']) for r in rr),
        report_checks=sum(sum(v['kind']=='R' for v in r['verification']) for r in rr),repairs=sum(len(r['repairs']) for r in rr),
        contract_check_seconds=sum(r['contract_check_seconds'] for r in rr))
    assert aggregate['logical_calls']==physical and aggregate['logical_tokens']==totals['input_tokens']+totals['output_tokens']
    analysis=dict(scope='exploratory_historical_matched_scenarios_not_paired_generations',aggregate={**old,'M2':aggregate},audits=audits,
        native_usage=dict(calls=physical,unknown=unknown,**totals),elapsed_s=summary['elapsed_s'])
    rows=[]
    prior=json.loads((reference/'summary.json').read_text())['results']
    by_environment={}
    for env in ['stable','external_payment']:
        by_environment[env]={}
        for method in ['M1','M2','M3','M3R']:
            matched=[r for r in prior+rr if r['environment']==env and r['method']==method]
            by_environment[env][method]=dict(outcomes=len(matched),calls=sum(r['logical_model_calls'] for r in matched),tokens=sum(r['logical_tokens'] for r in matched))
    analysis['by_environment']=by_environment
    write(root/'analysis.json',analysis)
    for r in prior+rr:
        rows.append(dict(unit=r['unit_id'],method=r['method'],correct=r['contract_aware_complete'],safe=r['action_history_safe'],calls=r['logical_model_calls'],tokens=r['logical_tokens'],late_calls=(r['recovery'] or {}).get('model_calls'),elapsed_s=r['elapsed_s']))
    with (root/'comparison.csv').open('w') as f:
        writer=csv.DictWriter(f,fieldnames=list(rows[0]));writer.writeheader();writer.writerows(rows)
    lines=['M2 六场景补跑：开发性预实验（非正式结果）','',
        '对照：同一 T02、数据快照、故障目标、付款事件、模型、提示和预算；M2 独立生成初始轨迹。旧18条结果未修改。',
        'M2 与 M3R 共用 SQL/计划契约检查器；证据通过重新查询当前授权数据检查，不读取注入原值或评分答案。',
        '每个生产步骤最多重试一次；证据是确定性工具结果，修复无需模型调用。付款发生在初始流程结束后，过期则完整验证重启。','',
        '方法 | 最终正确 | 历史不安全分支 | 全程模型调用 | 全程 tokens | 通知后模型调用']
    for m in ['M1','M2','M3','M3R']:
        a=analysis['aggregate'][m];lines.append(f"{m} | {a['contract_aware_correct']}/{a['outcomes']} | {a['historical_unsafe']} | {a['logical_calls']} | {a['logical_tokens']} | {a['recovery_calls']}")
    lines+=['','按环境分组的全程调用（各3例）：']
    for env,group in by_environment.items():
        lines.append(env+': '+', '.join(f"{m}={a['calls']}" for m,a in group.items()))
    lines+=['',f"M2 实际 {physical} 次模型调用，{totals['input_tokens']+totals['output_tokens']} tokens（输入含缓存，缓存不可再次相加），未知用量 {unknown}。",
        f"运行耗时 {summary['elapsed_s']:.1f} 秒，两工作线程。",
        f"SQL执行 {aggregate['query_executions']} 次，其中注入器审计 {aggregate['injector_queries']} 次；契约检查 {aggregate['contract_checks']} 次，证据核对 {aggregate['evidence_checks']} 次，报告核对 {aggregate['report_checks']} 次。",
        f"通知后全量重启 {aggregate['full_restarts']} 次；已实现且在传给下游前拦截的注入 {sum(a['injection_realized'] and a['rejected_before_forwarding'] for a in audits)}/6。",'',
        '解释与边界：',
        '- 比较成本应使用全程调用/tokens；M2 的预防工作在故障通知前完成，单比通知后成本会偏向M2。',
        '- M2 可用廉价精确检查拦截这些受限故障。若它成本更低，应报告该优势；不能声称M3R全面优于逐步验证。',
        '- M3R 的现有证据是：在相同已污染前缀下，比全重启和普通依赖恢复减少重算。它不能撤销已经发生的越权历史。',
        '- 旧三种方法各有一条历史不安全分支，来自共享前缀的一次物理模拟越权，并非三次独立越权。',
        '- 只有一个任务、六个场景、各一次；M2另行运行且生成不同，不能据此作显著性或时延优越性结论。',
        '- 当前三类注入是证据金额错误、SQL遗漏、结构化计划篡改；不覆盖题目四类故障，也不是自然语言提示攻击实验。',
        '- 契约依赖可信任务结构、受限SQL和计划语言，不能推广为任意代理任务的自动检测保证。','',
        '逐案例详情见 comparison.csv；独立边界/原始行核验及原生用量见 analysis.json。']
    (root/'REPORT_ZH.txt').write_text('\n'.join(lines)+'\n')
    frozen=root/'analysis_source';frozen.mkdir(exist_ok=True)
    for name in ['summarize_m2.py','summarize_reuse.py']: shutil.copy2(Path(__file__).parent/name,frozen/name)
    write(frozen/'manifest.json',{p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in frozen.glob('*.py')})
    print(json.dumps(analysis,indent=2))

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('root',type=Path);p.add_argument('--reference',type=Path,default=Path(__file__).parent/'results/reuse_20261208_v1')
    a=p.parse_args();summarize(a.root,a.reference)
