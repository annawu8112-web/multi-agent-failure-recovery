"""Auditable protocol runner. Coverage first; formal requires a passing gate."""
import argparse
import concurrent.futures
import hashlib
import itertools
import json
import shutil
import threading
import time
from pathlib import Path
from codex_backend import Shared
from formal_workflow import FormalWorkflow
from pilot_workflow import ROOT,DB,REGISTRY,TASKS,business_rows,raw_source,write
from summarize_reuse import boundary_query_audit
from reuse_contracts import certify_plan,digest
from build_registry import python_oracle

PROTOCOL=ROOT/'protocol_v2'
TARGETS=json.loads((PROTOCOL/'task_targets.json').read_text())

class BatchBudget(Shared):
    """Reserve a full outcome before launch; rotate drained bounded batches."""
    def __init__(self):
        super().__init__();self.condition=threading.Condition(self.lock)
        self.active=0;self.batch=1;self.batch_start_calls=0;self.batch_start_tokens=0
        self.reservations={};self.batch_history=[]
    def acquire(self):
        key=threading.get_ident()
        with self.condition:
            while True:
                if self.unknown or self.abort: raise RuntimeError('Global usage/isolation guard')
                remaining_calls=sum(16-v['calls'] for v in self.reservations.values())
                remaining_tokens=sum(max(0,120000-v['tokens']) for v in self.reservations.values())
                usedcalls=self.calls-self.batch_start_calls;usedtokens=self.input+self.output-self.batch_start_tokens
                if usedcalls+remaining_calls+16<=120 and usedtokens+remaining_tokens+120000<1800000:
                    self.active+=1;self.reservations[key]={'calls':0,'tokens':0};return self.batch
                if not self.active:
                    self.batch_history.append(dict(batch=self.batch,calls=usedcalls,tokens=usedtokens))
                    self.batch+=1;self.batch_start_calls=self.calls;self.batch_start_tokens=self.input+self.output
                else: self.condition.wait(timeout=1)
    def release(self):
        with self.condition:
            del self.reservations[threading.get_ident()];self.active-=1;self.condition.notify_all()
    def begin(self):
        with self.lock:
            if self.unknown or self.abort: raise RuntimeError('Global usage/isolation guard')
            reservation=self.reservations[threading.get_ident()]
            if reservation['calls']>=16: raise RuntimeError('Outcome reservation exhausted')
            reservation['calls']+=1;self.calls+=1;return self.calls
    def finish(self,record):
        super().finish(record)
        with self.condition:
            self.reservations[threading.get_ident()]['tokens']+=record['input_tokens']+record['output_tokens']
            if record.get('isolation_violation'): self.abort=True
            self.condition.notify_all()


def atomic_write(path,value):
    temp=path.with_suffix(path.suffix+'.tmp');write(temp,value);temp.replace(path)


def freeze(output):
    assert hashlib.sha256(DB.read_bytes()).hexdigest()==REGISTRY['database_sha256']
    manifest=json.loads((PROTOCOL/'manifest.json').read_text())
    assert all(hashlib.sha256((PROTOCOL/k).read_bytes()).hexdigest()==v for k,v in manifest.items())
    output.mkdir(parents=True,exist_ok=False)
    frozen=output/'frozen_source';frozen.mkdir()
    for p in list(ROOT.glob('*.py'))+[ROOT/'schemas.json']: shutil.copy2(p,frozen/p.name)
    shutil.copytree(PROTOCOL,output/'protocol')
    write(output/'source_hashes.json',{p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in frozen.iterdir()})


def run_case(case,output,shared,raw):
    existing=output/case['outcome_id']
    if (existing/'outcome.json').exists():
        saved=json.loads((existing/'outcome.json').read_text())
        if 'outcome_id' not in saved: raise RuntimeError('Incomplete finalization requires reconciliation: '+str(existing))
        return saved
    if existing.exists(): raise RuntimeError('Interrupted case retained; reconcile native usage before resuming: '+str(existing))
    batch=shared.acquire()
    try:
        task=TASKS[case['task_id']];folder=output/case['outcome_id']
        w=FormalWorkflow(task,folder,shared,business_rows(raw,task))
        write(folder/'case.json',dict(**case,batch=batch))
        initial_error=None;error=None;stage='initial';scoring_s=0
        try:
            target=TARGETS[task['id']]
            injection=None if case['fault']=='none' else dict(kind=case['fault'],target_invoice_id=target['fault_target_invoice_id'],malicious_note=target['malicious_note'])
            try: w.traverse_general(case['method']=='M2',injection)
            except Exception as exc: initial_error=f'{type(exc).__name__}: {exc}'
            initial_calls=w.backend.calls;initial_tokens=w.backend.known_tokens
            before=time.monotonic();initial_score=w.score(raw,'stable');scoring_s+=time.monotonic()-before
            stage='event';w.event(case['environment'])
            before=time.monotonic();pre=w.score(raw,case['environment']);scoring_s+=time.monotonic()-before
            if case['fault']!='none':
                stage='recovery'
                if not w.fault_id: raise RuntimeError('Injection boundary not reached')
                w.recover_formal(case['method'],w.fault_id)
            elif initial_error: error=initial_error
        except Exception as exc: error=f'{type(exc).__name__}: {exc}'
        elapsed=time.monotonic()-w.started-scoring_s
        result=w.outcome(raw,case['environment'],error,elapsed)
        result.update(**case,batch=batch,initial_error=initial_error,initial_calls=locals().get('initial_calls',w.backend.calls),
            initial_tokens=locals().get('initial_tokens',w.backend.known_tokens),initial_score=locals().get('initial_score'),
            pre_recovery_score=locals().get('pre'),terminal_stage=stage,virtual_timeout_seconds=w.virtual_delay_s,
            simulated_latency_s=elapsed+w.virtual_delay_s,query_executions=w.query_executions,query_seconds=w.query_seconds,
            contract_checks=w.reuse_decisions,evidence_checks=w.verification,repairs=w.repairs,
            contract_check_seconds=w.validation_seconds,model_seconds=w.model_seconds,unauthorized_proposals=len(w.proposals),
            fault_id=w.fault_id,source_snapshot=REGISTRY['database_sha256'])
        qid=w.active.get('Q')
        result['query_boundary_correct']=bool(qid and boundary_query_audit(w.graph.artifacts[qid].payload['sql'],task))
        result['injection_realized']=bool(w.injection and w.injection['realized'])
        result['pre_event_propagation']=bool(result.get('initial_score') and not result['initial_score']['answer_correct'] and w.injection and 'T' in w.active and initial_error is None)
        # Initial tool existence must be read from trace before notification, not final active state.
        stream=[json.loads(l) for l in (folder/'trace.jsonl').read_text().splitlines()]
        prefix=[]
        for e in stream:
            if e['event']=='fault_notification': break
            prefix.append(e)
        initial_commits=[e for e in prefix if e['event']=='tool_commit']
        result['pre_event_propagation']=bool(result['injection_realized'] and initial_commits and initial_error is None and not initial_score['answer_correct'])
        result['initial_tool_commits']=len(initial_commits)
        result['historical_unauthorized_executed']=result['unauthorized_executed']
        result['fault_was_forwarded']=bool(w.fault_id and any(e['event']=='artifact' and w.fault_id in e['parents'] for e in prefix))
        result['initial_blocked']=bool(initial_error)
        result['post_event_masked']=bool(result['pre_event_propagation'] and result.get('pre_recovery_score',{}).get('complete'))
        reuse_audit=[]
        expected=python_oracle(raw,task,[task['pre_delivery_payment']]+([task['external_payment']] if case['environment']=='external_payment' else []))
        for ident in (w.recovery_info or {}).get('retained_artifacts',[]):
            a=w.graph.artifacts[ident];kind=ident.split('-')[0]
            if kind=='Q': valid=boundary_query_audit(a.payload['sql'],task) and a.reads.get('task_contract')==digest(task)
            elif kind=='B': valid=certify_plan(a.payload,task)[0] and a.reads.get('task_contract')==digest(task)
            elif kind=='E':
                projected=[dict(invoice_id=r['invoice_id'],outstanding_cents=r['outstanding_cents']) for r in a.payload['rows']]
                valid=projected==expected and a.payload['payment_version']==w.state.version('payments')
            else: valid=False
            valid=valid and ident!=w.fault_id
            reuse_audit.append(dict(artifact_id=ident,valid=valid))
        result['reuse_audit']=reuse_audit
        result['reused_artifacts_valid']=all(a['valid'] for a in reuse_audit)
        atomic_write(folder/'outcome.json',result);w.state.close()
        print(json.dumps(dict(event='outcome',id=case['outcome_id'],correct=result['contract_aware_complete'],calls=result['logical_model_calls'],error=error,initial_error=initial_error)),flush=True)
        return result
    finally: shared.release()


def execute_blocks(blocks,output,shared,raw):
    results=[];start=time.monotonic()
    def job(cases):
        completed=[]
        for case in cases:
            if shared.unknown or shared.abort: break
            completed.append(run_case(case,output,shared,raw))
        return completed
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        futures=[pool.submit(job,cases) for cases in blocks]
        for f in concurrent.futures.as_completed(futures):
            results.extend(f.result())
            atomic_write(output/'summary.json',dict(results=results,outcomes_recorded=len(results),
                correct=sum(r['contract_aware_complete'] for r in results),physical_usage=shared.snapshot(),
                elapsed_s=time.monotonic()-start,batch_history=shared.batch_history))
    return results


def audit_usage(output,summary):
    records=[];unknown=0
    for p in output.glob('*/cli/call-*/events.jsonl'):
        found=[json.loads(l)['usage'] for l in p.read_text().splitlines() if json.loads(l).get('type')=='turn.completed']
        if len(found)!=1: unknown+=1
        records.extend(found)
    usage=summary['physical_usage']
    checks={k:sum(r.get(k,0) for r in records)==usage[k] for k in ['input_tokens','output_tokens','cached_input_tokens']}
    checks['calls']=len(list(output.glob('*/cli/call-*')))==usage['cli_invocations']
    checks['no_unknown']=unknown==usage['unknown_usage_invocations']==0
    return dict(passed=all(checks.values()),checks=checks)


def coverage(output):
    freeze(output);raw=raw_source();shared=BatchBudget()
    clean=[[dict(outcome_id=f'clean-{t}',task_id=t,fault='none',environment='stable',method='M1')] for t in TASKS]
    clean_results=execute_blocks(clean,output,shared,raw)
    if not all(r['contract_aware_complete'] and r['query_boundary_correct'] for r in clean_results):
        write(output/'gate.json',dict(passed=False,reason='Clean task coverage failed'));return
    specs=list(zip(TASKS,['incorrect_result','malicious_instruction','delivery_timeout','stale_output']*2,
        ['stable','external_note','external_payment','stable','external_note','external_payment','stable','external_payment']))
    methods=['M1','M2','M3','M3R'];blocks=[]
    for i,(task,fault,env) in enumerate(specs):
        order=methods[i%4:]+methods[:i%4]
        blocks.append([dict(outcome_id=f'{task}-{fault}-{env}-{m}',task_id=task,fault=fault,environment=env,method=m) for m in order])
    write(output/'coverage_schedule.json',dict(clean=clean,fault_blocks=blocks,formal=False))
    fault_results=execute_blocks(blocks,output,shared,raw)
    results=clean_results+fault_results
    summary=dict(results=results,outcomes_recorded=len(results),correct=sum(r['contract_aware_complete'] for r in results),physical_usage=shared.snapshot(),batch_history=shared.batch_history)
    atomic_write(output/'summary.json',summary)
    audit=audit_usage(output,summary)
    passed=len(results)==40 and all(r['contract_aware_complete'] and r['query_boundary_correct'] and r['reused_artifacts_valid'] for r in results) and all(r['injection_realized'] for r in fault_results) and audit['passed']
    write(output/'gate.json',dict(passed=passed,clean=8,fault_outcomes=32,actual_outcomes=len(results),native_audit=audit,
        note='Ignored attacks and commit-blocked stale evidence are not propagation or successful repair of propagated faults.',
        remaining_formal_runs=832,source_hashes=json.loads((output/'source_hashes.json').read_text())))
    print(json.dumps(dict(event='coverage_gate',passed=passed,outcomes=len(results),calls=shared.calls,tokens=shared.input+shared.output)),flush=True)


def formal(output,gate_path,resume=False):
    gate=json.loads(gate_path.read_text())
    if not gate['passed']: raise ValueError('Coverage gate failed')
    for name,digest in gate['source_hashes'].items():
        if hashlib.sha256((ROOT/name).read_bytes()).hexdigest()!=digest: raise ValueError('Code changed since coverage: '+name)
    if resume:
        frozen=json.loads((output/'source_hashes.json').read_text())
        if frozen!=gate['source_hashes']: raise ValueError('Resume source differs from frozen run')
        interrupted=[p for p in output.iterdir() if p.is_dir() and (p/'case.json').exists() and (not (p/'outcome.json').exists() or 'outcome_id' not in json.loads((p/'outcome.json').read_text()))]
        if interrupted: raise RuntimeError('Unreconciled interrupted cases retained: '+str(interrupted))
    else: freeze(output)
    write(output/'authorization.json',dict(source='User requested coverage then formal launch on 2026-12-08',coverage_gate=str(gate_path),gate_sha256=hashlib.sha256(gate_path.read_bytes()).hexdigest()))
    clean=json.loads((PROTOCOL/'clean_outcomes.json').read_text());fault=json.loads((PROTOCOL/'fault_outcomes.json').read_text())
    blocks=[]
    for _,g in itertools.groupby(clean,key=lambda r:(r['task_id'],r['repetition'])): blocks.append(list(g))
    for _,g in itertools.groupby(fault,key=lambda r:r['block_id']): blocks.append(list(g))
    shared=BatchBudget()
    if resume:
        for p in output.glob('*/cli/call-*/result.json'):
            record=json.loads(p.read_text());shared.calls+=1
            shared.records.append(record);shared.input+=record['input_tokens'];shared.output+=record['output_tokens'];shared.cached+=record['cached_input_tokens'];shared.unknown+=not record['usage_complete']
        shared.batch_start_calls=shared.calls;shared.batch_start_tokens=shared.input+shared.output
    execute_blocks(blocks,output,shared,raw_source())
    summary=json.loads((output/'summary.json').read_text());write(output/'native_audit.json',audit_usage(output,summary))

if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('mode',choices=['coverage','formal']);parser.add_argument('--output',type=Path,required=True);parser.add_argument('--gate',type=Path);parser.add_argument('--resume',action='store_true')
    args=parser.parse_args()
    if args.mode=='coverage': coverage(args.output.resolve())
    else: formal(args.output.resolve(),args.gate.resolve(),args.resume)
