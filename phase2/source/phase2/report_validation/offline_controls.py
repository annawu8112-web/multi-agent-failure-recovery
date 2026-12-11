"""Offline component controls and paired graph-bookkeeping benchmark; no inference.

These are post-experiment software checks, not new LLM outcomes or an
independent provenance audit. The benchmark isolates in-memory graph operations
and log serialization, excluding disk, contracts, snapshots and model calls.
"""
import argparse
import copy
import hashlib
import json
import platform
import sqlite3
import statistics
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'phase2'))
from recovery import Artifact, DependencyGraph, StateStore, Conflict
from reuse_contracts import digest, expected_plan, certify_plan


def controls():
    tasks = json.loads((ROOT/'phase2/protocol_v6_supplement/tasks.json').read_text())['tasks']
    results = []
    for task in tasks:
        def record(name, passed):
            results.append(dict(task=task['id'], check=name, passed=bool(passed)))
        versions = {'task_contract':digest(task), 'payments':1}
        def graph():
            g = DependencyGraph()
            g.add(Artifact('Q', reads={'task_contract':digest(task)}))
            g.add(Artifact('E', ('Q',), {'payments':1}))
            g.add(Artifact('B', ('E',), {'task_contract':digest(task)}, expected_plan(task)))
            g.add(Artifact('C', ('B',)))
            g.add(Artifact('independent'))
            return g
        g = graph()
        record('unchanged_positive_control', g.reusable(versions)=={'Q','E','B','C','independent'})
        g = graph(); changed = {**versions, 'payments':2}
        record('stale_payment_excludes_descendants', g.reusable(changed)=={'Q','independent'})
        g = graph(); g.invalidate('E', versions)
        record('invalid_parent_excludes_descendants', g.reusable(versions)=={'Q','independent'})
        g = graph(); g.invalidate('B', versions)
        record('direct_fault_excluded_from_graph_reuse', g.reusable(versions)=={'Q','E','independent'})
        changed_task = {**task, 'minimum_outstanding_cents':task['minimum_outstanding_cents']+1}
        g = graph(); changed = {**versions, 'task_contract':digest(changed_task)}
        record('changed_task_rejects_old_query_and_plan', g.reusable(changed)=={'independent'} and not certify_plan(expected_plan(task),changed_task)[0])
        state = StateStore()
        try:
            state.seed('i','amount',100,'agent'); state.seed('i','note','human','external')
            state.snapshot_agent('before'); state.commit('agent','B',[('i','amount',200)],{})
            state.external_write('i','amount',300)
            r = state.restore_agent('before')
            record('snapshot_preserves_external_writer', state.cell('i','amount')['value']==300 and len(r['conflicts'])==1)
            rejected = False
            try: state.commit('bad','B',[('i','note','changed')],{})
            except PermissionError: rejected = True
            record('agent_cannot_write_external_owned_field', rejected and state.cell('i','note')['value']=='human')
        finally: state.close()
    return dict(n=len(results), passed=sum(r['passed'] for r in results), checks=results,
                scope='runtime component regression controls; not full controller or independent provenance audit')


def selected_prefixes():
    formal = ROOT/'phase2/results/v5_formal_20261209T234434Z'
    retry = ROOT/'phase2/results/v5_retry_20261210T072953Z'
    chosen = {}
    for base in (formal,retry):
        for p in sorted(base.glob('*/M3R/outcome.json')):
            r = json.loads(p.read_text())
            chosen[r['case_id']] = p.parent.parent/'prefix/trace.jsonl'
    cases = []
    for key,path in sorted(chosen.items()):
        events = [json.loads(x) for x in path.read_text().splitlines() if x.strip()]
        artifacts = [e for e in events if e.get('event')=='artifact']
        assert artifacts, path
        cases.append((key, artifacts, str(path.relative_to(ROOT)), hashlib.sha256(path.read_bytes()).hexdigest()))
    assert len(cases)==320, len(cases)
    return cases


def replay(events, tracked):
    start = time.perf_counter_ns()
    g = DependencyGraph() if tracked else {}
    serialized = []
    for e in events:
        if tracked:
            # Same two payload copies used by Workflow.art and DependencyGraph.add.
            g.add(Artifact(e['id'],tuple(e.get('parents',[])),e.get('reads',{}),copy.deepcopy(e['payload'])))
            log = e
        else:
            g[e['id']] = copy.deepcopy(e['payload'])
            log = {k:v for k,v in e.items() if k not in ('parents','reads')}
        serialized.append(json.dumps(log)+'\n')
    if tracked:
        current = {}
        for e in events: current.update(e.get('reads',{}))
        g.invalidate(events[min(1,len(events)-1)]['id'],current)
        g.reusable(current)
    elapsed = time.perf_counter_ns()-start
    return elapsed, sum(len(s.encode()) for s in serialized)


def benchmark(rounds):
    cases = selected_prefixes()
    # Unmeasured warm-up; paired order alternates across cases and rounds.
    for _,events,_,_ in cases: replay(events,False); replay(events,True)
    samples = []; sizes = []
    for round_id in range(rounds):
        plain = []; tracked = []
        for i,(_,events,_,_) in enumerate(cases):
            order = (False,True) if (round_id+i)%2==0 else (True,False)
            values = {mode:replay(events,mode) for mode in order}
            plain.append(values[False][0]); tracked.append(values[True][0])
            if round_id==0: sizes.append((values[False][1],values[True][1]))
        samples.append(dict(round=round_id+1, plain_ms=statistics.mean(plain)/1e6,
                            tracked_ms=statistics.mean(tracked)/1e6,
                            incremental_ms=statistics.mean([b-a for a,b in zip(plain,tracked)])/1e6))
    deltas = [s['incremental_ms'] for s in samples]
    return dict(prefixes=len(cases), rounds=rounds, samples=samples,
        incremental_ms_median=statistics.median(deltas), incremental_ms_min=min(deltas),incremental_ms_max=max(deltas),
        payload_log_bytes_mean=statistics.mean(a for a,b in sizes), tracked_log_bytes_mean=statistics.mean(b for a,b in sizes),
        extra_metadata_bytes_mean=statistics.mean(b-a for a,b in sizes),
        scope='in-memory artifact storage, JSON serialization, one invalidation and reusable-set calculation; excludes disk I/O, contracts, snapshots, cloning, inference and end-to-end recovery',
        traces=[dict(case=k,path=p,sha256=h) for k,_,p,h in cases])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--rounds',type=int,default=7)
    args = parser.parse_args()
    out = dict(recorded_utc=datetime.now(timezone.utc).isoformat(),
        environment=dict(python=platform.python_version(),sqlite=sqlite3.sqlite_version,os=platform.platform(),machine=platform.machine(),
            notice='post-experiment offline validation host; not historical inference-run metadata'),
        controls=controls(),benchmark=benchmark(args.rounds))
    assert out['controls']['n']==out['controls']['passed']
    args.output.parent.mkdir(parents=True,exist_ok=True)
    args.output.write_text(json.dumps(out,indent=2)+'\n')
    print(json.dumps({**out['environment'],'checks':out['controls']['n'], 'benchmark':{k:v for k,v in out['benchmark'].items() if k not in ('traces','samples')}},indent=2))

if __name__=='__main__': main()
