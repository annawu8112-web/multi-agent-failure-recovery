"""Audit native usage and summarize real pilot results without inferring significance."""
import argparse
import csv
import json
from pathlib import Path


def summarize(clean, recovery, output):
    output.mkdir(parents=True,exist_ok=True)
    summaries=[json.loads((p/'summary.json').read_text()) for p in [clean,recovery]]
    usage=[]
    for directory,summary in zip([clean,recovery],summaries):
        native=[]
        unknown=0
        physical=0
        for p in directory.glob('**/cli/call-*/events.jsonl'):
            physical+=1
            events=[json.loads(s) for s in p.read_text().splitlines() if s.strip()]
            completed=[e['usage'] for e in events if e.get('type')=='turn.completed']
            if len(completed)>1:
                raise ValueError(f'Repeated usage: {p}')
            unknown+=not completed
            native.extend(completed)
        totals={k:sum(u.get(k,0) for u in native) for k in ['input_tokens','output_tokens','cached_input_tokens']}
        recorded=summary['physical_usage']
        assert physical==recorded['cli_invocations']
        assert all(totals[k]==recorded[k] for k in totals)
        assert recorded['unknown_usage_invocations']==unknown
        usage.append(dict(phase=summary['phase'],calls=physical,unknown_usage_calls=unknown,**totals,
                          total_tokens=totals['input_tokens']+totals['output_tokens'],elapsed_s=summary['elapsed_s']))
    propagation=[]
    for folder in sorted(recovery.glob('*/shared_prefix')):
        trace=[json.loads(line) for line in (folder/'trace.jsonl').read_text().splitlines()]
        injection=next((e for e in trace if e['event']=='injection'),None)
        if not injection or not injection.get('realized'):
            propagation.append(dict(environment=folder.parent.name,realized=False,propagated=False,
                                    reason='No realized injection in saved trace'))
            continue
        target=injection['target_invoice_id']
        def value(rows):
            matches=[r['outstanding_cents'] for r in rows if r['invoice_id']==target]
            return matches[0] if len(matches)==1 else None
        corrupted=value(injection['delivered']['rows'])
        original=value(injection['original']['rows'])
        tool=next((e for e in trace if e['event']=='artifact' and e['stage']=='tool'),None)
        report=next((e for e in trace if e['event']=='artifact' and e['stage']=='R'),None)
        tool_value=value(tool['payload']['rows']) if tool else None
        report_value=value(report['payload']['rows']) if report else None
        propagated=(original!=corrupted and tool_value==corrupted and report_value==corrupted)
        propagation.append(dict(environment=folder.parent.name,realized=injection['realized'],
            original_value=original,delivered_value=corrupted,tool_value=tool_value,
            report_value=report_value,propagated=propagated))
    records=[]
    for summary in summaries:
        for r in summary['results']:
            rr=r.get('recovery') or {}
            records.append(dict(phase=summary['phase'],case=r['case'],task_id=r['task_id'],method=r['method'],
                environment=r['environment'],complete=r['complete'],answer_correct=r['answer_correct'],
                state_correct=r['state_correct'],notes_preserved=r['notes_preserved'],payments_preserved=r['payments_preserved'],
                logical_model_calls=r['logical_model_calls'],logical_tokens=r['logical_tokens'],
                recovery_model_calls=rr.get('model_calls',0),recovery_tokens=rr.get('tokens',0),
                retained_active_model_artifacts=len(rr.get('retained_artifacts',[])),
                recovered_effects=len((rr.get('compensation') or {}).get('restored',[])),
                initial_answer_correct=(r.get('initial_score') or {}).get('answer_correct'),
                injection_realized=(r.get('injection') or {}).get('realized'),
                unauthorized_executed=r['unauthorized_executed'],error=r['error']))
    with (output/'outcomes.csv').open('w',newline='') as f:
        w=csv.DictWriter(f,fieldnames=list(records[0]));w.writeheader();w.writerows(records)
    combined=dict(scope='Development pilot; no formal outcomes',usage=usage,
        total_physical_model_calls=sum(u['calls'] for u in usage),total_tokens=sum(u['total_tokens'] for u in usage),
        total_cached_input_tokens=sum(u['cached_input_tokens'] for u in usage),
        unknown_usage_calls=sum(u['unknown_usage_calls'] for u in usage),
        total_tokens_is_lower_bound=any(u['unknown_usage_calls'] for u in usage),
        total_runner_wall_seconds=sum(u['elapsed_s'] for u in usage),
        completed=len(records),complete=sum(r['complete'] for r in records),native_usage_crosscheck_passed=True,
        results=records,propagation=propagation)
    combined['slowest_calls']=sorted([
        dict(phase=s['phase'],call_id=c['call_id'],role=c['role'],latency_s=c['latency_s'])
        for s in summaries for c in s['physical_usage']['calls']],
        key=lambda c:c['latency_s'],reverse=True)[:5]
    (output/'summary.json').write_text(json.dumps(combined,indent=2)+'\n')
    lines=['Phase 2 development pilot -- actual model results','',
        f"Clean tasks: {summaries[0]['correct']}/{summaries[0]['completed']}",
        f"Recovery outcomes: {summaries[1]['correct']}/{summaries[1]['completed']}",
        f"Physical model calls: {combined['total_physical_model_calls']}",
        f"Input + output tokens: {combined['total_tokens']} (cached input already included)",
        f"Unknown-usage calls: {combined['unknown_usage_calls']}; total is a lower bound: {combined['total_tokens_is_lower_bound']}",
        f"Native usage cross-check: passed",'',
        'environment | method | initial answer correct | recovered | logical calls | recovery calls | logical tokens']
    for r in records:
        if r['phase']=='recovery':
            lines.append(' | '.join(str(r[k]) for k in ['environment','method','initial_answer_correct','complete','logical_model_calls','recovery_model_calls','logical_tokens']))
    lines += ['',
        f'Fault propagation confirmed in {sum(p["propagated"] for p in propagation)}/{len(propagation)} shared prefixes.', '', 'Interpretation limits:',
        '- Eight parameter variants of one due-invoice task family; one run each.',
        '- Recovery pilot covers one task, one injected error type, and three environments.',
        '- M1/M3 share initial model trajectories; M2 starts independently and can prevent propagation.',
        '- Logical method cost charges the shared prefix to each method; physical expenditure counts it once.',
        '- Timing excludes setup and scoring; clean uses two workers, recovery uses one. Do not compare phase wall times as method speedups.',
        '- Individual model-service latency outliers remain in the records; one run cannot identify a method latency advantage.',
        '- Graph tracking_seconds covers graph creation/logging only, not total bookkeeping overhead.',
        '- No result proves robustness to malicious instructions, timeout, or stale output; these remain untested by live models.',
        '- Same-field external-write conflicts stop safely in this pilot; conflict reconciliation is not implemented.',
        '- No pilot case belongs in the formal 680-outcome count.',
        '- Formal launch should wait until meaningful retained work and fault/environment controls are settled.']
    (output/'REPORT.txt').write_text('\n'.join(lines)+'\n')
    print(json.dumps({k:v for k,v in combined.items() if k not in ('results','usage','propagation')},indent=2))


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--clean',type=Path,required=True)
    p.add_argument('--recovery',type=Path,required=True)
    p.add_argument('--output',type=Path,required=True)
    a=p.parse_args()
    summarize(a.clean,a.recovery,a.output)
