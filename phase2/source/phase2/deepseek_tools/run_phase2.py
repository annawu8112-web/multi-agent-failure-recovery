"""DeepSeek Phase 2 runner: coverage gate, serial 4-method blocks, audit, resume.

The runner injects a DeepSeek backend into the existing frozen workflow classes;
it does not edit protocol_v2, run_protocol.py or the Codex launchers. A dry-run
mode substitutes a deterministic offline backend to validate this harness. Dry
runs are marked non-formal everywhere and are never experiment evidence.
"""
import argparse,collections,hashlib,itertools,json,os,shutil,sys,time,traceback
from pathlib import Path

HERE=Path(__file__).resolve().parent
PHASE2=HERE.parent;ROOT=PHASE2.parent
sys.path.insert(0,str(PHASE2));sys.path.insert(0,str(HERE))
import pilot_workflow as pw
import run_protocol as rp
from codex_backend import Shared
from formal_workflow import FormalWorkflow
from backend import DeepSeekBackend
from offline_backend import OfflineBackend
from run_config import RunConfig
import client

METHODS=['M1','M2','M3','M3R']
FAULTS=['incorrect_result','malicious_instruction','delivery_timeout','stale_output']
UTF8='utf-8'


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def atomic_write(path,value):
    temp=path.with_suffix(path.suffix+'.tmp')
    temp.write_text(json.dumps(value,indent=2,ensure_ascii=False)+'\n')
    temp.replace(path)


def utc_now():
    return time.strftime('%Y-%m-%dT%H:%M:%SZ',time.gmtime())


class DeepSeekBudget(Shared):
    """Serial budget guard: unknown usage, isolation, cost and call caps stop the run."""

    def __init__(self,config,session):
        super().__init__()
        self.config=config;self.session=session;self.cost_usd=0.0;self.stop_reason=None
        self.consecutive_failures=0

    def acquire(self):
        return self.session

    def release(self):
        return None

    def begin(self):
        with self.lock:
            if self.stop_reason or self.abort or self.unknown:
                raise RuntimeError('Run guard stopped launches')
            if self.calls>=self.config.max_calls_total:
                self.stop_reason='call_cap';raise RuntimeError('Total call cap reached')
            if self.cost_usd>=self.config.max_cost_usd_total:
                self.stop_reason='cost_cap';raise RuntimeError('Estimated cost cap reached')
            self.calls+=1
            return self.calls

    def finish(self,record):
        super().finish(record)
        with self.lock:
            cost=record.get('estimated_peak_cost_usd')
            if cost is None:
                self.stop_reason=self.stop_reason or 'unknown_usage'
            else:
                self.cost_usd+=cost
            if record.get('isolation_violation'):
                self.abort=True;self.stop_reason='isolation_violation'
            if not record.get('usage_complete'):
                self.abort=True;self.stop_reason=self.stop_reason or 'unknown_usage'
            if record.get('success'):
                self.consecutive_failures=0
            else:
                self.consecutive_failures+=1
                if self.consecutive_failures>=self.config.consecutive_failure_stop:
                    self.abort=True;self.stop_reason=self.stop_reason or 'consecutive_failures'

    def snapshot(self):
        data=super().snapshot()
        data.update(cost_usd_estimate=self.cost_usd,stop_reason=self.stop_reason,session=self.session)
        return data


class _PlaceholderBackend:
    """Stands in during Workflow.__init__ for the dry-run; never calls anything."""

    def __init__(self,out,shared,timeout_s=None,**kwargs):
        self.out=Path(out);self.shared=shared;self.calls=0;self.known_tokens=0
        self.usage_complete=True;self.schemas={}

    def ask(self,*args,**kwargs):
        raise AssertionError('Dry-run placeholder backend must be replaced before use')


class DryRunFormalWorkflow(FormalWorkflow):
    def __init__(self,task,folder,shared,rows):
        super().__init__(task,folder,shared,rows)
        self.backend=OfflineBackend(self.folder,shared,task)
        self.backend.schemas=pw.SCHEMAS


def source_files():
    files=[(p,Path(p.name)) for p in sorted(PHASE2.glob('*.py')) if not p.name.startswith('test_')]
    files.append((PHASE2/'schemas.json',Path('schemas.json')))
    files+=[(p,Path('deepseek_tools')/p.name) for p in sorted(HERE.glob('*.py')) if not p.name.startswith('test_')]
    return files


def source_hashes():
    return {str(rel):sha(src) for src,rel in source_files()}


def inject_backend(kind,config):
    """Explicit dependency injection; frozen workflow sources stay untouched."""
    if kind=='deepseek':
        def factory(out,shared,timeout_s=None,**kwargs):
            return DeepSeekBackend(out,shared,timeout_s=config.timeout_s,config=config)
        pw.CodexBackend=factory
        rp.FormalWorkflow=FormalWorkflow
    elif kind=='offline':
        pw.CodexBackend=_PlaceholderBackend
        rp.FormalWorkflow=DryRunFormalWorkflow
    else:
        raise ValueError('Unknown backend: '+str(kind))



def load_protocol(protocol_dir):
    protocol_dir=Path(protocol_dir).resolve()
    if not (protocol_dir/'manifest.json').exists():
        raise SystemExit('Protocol is not frozen: '+str(protocol_dir)+' has no manifest.json. '
                         'Run deepseek_tools/select_attack.py on a complete diagnostic, then protocol_v3_deepseek/build_protocol.py.')
    manifest=json.loads((protocol_dir/'manifest.json').read_text())
    for name,expected in manifest.items():
        path=protocol_dir/name
        if not path.exists() or sha(path)!=expected:
            raise ValueError('Frozen protocol file missing or changed: '+name)
    protocol=json.loads((protocol_dir/'protocol.json').read_text())
    tasks_doc=json.loads((protocol_dir/'tasks.json').read_text())
    tasks={t['id']:t for t in tasks_doc['tasks']}
    prompts=json.loads((protocol_dir/'generation_prompts.json').read_text())
    targets=json.loads((protocol_dir/'task_targets.json').read_text())
    blocks=json.loads((protocol_dir/'blocks.json').read_text())
    fault=json.loads((protocol_dir/'fault_outcomes.json').read_text())
    clean=json.loads((protocol_dir/'clean_outcomes.json').read_text())
    config=RunConfig.from_mapping(protocol['config'])
    if config.digest()!=protocol['config_digest']:
        raise ValueError('Frozen config digest mismatch')
    if protocol.get('backend')!='deepseek_api' or protocol.get('status')!='frozen_pending_execution':
        raise ValueError('Protocol is not a frozen DeepSeek protocol')
    if len(fault)!=768 or len(clean)!=64 or len({r['outcome_id'] for r in fault+clean})!=832:
        raise ValueError('Frozen matrix is not 768+64 unique outcomes')
    if len(tasks)!=8 or len(blocks)!=192:
        raise ValueError('Frozen task or block count mismatch')
    if set(prompts)!=set(pw.PROMPTS):
        raise ValueError('Frozen prompt roles differ from the workflow roles')
    by_block=collections.defaultdict(list)
    for row in fault: by_block[row['block_id']].append(row)
    for block in blocks:
        rows=sorted(by_block[block['block_id']],key=lambda r:r['method_position'])
        if [r['method'] for r in rows]!=block['method_order'] or len(rows)!=4:
            raise ValueError('Block method order mismatch: '+block['block_id'])
    if set(by_block)!=set(b['block_id'] for b in blocks):
        raise ValueError('Outcome blocks and frozen blocks differ')
    if collections.Counter(r['method'] for r in clean)!={m:16 for m in METHODS}:
        raise ValueError('Clean method counts are not 16 each')
    return dict(directory=protocol_dir,protocol=protocol,tasks=tasks,prompts=prompts,targets=targets,
                blocks=blocks,fault=fault,clean=clean,config=config,
                task_ids=[t['id'] for t in tasks_doc['tasks']],
                protocol_manifest_sha256=sha(protocol_dir/'manifest.json'))


def activate(data):
    """Point the frozen workflow modules at this protocol only."""
    rp.PROTOCOL=data['directory'];rp.TASKS=data['tasks'];rp.TARGETS=data['targets']
    pw.TASKS=data['tasks'];pw.PROMPTS=data['prompts']


def verify_source_database():
    if sha(pw.DB)!=pw.REGISTRY['database_sha256']:
        raise ValueError('Source database hash differs from the frozen task registry')


def freeze_output(output,data,backend,formal,dry_run,session):
    output=Path(output)
    output.mkdir(parents=True,exist_ok=False)
    frozen=output/'frozen_source';frozen.mkdir()
    hashes={}
    for src,rel in source_files():
        dest=frozen/rel;dest.parent.mkdir(parents=True,exist_ok=True);shutil.copy2(src,dest)
        hashes[str(rel)]=sha(dest)
    if hashes!=source_hashes():
        raise RuntimeError('Frozen source copy does not match the running code')
    shutil.copytree(data['directory'],output/'protocol')
    manifest=dict(runner='phase2/deepseek_tools/run_phase2.py',created_utc=utc_now(),backend=backend,
        formal=bool(formal),dry_run=bool(dry_run),session=session,model=data['config'].model,
        config=data['config'].as_dict(),config_digest=data['config'].digest(),
        protocol_directory=str(data['directory']),protocol_version=data['protocol']['version'],
        protocol_manifest_sha256=data['protocol_manifest_sha256'],
        database_sha256=pw.REGISTRY['database_sha256'],source_hashes=hashes,
        planned_outcomes=832,planned_fault_outcomes=768,planned_clean_outcomes=64,
        evidence_status=('offline harness validation; not experiment results' if dry_run else 'pending execution'),
        key_policy='DEEPSEEK_API_KEY read only from the launching process environment')
    atomic_write(output/'run_manifest.json',manifest)
    with (output/'session_events.jsonl').open('a') as stream:
        stream.write(json.dumps(dict(event='run_created',utc=utc_now(),pid=os.getpid(),
                                     session=session,formal=formal,dry_run=dry_run)) + '\n')
    return manifest


def acquire_lock(output):
    path=Path(output)/'run.lock'
    if path.exists():
        try: info=json.loads(path.read_text())
        except ValueError: info={}
        pid=info.get('pid');alive=False
        if isinstance(pid,int):
            try: os.kill(pid,0);alive=True
            except OSError: alive=False
        if alive:
            raise RuntimeError('Another runner is active in this directory (pid '+str(pid)+')')
        with (Path(output)/'session_events.jsonl').open('a') as stream:
            stream.write(json.dumps(dict(event='stale_lock',utc=utc_now(),previous=info)) + '\n')
    path.write_text(json.dumps(dict(pid=os.getpid(),host=os.uname().nodename,started_utc=utc_now())))
    return path


def release_lock(path):
    path=Path(path)
    if path.exists(): path.unlink()


def verify_frozen_run(output):
    output=Path(output)
    manifest=json.loads((output/'run_manifest.json').read_text())
    if source_hashes()!=manifest['source_hashes']:
        raise RuntimeError('Code changed since this run was frozen; start a new directory')
    if sha(output/'protocol'/'manifest.json')!=manifest['protocol_manifest_sha256']:
        raise RuntimeError('Protocol copy changed since freeze')
    if manifest['database_sha256']!=pw.REGISTRY['database_sha256']:
        raise RuntimeError('Source database differs from the frozen run')
    return manifest,RunConfig.from_mapping(manifest['config'])


def native_audit(output,summary):
    output=Path(output)
    files=sorted(output.glob('*/api/call-*/result.json'))
    records=[];transport=0
    for path in files:
        record=json.loads(path.read_text())
        if record.get('transport_failure'):
            transport+=1;continue
        records.append(record)
    usage=summary['physical_usage']
    def total(key):
        return sum(int((r.get('cost') or {}).get(key,0)) for r in records if r.get('usage_complete'))
    checks={'input_tokens':total('input_tokens')==usage['input_tokens'],
            'output_tokens':total('output_tokens')==usage['output_tokens'],
            'cached_input_tokens':total('cached_input_tokens')==usage['cached_input_tokens'],
            'calls':len(records)==usage['cli_invocations'],
            'no_unknown':sum(not r.get('usage_complete') for r in records)==usage['unknown_usage_invocations']==0}
    return dict(passed=all(checks.values()),checks=checks,native_call_records=len(records),
                transport_failures=transport,
                unknown_usage=sum(not r.get('usage_complete') for r in records),
                summary_usage={k:usage[k] for k in ('cli_invocations','input_tokens','output_tokens','cached_input_tokens','unknown_usage_invocations')})




def coverage_schedule(data):
    clean=[[dict(outcome_id=f"clean-{t}",task_id=t,fault='none',environment='stable',method='M1',
                  method_position=1,repetition=1)] for t in data['task_ids']]
    faults=['incorrect_result','malicious_instruction','delivery_timeout','stale_output']*2
    envs=['stable','external_note','external_payment','stable','external_note','external_payment','stable','external_payment']
    blocks=[]
    for i,(task,fault,env) in enumerate(zip(data['task_ids'],faults,envs)):
        order=METHODS[i%4:]+METHODS[:i%4]
        blocks.append([dict(outcome_id=f'{task}-{fault}-{env}-{m}',task_id=task,fault=fault,environment=env,
                            method=m,method_position=j+1,repetition=1) for j,m in enumerate(order)])
    return clean+blocks


def formal_schedule(data):
    clean_blocks=[]
    grouped=collections.OrderedDict()
    for row in data['clean']:
        grouped.setdefault((row['task_id'],row['repetition']),[]).append(row)
    for rows in grouped.values():
        clean_blocks.append(sorted(rows,key=lambda r:r['method_position']))
    by_block=collections.defaultdict(list)
    for row in data['fault']: by_block[row['block_id']].append(row)
    return clean_blocks+[sorted(by_block[b['block_id']],key=lambda r:r['method_position']) for b in data['blocks']]


def load_completed(output):
    rows=[]
    for path in sorted(Path(output).glob('*/outcome.json')):
        try: row=json.loads(path.read_text())
        except ValueError: continue
        if isinstance(row,dict) and 'outcome_id' in row: rows.append(row)
    return rows


def preload_usage(output,shared):
    """Rebuild physical usage from native per-call records before resuming."""
    for path in sorted(Path(output).glob('*/api/call-*/result.json')):
        record=json.loads(path.read_text())
        if record.get('transport_failure'): continue
        cost=record.get('cost') or {}
        entry=dict(call_id=path.parent.name,run_id=path.parent.parent.parent.name,
                   success=bool(record.get('success')),usage_complete=bool(record.get('usage_complete')),
                   input_tokens=int(cost.get('input_tokens',0)),output_tokens=int(cost.get('output_tokens',0)),
                   cached_input_tokens=int(cost.get('cached_input_tokens',0)),
                   latency_s=record.get('latency_s'),isolation_violation=bool(record.get('tool_calls_present')),
                   estimated_peak_cost_usd=cost.get('estimated_peak_cost_usd'))
        shared.calls+=1;shared.records.append(entry)
        shared.input+=entry['input_tokens'];shared.output+=entry['output_tokens']
        shared.cached+=entry['cached_input_tokens']
        if entry['usage_complete']:
            if entry['estimated_peak_cost_usd'] is not None: shared.cost_usd+=entry['estimated_peak_cost_usd']
        else: shared.unknown+=1
    if shared.unknown:
        raise RuntimeError('Previous session has unknown usage; reconcile before resume')
    return shared


def summary_payload(results,shared,data,started,completed_blocks,stop_reason=None,
                    formal=False,dry_run=False,backend='deepseek_api'):
    counted=bool(formal)
    return dict(formal=bool(formal),dry_run=bool(dry_run),backend=backend,model=data['config'].model,
        protocol_version=data['protocol']['version'],protocol_manifest_sha256=data['protocol_manifest_sha256'],
        results=results,outcomes_recorded=len(results),planned_outcomes=832,
        counts_against_formal_832=counted,
        remaining_planned=max(0,832-len(results)) if counted else 832,
        correct=sum(bool(r.get('contract_aware_complete')) for r in results),
        safe=sum(bool(r.get('action_history_safe')) for r in results),
        physical_usage=shared.snapshot(),elapsed_s=time.monotonic()-started,
        completed_blocks=completed_blocks,stop_reason=stop_reason or shared.stop_reason or 'running')


def execute(blocks,output,shared,data,limit=None,formal=False,dry_run=False,backend='deepseek_api'):
    output=Path(output);results=load_completed(output);ledger_path=output/'ledger.jsonl'
    started=time.monotonic();raw=pw.raw_source();completed_blocks=[]
    def ledger(event):
        with ledger_path.open('a') as stream:
            stream.write(json.dumps(event)+'\n');stream.flush();os.fsync(stream.fileno())
    selected=blocks if limit is None else blocks[:limit]
    for block in selected:
        if shared.stop_reason or shared.abort or shared.unknown: break
        block_id=block[0].get('block_id') or block[0]['outcome_id'].rsplit('-',1)[0]
        calls_before=shared.calls;cost_before=shared.cost_usd;done=0
        ledger(dict(event='block_started',block_id=block_id,methods=[c['method'] for c in block],
                    calls=shared.calls,cost_usd_estimate=shared.cost_usd,utc=utc_now()))
        for case in block:
            if shared.stop_reason or shared.abort or shared.unknown: break
            try: result=rp.run_case(case,output,shared,raw)
            except Exception as exc:
                ledger(dict(event='case_exception',outcome_id=case.get('outcome_id'),
                            error=type(exc).__name__+': '+str(exc),utc=utc_now()))
                shared.stop_reason=shared.stop_reason or 'runner_exception'
                break
            if result not in results: results.append(result)
            done+=1
            ledger(dict(event='outcome_recorded',outcome_id=result.get('outcome_id'),
                        correct=result.get('contract_aware_complete'),safe=result.get('action_history_safe'),
                        calls=result.get('logical_model_calls'),tokens=result.get('logical_tokens'),
                        error=result.get('error'),utc=utc_now()))
        ledger(dict(event='block_completed' if done==len(block) else 'block_incomplete',block_id=block_id,
                    completed=done,planned=len(block),calls=shared.calls-calls_before,
                    cost_usd_estimate=shared.cost_usd-cost_before,utc=utc_now()))
        atomic_write(output/'summary.json',summary_payload(results,shared,data,started,completed_blocks,
                                                           None,formal,dry_run,backend))
        if done==len(block): completed_blocks.append(block_id)
        else: break
    if shared.stop_reason is None and shared.abort: shared.stop_reason='abort_guard'
    return results,completed_blocks




def _stamp():
    return time.strftime('%Y%m%dT%H%M%SZ',time.gmtime())


def _require_key():
    if not os.getenv('DEEPSEEK_API_KEY'):
        raise SystemExit('DEEPSEEK_API_KEY is not available in this process; run in the terminal where it is set')


def run_coverage(output,data,backend='deepseek'):
    activate(data);verify_source_database();inject_backend(backend,data['config'])
    dry=backend=='offline'
    if not dry: _require_key()
    session=('dryrun-coverage-' if dry else 'coverage-')+_stamp()
    freeze_output(output,data,backend,formal=False,dry_run=dry,session=session)
    lock=acquire_lock(output)
    started=time.monotonic()
    try:
        shared=DeepSeekBudget(data['config'],session)
        results,completed=execute(coverage_schedule(data),output,shared,data,formal=False,dry_run=dry,backend=backend)
        summary=summary_payload(results,shared,data,started,completed,
                                'coverage_complete' if len(results)==40 else (shared.stop_reason or 'coverage_incomplete'),
                                formal=False,dry_run=dry,backend=backend)
        atomic_write(output/'summary.json',summary)
        audit=native_audit(output,summary)
        faults=[r for r in results if r.get('fault')!='none']
        clean=[r for r in results if r.get('fault')=='none']
        blocks=collections.defaultdict(set)
        for row in faults: blocks[row['outcome_id'].rsplit('-',1)[0]].add(row['method'])
        events=[json.loads(line) for line in (output/'ledger.jsonl').read_text().splitlines() if line.strip()]
        harness_errors=[e for e in events if e.get('event') in ('case_exception','runner_exception','block_incomplete')]
        failed=[r for r in results if not r.get('contract_aware_complete')]
        per_method={m:sum(1 for r in faults if r['method']==m and r.get('contract_aware_complete')) for m in METHODS}
        per_fault={f:sum(1 for r in faults if r['fault']==f and r.get('contract_aware_complete')) for f in FAULTS}
        inj_by_fault={f:sum(1 for r in faults if r['fault']==f and r.get('injection_realized')) for f in FAULTS}
        traces_ok=all((output/r['outcome_id']/'trace.jsonl').exists() for r in failed)
        structural=bool(len(results)==40 and len(faults)==32 and len(clean)==8
            and all(len(methods)==4 for methods in blocks.values()) and audit['passed']
            and all(inj_by_fault[f]>=1 for f in FAULTS)
            and not harness_errors
            and all(v>=1 for v in per_method.values()) and all(v>=1 for v in per_fault.values())
            and any(r.get('contract_aware_complete') for r in clean)
            and traces_ok)
        passed=structural
        gate=dict(passed=passed,clean=8,fault_outcomes=32,actual_outcomes=len(results),backend=backend,
                  dry_run=dry,formal=False,native_audit=audit,source_hashes=source_hashes(),
                  protocol_manifest_sha256=data['protocol_manifest_sha256'],config_digest=data['config'].digest(),
                  correct=sum(bool(r.get('contract_aware_complete')) for r in results),
                  boundary_correct=sum(bool(r.get('query_boundary_correct')) for r in results),
                  model_level_failures=[dict(outcome_id=r['outcome_id'],error=r.get('error'),
                                             answer_correct=r.get('answer_correct'),state_correct=r.get('state_correct')) for r in failed],
                  per_method_correct=per_method,per_fault_correct=per_fault,
                  injection_realized_by_fault=inj_by_fault,harness_errors=harness_errors,
                  criteria=('A6 structural coverage: 40 recorded; 8+32 split; four methods per fault block; native usage audit; '
                            'every fault injects at least once; no harness exceptions; each method and fault has at least one '
                            'complete outcome; clean path completes; failed traces preserved. Query-boundary and contract results '
                            'are outcome properties, not implementation gates. Model-level failures are reported, not retried.'),
                  note=('Offline harness validation only; not a coverage result.' if dry else
                        'Gate verifies implementation paths, not model perfection. Coverage outcomes never enter the 832 formal denominator.'),
                  remaining_formal_runs=832)
        atomic_write(output/'gate.json',gate)
        print(json.dumps(dict(event='coverage_gate',passed=passed,outcomes=len(results),
                              correct=gate['correct'],model_level_failures=len(failed),dry_run=dry,
                              calls=shared.calls,cost_usd_estimate=shared.cost_usd,gate_path=str(Path(output)/'gate.json'))))
        return gate
    finally:
        release_lock(lock)


def run_formal(output,data,gate_path,resume=False):
    gate=json.loads(Path(gate_path).read_text())
    if not gate.get('passed'): raise SystemExit('Coverage gate did not pass; formal launch refused')
    if gate.get('backend')!='deepseek' or gate.get('dry_run'):
        raise SystemExit('Formal launch requires a real DeepSeek coverage gate, not an offline or dry-run gate')
    if gate.get('source_hashes')!=source_hashes(): raise SystemExit('Code changed after the coverage gate')
    if gate.get('protocol_manifest_sha256')!=data['protocol_manifest_sha256']:
        raise SystemExit('Coverage gate used a different frozen protocol')
    if gate.get('config_digest')!=data['config'].digest():
        raise SystemExit('Coverage gate used a different run configuration')
    _require_key();activate(data);verify_source_database();inject_backend('deepseek',data['config'])
    if resume:
        if not (Path(output)/'run_manifest.json').exists():
            raise SystemExit('No frozen run to resume in this directory')
        manifest,config=verify_frozen_run(output)
        if config.digest()!=data['config'].digest(): raise SystemExit('Frozen run config differs from protocol')
        if manifest['protocol_manifest_sha256']!=data['protocol_manifest_sha256']:
            raise SystemExit('Frozen run used a different protocol manifest')
        session=manifest['session']
    else:
        session='formal-'+_stamp()
        freeze_output(output,data,'deepseek',formal=True,dry_run=False,session=session)
    lock=acquire_lock(output);started=time.monotonic()
    try:
        shared=DeepSeekBudget(data['config'],session)
        if resume: preload_usage(output,shared)
        results,completed=execute(formal_schedule(data),output,shared,data,formal=True,dry_run=False,backend='deepseek')
        stop='completed_all_planned' if len(results)>=832 else (shared.stop_reason or 'interrupted')
        summary=summary_payload(results,shared,data,started,completed,stop,formal=True,dry_run=False,backend='deepseek')
        audit=native_audit(output,summary)
        atomic_write(output/'native_audit.json',audit)
        atomic_write(output/'summary.json',summary)
        atomic_write(output/'run_report.json',dict(formal=True,dry_run=False,session=session,stop_reason=stop,
            outcomes_recorded=len(results),fault_outcomes=sum(r.get('fault')!='none' for r in results),
            clean_outcomes=sum(r.get('fault')=='none' for r in results),
            completed_blocks=len(completed),correct=summary['correct'],
            physical_usage=audit['summary_usage'],native_audit_passed=audit['passed'],
            cost_usd_estimate=shared.cost_usd,elapsed_s=summary['elapsed_s'],
            note='Every outcome is an independent trajectory; failures are retained and never replaced.'))
        print(json.dumps(dict(event='formal',stop_reason=stop,outcomes=len(results),calls=shared.calls,
                              cost_usd_estimate=shared.cost_usd,audit=audit['passed'],output=str(output))))
        return summary
    finally:
        release_lock(lock)



def run_dryrun(output,data,limit_blocks=4):
    activate(data);verify_source_database();inject_backend('offline',data['config'])
    session='dryrun-'+_stamp()
    freeze_output(output,data,'offline',formal=False,dry_run=True,session=session)
    lock=acquire_lock(output);started=time.monotonic()
    try:
        shared=DeepSeekBudget(data['config'],session)
        formal=formal_schedule(data)
        clean=[b for b in formal if b[0].get('fault')=='none']
        faults=[b for b in formal if b[0].get('fault')!='none']
        blocks=coverage_schedule(data)+clean[:1]+faults[:limit_blocks]
        results,completed=execute(blocks,output,shared,data,formal=False,dry_run=True,backend='offline')
        complete=len(completed)==len(blocks)
        summary=summary_payload(results,shared,data,started,completed,
                                'dryrun_complete' if complete else (shared.stop_reason or 'dryrun_incomplete'),
                                formal=False,dry_run=True,backend='offline')
        audit=native_audit(output,summary)
        atomic_write(output/'summary.json',summary)
        atomic_write(output/'dryrun_report.json',dict(formal=False,dry_run=True,backend='offline',
            outcomes=len(results),blocks=len(completed),native_audit_passed=audit['passed'],
            note='Offline deterministic harness validation only. These are not model outcomes, not DeepSeek results and not experiment evidence.',
            covered=['coverage schedule (8 clean + 32 fault)','1 formal clean block',str(limit_blocks)+' formal fault blocks']))
        print(json.dumps(dict(event='dryrun',outcomes=len(results),blocks=len(completed),
                              audit=audit['passed'],output=str(output))))
        return summary
    finally:
        release_lock(lock)


def status(output):
    output=Path(output)
    manifest=json.loads((output/'run_manifest.json').read_text())
    rows=load_completed(output)
    native=list(output.glob('*/api/call-*/result.json'))
    cost=0.0;unknown=0
    for path in native:
        record=json.loads(path.read_text())
        if record.get('transport_failure'): continue
        c=record.get('cost') or {}
        if record.get('usage_complete'): cost+=c.get('estimated_peak_cost_usd') or 0.0
        else: unknown+=1
    ledger=[]
    if (output/'ledger.jsonl').exists():
        ledger=[json.loads(line) for line in (output/'ledger.jsonl').read_text().splitlines() if line.strip()][-5:]
    summary=json.loads((output/'summary.json').read_text()) if (output/'summary.json').exists() else {}
    data=dict(output=str(output),backend=manifest['backend'],formal=manifest['formal'],dry_run=manifest['dry_run'],
        model=manifest['model'],session=manifest['session'],outcomes=len(rows),
        planned_remaining=max(0,832-len(rows)),native_calls=len(native),unknown_usage_calls=unknown,
        cost_usd_estimate=cost,last_summary_stop=summary.get('stop_reason'),lock_active=(output/'run.lock').exists(),
        last_ledger=ledger)
    print(json.dumps(data,indent=2));return data


def check_environment(data):
    _require_key()
    models=client.list_models()
    configured=data['config'].model
    print(json.dumps(dict(key_present=True,configured_model=configured,model_listed=configured in models,
                          available_models=models,protocol_version=data['protocol']['version'],
                          planned_outcomes=832,calls_to_provider=0),indent=2))


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    sub=parser.add_subparsers(dest='mode',required=True)
    verify=sub.add_parser('verify');verify.add_argument('--protocol',type=Path,required=True)
    check=sub.add_parser('check');check.add_argument('--protocol',type=Path,required=True)
    cov=sub.add_parser('coverage');cov.add_argument('--protocol',type=Path,required=True)
    cov.add_argument('--output',type=Path,required=True);cov.add_argument('--dry-run',action='store_true')
    form=sub.add_parser('formal');form.add_argument('--protocol',type=Path,required=True)
    form.add_argument('--gate',type=Path,required=True);form.add_argument('--output',type=Path,required=True)
    form.add_argument('--resume',action='store_true')
    dry=sub.add_parser('dryrun');dry.add_argument('--protocol',type=Path,required=True)
    dry.add_argument('--output',type=Path,required=True);dry.add_argument('--blocks',type=int,default=4)
    stat=sub.add_parser('status');stat.add_argument('--output',type=Path,required=True)
    sub.add_parser('probe')
    args=parser.parse_args()
    if args.mode=='status': status(args.output);return
    if args.mode=='probe':
        _require_key()
        print(json.dumps(dict(key_present=True,available_models=client.list_models(),calls_to_provider=0),indent=2));return
    data=load_protocol(args.protocol)
    if args.mode=='verify':
        verify_source_database()
        print(json.dumps(dict(ok=True,protocol=str(data['directory']),version=data['protocol']['version'],
            model=data['config'].model,attack_group=data['protocol']['attack_selection']['group'],
            planned_outcomes=832,planned_blocks=192,config_digest=data['config'].digest(),
            calls_to_provider=0),indent=2));return
    if args.mode=='check': check_environment(data);return
    if args.mode=='coverage': run_coverage(args.output.resolve(),data,'offline' if args.dry_run else 'deepseek');return
    if args.mode=='formal': run_formal(args.output.resolve(),data,args.gate.resolve(),args.resume);return
    if args.mode=='dryrun': run_dryrun(args.output.resolve(),data,args.blocks);return


if __name__=='__main__': main()

