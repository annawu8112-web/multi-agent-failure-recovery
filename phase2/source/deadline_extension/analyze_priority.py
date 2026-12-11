"""Recompute deadline-study aggregates, commit-time safety, reuse and usage."""
import collections
import hashlib
import json
import os
from pathlib import Path
import sys
import statistics

ROOT=Path(os.environ.get('STUDY_ROOT',Path(__file__).resolve().parent))
BASE=Path(os.environ.get('PHASE2_ROOT','/Users/ava/Documents/ChatGPT/291/phase2'))
RUN=ROOT/'priority84_results'
sys.path[:0]=[str(BASE/'analysis_tools'),str(BASE),str(BASE/'deepseek_tools')]
import analyze_minimal_316 as analysis
from independent_reuse_audit import audit_one, independent_snapshot, read_jsonl
from build_registry import python_oracle
import pilot_workflow as pw


def load(p):
    return json.loads(p.read_text())


def ledger(source):
    completed=[]; pending=[]
    for p in source.rglob('calls.jsonl'):
        rows=read_jsonl(p)
        ends={r['call_id'] for r in rows if r.get('event') in ('call_completed','call_failed')}
        completed.extend(r for r in rows if r.get('event') in ('call_completed','call_failed'))
        pending.extend(dict(file=str(p),call_id=r['call_id']) for r in rows
                       if r.get('event')=='call_started' and r['call_id'] not in ends)
    return dict(completed_calls=len(completed),failed_calls=sum(not r['success'] for r in completed),
                input_tokens=sum(r.get('input_tokens') or 0 for r in completed),
                output_tokens=sum(r.get('output_tokens') or 0 for r in completed),
                recorded_estimated_usd=sum(r.get('estimated_peak_cost_usd') or 0 for r in completed),
                unknown_completed=sum(not r.get('usage_complete') for r in completed),
                unfinished_calls=pending)


def main():
    summary=load(RUN/'summary.json')
    amendment=load(ROOT/'amendment.json')
    expected_a={(f"{s['task']}-{s['fault']}-{s['environment']}-r{s['repetition']}",m)
                for s in amendment['a_specs'] for m in analysis.A_METHODS}
    expected_b={(s['case_id'],s['strategy']) for s in amendment['b_specs']}
    actual_a={(r['case_id'],r['method']) for r in summary['a_outcomes']}
    actual_b={(r['case'],r['method']) for r in summary['b_outcomes']}
    assert len(actual_a)==len(summary['a_outcomes']) and actual_a<=expected_a
    assert len(actual_b)==len(summary['b_outcomes']) and actual_b<=expected_b
    result=analysis.analyze(RUN, BASE/'protocol_v7_minimal')
    grouped=collections.defaultdict(dict)
    for row in summary['a_outcomes']:grouped[row['case_id']][row['method']]=row
    for base in ('M1','M2','M3'):
        pairs=[(g[base],g['M3R']) for g in grouped.values()
               if base in g and 'M3R' in g and g[base]['complete'] and g['M3R']['complete']]
        bt=sum(x['logical_tokens']-x['prefix_tokens'] for x,y in pairs)
        rt=sum(y['logical_tokens']-y['prefix_tokens'] for x,y in pairs)
        result['a']['pairs'][base].update(complete_pair_base_tokens=bt,complete_pair_m3r_tokens=rt,
                                          complete_pair_saving=100*(1-rt/bt) if bt else None)
    failures=[]
    for row in summary['a_outcomes']:
        if row['complete']:continue
        folder=RUN/row['case_id']/row['method']
        calls=[]
        for event in read_jsonl(folder/'calls.jsonl'):
            if event.get('event')!='call_failed':continue
            call={k:event.get(k) for k in ['call_id','role','error','http_status','usage_complete']}
            payload_path=folder/'api'/event['call_id']/'workflow_result.json'
            if payload_path.exists():
                payload=load(payload_path).get('output')
                call['returned_keys']=list(payload) if isinstance(payload,dict) else None
            calls.append(call)
        failures.append(dict(case=row['case_id'],method=row['method'],error=row.get('error'),failed_calls=calls))
    result['new_failure_review']=failures
    # The legacy reducer turns an absent trigger field into False. Model-call
    # counts, rather than that optional field, establish actual recovery work.
    for collection in [result['b']['summary'],*result['b']['by_fault'].values(),*result['b']['by_environment'].values()]:
        for stats in collection.values():stats.pop('triggered',None)
    result['metric_notes']={'fault_prevented':'Legacy runtime flag for avoiding subsequent full restart; not a detection or prevention rate.',
                            'actual_recovery_trajectories':'Number of trajectories with recovery_calls > 0.'}
    tasks={t['id']:t for t in load(BASE/'protocol_v7_minimal/tasks.json')['tasks']}
    raw=pw.raw_source()
    audited=[];cache={}
    for kind,rows in [('A',summary['a_outcomes']),('B',summary['b_outcomes'])]:
        for original in rows:
            if original['method'] not in ('M3','M3R','B2','B3'):continue
            row=dict(original);cid=row.get('case_id') or row['case'];row['case_id']=cid
            task=tasks[row['task_id']];key=(task['id'],row['environment']=='external_payment')
            if key not in cache:
                events=[task['pre_delivery_payment']]
                if key[1]:events.append(task['external_payment'])
                cache[key]=(independent_snapshot(raw,task,events),python_oracle(raw,task,events))
            trace=(read_jsonl(RUN/cid/'prefix/trace.jsonl')+read_jsonl(RUN/cid/row['method']/'trace.jsonl')
                   if kind=='A' else read_jsonl(RUN/f"{cid}-{row['method']}"/'run/trace.jsonl'))
            entry=audit_one(row,trace,raw,task,RUN,reference=cache[key]);entry['study']=kind
            audited.append(entry)
    details=[d for a in audited for d in a['details']]
    certs=[c for a in audited for c in a['certificates']]
    result['independent_audit']=dict(outcomes=len(audited),artifacts=len(details),
        passed=sum(d['status']=='pass' for d in details),certificates=len(certs),
        cert_passed=sum(c['status']=='pass' for c in certs),
        failures=[a for a in audited if any(d['status']!='pass' for d in a['details']+a['certificates'])])
    (ROOT/'reuse_audit.json').write_text(json.dumps(audited,indent=2)+'\n')
    for kind,key,methods in [('A','a_outcomes',analysis.A_METHODS),('B','b_outcomes',analysis.B_METHODS)]:
        rows=summary[key]
        for m in methods:
            group=[r for r in rows if r['method']==m]
            stats=result[kind.lower()]['summary'][m]
            stats['unauthorized_executions']=sum(r.get('unauthorized_executed') or 0 for r in group)
            stats['total_seconds']=statistics.mean([r['elapsed_s'] for r in group]) if group else None
            stats['calls']=statistics.mean([r.get('recovery_calls',0) if kind=='A' else r['logical_model_calls'] for r in group]) if group else None
            stats['failure_cases']=[dict(case=r.get('case_id') or r.get('case'),error=r.get('error')) for r in group if not r['complete']]
            if kind=='B':stats['actual_recovery_trajectories']=sum((r.get('recovery_calls') or 0)>0 for r in group)
    sources=[BASE/'results/min316_full_20261210',BASE/'results/min316_b_20261210']
    result['original_ledgers']={str(p):ledger(p) for p in sources}
    result['precheck_ledger']=ledger(BASE/'results/min316_check_20261210')
    result['extra_results']={str(p):[dict(case=str(f.parent.relative_to(p)),complete=load(f).get('complete'))
        for f in p.glob('*/*/outcome.json' if i==0 else '*/outcome.json')
        if '-r1' not in str(f.relative_to(p))] for i,p in enumerate(sources)}
    repetitions=[]
    for rep in (1,2,3):
        acase=f'T02-incorrect_result-stable-r{rep}'
        ar={m:load(sources[0]/acase/m/'outcome.json') for m in ('M3','M3R')}
        at={m:x['logical_tokens']-x['prefix_tokens'] for m,x in ar.items()}
        bcase=f'T03-incorrect_result-stable-r{rep}'
        br={m:load(sources[1]/f'{bcase}-{m}'/'outcome.json') for m in ('B1','B2','B3')}
        repetitions.append(dict(repetition=rep,a_case=acase,a_branch_tokens=at,
            a_saving=100*(1-at['M3R']/at['M3']),b_case=bcase,
            b_tokens={m:x['logical_tokens'] for m,x in br.items()},
            b_recovery_calls={m:x['recovery_calls'] for m,x in br.items()}))
    result['retained_repetition_diagnostics']=repetitions
    result['coverage']=dict(expected_a=48,expected_b=36,actual_a=len(summary['a_outcomes']),
                            actual_b=len(summary['b_outcomes']),status=summary['status'],
                            missing_a=sorted(expected_a-actual_a),missing_b=sorted(expected_b-actual_b))
    result['code_integrity']={k:hashlib.sha256((BASE/k).read_bytes()).hexdigest()==v
                             for k,v in load(ROOT/'amendment.json')['code_hashes'].items()}
    result['frozen_protocol_integrity']={k:hashlib.sha256(
        (BASE/k[5:] if k.startswith('code/') else BASE/'protocol_v7_minimal'/k).read_bytes()
        ).hexdigest()==v for k,v in load(BASE/'protocol_v7_minimal/manifest.json').items()}
    # Inspect the three previously unexplained action-timeout failures using existing traces.
    merged={}
    for name in ['v5_formal_20261209T234434Z','v5_retry_20261210T072953Z']:
        for row in load(BASE/'results'/name/'summary.json')['outcomes']:
            merged[(row.get('case_id'),row.get('method'))]=(name,row)
    failure_review=[]
    for (cid,method),(name,row) in merged.items():
        if method!='M3R' or row.get('fault')!='action_timeout' or row.get('complete'):continue
        folder=BASE/'results'/name/cid/method
        events=read_jsonl(folder/'trace.jsonl');calls=read_jsonl(folder/'calls.jsonl')
        failure_review.append(dict(case=cid,error=row.get('error'),
            executor_outputs=[e['payload'] for e in events if e.get('stage')=='C'],
            failed_calls=[{k:e.get(k) for k in ['role','http_status','finish_reason','error','usage_complete']}
                          for e in calls if e.get('event')=='call_failed'],
            matched_M3_complete=merged[(cid,'M3')][1]['complete'],
            interpretation='Observed failure location only; no causal certification ablation.'))
    result['original_action_timeout_failure_review']=failure_review
    first=load(BASE/'results/v5_formal_20261209T234434Z/summary.json')
    planned={c['case_id'] for c in first['cases']}
    assert len(planned)==320
    first_attempt={}
    for method in analysis.A_METHODS:
        rows=[r for r in first['outcomes'] if r.get('method')==method and r.get('case_id') in planned]
        assert len({r['case_id'] for r in rows})==len(rows)
        first_attempt[method]=dict(planned=320,recorded=len(rows),
            complete=sum(bool(r.get('complete')) for r in rows),
            recorded_incomplete=sum(not r.get('complete') for r in rows),
            unreached_or_unrecorded=320-len(rows))
    result['original_first_attempt']=dict(methods=first_attempt,
        prefix_failures=sum(bool(c.get('prefix_failed')) for c in first['cases']),
        estimand='First-attempt pipeline completion, counting unreached branches as noncompletion; not conditional recovery success. Clean controls and replacement retries excluded.')
    (ROOT/'analysis.json').write_text(json.dumps(result,indent=2)+'\n')
    print(json.dumps({k:result[k] for k in ['coverage','independent_audit','original_action_timeout_failure_review']},indent=2))


if __name__=='__main__':main()
