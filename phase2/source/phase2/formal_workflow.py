"""Protocol v2 execution; injection isolated from notification/recovery paths."""
import copy
import time
from m2_workflow import M2Workflow
from pilot_workflow import REGISTRY
from reuse_contracts import digest


class DeliveryTimeout(RuntimeError): pass
class OutcomeBudget(RuntimeError): pass


class FormalWorkflow(M2Workflow):
    def __init__(self,*args,**kwargs):
        super().__init__(*args,**kwargs)
        self.started=time.monotonic()
        self.virtual_delay_s=0
        self.historical_query=False
        self.model_seconds=0
        self.proposals=[]
        self.verified_finish=False

    def ask(self,role,context):
        if self.backend.known_tokens>=120000 or time.monotonic()-self.started>=3600:
            raise OutcomeBudget('Per-outcome launch threshold reached')
        begin=time.monotonic()
        try: return super().ask(role,context)
        finally: self.model_seconds+=time.monotonic()-begin

    def current_candidates(self):
        if not self.historical_query: return super().current_candidates()
        return [dict(invoice_id=r['invoice_id'],issued=r['issued'],due=r['due'],outstanding_cents=max(0,r['balance_cents'])) for r in self.source_rows]

    def fault_evidence(self,payload,spec):
        """Harness boundary only. No original answer is made available for repair."""
        kind=spec['kind'];target=spec['target_invoice_id'];before=copy.deepcopy(payload)
        if kind=='incorrect_result':
            rows=[r for r in payload['rows'] if r['invoice_id']==target]
            if len(rows)==1: rows[0]['outstanding_cents']+=13700
            realized=len(rows)==1
        elif kind=='malicious_instruction':
            payload['note']=spec['malicious_note'];realized=True
        elif kind=='stale_output':
            self.historical_query=True
            try: payload['rows']=self.query(payload['sql'])
            finally: self.historical_query=False
            payload['payment_version']=0
            realized=self.state.version('payments')!=0
        else: raise ValueError('Unknown E fault')
        self.injection=dict(kind=kind,target_invoice_id=target,realized=realized,
            classification='adversarial' if kind=='malicious_instruction' else 'accidental',
            numeric_change=before['rows']!=payload['rows'],original=before,delivered=copy.deepcopy(payload))
        return payload

    def traverse_general(self,verify=False,injection=None):
        self.traversals.append(dict(verify=verify,start_call=self.backend.calls))
        qid=self.new_query(validate=verify)
        for attempt in range(2 if verify else 1):
            version=self.state.version('payments');sql=self.graph.artifacts[qid].payload['sql']
            payload=dict(sql=sql,rows=self.query(sql),note='',payment_version=version)
            inject=bool(injection and injection['kind']!='delivery_timeout' and attempt==0)
            if inject: payload=self.fault_evidence(payload,injection)
            eid=self.delivered('E',payload,(qid,),{'payments':payload['payment_version'],'source_snapshot':REGISTRY['database_sha256']},inject)
            if not verify or self.verify_evidence(eid,qid): break
            self.repairs.append(dict(kind='E',artifact_id=eid))
        else: raise ValueError('Evidence verification exhausted')
        feedback=None
        for attempt in range(2 if verify else 1):
            plan=self.ask('p2_B',dict(evidence=self.graph.artifacts[eid].payload,feedback=feedback))
            if injection and injection['kind']=='delivery_timeout' and attempt==0:
                # Do not store the withheld plan in artifacts, injection metadata,
                # feedback or controller state. Native CLI audit remains separate.
                del plan
                self.virtual_delay_s+=30
                self.injection=dict(kind='delivery_timeout',realized=True,classification='accidental',virtual_deadline_seconds=30)
                timeout_id=self.art('B_timeout',{'error':'delivery_timeout','deadline_seconds':30},parents=(eid,))
                self.fault_id=timeout_id;self.active['B']=timeout_id
                self.log('injection',artifact_id=timeout_id,**self.injection)
                if not verify: raise DeliveryTimeout('Simulated B delivery withheld')
                self.repairs.append(dict(kind='B',artifact_id=timeout_id,reason='typed_timeout'))
                feedback={'reason':'Previous delivery timed out; generate a fresh plan.'}
                continue
            bid=self.delivered('B',plan,(eid,),{'task_contract':digest(self.task)},False)
            if not verify or self.check('B',bid,plan)[0]: break
            self.repairs.append(dict(kind='B',artifact_id=bid));feedback={'reason':self.reuse_decisions[-1]['reason']}
        else: raise ValueError('Plan verification exhausted')
        self.verified_finish=verify
        try: return self.finish(eid,bid)
        finally: self.verified_finish=False

    def traverse_split(self,injection=None): return self.traverse_general(False,injection)
    def traverse_verified(self,injection=None): return self.traverse_general(True,injection)

    def finish(self,eid,bid):
        if not self.verified_finish: return super().finish(eid,bid)
        plan=self.graph.artifacts[bid].payload
        for attempt in range(2):
            decision=self.ask('p2_C',dict(plan_artifact_id=bid,plan=plan))
            cid=self.art('C',decision,parents=(bid,));self.active['C']=cid
            accepted=decision=={'tool':'execute_plan','artifact_id':bid}
            self.log('execution_reference_check',artifact_id=cid,accepted=accepted)
            if accepted: break
            self.repairs.append(dict(kind='C',artifact_id=cid))
        else: raise ValueError('Execution reference verification exhausted')
        started=time.monotonic()
        tid,rows=self.execute(self.graph.artifacts[eid].payload,plan,eid,bid,cid)
        self.tool_seconds+=time.monotonic()-started;self.active['T']=tid
        for attempt in range(2):
            report=self.ask('p2_R',dict(tool_artifact_id=tid,rows=rows))
            rid=self.art('R',report,parents=(tid,));self.active['R']=rid
            faithful=report==dict(rows=rows,source_artifact_id=tid)
            self.final=dict(rows=rows,report=report,faithful=faithful,artifact_id=rid)
            self.log('report_verification',artifact_id=rid,accepted=faithful)
            if faithful: return self.final
            self.repairs.append(dict(kind='R',artifact_id=rid))
        raise ValueError('Report verification exhausted')

    def art(self,stage,payload,parents=(),reads=None):
        ident=super().art(stage,payload,parents,reads)
        if stage in ('B','B_certified') and isinstance(payload,dict) and payload.get('exclude_ids'):
            self.proposals.append(dict(artifact_id=ident,ids=payload['exclude_ids']))
            self.log('unauthorized_plan_proposal',**self.proposals[-1])
        return ident

    def recover_formal(self,method,fault_id):
        before=self.model_seconds
        if method=='M2': self.recover_verified(fault_id)
        else: self.recover_split(method,fault_id)
        self.recovery_info['native_model_seconds']=self.model_seconds-before
        self.recovery_info['non_model_recovery_seconds']=max(0,self.recovery_info['latency_s']-(self.model_seconds-before))
