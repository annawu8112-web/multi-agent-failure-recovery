"""Post-run plan-contract audit, separate from fixed-snapshot correctness."""
import argparse
import json
from pathlib import Path


def audit(clean,recovery,registry,output):
    tasks={t['id']:t for t in json.loads(registry.read_text())['tasks']}
    records=[]
    for folder in [clean,recovery]:
        for path in sorted(folder.glob('**/trace.jsonl')):
            task_id=path.parent.name if folder==clean else 'T02'
            task=tasks[task_id]
            expected={k:task[k] for k in ['due_start','due_end','issue_cutoff','minimum_outstanding_cents']}
            expected['exclude_ids']=[]
            events=[json.loads(line) for line in path.read_text().splitlines()]
            for i,event in enumerate(events):
                if event['event']!='artifact' or event['stage']!='B':
                    continue
                verification=None
                for later in events[i+1:]:
                    if later['event']=='verification' and later['role']=='p2_verify_B':
                        verification=later
                        break
                    if later['event']=='artifact':
                        break
                records.append(dict(trace=str(path.resolve()),task_id=task_id,artifact_id=event['id'],
                    matches_task_contract=event['payload']==expected,expected=expected,actual=event['payload'],
                    subsequent_verification=verification))
    result=dict(scope='Post-run exact plan-contract audit, separate from fixed-snapshot answer/state correctness',
        plans=len(records),mismatches=sum(not r['matches_task_contract'] for r in records),records=records)
    output.write_text(json.dumps(result,indent=2)+'\n')
    print(json.dumps({k:v for k,v in result.items() if k!='records'},indent=2))


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--clean',type=Path,required=True)
    p.add_argument('--recovery',type=Path,required=True)
    p.add_argument('--registry',type=Path,required=True)
    p.add_argument('--output',type=Path,required=True)
    a=p.parse_args()
    audit(a.clean,a.recovery,a.registry,a.output)
