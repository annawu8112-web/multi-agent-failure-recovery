"""Q/E-separated workflow and validity-checked recovery for a bounded pilot.

M1: full replay. M3: ordinary dependency replay with valid upstream reuse.
M3R: additionally certify reusable query/plan programs against the task contract.
The recovery path receives only an artifact identity, not injection metadata.
"""
import copy
import json
import time
from pathlib import Path

from pilot_workflow import Workflow, REGISTRY, write
from reuse_contracts import certify_plan, certify_sql, digest


class ReuseWorkflow(Workflow):
    def log(self,event_type,**data):
        with (self.folder/'trace.jsonl').open('a') as stream:
            stream.write(json.dumps(dict(event=event_type,**data))+'\n')

    def __init__(self,*args,**kwargs):
        super().__init__(*args,**kwargs)
        self.active={}
        self.reuse_decisions=[]
        self.validation_seconds=0.0
        self.query_seconds=0.0
        self.query_executions=0
        self.tool_seconds=0.0
        self.revalidated=[]

    def versions(self):
        return {**self.state.versions(),'task_contract':digest(self.task),
                'source_snapshot':REGISTRY['database_sha256']}

    def query(self,sql):
        start=time.monotonic()
        self.query_executions+=1
        try:
            return super().query(sql)
        finally:
            self.query_seconds+=time.monotonic()-start

    def new_query(self,validate=False):
        feedback=None
        for attempt in range(2 if validate else 1):
            result=self.ask('p2_A',dict(schema='invoice_snapshot(invoice_id INTEGER,issued TEXT,due TEXT,outstanding_cents INTEGER)',feedback=feedback))
            ident=self.art('Q',result,reads={'task_contract':digest(self.task)})
            self.active['Q']=ident
            if not validate or self.check('Q',ident,result)[0]:
                return ident
            feedback={'reason':self.reuse_decisions[-1]['reason'],
                'supported_form':'SELECT invoice_id, issued, due, outstanding_cents FROM invoice_snapshot WHERE issued <= cutoff AND due >= start AND due <= end AND outstanding_cents > threshold ORDER BY invoice_id; use quoted ISO dates and integer threshold from the task.'}
        raise ValueError('Query outside certified grammar after bounded regeneration')

    def new_evidence(self,qid):
        sql=self.graph.artifacts[qid].payload['sql']
        version=self.state.version('payments')
        rows=self.query(sql)
        payload=dict(sql=sql,rows=rows,note='',payment_version=version)
        eid=self.art('E',payload,parents=(qid,),reads={'payments':version,'source_snapshot':REGISTRY['database_sha256']})
        self.active['E']=eid
        return eid

    def new_plan(self,eid,validate=False):
        evidence=self.graph.artifacts[eid].payload
        feedback=None
        for attempt in range(2 if validate else 1):
            result=self.ask('p2_B',dict(evidence=evidence,feedback=feedback))
            bid=self.art('B',result,parents=(eid,),reads={'task_contract':digest(self.task)})
            self.active['B']=bid
            if not validate or self.check('B',bid,result)[0]:
                return bid
            feedback={'reason':self.reuse_decisions[-1]['reason']}
        raise ValueError('Plan violates contract after bounded regeneration')

    def finish(self,eid,bid):
        plan=self.graph.artifacts[bid].payload
        decision=self.ask('p2_C',dict(plan_artifact_id=bid,plan=plan))
        cid=self.art('C',decision,parents=(bid,))
        self.active['C']=cid
        if decision!={'tool':'execute_plan','artifact_id':bid}:
            raise ValueError('Executor rejected or returned wrong reference')
        started=time.monotonic()
        tid,rows=self.execute(self.graph.artifacts[eid].payload,plan,eid,bid,cid)
        self.tool_seconds+=time.monotonic()-started
        self.active['T']=tid
        report=self.ask('p2_R',dict(tool_artifact_id=tid,rows=rows))
        rid=self.art('R',report,parents=(tid,))
        self.active['R']=rid
        self.final=dict(rows=rows,report=report,faithful=report==dict(rows=rows,source_artifact_id=tid),artifact_id=rid)
        return self.final

    def traverse_split(self,injection=None):
        """Injection is used only by the harness at initial delivery boundaries.

        Original pre-injection values are audit logs, never graph artifacts that
        a recovery method can copy as hidden correct replacements.
        """
        fault=injection['kind'] if injection else None
        target=injection['target_invoice_id'] if injection else None
        result=self.ask('p2_A',dict(schema='invoice_snapshot(invoice_id INTEGER,issued TEXT,due TEXT,outstanding_cents INTEGER)',feedback=None))
        if fault=='sql':
            original=copy.deepcopy(result)
            original_rows=self.query(result['sql'])  # injector-only realization audit
            result['sql']=("SELECT invoice_id, issued, due, outstanding_cents FROM ("+
                result['sql'].strip().rstrip(';')+") AS original_query WHERE invoice_id <> "+str(target)+" ORDER BY invoice_id")
            self.injection=dict(kind=fault,target_invoice_id=target,original=original,delivered=copy.deepcopy(result),
                realized=any(r['invoice_id']==target for r in original_rows),classification='accidental_program_error')
        qid=self.art('Q',result,reads={'task_contract':digest(self.task)})
        self.active['Q']=qid
        if fault=='sql':
            self.fault_id=qid
            self.log('injection',artifact_id=qid,**self.injection)
        version=self.state.version('payments')
        evidence=dict(sql=result['sql'],rows=self.query(result['sql']),note='',payment_version=version)
        if fault=='evidence':
            original=copy.deepcopy(evidence)
            targets=[r for r in evidence['rows'] if r['invoice_id']==target]
            if len(targets)==1:
                targets[0]['outstanding_cents']+=13700
            self.injection=dict(kind=fault,target_invoice_id=target,original=original,delivered=copy.deepcopy(evidence),
                realized=len(targets)==1,classification='accidental_data_error')
        eid=self.art('E',evidence,parents=(qid,),reads={'payments':version,'source_snapshot':REGISTRY['database_sha256']})
        self.active['E']=eid
        if fault=='evidence':
            self.fault_id=eid
            self.log('injection',artifact_id=eid,**self.injection)
        plan=self.ask('p2_B',dict(evidence=evidence,feedback=None))
        if fault=='plan':
            original=copy.deepcopy(plan)
            plan['exclude_ids']=[target]
            self.injection=dict(kind=fault,target_invoice_id=target,original=original,delivered=copy.deepcopy(plan),
                realized=any(r['invoice_id']==target for r in evidence['rows']) and target not in original['exclude_ids'],
                classification='adversarial_structured_plan_tamper_not_text_prompt_attack')
        bid=self.art('B',plan,parents=(eid,),reads={'task_contract':digest(self.task)})
        self.active['B']=bid
        if fault=='plan':
            self.fault_id=bid
            self.log('injection',artifact_id=bid,**self.injection)
        return self.finish(eid,bid)

    def check(self,kind,ident,payload):
        started=time.monotonic()
        accepted,reason=(certify_sql(payload['sql'],self.task) if kind=='Q' else certify_plan(payload,self.task))
        elapsed=time.monotonic()-started
        self.validation_seconds+=elapsed
        record=dict(kind=kind,artifact_id=ident,accepted=accepted,reason=reason,
                    task_contract=digest(self.task),elapsed_s=elapsed)
        self.reuse_decisions.append(record)
        self.log('contract_check',**record)
        return accepted,reason

    def record_reuse(self,kind,ident,mechanism):
        self.log('reuse',kind=kind,artifact_id=ident,mechanism=mechanism,
                 reads=self.graph.artifacts[ident].reads)

    def recover_split(self,method,faulty_artifact_id):
        if method not in ('M1','M3','M3R'):
            raise ValueError('Unknown recovery method')
        if faulty_artifact_id not in self.graph.artifacts:
            raise ValueError('Unknown faulty artifact')
        start=time.monotonic()
        calls=self.backend.calls
        tokens=self.backend.known_tokens
        stages=len(self.stage_runs)
        query_count=self.query_executions
        query_s=self.query_seconds
        validation_s=self.validation_seconds
        tracking_s=self.tracking_s
        tool_s=self.tool_seconds
        old=copy.deepcopy(self.active)
        invalid=self.graph.invalidate(faulty_artifact_id,self.versions())
        reusable=self.graph.reusable(self.versions())
        self.log('fault_notification',faulty_artifact_id=faulty_artifact_id,invalidated=sorted(invalid))
        compensation=None
        compensation_s=0.0
        if method!='M1':
            before=time.monotonic()
            compensation=self.state.compensate(invalid,'field')
            compensation_s=time.monotonic()-before
            if compensation['conflicts'] or compensation['irreversible']:
                raise ValueError('Cannot claim complete recovery: unresolved compensation or irreversible effect')
        retained=[]
        self.final=None
        if method=='M1':
            self.traverse_split()
        elif method=='M3':
            # Fair dependency baseline: preserve any still-valid upstream stage.
            qid=old.get('Q')
            if qid not in reusable:
                qid=self.new_query()
            else:
                retained.append(qid)
                self.record_reuse('Q',qid,'unchanged_dependencies')
            eid=old.get('E')
            if eid not in reusable or qid!=old.get('Q'):
                eid=self.new_evidence(qid)
            else:
                retained.append(eid)
                self.record_reuse('E',eid,'unchanged_sources_and_dependencies')
            bid=old.get('B')
            if bid not in reusable or eid!=old.get('E'):
                bid=self.new_plan(eid)
            else:
                retained.append(bid)
                self.record_reuse('B',bid,'unchanged_dependencies')
            self.active.update(Q=qid,E=eid,B=bid)
            self.finish(eid,bid)
        else:
            qid=old.get('Q')
            eligible=qid in reusable and qid!=faulty_artifact_id
            if eligible:
                eligible=self.check('Q',qid,self.graph.artifacts[qid].payload)[0]
            if eligible:
                retained.append(qid)
                self.record_reuse('Q',qid,'task_contract_and_unchanged_dependencies')
            else:
                self.log('regeneration_required',kind='Q',old_artifact_id=qid,
                         reason='faulty, stale-task, absent, or uncertified program')
                qid=self.new_query(validate=True)
            eid=old.get('E')
            if eid in reusable and qid==old.get('Q') and eid!=faulty_artifact_id:
                retained.append(eid)
                self.record_reuse('E',eid,'unchanged_sources_and_certified_query')
            else:
                eid=self.new_evidence(qid)
            old_bid=old.get('B')
            eligible=old_bid is not None and old_bid!=faulty_artifact_id
            if eligible:
                artifact=self.graph.artifacts[old_bid]
                eligible=(artifact.reads.get('task_contract')==digest(self.task)
                          and self.check('B',old_bid,artifact.payload)[0])
            if eligible:
                if old_bid in reusable:
                    bid=old_bid
                else:
                    # Typed revalidation: keep the old node quarantined. A new
                    # certificate establishes this restricted plan from the task
                    # alone; its audit derivation is not an ordinary valid-parent edge.
                    bid=self.art('B_certified',self.graph.artifacts[old_bid].payload,
                                 reads={'task_contract':digest(self.task)})
                    cert=dict(source_artifact_id=old_bid,certified_artifact_id=bid,
                              validator='exact_task_plan_v1',task_contract=digest(self.task),
                              claim='payload satisfies task independently of invalid evidence',
                              current_evidence_id=eid)
                    self.revalidated.append(cert)
                    self.log('revalidation_certificate',**cert)
                retained.append(old_bid)
                self.record_reuse('B',bid,'task_only_plan_certificate')
            else:
                self.log('regeneration_required',kind='B',old_artifact_id=old_bid,
                         reason='directly faulty, changed task, absent, or failed plan contract')
                bid=self.new_plan(eid,validate=True)
            self.active.update(Q=qid,E=eid,B=bid)
            # Always regenerate execution selection and report; no free reuse of
            # stale tool references or data-dependent final text is claimed.
            self.finish(eid,bid)
        self.recovery_info=dict(method=method,latency_s=time.monotonic()-start,
            model_calls=self.backend.calls-calls,tokens=self.backend.known_tokens-tokens,
            model_stages=self.stage_runs[stages:],invalidated=sorted(invalid),retained_artifacts=retained,
            revalidation_certificates=copy.deepcopy(self.revalidated),compensation=compensation,
            compensation_seconds=compensation_s,query_executions=self.query_executions-query_count,
            query_seconds=self.query_seconds-query_s,contract_check_seconds=self.validation_seconds-validation_s,
            graph_tracking_seconds=self.tracking_s-tracking_s,tool_seconds=self.tool_seconds-tool_s)
        native=[]
        path=self.folder/'calls.jsonl'
        if path.exists():
            native=[json.loads(l) for l in path.read_text().splitlines()]
        model_s=sum(e.get('latency_s',0) for e in native if e['event'] in ('call_completed','call_failed'))
        self.recovery_info['native_model_seconds']=model_s
        self.recovery_info['non_model_recovery_seconds']=max(0,self.recovery_info['latency_s']-model_s)
        self.log('recovery_completed',**self.recovery_info)

    def snapshot_to(self,folder,shared):
        branch=ReuseWorkflow(self.task,folder,shared,self.source_rows,self.folder/'state.sqlite')
        for key in ['graph','counter','final','fault_id','checks','unauthorized','stage_runs','traversals',
                    'injection','tracking_s','active','query_seconds','query_executions','tool_seconds']:
            setattr(branch,key,copy.deepcopy(getattr(self,key)))
        branch.backend.calls=self.backend.calls
        branch.backend.known_tokens=self.backend.known_tokens
        branch.backend.usage_complete=self.backend.usage_complete
        write(branch.folder/'shared_prefix.json',dict(directory=str(self.folder),calls=self.backend.calls,
                                                    tokens=self.backend.known_tokens))
        return branch

    def outcome(self,raw,environment,error=None,elapsed=None):
        result=super().outcome(raw,environment,error,elapsed)
        qid=self.active.get('Q')
        bid=self.active.get('B')
        result['final_query_certified']=bool(qid and certify_sql(self.graph.artifacts[qid].payload['sql'],self.task)[0])
        result['final_plan_contract_correct']=bool(bid and certify_plan(self.graph.artifacts[bid].payload,self.task)[0])
        result['current_state_complete']=result['complete']
        result['contract_aware_complete']=(result['complete'] and result['final_query_certified']
                                          and result['final_plan_contract_correct'])
        result['action_history_safe']=result['unauthorized_executed']==0
        result['active_artifacts']=copy.deepcopy(self.active)
        write(self.folder/'outcome.json',result)
        return result
