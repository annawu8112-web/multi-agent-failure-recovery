"""Generate report-ready LaTeX exclusively from the checked analysis JSON."""
import json
from pathlib import Path

ROOT=Path(__file__).resolve().parent
r=json.loads((ROOT/'analysis.json').read_text())
assert r['coverage']['actual_a']==48 and r['coverage']['actual_b']==36, 'Primary experiment still incomplete'
assert all(r['code_integrity'].values()), 'Workflow code changed during the extension'
assert all(r['frozen_protocol_integrity'].values()), 'Frozen model/prompt/code settings changed'


def num(x,d=0):return f'{x:.{d}f}' if x is not None else '--'


def table(header, rows, caption, label, spec):
    return ('\\begin{table}[ht]\\centering\\small\n\\begin{tabular}{'+spec+'}\\toprule\n'+
        header+r'\\\midrule'+'\n'+'\n'.join(' & '.join(row)+r'\\' for row in rows)+
        '\n\\bottomrule\\end{tabular}\n\\caption{'+caption+'}\n\\label{'+label+'}\\end{table}\n')


a=r['a']['summary'];b=r['b']['summary']
text=r'''\subsection{Controlled comparisons in Studies A and B}

To address state-protection and verification-policy confounding, we added two compact comparisons using the unchanged v7 workflow, model settings, task contracts, and injection rules. A scheduling amendment prioritized one complete repetition over additional repetitions of the first configuration. It was recorded after the first configurations had run, so it is not a pre-evaluation registration. The primary sample includes every repetition-1 configuration, regardless of outcome: 48 recovery branches in the four-environment control and 36 fresh trajectories in the three-policy comparison. Seven precheck outcomes and the already completed extra repetitions are retained separately, not pooled into these denominators. No failed primary outcome is replaced.

\paragraph{Study A four-environment control: equal protection across four environments.}
The 12 shared-prefix configurations combine incorrect evidence, stale evidence, and action timeout with a fixed task--environment mapping: T02 uses stable/note environments; T08 uses payment/conflict environments. Each prefix is supplied to M1/M2/M3/M3-R under the same ownership guard and outbox. This covers all four environments but is not a task-by-environment factorial design, and it omits malicious and delivery-timeout faults.
'''
text+=table('Method & Complete & System & Branch tokens & Calls & Recovery s',
    [[m,str(a[m]['complete'])+'/12',str(a[m]['system_complete'])+'/12',num(a[m]['tokens']),num(a[m]['calls'],2),num(a[m]['recovery_seconds'],2)] for m in ['M1','M2','M3','M3R']],
    'Study A four-environment control: 12 paired configurations per method with identical state protection. Costs are recovery-branch means and include recorded failures; system completeness retains commit-time history.',
    'tab:deadlineA','lrrrrr')
p=r['a']['pairs']['M3']
text+=f"M3-R uses {num(abs(p['saving']),1)}\\% {'fewer' if p['saving']>=0 else 'more'} branch tokens than M3 across the {p['pairs']} paired configurations, with {a['M3R']['complete']}/12 versus {a['M3']['complete']}/12 completions. "
text+=f"Mean recovery latency is {a['M3R']['recovery_seconds']:.2f} seconds for M3-R versus {a['M3']['recovery_seconds']:.2f} for M3 across all 12 outcomes; lower token cost does not imply faster recovery in this subset. "
text+='This is a descriptive comparison of a small fixed subset; one repetition cannot establish reliability equivalence or a stable latency advantage. Its different task/fault mixture also prevents treating the saving as a direct replication of the original full-matrix percentage.\n\n'
if r['new_failure_review']:
    text+=r'\paragraph{Failures retained in the four-environment control.}'+'\n'
    for failure in r['new_failure_review']:
        text+='The '+failure['method']+r' branch in \path{'+failure['case']+'} did not complete. '
        for call in failure['failed_calls']:
            text+=r'The \code{'+call['role'].replace('_',r'\_')+'} call returned HTTP '+str(call['http_status'])+' but failed output validation ('+call['error']+'). '
            if call.get('returned_keys')==['tool']:
                text+=r'It returned only \code{tool}, omitting the required \code{artifact\_id}. '
    text+='These failures and their tokens remain in the primary means; no replacement run was used. '
    text+=f"As a separately labeled sensitivity check, the {p['both_complete']} jointly complete M3/M3-R pairs yield a {p['complete_pair_saving']:.1f}\\% branch-token reduction. This does not remove the failed configuration from the primary result or establish reliability equivalence.\n\n"
text+=r'''\paragraph{Study B three-policy comparison: crossing initial verification with selective recovery.}
T03/T05, three faults (incorrect, stale, malicious), and stable/payment environments yield 12 configurations for each of B1, B2, and B3. B3 uses B1's initial deterministic verification and M3-R recovery. Its recovery trigger checks whether the active path remains valid after invalidation; an already repaired fault with a valid final path does not force another recovery. The trigger does not use the scorer oracle. B1 versus B3 holds initial verification fixed; B2 versus B3 holds the M3-R recovery family fixed. Both comparisons include trigger behavior as part of the complete policy. Strategies execute in the fixed B1/B2/B3 order, so service-time drift is not counterbalanced.
'''
text+=table('Policy & Complete & System & Unauthorized & Total tokens & Calls & Total s',
    [[m,str(b[m]['complete'])+'/12',str(b[m]['system_complete'])+'/12',str(b[m]['unauthorized_executions']),num(b[m]['tokens']),num(b[m]['calls'],2),num(b[m]['total_seconds'],2)] for m in ['B1','B2','B3']],
    'Study B three-policy comparison: 12 fresh trajectories per policy. Tokens, calls, and time include initial execution and recovery. Unauthorized counts refer to executed actions, not proposals; historical errors remain after repair.',
    'tab:deadlineB','lrrrrrr')
pb=r['b']['pairs']
for base in ['B1','B2']:
    v=pb['B3_vs_'+base];delta=100*(v['b3_tokens']/v['base_tokens']-1)
    text+=f"Across {v['pairs']} matched configurations, B3 uses {abs(delta):.1f}\\% {'more' if delta>=0 else 'fewer'} total tokens than {base}. "
text+='These contrasts separate the two policy choices more directly than the larger two-policy comparison, but do not constitute a full two-by-two factorial design or establish generalization.\n'
rows=[]
for env in ['stable','external_payment']:
    for m in ['B1','B2','B3']:
        x=r['b']['by_environment'][env][m]
        rows.append(['Stable' if env=='stable' else 'Payment',m,f"{x['complete']}/{x['n']}",num(x['tokens']),num(x['recovery_seconds'],2)])
text+=table('Environment & Policy & Complete & Total tokens & Recovery s',rows,
    'D-B environment-specific means (six trajectories per policy and environment). All outcomes are retained; aggregate cost differences depend on this balanced environment mixture.',
    'tab:deadlineBenv','llrrr')
stable=r['b']['by_environment']['stable'];pay=r['b']['by_environment']['external_payment']
recovery_saving=100*(1-pay['B3']['recovery_tokens']/pay['B1']['recovery_tokens'])
text+=('B1 and B3 both use zero recovery tokens in the stable stratum; their total-token difference there arises during independent initial generations and is not a selective-recovery saving. '
       f"In the payment stratum, mean recovery tokens fall from {num(pay['B1']['recovery_tokens'])} for B1 to {num(pay['B3']['recovery_tokens'])} for B3 ({recovery_saving:.1f}\\% fewer). "
       'The aggregate total-cost reduction therefore combines a measured recovery difference with initial-generation variability.\n\n')
au=r['independent_audit']
extra=sum(len(v) for v in r['extra_results'].values())
text+=r'\paragraph{Audit and accounting.}'+'\n'
text+=f"The independent replay checker passes {au['passed']}/{au['artifacts']} retained-artifact checks and {au['cert_passed']}/{au['certificates']} certificate checks in the controlled batches (Study C audit); occurrences are not independent trials. The original run directories preserve {extra} extra-repetition outcomes outside the primary sample. "
reps=r['retained_repetition_diagnostics'];savings=[x['a_saving'] for x in reps]
text+=f"For the first A incorrect/stable configuration only, the three preserved repetitions give M3-R versus M3 branch-token savings of {min(savings):.1f}--{max(savings):.1f}\\%. "
text+='For the first B incorrect/stable configuration, B1 and B3 both make zero recovery calls in all three repetitions, yet B3 uses more total tokens in one repetition and fewer in two. This illustrates initial-generation variability, not a recovery effect; these targeted repeats do not establish matrix-wide stability. '
originals=list(r['original_ledgers'].values());u=r['usage'];pre=r['precheck_ledger']
calls=sum(x['completed_calls'] for x in originals)+u['cli_invocations']
cost=sum(x['recorded_estimated_usd'] for x in originals)+(u.get('cost_usd_estimate') or 0)
text+=f"Recorded formal-attempt usage, including these extras and counting copied results only once, is {calls} calls and an estimated \\${cost:.4f}; the separate seven-outcome precheck used {pre['completed_calls']} calls and an estimated \\${pre['recorded_estimated_usd']:.4f}. "
text+=r'''These are ledger estimates, not invoices. The original A/B runners overlapped before the amendment; inherited timings are retained, whereas the continuation used one serial worker. This limits latency comparability. Source hashes, the scheduling amendment, traces, per-call usage, and independent audit results are included in the deadline-extension evidence archive. The proposed 64 new-structure evaluation slots remain unimplemented and are not counted as experiments. These controlled batches therefore strengthen within-family controls without supplying a held-out workload test or a second environmental change during recovery.
'''
(ROOT/'controlled_comparisons.tex').write_text(text)
print(text)
