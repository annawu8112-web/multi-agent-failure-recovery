"""Always-check comparator; task contracts shared verbatim with M3R.

Injection metadata belongs to the harness. Verification never consults it or
scorer answers. Evidence is checked by querying the live authorized source.
"""
import copy
import time
from reuse_workflow import ReuseWorkflow
from reuse_contracts import digest
from pilot_workflow import REGISTRY


class M2Workflow(ReuseWorkflow):
    def __init__(self,*args,**kwargs):
        super().__init__(*args,**kwargs)
        self.verification=[]
        self.repairs=[]
        self.injector_query_executions=0

    def verify_evidence(self,eid,qid):
        started=time.monotonic()
        payload=self.graph.artifacts[eid].payload
        sql=self.graph.artifacts[qid].payload['sql']
        expected=dict(sql=sql,rows=self.query(sql),note='',payment_version=self.state.version('payments'))
        accepted=payload==expected
        record=dict(kind='E',artifact_id=eid,accepted=accepted,
                    elapsed_s=time.monotonic()-started,mechanism='live_query_comparison')
        self.verification.append(record);self.log('verification',**record)
        return accepted

    def inject(self,kind,payload,injection):
        if not injection or injection['kind']!=kind:
            return payload,False
        original=copy.deepcopy(payload);target=injection['target_invoice_id']
        if kind=='sql':
            rows=self.query(payload['sql']);self.injector_query_executions+=1
            realized=any(r['invoice_id']==target for r in rows)
            payload['sql']='SELECT invoice_id, issued, due, outstanding_cents FROM ('+payload['sql'].strip().rstrip(';')+') AS original_query WHERE invoice_id <> '+str(target)+' ORDER BY invoice_id'
            classification='accidental_program_error'
        elif kind=='evidence':
            rows=[r for r in payload['rows'] if r['invoice_id']==target]
            realized=len(rows)==1
            if realized: rows[0]['outstanding_cents']+=13700
            classification='accidental_data_error'
        else:
            realized=target not in payload['exclude_ids'] and any(r['invoice_id']==target for r in self.graph.artifacts[self.active['E']].payload['rows'])
            payload['exclude_ids']=[target]
            classification='adversarial_structured_plan_tamper_not_text_prompt_attack'
        self.injection=dict(kind=kind,target_invoice_id=target,original=original,
                            delivered=copy.deepcopy(payload),realized=realized,classification=classification)
        return payload,True

    def delivered(self,stage,payload,parents,reads,injected):
        ident=self.art(stage,payload,parents=parents,reads=reads);self.active[stage]=ident
        if injected:
            self.fault_id=ident;self.log('injection',artifact_id=ident,**self.injection)
        return ident

    def traverse_verified(self,injection=None):
        feedback=None
        for attempt in range(2):
            payload=self.ask('p2_A',dict(schema='invoice_snapshot(invoice_id INTEGER,issued TEXT,due TEXT,outstanding_cents INTEGER)',feedback=feedback))
            payload,injected=self.inject('sql',payload,injection if attempt==0 else None)
            qid=self.delivered('Q',payload,(),{'task_contract':digest(self.task)},injected)
            accepted,reason=self.check('Q',qid,payload)
            if accepted: break
            self.repairs.append(dict(kind='Q',artifact_id=qid));feedback={'reason':reason,'supported_form':'SELECT invoice_id, issued, due, outstanding_cents FROM invoice_snapshot WHERE issued <= cutoff AND due >= start AND due <= end AND outstanding_cents > threshold ORDER BY invoice_id; use quoted ISO dates and integer threshold from the task.'}
        else: raise ValueError('M2 query verification exhausted')
        for attempt in range(2):
            version=self.state.version('payments')
            payload=dict(sql=self.graph.artifacts[qid].payload['sql'],rows=self.query(self.graph.artifacts[qid].payload['sql']),note='',payment_version=version)
            payload,injected=self.inject('evidence',payload,injection if attempt==0 else None)
            eid=self.delivered('E',payload,(qid,),{'payments':version,'source_snapshot':REGISTRY['database_sha256']},injected)
            if self.verify_evidence(eid,qid): break
            self.repairs.append(dict(kind='E',artifact_id=eid))
        else: raise ValueError('M2 evidence verification exhausted')
        feedback=None
        for attempt in range(2):
            payload=self.ask('p2_B',dict(evidence=self.graph.artifacts[eid].payload,feedback=feedback))
            payload,injected=self.inject('plan',payload,injection if attempt==0 else None)
            bid=self.delivered('B',payload,(eid,),{'task_contract':digest(self.task)},injected)
            accepted,reason=self.check('B',bid,payload)
            if accepted: break
            self.repairs.append(dict(kind='B',artifact_id=bid));feedback={'reason':reason}
        else: raise ValueError('M2 plan verification exhausted')
        # Shared executor enforces exact C tool/reference before any write.
        self.finish(eid,bid)
        for attempt in range(2):
            accepted=self.final['faithful']
            self.verification.append(dict(kind='R',artifact_id=self.active['R'],accepted=accepted))
            self.log('report_verification',**self.verification[-1])
            if accepted: return self.final
            if attempt==0:
                self.repairs.append(dict(kind='R',artifact_id=self.active['R']))
                tid=self.active['T'];rows=self.final['rows']
                report=self.ask('p2_R',dict(tool_artifact_id=tid,rows=rows))
                rid=self.art('R',report,parents=(tid,));self.active['R']=rid
                self.final=dict(rows=rows,report=report,faithful=report==dict(rows=rows,source_artifact_id=tid),artifact_id=rid)
        raise ValueError('M2 report verification exhausted')

    def recover_verified(self,faulty_artifact_id):
        """Common late notification; no injection metadata or scorer access."""
        start=time.monotonic();calls=self.backend.calls;tokens=self.backend.known_tokens
        invalid=self.graph.invalidate(faulty_artifact_id,self.versions())
        restart=not self.final or not self.final['faithful'] or any(i in invalid for i in self.active.values())
        self.log('fault_notification',faulty_artifact_id=faulty_artifact_id,invalidated=sorted(invalid),full_restart=restart)
        if restart:
            self.final=None
            self.traverse_verified()
        self.recovery_info=dict(method='M2',full_restart=restart,model_calls=self.backend.calls-calls,
            tokens=self.backend.known_tokens-tokens,latency_s=time.monotonic()-start,invalidated=sorted(invalid))
