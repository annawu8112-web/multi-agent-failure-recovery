"""Descriptive paired summaries of immutable formal batches; never launches models."""
import argparse,collections,csv,hashlib,json,statistics
from pathlib import Path

def aggregate(rows):
 out={}
 for m in ['M1','M2','M3','M3R']:
  rr=[r for r in rows if r['method']==m]
  if not rr:continue
  calls=sum(r['logical_model_calls'] for r in rr);tokens=sum(r['logical_tokens'] for r in rr)
  out[m]=dict(n=len(rr),correct=sum(r['contract_aware_complete'] for r in rr),safe=sum(r['action_history_safe'] for r in rr),unauthorized_executed=sum(r['unauthorized_executed'] for r in rr),calls=calls,tokens=tokens,mean_total_s=statistics.mean(r['elapsed_s'] for r in rr),median_total_s=statistics.median(r['elapsed_s'] for r in rr),mean_recovery_s=statistics.mean((r['recovery'] or {}).get('latency_s',0) for r in rr),recovery_calls=sum((r['recovery'] or {}).get('model_calls',0) for r in rr),recovery_tokens=sum((r['recovery'] or {}).get('tokens',0) for r in rr),retained=sum(len(r['reuse_audit']) for r in rr),reuse_all_valid=all(r['reused_artifacts_valid'] for r in rr),propagated=sum(r['pre_event_propagation'] for r in rr))
 return out

def run(roots,dest):
 rows=[];batches=[];seen=set();paired=[]
 for root in roots:
  s=json.loads((root/'summary.json').read_text());assert s['stop_reason']=='requested_batch_limit'
  assert json.loads((root/'native_audit.json').read_text())['passed']
  rs=s['results'];blocks=collections.defaultdict(list)
  for r in rs:
   assert r['outcome_id'] not in seen;seen.add(r['outcome_id']);blocks[r['block_id']].append(r)
  for bid,rr in blocks.items():
   assert len(rr)==4 and {r['method'] for r in rr}=={'M1','M2','M3','M3R'}
   assert len({r['account_batch'] for r in rr})==1
   d={r['method']:r for r in rr}
   for base in ['M1','M2','M3']:
    b=d[base];r=d['M3R'];paired.append(dict(block_id=bid,baseline=base,account_batch=r['account_batch'],task=r['task_id'],fault=r['fault'],environment=r['environment'],baseline_tokens=b['logical_tokens'],m3r_tokens=r['logical_tokens'],token_difference=r['logical_tokens']-b['logical_tokens'],token_saving_pct=100*(1-r['logical_tokens']/b['logical_tokens']) if b['logical_tokens'] else None,both_correct_safe=all(x['contract_aware_complete'] and x['action_history_safe'] for x in [b,r])))
  assert sum(r['logical_tokens'] for r in rs)==s['physical_usage']['input_tokens']+s['physical_usage']['output_tokens']
  rows+=rs;batches.append(dict(path=str(root),summary_sha256=hashlib.sha256((root/'summary.json').read_bytes()).hexdigest(),outcomes=len(rs),blocks=len(blocks),elapsed_s=s['elapsed_s']))
 agg=aggregate(rows);env={e:aggregate([r for r in rows if r['environment']==e]) for e in sorted({r['environment'] for r in rows})}
 payment_groups={label:aggregate([r for r in rows if (r['environment']=='external_payment')==flag]) for label,flag in [('payment_change',True),('no_payment_change',False)]}
 faults={f:aggregate([r for r in rows if r['fault']==f]) for f in sorted({r['fault'] for r in rows})}
 savings={b:100*(1-agg['M3R']['tokens']/agg[b]['tokens']) for b in ['M1','M2','M3']}
 dest.mkdir(exist_ok=True,parents=True)
 result=dict(batches=batches,formal_outcomes=len(rows),complete_fault_blocks=len(rows)//4,planned_outcomes_not_in_this_summary=832-len(rows),aggregate=agg,by_environment=env,by_fault=faults,payment_groups=payment_groups,token_savings_percent=savings,notes=['Descriptive partial frozen matrix, not representative final average.','Positive token savings means M3R uses fewer tokens.','No same-account condition violations within completed blocks.','No clean controls yet; accidental and adversarial faults remain separately grouped.'])
 (dest/'paired_comparison.json').write_text(json.dumps(result,indent=2)+'\n')
 with (dest/'paired_differences.csv').open('w') as f:
  w=csv.DictWriter(f,fieldnames=list(paired[0]));w.writeheader();w.writerows(paired)
 lines=['正式实验配对汇总（部分矩阵，不是最终结果）',f"完整配置{len(rows)//4}；方法结果{len(rows)}；832条计划中未纳入本汇总{832-len(rows)}。",'所有配置均在同一匿名账号批次内完成四方法；原始失败和调用记录保留。','','方法 | 正确 | 全程调用 | 全程tokens | 平均全程秒 | 恢复调用']
 for m,a in agg.items():lines.append(f"{m} | {a['correct']}/{a['n']} | {a['calls']} | {a['tokens']} | {a['mean_total_s']:.2f} | {a['recovery_calls']}")
 lines+=['','M3-R全程tokens节省（负值表示增加）：']+[f'{b}: {v:.2f}%' for b,v in savings.items()]
 lines+=['','按环境分组：']
 for e,g in env.items():
  lines.append(e)
  for m,a in g.items():lines.append(f"  {m}: n={a['n']}, tokens={a['tokens']}, calls={a['calls']}, mean_seconds={a['mean_total_s']:.2f}")
 lines+=['','付款变化与无付款变化（M3-R vs M2；全程指标）：']
 for label,g in payment_groups.items():
  if not g:continue
  b=g['M2'];r=g['M3R']
  lines.append(f"{label}: n={b['n']} per method; M2 tokens={b['tokens']}, mean latency={b['mean_total_s']:.2f}s; M3R tokens={r['tokens']}, mean latency={r['mean_total_s']:.2f}s; token difference={r['tokens']-b['tokens']} ({100*(r['tokens']/b['tokens']-1):+.2f}%); mean latency difference={r['mean_total_s']-b['mean_total_s']:+.2f}s ({100*(r['mean_total_s']/b['mean_total_s']-1):+.2f}%).")
 lines+=['','本轮只描述已完成配置，不能代表完整平衡矩阵；不以当前排名调整后续顺序。','故障传播、阻断与恶意指令忽略分别记录；最终正确不等于发生过错误传播。','Phase1兼容详细指标保存在各批次目录；完整原生用量审计另列。']
 (dest/'REPORT_ZH.txt').write_text('\n'.join(lines)+'\n')
 print(json.dumps(result,indent=2))
if __name__=='__main__':
 p=argparse.ArgumentParser();p.add_argument('roots',nargs='+',type=Path);p.add_argument('--output',type=Path,required=True);a=p.parse_args();run(a.roots,a.output)
