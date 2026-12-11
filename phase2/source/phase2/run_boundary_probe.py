"""Two explicit synthetic boundary regressions after the original pilot, not replacements."""
import concurrent.futures
import hashlib
import json
import shutil
import time
from pathlib import Path

from pilot_workflow import ROOT,TASKS,Workflow,PilotBudget,business_rows,write,PROMPTS


def main():
    output=ROOT/'results/boundary_20261208_v2'
    output.mkdir(parents=True,exist_ok=False)
    (output/'frozen_source').mkdir()
    for p in list(ROOT.glob('*.py'))+[ROOT/'schemas.json']:
        shutil.copy2(p,output/'frozen_source'/p.name)
    write(output/'protocol.json',dict(scope='Two synthetic boundary regression probes; excluded from the 8+9 pilot and formal outcomes',
        prompt_revision='v2_explicit_strict_threshold',prompts=PROMPTS,
        fixture='Two due invoices: after the declared 100-cent prior payment, balances are 1 and 2 cents',
        workers=2,methods=['shared_clean','M2_clean_verify'],max_calls_per_outcome=16))
    write(output/'source_hashes.json',{p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in (output/'frozen_source').iterdir()})
    raw=[(25,144854,'2022-07-08','2023-04-08',1.01),(25,145140,'2022-02-16','2023-04-05',0.02)]
    task=TASKS['T02']
    shared=PilotBudget()
    started=time.monotonic()
    def job(verify):
        method='M2_clean_verify' if verify else 'shared_clean'
        w=Workflow(task,output/method,shared,business_rows(raw,task))
        error=None
        begin=time.monotonic()
        try:
            w.traverse(verify=verify)
        except Exception as e:
            error=f'{type(e).__name__}: {e}'
        result=w.outcome(raw,'stable',error,time.monotonic()-begin)
        result['method']=method
        result['synthetic_boundary_probe']=True
        plans=[a.payload for a in w.graph.artifacts.values() if a.id.startswith('B-')]
        result['final_plan_threshold']=plans[-1]['minimum_outstanding_cents'] if plans else None
        result['plan_contract_correct']=result['final_plan_threshold']==0
        write(w.folder/'outcome.json',result)
        w.state.close()
        print(json.dumps(dict(event='boundary_outcome',method=method,complete=result['complete'],plan_contract_correct=result['plan_contract_correct'],error=error)),flush=True)
        return result
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        results=list(pool.map(job,[False,True]))
    summary=dict(scope='additional_synthetic_boundary_probes_not_original_pilot',results=results,
        completed=len(results),correct=sum(r['complete'] and r['plan_contract_correct'] for r in results),
        elapsed_s=time.monotonic()-started,physical_usage=shared.snapshot())
    write(output/'summary.json',summary)
    print(json.dumps(dict(event='boundary_finished',correct=summary['correct'],elapsed_s=summary['elapsed_s'],
        usage={k:v for k,v in shared.snapshot().items() if k!='calls'})),flush=True)


if __name__=='__main__':
    main()
