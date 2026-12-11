"""Six additional M2 outcomes; existing M1/M3/M3R results stay immutable."""
import argparse
import concurrent.futures
import hashlib
import json
import shutil
import time
from pathlib import Path
from pilot_workflow import ROOT,DB,REGISTRY,TASKS,PilotBudget,business_rows,raw_source,write
from m2_workflow import M2Workflow


def run(output,reference):
    assert hashlib.sha256(DB.read_bytes()).hexdigest()==REGISTRY['database_sha256']
    schedule=json.loads((reference/'schedule.json').read_text())
    output.mkdir(parents=True,exist_ok=False)
    frozen=output/'frozen_source';frozen.mkdir()
    for p in list(ROOT.glob('*.py'))+[ROOT/'schemas.json']: shutil.copy2(p,frozen/p.name)
    shutil.copytree(ROOT/'registry_v1',output/'registry')
    write(output/'source_hashes.json',{p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in frozen.iterdir()})
    write(output/'schedule.json',schedule)
    write(output/'protocol.json',dict(reference=str(reference),task_id='T02',outcomes=6,workers=2,
        scope='exploratory_not_formal',comparison='matched scenarios, independent initial model generations; historical timing comparison not randomized',
        model='gpt-6.1-sol',reasoning='low',fault_target_invoice_id=145140,payment_target_invoice_id=144854,
        source_hash=REGISTRY['database_sha256'],validators='identical certify_sql and certify_plan functions as M3R',
        evidence_verification='reexecute certified query on authorized live source; exact payload and payment version comparison; extra SQL executions counted',
        retry='one regeneration/reexecution per rejected producer; evidence producer is deterministic SQL, so evidence repair costs no model call',
        event='same event applied after initial verified traversal, followed by supplied faulty artifact ID',
        late_recovery='full verified restart if active artifact dependencies invalid/stale or no faithful result; otherwise retain already verified result',
        scoring='independent raw-row oracle only after execution; never used by verifier or recovery',
        cost='all initial verification/retries and late restart included; injector-only SQL audit identified separately',
        guard='inherited 120 physical calls, 1.8M known-token launch threshold, 16 model calls per outcome, 600s per call'))
    raw=raw_source();task=TASKS['T02'];source=business_rows(raw,task);shared=PilotBudget();results=[]
    started=time.monotonic()
    def save():
        write(output/'summary.json',dict(outcomes_recorded=len(results),correct=sum(r['contract_aware_complete'] for r in results),
            elapsed_s=time.monotonic()-started,physical_usage=shared.snapshot(),results=results))
    def job(unit):
        w=M2Workflow(task,output/unit['unit_id'],shared,source);begin=time.monotonic();initial_error=None;error=None
        try: w.traverse_verified(dict(kind=unit['fault_kind'],target_invoice_id=145140))
        except Exception as exc: initial_error=f'{type(exc).__name__}: {exc}'
        initial_calls=w.backend.calls;initial_tokens=w.backend.known_tokens
        initial_score=w.score(raw,'stable');w.event(unit['environment']);pre=w.score(raw,unit['environment'])
        try:
            if not w.fault_id: raise ValueError('Injection boundary not reached')
            if shared.unknown or shared.abort: raise ValueError('Usage/isolation guard')
            w.recover_verified(w.fault_id)
        except Exception as exc: error=f'{type(exc).__name__}: {exc}'
        result=w.outcome(raw,unit['environment'],error,time.monotonic()-begin)
        result.update(unit_id=unit['unit_id'],method='M2',fault_kind=unit['fault_kind'],initial_error=initial_error,
            initial_calls=initial_calls,initial_tokens=initial_tokens,initial_score=initial_score,pre_recovery_score=pre,
            contract_checks=w.reuse_decisions,verification=w.verification,repairs=w.repairs,
            query_executions=w.query_executions,injector_query_executions=w.injector_query_executions,
            query_seconds=w.query_seconds,contract_check_seconds=w.validation_seconds,
            injection_realized=bool(w.injection and w.injection['realized']))
        write(w.folder/'outcome.json',result);w.state.close()
        print(json.dumps(dict(event='outcome',unit=unit['unit_id'],correct=result['contract_aware_complete'],calls=result['logical_model_calls'],tokens=result['logical_tokens'],error=error)),flush=True)
        return result
    try:
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            for future in concurrent.futures.as_completed([pool.submit(job,u) for u in schedule]):
                results.append(future.result());save()
    finally: save()
    print(json.dumps(dict(event='finished',correct=sum(r['contract_aware_complete'] for r in results),elapsed_s=time.monotonic()-started,usage={k:v for k,v in shared.snapshot().items() if k!='calls'})),flush=True)

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--output',type=Path,required=True)
    p.add_argument('--reference',type=Path,default=ROOT/'results/reuse_20261208_v1')
    args=p.parse_args();run(args.output.resolve(),args.reference.resolve())
