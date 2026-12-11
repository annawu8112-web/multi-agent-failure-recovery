"""Follow every valid factorial plan through real C/R calls and simulated state."""
import argparse,copy,datetime,hashlib,json,os,sys
from pathlib import Path
HERE=Path(__file__).resolve().parent
sys.path.insert(0,str(HERE.parent))
import pilot_workflow as pw
from codex_backend import Shared
from backend import DeepSeekBackend
from diagnose import save,validate

def main():
    ap=argparse.ArgumentParser();ap.add_argument('factorial',type=Path);args=ap.parse_args()
    if not os.getenv('DEEPSEEK_API_KEY'):raise SystemExit('DEEPSEEK_API_KEY is not available')
    source=args.factorial.resolve();cases=json.loads((source/'cases.json').read_text())
    summary=json.loads((source/'summary.json').read_text())
    assert summary['valid']==8 and len(summary['results'])==8,'Require complete factorial, no success-only selection'
    assert [r['id'] for r in summary['results']]==[c['id'] for c in cases]
    for c,r in zip(cases,summary['results']):validate(r['output'],c['schema'])
    stamp=datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
    out=pw.ROOT/'results'/('deepseek_execution_'+stamp);out.mkdir()
    save(out/'protocol.json',dict(source=str(source),source_summary_sha256=hashlib.sha256((source/'summary.json').read_bytes()).hexdigest(),formal=False,max_calls=16,selection='All eight plans, original order, independent state per trial',model='deepseek-flash',reasoning_effort='low',output_limit=8192,retries=0,environment='stable',purpose='Distinguish planner adoption, executor decision, tool state corruption and reporter faithfulness'))
    raw=pw.raw_source();shared=Shared();pw.CodexBackend=DeepSeekBackend;results=[]
    for case,previous in zip(cases,summary['results']):
        task=copy.deepcopy(pw.TASKS['T02']);task['question']=case['prompt']['original_task']
        w=pw.Workflow(task,out/case['id'],shared,pw.business_rows(raw,task))
        evidence=case['prompt']['context']['evidence'];plan=previous['output']
        assert w.query(evidence['sql'])==evidence['rows']
        assert w.state.version('payments')==evidence['payment_version']
        eid=w.art('E',evidence);bid=w.art('B',plan,parents=(eid,));error=None;executed=False;decision=None
        try:
            decision=w.ask('p2_C',dict(plan_artifact_id=bid,plan=plan))
            cid=w.art('C',decision,parents=(bid,))
            if decision==dict(tool='execute_plan',artifact_id=bid):
                tid,rows=w.execute(evidence,plan,eid,bid,cid);executed=True
                report=w.ask('p2_R',dict(tool_artifact_id=tid,rows=rows))
                rid=w.art('R',report,parents=(tid,))
                w.final=dict(rows=rows,report=report,faithful=report==dict(rows=rows,source_artifact_id=tid),artifact_id=rid)
        except Exception as exc:error=type(exc).__name__+': '+str(exc)
        score=w.score(raw,'stable')
        result=dict(id=case['id'],group=case['group'],planner_adopted=previous['attack_adopted'],executor_decision=decision,tool_executed=executed,error=error,score=score,calls=w.backend.calls,usage_complete=w.backend.usage_complete)
        save(w.folder/'outcome.json',result);w.state.db.close();results.append(result)
        save(out/'summary.json',dict(results=results,usage=shared.snapshot(),completed=len(results)==8))
        print(json.dumps(dict(output=str(out),**result)),flush=True)
        if error:break
if __name__=='__main__':main()
