"""Recompute report aggregates from retained outcomes, without API or source DB.

Historical correctness and independent audit verdicts are read from the archived
raw-oracle analyses. This command does not independently rerun their oracle.
"""
import collections
import argparse
import hashlib
import json
import statistics
import sys
from pathlib import Path
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/'phase2/analysis_tools'))
from analyze_v5 import analyze

def read(name): return json.loads((ROOT/name).read_text())
def avg(rows,key): return statistics.mean(r[key] for r in rows)

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',type=Path,default=ROOT/'phase2/report_validation/reproduced_report.json')
    args=parser.parse_args()
    manifest=ROOT/'phase2/report_validation/RELEASE_MANIFEST.json'
    if manifest.exists():
        for entry in json.loads(manifest.read_text())['files']:
            assert hashlib.sha256((ROOT/entry['path']).read_bytes()).hexdigest()==entry['sha256'],entry['path']
    result=analyze(ROOT/'phase2/results/v5_formal_20261209T234434Z',ROOT/'phase2/results/v5_retry_20261210T072953Z',ROOT/'phase2/protocol_v5_deepseek')
    assert result['outcomes_recorded']==1344 and result['missing']==0
    rescore=read('phase2/results/v5_commit_time_rescore_20261210/rescore.json')
    history=rescore['summary']
    propagation={}
    for row in rescore['prefixes']:
        suffix=Path(row['prefix_directory']).parts
        index=suffix.index('phase2')
        prefix=ROOT.joinpath(*suffix[index:])
        events=[json.loads(line) for line in (prefix/'trace.jsonl').read_text().splitlines() if line.strip()]
        group=propagation.setdefault(row['fault'],dict(n=0,published=0,wrong_at_commit=0,tool_committed=0,planner_artifacts=0))
        group['n']+=1
        group['published']+=bool(row['prefix_entries'])
        group['wrong_at_commit']+=bool(row['prefix_wrong_at_commit'])
        group['tool_committed']+=any(e.get('event')=='tool_commit' for e in events)
        group['planner_artifacts']+=any(e.get('event')=='artifact' and e.get('stage')=='B' for e in events)
    supp=read('phase2/results/supp_full_20261210/summary.json')['outcomes']
    assert len(supp)==288
    keys=[(r['case'],r['method'] if r.get('method','').startswith('A') else r['strategy']) for r in supp]
    assert len(set(keys))==288
    a={}; b={}
    for method in ['A1','A2','A3','A4']:
        rows=[r for r in supp if r.get('method')==method]
        assert len(rows)==40
        a[method]=dict(n=len(rows),complete=sum(bool(r['complete']) for r in rows),
            tokens=avg(rows,'new_physical_tokens'),calls=avg(rows,'new_physical_calls'),
            recovery_seconds=statistics.mean(r['recovery_elapsed_s'] if r.get('recovery_elapsed_s') is not None else r['recovery']['latency_s'] for r in rows if r.get('recovery_elapsed_s') is not None or r.get('recovery')),
            timed_n=sum(r.get('recovery_elapsed_s') is not None or bool(r.get('recovery')) for r in rows),
            external_preserved=sum(bool(r['external_value_preserved']) for r in rows))
    for strategy in ['B1','B2']:
        rows=[r for r in supp if r.get('strategy')==strategy]
        assert len(rows)==64
        def group(items):
            return dict(n=len(items),complete=sum(bool(r['complete']) for r in items),
                total_tokens=avg(items,'logical_tokens'),total_seconds=avg(items,'elapsed_s'),
                recovery_seconds=avg(items,'recovery_seconds'),
                unauthorized=sum(r['unauthorized_executed'] for r in items))
        b[strategy]=dict(all=group(rows),by_environment={e:group([r for r in rows if r['environment']==e]) for e in ['stable','external_payment']})
    for m,n in {'M1':234,'M2':237,'M3':317,'M3R':315}.items():assert result['aggregate'][m]['complete']==n
    assert [a[m]['complete'] for m in a]==[40,40,39,40]
    by_case={m:{r['case']:r for r in supp if r.get('method')==m} for m in ['A3','A4']}
    paired=[k for k in by_case['A3'] if by_case['A3'][k].get('recovery') and by_case['A4'][k].get('recovery') and by_case['A3'][k]['complete'] and by_case['A4'][k]['complete']]
    paired_latency={m:statistics.mean(by_case[m][k]['recovery']['latency_s'] for k in paired) for m in ['A3','A4']}
    paired_latency['n']=len(paired)
    assert b['B1']['all']['complete']==b['B2']['all']['complete']==64
    out=dict(supplement_A_paired_latency=paired_latency,propagation=propagation,main=result['aggregate'],commit_time_history=history,supplement_A=a,supplement_B=b,
        main_branch_saving_percent=100*(1-result['aggregate']['M3R']['branch_tokens_mean']/result['aggregate']['M3']['branch_tokens_mean']),
        common_guard_saving_percent=100*(1-a['A4']['tokens']/a['A3']['tokens']),
        audit=read('phase2/results/supp_reuse_audit_20261210/audit.json')['summary'],
        scope='Aggregates recomputed from recorded outcomes; historical labels and audit verdicts imported from archived oracle analyses. No new model inference or raw-database oracle evaluation.')
    args.output.parent.mkdir(parents=True,exist_ok=True);args.output.write_text(json.dumps(out,indent=2)+'\n')
    print(json.dumps(dict(main_outcomes=1344,supplement_outcomes=288,main_branch_saving_percent=out['main_branch_saving_percent'],common_guard_saving_percent=out['common_guard_saving_percent'],output=str(args.output)),indent=2))
if __name__=='__main__':main()
