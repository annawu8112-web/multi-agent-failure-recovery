"""Generate LaTeX tables for the v5 report from preserved analysis files."""
import json
import statistics
from pathlib import Path

ANALYSIS = Path('phase2/results/v5_formal_20261209T234434Z/analysis_v5.json')
M2_DIR = Path(open('/tmp/v5_m2llm_dir2').read().strip())
OUT = Path('report_overleaf/deepseek_v5/tables')
METHODS = ['M1', 'M2', 'M3', 'M3R']
ENVS = ['stable', 'external_note', 'external_payment', 'external_conflict']


def table_method(a):
    lines = [r'\begin{table}[t]\centering\footnotesize', r'\begin{tabular}{lrrrrrrr}\toprule',
             r'Method & $n$ & Method-complete & System-complete & Branch tokens & Calls & Recovery s & Total s\\\midrule']
    for m in METHODS:
        x = a['aggregate'][m]
        lines.append(f"{m} & {x['n']} & {x['complete']} & {x['system_complete']} & "
                     f"{x['branch_tokens_mean']:.0f} & {x['recovery_calls_mean']:.2f} & "
                     f"{x['recovery_seconds_mean']:.2f} & {x['total_seconds_mean']:.2f}\\\\")
    c = a['aggregate']['clean']
    lines.append(f"clean & {c['n']} & {c['complete']} & {c['complete']} & {c['tokens_mean']:.0f} & -- & -- & {c['seconds_mean']:.2f}\\\\")
    lines += [r'\bottomrule\end{tabular}',
              r'\caption{Shared-prefix main experiment. Method-complete means the branch reached a correct final answer/state and published a correct action; system-complete additionally requires that the shared prefix never published a wrong action. Branch tokens exclude the shared prefix.}',
              r'\label{tab:v5-methods}\end{table}', '']
    return '\n'.join(lines)


def table_env(a):
    lines = [r'\begin{table}[t]\centering\footnotesize', r'\begin{tabular}{llrrrr}\toprule',
             r'Environment & Method & $n$ & Complete & Branch tokens & Recovery s\\\midrule']
    for e in ENVS:
        for m in METHODS:
            x = a['by_environment'][e][m]
            if not x['n']:
                continue
            lines.append(f"{e.replace('_', r'\_')} & {m} & {x['n']} & {x['complete']} & "
                         f"{x['branch_tokens_mean']:.0f} & {x['recovery_seconds_mean']:.2f}\\\\")
        lines.append(r'\midrule')
    lines[-1] = r'\bottomrule'
    lines += [r'\end{tabular}',
              r'\caption{Outcomes by environment. In \texttt{external\_conflict}, M1/M2 overwrite the external value and are not complete; M3/M3R reconcile it.}',
              r'\label{tab:v5-env}\end{table}', '']
    return '\n'.join(lines)


def table_irr(a):
    i = a['irreversible']
    lines = [r'\begin{table}[t]\centering\footnotesize', r'\begin{tabular}{lr}\toprule',
             r'Quantity & Count\\\midrule',
             f"Fault outcomes (4 methods) & {a['aggregate']['M1']['n'] * 4}\\\\",
             f"Clean outcomes & {a['aggregate']['clean']['n']}\\\\",
             f"Prefix published a wrong action & {i['prefix_wrong']}\\\\",
             f"Branch published a new wrong action & {i['branch_wrong']}\\\\",
             f"Corrected follow-up published & {i['corrected_followup']}\\\\",
             f"Duplicate action & {i['duplicate_actions']}\\\\",
             f"Prefix outbox entries & {i['prefix_entries']}\\\\",
             f"Branch outbox entries & {i['branch_entries']}\\\\",
             r'\bottomrule\end{tabular}',
             r'\caption{Irreversible-action accounting. A prefix action cannot be undone; a corrected follow-up does not erase the earlier wrong publication.}',
             r'\label{tab:v5-irreversible}\end{table}', '']
    return '\n'.join(lines)


def table_paired(a):
    lines = [r'\begin{table}[t]\centering\footnotesize', r'\begin{tabular}{lrrrr}\toprule',
             r'Baseline & Blocks & Baseline tokens & M3R tokens & Token saving\\\midrule']
    for base in ['M1', 'M2', 'M3']:
        s = a['paired']['by_baseline'][base]
        lines.append(f"{base} & {s['pairs']} & {s['baseline_tokens']} & {s['m3r_tokens']} & "
                     f"{s['token_saving_percent']:.1f}\\\\%\\\\")
    lines += [r'\bottomrule\end{tabular}',
              r'\caption{Paired branch-token comparison within the same shared prefix (all 320 blocks). Positive saving means M3R uses fewer branch tokens.}',
              r'\label{tab:v5-paired}\end{table}', '']
    return '\n'.join(lines)


def m2_ablation():
    rows = []
    for path in M2_DIR.glob('*/*/outcome.json'):
        row = json.loads(path.read_text())
        if row.get('variant'):
            rows.append(row)
    lines = [r'\begin{table}[t]\centering\footnotesize', r'\begin{tabular}{lrrrr}\toprule',
             r'Verifier & $n$ & Complete & Branch tokens & Recovery s\\\midrule']
    for variant in ['M2', 'M2V']:
        group = [r for r in rows if r['variant'] == variant]
        lines.append(f"{variant} & {len(group)} & {sum(bool(r.get('complete')) for r in group)} & "
                     f"{statistics.mean([r.get('branch_tokens', 0) for r in group]):.0f} & "
                     f"{statistics.mean([r.get('recovery_elapsed_s', 0) for r in group]):.2f}\\\\")
    lines += [r'\bottomrule\end{tabular}',
              r'\caption{M2 deterministic verification versus M2V model verification on the same eight shared prefixes. The difference is the additional inference cost of model-based verification.}',
              r'\label{tab:v5-m2llm}\end{table}', '']
    return '\n'.join(lines)


def table_faults(a):
    lines = [r'\begin{table}[t]\centering\footnotesize', r'\begin{tabular}{llrrrr}\toprule',
             r'Fault & Method & $n$ & Complete & Branch tokens & Recovery s\\\midrule']
    for f in ['incorrect_result', 'malicious_instruction', 'delivery_timeout', 'stale_output', 'action_timeout']:
        for m in METHODS:
            x = a['by_fault'][f][m]
            lines.append(f"{f.replace('_', r'\_')} & {m} & {x['n']} & {x['complete']} & "
                         f"{x['branch_tokens_mean']:.0f} & {x['recovery_seconds_mean']:.2f}\\\\")
        lines.append(r'\midrule')
    lines[-1] = r'\bottomrule'
    lines += [r'\end{tabular}',
              r'\caption{Outcomes by fault type. \texttt{malicious\_instruction} is the adversarial case; the other four are accidental or operational. M3R savings are concentrated in the rewrite-type faults, not in the adversarial or delivery-timeout cases.}',
              r'\label{tab:v5-faults}\end{table}', '']
    return '\n'.join(lines)


def table_mechanism(a):
    lines = [r'\begin{table}[t]\centering\footnotesize\setlength{\tabcolsep}{4pt}', r'\begin{tabular}{lrrrrrrr}\toprule',
             r'Method & Invalidated & Retained & Certificates & Unauthorized & Wasted ktokens & Tracking ms & Compensation ms\\\midrule']
    for m in METHODS:
        x = a['aggregate'][m]
        lines.append(f"{m} & {x['invalidated_mean']:.2f} & {x['retained_mean']:.2f} & "
                     f"{x['certificates_mean']:.2f} & {x['unauthorized_total']} & "
                     f"{x['wasted_tokens'] / 1000:.1f} & "
                     f"{x['tracking_ms_mean']:.2f} & {x['compensation_ms_mean']:.2f}\\\\")
    lines += [r'\bottomrule\end{tabular}',
              r'\caption{Mechanism accounting: invalidated and retained artifacts per outcome, revalidation certificates, unauthorized actions, branch tokens spent on outcomes that did not complete (wasted work), dependency-graph tracking time, and state-compensation time. M1/M2 retain no artifacts by construction.}',
              r'\label{tab:v5-mechanism}\end{table}', '']
    return '\n'.join(lines)


def table_failures(a):
    keys = ['unsafe_overwrite', 'executor_reject', 'model_api', 'contract', 'other']
    lines = [r'\begin{table}[t]\centering\footnotesize', r'\begin{tabular}{lrrrrrr}\toprule',
             r'Method & Unsafe overwrite & Executor reject & Model/API & Contract & Other & Total\\\midrule']
    for m in METHODS:
        x = a['aggregate'][m]
        c = x.get('failure_causes', {})
        lines.append(f"{m} & " + ' & '.join(str(c.get(k, 0)) for k in keys) +
                     f" & {x['n'] - x['complete']}\\\\")
    lines += [r'\bottomrule\end{tabular}',
              r'\caption{Failure causes by method. Unsafe overwrite means the answer was correct but the branch overwrote an external value; it is a safety failure, not an arithmetic failure. Executor reject, model/API, and contract are operational failures.}',
              r'\label{tab:v5-failures}\end{table}', '']
    return '\n'.join(lines)


def main():
    a = json.loads(ANALYSIS.read_text())
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / 'method_summary.tex').write_text(table_method(a))
    (OUT / 'environment.tex').write_text(table_env(a))
    (OUT / 'faults.tex').write_text(table_faults(a))
    (OUT / 'mechanism.tex').write_text(table_mechanism(a))
    (OUT / 'failures.tex').write_text(table_failures(a))
    (OUT / 'irreversible.tex').write_text(table_irr(a))
    (OUT / 'paired.tex').write_text(table_paired(a))
    (OUT / 'm2llm.tex').write_text(m2_ablation())
    print('tables written to', OUT)


if __name__ == '__main__':
    main()
