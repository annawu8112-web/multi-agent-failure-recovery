"""Supplement A/B workflows: shared guard, prefix replay, always-verify.

This module does not edit the frozen v5 workflow.  A uses an existing v5 prefix
without replaying it through the model.  B starts independent trajectories so
pre-verification can actually prevent the injected artifact from being used.
"""
import copy
import hashlib
import json
import re
import shutil
import sqlite3
import time
from pathlib import Path

from recovery import Artifact
from v5_workflow import V5Workflow


def _artifact_counter(ids):
    values = []
    for ident in ids:
        match = re.search(r'(\d+)$', ident)
        if match:
            values.append(int(match.group(1)))
    return max(values, default=0)


def _load_graph(trace_path):
    graph = None
    artifacts = []
    for line in Path(trace_path).read_text().splitlines():
        if not line.strip():
            continue
        event = json.loads(line)
        if event.get('event') == 'artifact':
            artifacts.append(event)
    if not artifacts:
        raise ValueError('Prefix trace has no artifacts')
    from recovery import DependencyGraph
    graph = DependencyGraph()
    active = {}
    for event in artifacts:
        graph.add(Artifact(event['id'], tuple(event.get('parents') or []),
                           event.get('reads') or {}, copy.deepcopy(event.get('payload'))))
        stage = event.get('stage')
        key = {'tool': 'T', 'B_certified': 'B'}.get(stage, stage)
        if key in ('Q', 'E', 'B', 'C', 'T', 'X', 'R'):
            active[key] = event['id']
    return graph, active


def _copy_snapshots(source_state, target_state):
    source = sqlite3.connect(str(source_state))
    rows = source.execute('SELECT tag,row_id,field,value,version FROM agent_snapshots').fetchall()
    source.close()
    target = target_state if isinstance(target_state, sqlite3.Connection) else sqlite3.connect(str(target_state))
    target.execute('DELETE FROM agent_snapshots')
    target.executemany('INSERT INTO agent_snapshots VALUES (?,?,?,?,?)', rows)
    target.commit()
    if target is not target_state:
        target.close()


def _external_fields(workflow):
    rows = workflow.state.db.execute(
        "SELECT row_id,field FROM cells WHERE owner='agent' AND last_writer='external'"
    ).fetchall()
    return {(str(r['row_id']), r['field']) for r in rows}


class GuardedWorkflow(V5Workflow):
    """V5 workflow with one shared state-protection layer for every method."""

    def __init__(self, *args, **kwargs):
        self.guard_enabled = kwargs.pop('guard_enabled', True)
        super().__init__(*args, **kwargs)
        self.guard_events = []

    def recover_formal(self, method, fault_id):
        if self.guard_enabled:
            fields = _external_fields(self)
            self.preserve_fields = fields
            self.guard_events.append(dict(method=method, preserved=sorted(fields),
                                           source='last_writer_external'))
            self.log('guard_applied', **self.guard_events[-1])
        return super().recover_formal(method, fault_id)

    def apply_event(self, environment):
        self.event(environment)

    def clone(self, folder, shared, prefix_elapsed):
        branch = super().clone(folder, shared, prefix_elapsed)
        branch.__class__ = GuardedWorkflow
        branch.guard_enabled = self.guard_enabled
        branch.guard_events = copy.deepcopy(self.guard_events)
        return branch


def load_guarded_prefix(case, source_dir, task, folder, shared, source_rows, row):
    """Load a frozen v5 prefix from disk without making a model call.

    The prefix's graph, active artifact map, outbox and agent snapshot are
    restored.  Its state database is copied, never mutated.
    """
    prefix_dir = Path(source_dir)
    state_path = prefix_dir / 'state.sqlite'
    if not state_path.exists():
        raise FileNotFoundError(state_path)
    workflow = GuardedWorkflow(task, folder, shared, source_rows,
                               state_path=state_path, action_scope=case['case_id'])
    _copy_snapshots(state_path, workflow.state.db)
    workflow.graph, workflow.active = _load_graph(prefix_dir / 'trace.jsonl')
    workflow.counter = _artifact_counter(workflow.graph.artifacts)
    workflow.final = None
    workflow.fault_id = row.get('fault_id')
    workflow.injection = copy.deepcopy(row.get('injection'))
    workflow.conflict_target = row.get('conflict_target')
    workflow.conflict_value = row.get('conflict_value')
    workflow.prefix_keys = {e.get('key') for e in _read_jsonl(prefix_dir / 'external' / 'outbox.jsonl')}
    workflow.action_entries = _read_jsonl(prefix_dir / 'external' / 'outbox.jsonl')
    if (prefix_dir / 'external' / 'outbox.jsonl').exists():
        shutil.copy2(prefix_dir / 'external' / 'outbox.jsonl', workflow.outbox.path)
    workflow.backend.calls = int(row.get('prefix_calls') or 0)
    workflow.backend.known_tokens = int(row.get('prefix_tokens') or 0)
    workflow.started = time.monotonic() - float(row.get('prefix_elapsed_s') or 0)
    return workflow


def _read_jsonl(path):
    path = Path(path)
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


class AlwaysVerifyWorkflow(GuardedWorkflow):
    """B1: verify from the initial Q/E/B and never use an unverified artifact."""

    def run_initial(self, injection):
        self.traverse_general(True, injection)

    def apply_event(self, environment):
        self.event(environment)


class B3Workflow(AlwaysVerifyWorkflow):
    """B3: initial verification plus M3R recovery, with a validity trigger.

    If the injected artifact was isolated/repaired by initial verification and
    the current final path is still valid, do not force a recomputation.  The
    trigger reads only the dependency graph and state versions, never a hidden
    correct payload or scorer answer.
    """

    def recover_formal(self, method, fault_id):
        if method == 'M3R':
            invalid = self.graph.invalidate(fault_id, self.versions())
            active_invalid = any(i in invalid for i in self.active.values())
            final_invalid = (self.final is None or
                             self.final.get('artifact_id') in invalid)
            if not active_invalid and not final_invalid:
                self.recovery_info = dict(method='B3', triggered=False,
                                          invalidated=sorted(invalid),
                                          reason='fault repaired and active path valid')
                self.log('recovery_skipped', **self.recovery_info)
                return
        return super().recover_formal(method, fault_id)


class NoPreVerifyWorkflow(GuardedWorkflow):
    """B2: no pre-verification; recover with certified reuse after notification."""

    def run_initial(self, injection):
        self.traverse_general(False, injection)

