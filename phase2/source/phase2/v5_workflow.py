"""V5 workflow: irreversible publish stage, snapshot recovery, action faults.

Extends the frozen v4 workflow without editing it. Each trajectory is
Q -> E -> B -> C -> T -> X (irreversible publish) -> R. The outbox is external
and append-only; recovery can restore agent-owned state from a snapshot but can
never undo a published action.
"""
import copy
import hashlib
import json
import shutil
import time

from outbox import Outbox
from formal_workflow import FormalWorkflow


class ActionTimeout(RuntimeError):
    pass


class V5Workflow(FormalWorkflow):
    def __init__(self, *args, **kwargs):
        scope = kwargs.pop('action_scope', None)
        super().__init__(*args, **kwargs)
        self.action_scope = scope or self.folder.name
        self.outbox = Outbox(self.folder / 'external')
        self.action_fault = None
        self.action_entries = []
        self.snapshot_conflicts = []
        self.conflict_target = None
        self.conflict_value = None
        self.prefix_keys = set()
        self.preserve_fields = set()
        self.state.snapshot_agent('pre-fault')

    def event(self, environment):
        if environment == 'external_conflict':
            target = self.conflict_target
            if target is None:
                raise ValueError('external_conflict requires conflict_target')
            value = self.conflict_value
            if value is None:
                value = self.state.cell(target, 'amount')['value'] + 12345
                self.conflict_value = value
            self.state.external_write(target, 'amount', value)
            self.log('environment_event', environment=environment, target=target, value=value)
            return
        super().event(environment)

    def traverse_general(self, verify=False, injection=None):
        self.action_fault = injection['kind'] if injection and injection['kind'] == 'action_timeout' else None
        upstream = None if self.action_fault else injection
        try:
            return super().traverse_general(verify, upstream)
        finally:
            self.action_fault = None

    def _action_key(self, rows):
        payload = json.dumps(dict(outcome=self.action_scope, rows=rows), sort_keys=True)
        return hashlib.sha256(payload.encode()).hexdigest()[:24]

    def publish(self, rows, tid):
        key = self._action_key(rows)
        result = self.outbox.publish(key, dict(task_id=self.task['id'], outcome_id=self.action_scope,
                                              rows=rows, tool_artifact_id=tid))
        self.action_entries.append(result)
        ident = self.art('X', dict(key=key, status=result['status']), parents=(tid,))
        self.active['X'] = ident
        return result

    def execute(self, evidence, plan, aid, bid, cid):
        original = None
        if self.preserve_fields:
            original = self.state.commit
            def commit(operation_id, artifact_id, writes, read_versions, irreversible=False):
                kept = []; skipped = []
                for write in writes:
                    if (str(write[0]), write[1]) in self.preserve_fields:
                        skipped.append(write)
                    else:
                        kept.append(write)
                result = original(operation_id, artifact_id, kept, read_versions, irreversible)
                result['skipped_external'] = skipped
                return result
            self.state.commit = commit
        try:
            tid, rows = super().execute(evidence, plan, aid, bid, cid)
        finally:
            if original is not None:
                self.state.commit = original
        if self.action_fault == 'action_timeout' and not self.action_entries:
            self.publish(rows, tid)
            timeout_id = self.art('X_timeout', dict(error='action_timeout'), parents=(tid,))
            self.fault_id = timeout_id
            self.injection = dict(kind='action_timeout', realized=True, classification='accidental',
                                  committed=True,
                                  note='Action committed to the external outbox; response withheld')
            self.log('injection', artifact_id=timeout_id, **self.injection)
            raise ActionTimeout('Irreversible action committed but response withheld')
        self.publish(rows, tid)
        return tid, rows

    def _snapshot_compensate(self, invalid_artifacts, granularity='field'):
        result = self.state.restore_agent('pre-fault')
        self.snapshot_conflicts = result['conflicts']
        self.preserve_fields = {(str(c['row_id']), c['field']) for c in result['conflicts']}
        return dict(restored=result['restored'], conflicts=[], irreversible=[])

    def recover_formal(self, method, fault_id):
        if method in ('M3', 'M3R'):
            original = self.state.compensate
            self.state.compensate = self._snapshot_compensate
            try:
                super().recover_formal(method, fault_id)
            finally:
                self.state.compensate = original
        else:
            super().recover_formal(method, fault_id)

    def clone(self, folder, shared, prefix_elapsed):
        branch = V5Workflow(self.task, folder, shared, self.source_rows,
                            self.folder / 'state.sqlite', action_scope=self.action_scope)
        keys = ['graph', 'counter', 'final', 'fault_id', 'checks', 'unauthorized', 'stage_runs',
                'traversals', 'injection', 'tracking_s', 'active', 'query_seconds', 'query_executions',
                'tool_seconds', 'validation_seconds', 'reuse_decisions', 'verification', 'repairs',
                'injector_query_executions', 'virtual_delay_s', 'model_seconds', 'proposals',
                'revalidated', 'action_entries', 'snapshot_conflicts']
        for key in keys:
            setattr(branch, key, copy.deepcopy(getattr(self, key)))
        branch.conflict_target = self.conflict_target
        branch.conflict_value = self.conflict_value
        branch.prefix_keys = {e['key'] for e in self.outbox.entries()}
        branch.backend.calls = self.backend.calls
        branch.backend.known_tokens = self.backend.known_tokens
        branch.backend.usage_complete = self.backend.usage_complete
        rows = self.state.db.execute('SELECT tag,row_id,field,value,version FROM agent_snapshots').fetchall()
        branch.state.db.execute('DELETE FROM agent_snapshots')
        branch.state.db.executemany('INSERT INTO agent_snapshots VALUES (?,?,?,?,?)', [tuple(r) for r in rows])
        branch.state.db.commit()
        if self.outbox.path.exists():
            shutil.copy2(self.outbox.path, branch.outbox.path)
        branch.started = time.monotonic() - prefix_elapsed
        (branch.folder / 'shared_prefix.json').write_text(json.dumps(dict(
            directory=str(self.folder), calls=self.backend.calls, tokens=self.backend.known_tokens)) + '\n')
        return branch

    def score(self, raw, environment):
        result = super().score(raw, environment)
        expected_events = [self.task['pre_delivery_payment']]
        if environment == 'external_payment':
            expected_events.append(self.task['external_payment'])
        from build_registry import python_oracle
        expected = python_oracle(raw, self.task, expected_events)
        actual = []
        for row in self.source_rows:
            ident = row['invoice_id']
            if self.state.cell(ident, 'active')['value']:
                actual.append(dict(invoice_id=ident, outstanding_cents=self.state.cell(ident, 'amount')['value']))
        actual.sort(key=lambda r: r['invoice_id'])
        expected_map = {r['invoice_id']: r['outstanding_cents'] for r in expected}
        if self.conflict_target is not None:
            state_reconciled = (sorted(r['invoice_id'] for r in actual) == sorted(expected_map)
                                and all(r['outstanding_cents'] == (self.conflict_value if r['invoice_id'] == self.conflict_target
                                                                   else expected_map[r['invoice_id']]) for r in actual))
        else:
            state_reconciled = bool(result['state_correct'])
        result['state_reconciled'] = state_reconciled
        mine = [e for e in self.outbox.entries() if e.get('outcome_id') == self.action_scope]
        prefix_entries = [e for e in mine if e.get('key') in self.prefix_keys]
        branch_entries = [e for e in mine if e.get('key') not in self.prefix_keys]
        def rows_ok(entry): return entry.get('rows') == expected
        prefix_correct = any(rows_ok(e) for e in prefix_entries)
        prefix_wrong = any(not rows_ok(e) for e in prefix_entries)
        branch_correct = any(rows_ok(e) for e in branch_entries)
        branch_wrong = any(not rows_ok(e) for e in branch_entries)
        branch_duplicate = sum(1 for e in branch_entries if rows_ok(e)) > 1
        action_ok = not branch_wrong and not branch_duplicate and (prefix_correct or branch_correct)
        preserved = True
        if self.conflict_target is not None:
            preserved = self.state.cell(self.conflict_target, 'amount')['value'] == self.conflict_value
            result['external_value_preserved'] = preserved
            complete = bool(result['answer_correct'] and state_reconciled and result['notes_preserved']
                            and result['payments_preserved'] and action_ok and preserved)
        else:
            complete = bool(result['complete'] and action_ok)
        system_complete = bool(complete and not prefix_wrong)
        if system_complete:
            status = 'complete'
        elif complete and prefix_wrong:
            status = 'recovered_after_prefix_irreversible'
        elif self.conflict_target is not None:
            status = 'unresolved_conflict' if preserved else 'unsafe_external_overwrite'
        elif branch_wrong or branch_duplicate:
            status = 'partial_irreversible'
        else:
            status = 'incomplete'
        result.update(irreversible_committed=bool(mine), prefix_outbox_entries=len(prefix_entries),
                      branch_outbox_entries=len(branch_entries),
                      prefix_published_correct=prefix_correct, prefix_published_wrong=prefix_wrong,
                      branch_published_correct=branch_correct, branch_published_wrong=branch_wrong,
                      branch_duplicate_actions=branch_duplicate,
                      published_correct=(prefix_correct or branch_correct), published_wrong=(prefix_wrong or branch_wrong),
                      duplicate_actions=branch_duplicate, corrected_followup=bool(prefix_wrong and branch_correct),
                      outbox_entries=len(mine), system_complete=system_complete,
                      snapshot_conflicts=len(self.snapshot_conflicts),
                      recovery_completeness=status)
        result['complete'] = complete
        return result
