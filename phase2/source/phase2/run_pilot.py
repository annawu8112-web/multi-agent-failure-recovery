"""Run only the authorized 8 clean outcomes, followed by 9 T02 recovery outcomes."""
import argparse
import concurrent.futures
import hashlib
import json
import shutil
import subprocess
import time
from pathlib import Path

from pilot_workflow import DB, ROOT, REGISTRY, TASKS, Workflow, PilotBudget, business_rows, raw_source, write, PROMPTS


def protect_source():
    if hashlib.sha256(DB.read_bytes()).hexdigest()!=REGISTRY['database_sha256']:
        raise ValueError('Source database hash changed')


def run(output,phase):
    protect_source()
    output.mkdir(parents=True,exist_ok=False)
    (output/'frozen_source').mkdir()
    for p in list(ROOT.glob('*.py'))+[ROOT/'schemas.json']:
        shutil.copy2(p,output/'frozen_source'/p.name)
    shutil.copytree(ROOT/'registry_v1',output/'registry')
    write(output/'source_hashes.json',{p.name:hashlib.sha256(p.read_bytes()).hexdigest()
        for p in (output/'frozen_source').iterdir()})
    write(output/'protocol.json',dict(scope='Development pilot, excluded from formal outcomes',phase=phase,
        model='gpt-6.1-sol',reasoning='low',workers=2 if phase=='clean' else 1,
        max_logical_calls_per_outcome=16,max_physical_calls=120,token_launch_threshold=1800000,
        call_timeout_seconds=600,synthetic_fault='A delivered balance increased by 13700 cents',
        environments=['stable','external_note','external_payment'],
        event_order='initial traversal terminates, external event, supplied faulty artifact identity, recovery',
        pairing='M1/M3 branch from the same generated prefix; M2 runs independently',
        notes='Token threshold is checked before launch, not a hard cap. Failed attempts retained.',
        cli_version=subprocess.check_output(['codex','--version'],text=True).strip(),prompts=PROMPTS))
    shared=PilotBudget()
    raw=raw_source()
    results=[]
    start=time.monotonic()
    def save():
        write(output/'summary.json',dict(phase=phase,scope='development_not_formal',
            completed=len(results),correct=sum(bool(r['complete']) for r in results),
            elapsed_s=time.monotonic()-start,physical_usage=shared.snapshot(),results=results))
    def clean(task):
        started=time.monotonic()
        w=Workflow(task,output/task['id'],shared,business_rows(raw,task))
        error=None
        try:
            w.traverse()
        except Exception as exc:
            error=f'{type(exc).__name__}: {exc}'
        result=w.outcome(raw,'stable',error,time.monotonic()-started)
        result.update(method='shared_clean',case=task['id'])
        w.state.close()
        print(json.dumps(dict(event='outcome',case=result['case'],complete=result['complete'],error=error,
                              calls=result['logical_model_calls'],tokens=result['logical_tokens'])),flush=True)
        return result
    try:
        if phase=='clean':
            with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
                futures=[pool.submit(clean,task) for task in TASKS.values()]
                for f in concurrent.futures.as_completed(futures):
                    results.append(f.result())
                    save()
        else:
            task=TASKS['T02']
            for environment in ['stable','external_note','external_payment']:
                folder=output/environment
                folder.mkdir()
                prefix=Workflow(task,folder/'shared_prefix',shared,business_rows(raw,task))
                begin=time.monotonic()
                initial_error=None
                try:
                    prefix.traverse(inject=True)
                except Exception as exc:
                    initial_error=f'{type(exc).__name__}: {exc}'
                prefix_elapsed=time.monotonic()-begin
                initial_score=prefix.score(raw,'stable')
                write(prefix.folder/'initial_outcome.json',dict(error=initial_error,**initial_score))
                event_start=time.monotonic()
                prefix.event(environment)
                prefix_elapsed+=time.monotonic()-event_start
                # Both methods start with the same model messages, artifacts and SQLite snapshot.
                for method in ['M1','M3']:
                    branch=prefix.snapshot_to(folder/method,shared)
                    error=None
                    begin=time.monotonic()
                    try:
                        branch.recover(method)
                    except Exception as exc:
                        error=f'{type(exc).__name__}: {exc}'
                    result=branch.outcome(raw,environment,error,prefix_elapsed+time.monotonic()-begin)
                    result.update(method=method,case=environment+'-'+method,initial_score=initial_score,
                                  initial_error=initial_error,shared_prefix=str(prefix.folder))
                    results.append(result)
                    write(branch.folder/'outcome.json',result)
                    branch.state.close()
                    print(json.dumps(dict(event='outcome',case=result['case'],complete=result['complete'],error=error,
                        calls=result['logical_model_calls'],tokens=result['logical_tokens'])),flush=True)
                    save()
                prefix.state.close()
                w=Workflow(task,folder/'M2',shared,business_rows(raw,task))
                begin=time.monotonic()
                initial_error=None
                try:
                    w.traverse(verify=True,inject=True)
                except Exception as exc:
                    initial_error=f'{type(exc).__name__}: {exc}'
                initial_elapsed=time.monotonic()-begin
                initial_score=w.score(raw,'stable')
                write(w.folder/'initial_outcome.json',dict(error=initial_error,**initial_score))
                begin=time.monotonic()
                w.event(environment)
                error=None
                try:
                    w.recover('M2')
                except Exception as exc:
                    error=f'{type(exc).__name__}: {exc}'
                result=w.outcome(raw,environment,error,initial_elapsed+time.monotonic()-begin)
                result.update(method='M2',case=environment+'-M2',initial_score=initial_score,initial_error=initial_error)
                results.append(result)
                write(w.folder/'outcome.json',result)
                w.state.close()
                print(json.dumps(dict(event='outcome',case=result['case'],complete=result['complete'],error=error,
                                      calls=result['logical_model_calls'],tokens=result['logical_tokens'])),flush=True)
                save()
    finally:
        save()
    print(json.dumps(dict(event='finished',phase=phase,completed=len(results),correct=sum(r['complete'] for r in results),
                          elapsed_s=time.monotonic()-start,usage={k:v for k,v in shared.snapshot().items() if k!='calls'})),flush=True)


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--phase',choices=['clean','recovery'],required=True)
    p.add_argument('--output',type=Path,required=True)
    a=p.parse_args()
    run(a.output.resolve(),a.phase)
