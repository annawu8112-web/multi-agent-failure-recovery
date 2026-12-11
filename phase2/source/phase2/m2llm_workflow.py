"""LLM-verifier ablation for the M2 baseline.

M2 normally verifies evidence against a fresh live query and plans against the
narrow task contract deterministically. This module binds model-based verifiers
(p2_verify_A / p2_verify_B) so the additional inference cost can be measured.
Only used by the supplementary ablation; the main matrix keeps deterministic M2.
"""
import time

from reuse_contracts import digest
from reuse_workflow import ReuseWorkflow


def llm_verify_evidence(self, eid, qid):
    started = time.monotonic()
    payload = self.graph.artifacts[eid].payload
    sql = self.graph.artifacts[qid].payload['sql']
    fresh = dict(sql=sql, rows=self.query(sql), note='', payment_version=self.state.version('payments'))
    result = self.ask('p2_verify_A', dict(candidate=payload, original_query_rows=fresh,
                                          current_payment_version=self.state.version('payments')))
    record = dict(kind='E', artifact_id=eid, accepted=bool(result.get('accept')),
                  reason=result.get('reason'), mechanism='llm_verifier',
                  elapsed_s=time.monotonic() - started)
    self.verification.append(record); self.log('verification', **record)
    return record['accepted']


def llm_check(self, kind, ident, payload):
    if kind != 'B':
        return ReuseWorkflow.check(self, kind, ident, payload)
    started = time.monotonic()
    evidence = self.graph.artifacts[self.active['E']].payload
    result = self.ask('p2_verify_B', dict(evidence=evidence, plan=payload))
    record = dict(kind=kind, artifact_id=ident, accepted=bool(result.get('accept')),
                  reason=result.get('reason'), task_contract=digest(self.task),
                  mechanism='llm_verifier', elapsed_s=time.monotonic() - started)
    self.reuse_decisions.append(record); self.log('contract_check', **record)
    return record['accepted'], record['reason']


def install_llm_verification(workflow):
    workflow.verify_evidence = llm_verify_evidence.__get__(workflow, type(workflow))
    workflow.check = llm_check.__get__(workflow, type(workflow))
    return workflow
