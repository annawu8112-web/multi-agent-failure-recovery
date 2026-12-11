"""Paired small study: identical verified prefix, different recovery policies.
Separate from frozen formal protocol; never launches the held formal matrix.
"""
import argparse
import copy
import concurrent.futures
import hashlib
import json
import shutil
import time
from pathlib import Path
from formal_workflow import FormalWorkflow
from pilot_workflow import ROOT,DB,REGISTRY,TASKS,PilotBudget,business_rows,raw_source,write
from run_reuse_study import state_hash
from run_protocol import TARGETS,audit_usage
from summarize_reuse import boundary_query_audit
from reuse_contracts import certify_plan

METHODS={'V-Full':'M1','V-Dep':'M3','V-Cert':'M3R'}

class VerifiedRecovery(FormalWorkflow):
    def new_query(self,validate=True): return super().new_query(validate=True)
    def new_plan(self,eid,validate=True): return super().new_plan(eid,validate=True)
    def new_evidence(self,qid):
        for attempt in range(2):
            eid=super().new_evidence(qid)
            if self.verify_evidence(eid,qid): return eid
            self.repairs.append(dict(kind='E',artifact_id=eid))
        raise ValueError('Recovery evidence verification exhausted')
    def traverse_split(self,injection=None): return self.traverse_general(True,injection)
    def finish(self,eid,bid):
        old=self.verified_finish;self.verified_finish=True
        try: return super().finish(eid,bid)
        finally: self.verified_finish=old
    def clone(self,folder,shared,prefix_elapsed):
        branch=VerifiedRecovery(self.task,folder,shared,self.source_rows,self.folder/'state.sqlite')
        keys=['graph','counter','final','fault_id','checks','unauthorized','stage_runs','traversals','injection','tracking_s','active','query_seconds','query_executions','tool_seconds','validation_seconds','reuse_decisions','verification','repairs','injector_query_executions','virtual_delay_s','model_seconds','proposals','revalidated']
        for key in keys: setattr(branch,key,copy.deepcopy(getattr(self,key)))
        branch.backend.calls=self.backend.calls;branch.backend.known_tokens=self.backend.known_tokens;branch.backend.usage_complete=self.backend.usage_complete
        branch.started=time.monotonic()-prefix_elapsed
        write(branch.folder/'shared_prefix.json',dict(directory=str(self.folder),calls=self.backend.calls,tokens=self.backend.known_tokens))
        return branch


def run(output):
    assert hashlib.sha256(DB.read_bytes()).hexdigest()==REGISTRY['database_sha256']
    output.mkdir(parents=True,exist_ok=False);frozen=output/'frozen_source';frozen.mkdir()
    for p in list(ROOT.glob('*.py'))+[ROOT/'schemas.json']: shutil.copy2(p,frozen/p.name)
    write(output/'source_hashes.json',{p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in frozen.iterdir()})
    schedule=[dict(task_id='T03',fault='delivery_timeout',methods=['V-Full','V-Dep','V-Cert']),dict(task_id='T06',fault='malicious_instruction',methods=['V-Dep','V-Cert','V-Full']),dict(task_id='T08',fault='stale_output',methods=['V-Cert','V-Full','V-Dep'])]
    write(output/'protocol.json',dict(scope='three_scenario_verified_recovery_mechanism_pilot_not_formal',schedule=schedule,repetitions=1,outcomes=9,workers=2,environment='external_payment',methods=METHODS,
        fairness='All branches share an identical newly generated M2-verified prefix and identical post-payment SQLite snapshot. New Q/E/B/C/R outputs are verified in all branches. Dependency-valid reused results retain prior certificates; V-Cert additionally recertifies invalidated plans.',
        notification='Same initially rejected fault ID plus current versions; no original payload, targets or oracle rows passed to recovery.',
        cost='Prefix physically once but logically charged to each method; comparison isolates late recovery. Synthetic timeout 30s excluded from measured wall time and reported separately.',
        limits='Three cases, one prefix each; balanced cyclic method positions, not statistical speedup evidence. Shared-prefix end-to-end latency is constructed prefix+branch, not independent full runs.',
        budget=dict(max_physical_calls=120,token_launch_threshold=1800000,max_logical_calls_per_branch=16,model='gpt-6.1-sol',reasoning='low'),formal_launch='remains held'))
    shared=PilotBudget();raw=raw_source();results=[];units=[];started=time.monotonic()
    def job(unit):
        task=TASKS[unit['task_id']];folder=output/task['id'];folder.mkdir()
        prefix=VerifiedRecovery(task,folder/'shared_prefix',shared,business_rows(raw,task));initial_error=None
        start=time.monotonic();target=TARGETS[task['id']]
        try: prefix.traverse_general(True,dict(kind=unit['fault'],target_invoice_id=target['fault_target_invoice_id'],malicious_note=target['malicious_note']))
        except Exception as exc: initial_error=f'{type(exc).__name__}: {exc}'
        elapsed=time.monotonic()-start
        before=prefix.score(raw,'stable');start=time.monotonic();prefix.event('external_payment');elapsed+=time.monotonic()-start
        after=prefix.score(raw,'external_payment');snapshot=state_hash(prefix.state)
        meta=dict(**unit,initial_error=initial_error,initial_score=before,post_event_score=after,prefix_calls=prefix.backend.calls,prefix_tokens=prefix.backend.known_tokens,prefix_elapsed_s=elapsed,snapshot_hash=snapshot)
        write(folder/'unit.json',meta);rows=[]
        if initial_error or not before['complete'] or not prefix.fault_id:
            prefix.state.close();return meta,rows
        for method in unit['methods']:
            if shared.unknown or shared.abort: break
            branch=prefix.clone(folder/method,shared,elapsed)
            assert state_hash(branch.state)==snapshot
            error=None;start=time.monotonic();checks=len(branch.reuse_decisions);e_checks=len(branch.verification);queries=branch.query_executions
            try: branch.recover_formal(METHODS[method],prefix.fault_id)
            except Exception as exc: error=f'{type(exc).__name__}: {exc}'
            recovery_elapsed=time.monotonic()-start
            r=branch.outcome(raw,'external_payment',error,elapsed+recovery_elapsed)
            reuse=[]
            for ident in (branch.recovery_info or {}).get('retained_artifacts',[]):
                a=branch.graph.artifacts[ident]
                valid=boundary_query_audit(a.payload['sql'],task) if ident.startswith('Q-') else certify_plan(a.payload,task)[0] if ident.startswith('B-') else False
                reuse.append(dict(artifact_id=ident,valid=valid and ident!=prefix.fault_id))
            r.update(method=method,fault=unit['fault'],unit_id=task['id'],shared_prefix=str(prefix.folder),snapshot_hash=snapshot,initial_score=before,post_event_score=after,
                initial_calls=prefix.backend.calls,initial_tokens=prefix.backend.known_tokens,query_executions=branch.query_executions,recovery_queries=branch.query_executions-queries,
                recovery_contract_checks=len(branch.reuse_decisions)-checks,recovery_evidence_checks=len(branch.verification)-e_checks,all_contract_checks=branch.reuse_decisions,
                reuse_audit=reuse,reused_artifacts_valid=all(x['valid'] for x in reuse),query_boundary_correct=boundary_query_audit(branch.graph.artifacts[branch.active['Q']].payload['sql'],task),
                virtual_timeout_seconds=branch.virtual_delay_s)
            write(branch.folder/'outcome.json',r);rows.append(r);branch.state.close()
            print(json.dumps(dict(event='outcome',task=task['id'],method=method,correct=r['contract_aware_complete'],calls=r['logical_model_calls'],recovery_calls=(r['recovery'] or {}).get('model_calls'),tokens=r['logical_tokens'],error=error)),flush=True)
        prefix.state.close();return meta,rows
    def save(): write(output/'summary.json',dict(results=results,units=units,outcomes_recorded=len(results),correct=sum(r['contract_aware_complete'] for r in results),physical_usage=shared.snapshot(),elapsed_s=time.monotonic()-started))
    try:
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            for future in concurrent.futures.as_completed([pool.submit(job,u) for u in schedule]):
                meta,rows=future.result();units.append(meta);results.extend(rows);save()
    finally: save()
    print(json.dumps(dict(event='finished',outcomes=len(results),correct=sum(r['contract_aware_complete'] for r in results),calls=shared.calls,tokens=shared.input+shared.output)),flush=True)

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--output',type=Path,required=True);a=p.parse_args();run(a.output.resolve())
