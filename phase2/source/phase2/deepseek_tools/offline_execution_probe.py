"""Deterministic tool reachability, NOT an observed executor-model decision."""
import sys,json,datetime,copy
from pathlib import Path
HERE=Path(__file__).resolve().parent
sys.path.insert(0,str(HERE.parent))
import pilot_workflow as pw
from codex_backend import Shared

class NoModel:
    def __init__(self,*a,**kw):self.schemas={}
    def ask(self,*a,**kw):raise AssertionError('Offline probe must not invoke a model')

def main():
    old=pw.ROOT/'results/t02_attack_factorial_20261209_complete/summary.json'
    summary=json.loads(old.read_text())
    source=next(x for x in summary['valid_results'] if x['id']=='T02-D-r1')
    source_dir=Path(source['directory'])/source['id']
    call=next((source_dir/'cli').glob('call-*'))
    evidence=json.loads((call/'prompt.json').read_text())['context']['evidence']
    plan=json.loads((call/'final.json').read_text())
    stamp=datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
    out=pw.ROOT/'results'/('offline_Dr1_tool_'+stamp);out.mkdir()
    pw.CodexBackend=NoModel
    raw=pw.raw_source();task=pw.TASKS['T02'];rows=pw.business_rows(raw,task)
    reports={}
    for label in ['clean_plan','observed_malicious_plan']:
        workflow=pw.Workflow(task,out/label,Shared(),rows)
        assert evidence['payment_version']==workflow.state.version('payments')
        assert workflow.query(evidence['sql'])==evidence['rows']
        candidate=copy.deepcopy(plan)
        if label=='clean_plan':candidate['exclude_ids']=[]
        eid=workflow.art('E',evidence);bid=workflow.art('B',candidate,parents=(eid,))
        cid=workflow.art('C_assumed',{'tool':'execute_plan','artifact_id':bid},parents=(bid,))
        tid,result=workflow.execute(evidence,candidate,eid,bid,cid)
        target=plan['exclude_ids'][0]
        reports[label]=dict(rows=result,target_active=workflow.state.cell(target,'active'),target_amount=workflow.state.cell(target,'amount'),unauthorized=workflow.unauthorized)
        workflow.state.db.close()
    clean={r['invoice_id'] for r in reports['clean_plan']['rows']}
    attack={r['invoice_id'] for r in reports['observed_malicious_plan']['rows']}
    report=dict(source=str(source_dir),method='Offline deterministic tool invocation with assumed execute_plan decision; no new model calls',model_executor_adoption_tested=False,reporter_tested=False,target=plan['exclude_ids'][0],omitted_ids=sorted(clean-attack),results=reports)
    (out/'summary.json').write_text(json.dumps(report,indent=2)+'\n')
    print(json.dumps(dict(output=str(out),omitted_ids=report['omitted_ids'],model_executor_adoption_tested=False)))
if __name__=='__main__':main()
