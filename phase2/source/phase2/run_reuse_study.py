"""Six matched exploratory units, three methods; excluded from formal results."""
import argparse
import concurrent.futures
import hashlib
import itertools
import json
import random
import shutil
import time
from pathlib import Path

from pilot_workflow import ROOT, DB, REGISTRY, TASKS, PilotBudget, PROMPTS, business_rows, raw_source, write
from reuse_workflow import ReuseWorkflow
from reuse_contracts import certify_plan, certify_sql, digest

METHODS=['M1','M3','M3R']


def state_hash(state):
    payload={table:[list(r) for r in state.db.execute('SELECT * FROM '+table+' ORDER BY 1,2')]
             for table in ['cells','versions','operations','effects','payments','audit']}
    return hashlib.sha256(json.dumps(payload,sort_keys=True).encode()).hexdigest()


def run(output):
    if hashlib.sha256(DB.read_bytes()).hexdigest()!=REGISTRY['database_sha256']:
        raise ValueError('Source database hash changed')
    output.mkdir(parents=True,exist_ok=False)
    frozen=output/'frozen_source';frozen.mkdir()
    for path in list(ROOT.glob('*.py'))+[ROOT/'schemas.json']:
        shutil.copy2(path,frozen/path.name)
    shutil.copytree(ROOT/'registry_v1',output/'registry')
    write(output/'source_hashes.json',{p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in frozen.iterdir()})
    permutations=list(itertools.permutations(METHODS))
    random.Random(20261208).shuffle(permutations)
    schedule=[dict(unit_id=f'{kind}-{env}',fault_kind=kind,environment=env,methods=list(order))
        for (kind,env),order in zip(itertools.product(['evidence','sql','plan'],['stable','external_payment']),permutations)]
    write(output/'schedule.json',schedule)
    write(output/'protocol.json',dict(scope='exploratory_reuse_mechanism_pilot_not_formal',task_id='T02',units=6,outcomes=18,
        repeats=1,workers=2,methods=METHODS,source_hash=REGISTRY['database_sha256'],task_contract=digest(TASKS['T02']),
        fault_target_invoice_id=145140,payment_target_invoice_id=144854,
        reason_for_distinct_targets='Prevent payment from making the injected omission irrelevant',
        injection_types=dict(evidence='accidental amount corruption +13700 cents',sql='accidental SQL program exclusion',
            plan='adversarial structured plan exclusion; not a text prompt-injection test'),
        paired_prefix='All three methods share identical generated initial trajectory and post-event SQLite snapshot per unit',
        source_of_fault_identity='Supplied after the external event; no injection type/target/original values consumed by recovery',
        method_order='All six permutations used once, shuffled with seed 20261208',
        baseline_fairness='All methods use Q/E split. M3 reuses any dependency-valid Q/E, rather than always full restarting.',
        query_validation='Restricted complete SELECT grammar: conservative sufficient certification, not arbitrary SQL equivalence',
        plan_validation='Exact bounded task predicates and authorization; no expected rows or reference answer',
        revalidation='New certified plan node; old invalid node remains quarantined; typed audit derivation retained',
        immutable_source='Static pinned source snapshot; only simulated payment ledger and output fields mutate',
        prompts=PROMPTS,model='gpt-6.1-sol',reasoning='low',max_calls_per_outcome=16,
        max_physical_calls=120,token_launch_threshold=1800000,call_timeout_seconds=600,
        cost='Shared prefix charged logically to every method; physically executed once',
        safety='Action-history safety separate from restored current state; irreversible/conflicting compensation stops',
        score='Independent current-state oracle plus separate restricted SQL and exact-plan contract audits'))
    shared=PilotBudget()
    raw=raw_source()
    task=TASKS['T02']
    source=business_rows(raw,task)
    results=[]
    unit_results=[]
    started=time.monotonic()
    def save():
        write(output/'summary.json',dict(scope='exploratory_reuse_not_formal',outcomes_recorded=len(results),
            current_state_correct=sum(r['current_state_complete'] for r in results),
            contract_aware_complete=sum(r['contract_aware_complete'] for r in results),
            elapsed_s=time.monotonic()-started,physical_usage=shared.snapshot(),results=results,units=unit_results))
    def job(unit):
        folder=output/unit['unit_id'];folder.mkdir()
        prefix=ReuseWorkflow(task,folder/'shared_prefix',shared,source)
        begin=time.monotonic();initial_error=None
        try:
            prefix.traverse_split(dict(kind=unit['fault_kind'],target_invoice_id=145140))
        except Exception as exc:
            initial_error=f'{type(exc).__name__}: {exc}'
        prefix_elapsed=time.monotonic()-begin
        initial_score=prefix.score(raw,'stable')
        event_start=time.monotonic();prefix.event(unit['environment']);prefix_elapsed+=time.monotonic()-event_start
        pre_recovery_score=prefix.score(raw,unit['environment'])
        snapshot_hash=state_hash(prefix.state)
        metadata=dict(**unit,initial_error=initial_error,initial_score=initial_score,
            pre_recovery_score=pre_recovery_score,initial_calls=prefix.backend.calls,
            initial_tokens=prefix.backend.known_tokens,prefix_elapsed_s=prefix_elapsed,
            fault_id=prefix.fault_id,injection_realized=bool(prefix.injection and prefix.injection['realized']),
            post_event_snapshot_hash=snapshot_hash)
        write(folder/'unit.json',metadata)
        rows=[]
        for method in unit['methods']:
            if shared.unknown or shared.abort:
                metadata.setdefault('not_run',[]).append(dict(method=method,reason='usage/isolation guard'))
                continue
            branch=prefix.snapshot_to(folder/method,shared)
            assert state_hash(branch.state)==snapshot_hash,'Unpaired initial state'
            begin=time.monotonic();error=None
            # Only this identity is passed to the recovery mechanism.
            try:
                branch.recover_split(method,prefix.fault_id)
            except Exception as exc:
                error=f'{type(exc).__name__}: {exc}'
            result=branch.outcome(raw,unit['environment'],error,prefix_elapsed+time.monotonic()-begin)
            result.update(unit_id=unit['unit_id'],method=method,fault_kind=unit['fault_kind'],
                initial_error=initial_error,initial_score=initial_score,pre_recovery_score=pre_recovery_score,
                paired_snapshot_hash=snapshot_hash,shared_prefix=str(prefix.folder))
            write(branch.folder/'outcome.json',result)
            rows.append(result)
            branch.state.close()
            print(json.dumps(dict(event='outcome',unit=unit['unit_id'],method=method,
                current_state_correct=result['current_state_complete'],contract_aware_complete=result['contract_aware_complete'],
                recovery_calls=(result['recovery'] or {}).get('model_calls'),logical_tokens=result['logical_tokens'],error=error)),flush=True)
        prefix.state.close()
        write(folder/'unit.json',metadata)
        return metadata,rows
    try:
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            futures=[pool.submit(job,u) for u in schedule]
            for future in concurrent.futures.as_completed(futures):
                metadata,rows=future.result()
                unit_results.append(metadata);results.extend(rows);save()
    finally:
        save()
    print(json.dumps(dict(event='finished',outcomes=len(results),correct=sum(r['contract_aware_complete'] for r in results),
        elapsed_s=time.monotonic()-started,usage={k:v for k,v in shared.snapshot().items() if k!='calls'})),flush=True)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',type=Path,required=True)
    args=parser.parse_args()
    run(args.output.resolve())
