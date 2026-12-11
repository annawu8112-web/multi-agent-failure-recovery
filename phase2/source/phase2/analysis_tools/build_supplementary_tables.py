"""Generate LaTeX tables for the supplementary sections from frozen JSON."""
import json
import re
from pathlib import Path

ROOT = Path('/Users/ava/Documents/ChatGPT/291')
RESCORE = ROOT / 'phase2/results/v5_commit_time_rescore_20261210/rescore.json'
AUDIT = ROOT / 'phase2/results/v5_independent_audit_20261210/audit.json'
SUPP = ROOT / 'phase2/results/supp_full_20261210/analysis_supp/analysis_supp.json'
ANALYSIS = ROOT / 'phase2/results/v5_formal_20261209T234434Z/analysis_v5.json'
OUT = ROOT / 'report_overleaf/deepseek_v5/tables'


def load(path):
    return json.loads(Path(path).read_text())


def table_commit(a):
    s = a['summary']
    lines = [r'\begin{table}[t]\centering\footnotesize', r'\begin{tabular}{lrrrrrr}\toprule',
             r'Method & Old system & New system & Wrong at commit & Stale & Masked & Corrected\\\midrule']
    for m in ['M1', 'M2', 'M3', 'M3R']:
        x = s['methods'][m]
        lines.append(f"{m} & {x['old_system_complete']} & {x['new_system_complete']} & "
                     f"{x['new_prefix_wrong']} & {x['stale_after_event']} & "
                     f"{x['masked_by_later_event']} & {x['new_corrected_followup']}\\\\\\")
    lines += [r'\bottomrule\end{tabular}',
              r'\caption{Commit-time rescoring of the v5 outcomes. Wrong at commit uses only the pre-delivery payment; stale means correct at commit but outdated after the later external payment; masked means wrong at commit even if a later payment makes the rows look correct. Counts are logical outcomes across four methods.}',
              r'\label{tab:v5-commit}\end{table}', '']
    return '\n'.join(lines)


def table_audit(a):
    s = a['summary']
    lines = [r'\begin{table}[t]\centering\footnotesize', r'\begin{tabular}{lr}\toprule',
             r'Quantity & Count\\\midrule',
             f"M3/M3R outcomes & {s['m3_m3r_outcomes']}\\\\",
             f"Artifact occurrences & {s['artifact_occurrences']}\\\\",
             f"Unique artifacts & {s['unique_artifacts']}\\\\",
             f"Q occurrences & {s['by_kind'].get('Q', 0)}\\\\",
             f"B occurrences & {s['by_kind'].get('B', 0)}\\\\",
             f"E occurrences & {s['by_kind'].get('E', 0)}\\\\",
             f"Certificates (pass) & {s['certificates']} ({s['pass_certificates']})\\\\",
             f"Boundary tests (pass) & {s['boundary_tests']} ({s['boundary_pass']})\\\\",
             r'\bottomrule\end{tabular}',
             r'\caption{Independent reuse audit. Q programs are re-executed on an independently populated SQLite snapshot; plans use an independent predicate. Certificate counts are not treated as independent evidence.}',
             r'\label{tab:v5-audit}\end{table}', '']
    return '\n'.join(lines)


def table_a(a):
    lines = [r'\begin{table}[t]\centering\footnotesize', r'\begin{tabular}{lrrrrrrrr}\toprule',
             r'Method & $n$ & Complete & System & New tokens & Calls & Recovery s & Prefix wrong & Branch wrong\\\midrule']
    for m in ['A1', 'A2', 'A3', 'A4']:
        x = a['summary'][m]
        lines.append(f"{m} & {x['n']} & {x['complete']} & {x['system_complete']} & "
                     f"{fmt(x['tokens_mean'])} & {fmt(x['calls_mean'], 2)} & "
                     f"{fmt(x['recovery_seconds_mean'], 2)} & {x['prefix_wrong']} & {x['branch_wrong']}\\\\\\")
    lines += [r'\bottomrule\end{tabular}',
              r'\caption{Supplement A: the same Guard is available to every method. New tokens count only the new physical branch; the old prefix is read, not regenerated. System-complete uses commit-time history.}',
              r'\label{tab:v5-a}\end{table}', '']
    return '\n'.join(lines)


def table_a_pairs(a):
    lines = [r'\begin{table}[t]\centering\footnotesize', r'\begin{tabular}{lrrrrrr}\toprule',
             r'Baseline & Blocks & Base tokens & A4 tokens & Saving & Both complete & Both system\\\midrule']
    for base in ['A1', 'A2', 'A3']:
        x = a['pairs'][base]
        saving = f"{x['token_saving_percent']:.1f}\\%" if x['token_saving_percent'] is not None else '--'
        lines.append(f"{base} & {x['pairs']} & {x['base_tokens']} & {x['a4_tokens']} & {saving} & "
                     f"{x['both_complete']} & {x['both_system']}\\\\\\")
    lines += [r'\bottomrule\end{tabular}',
              r'\caption{Supplement A paired comparison on the 40 external-conflict prefixes. Tokens exclude the old prefix. The both-complete column is a sensitivity subset, not the primary denominator.}',
              r'\label{tab:v5-a-pairs}\end{table}', '']
    return '\n'.join(lines)


def table_b(a):
    lines = [r'\begin{table}[t]\centering\footnotesize', r'\begin{tabular}{lrrrrrrrr}\toprule',
             r'Strategy & $n$ & Complete & System & Total tokens & Calls & Initial tokens & Recovery tokens & Recovery s\\\midrule']
    for m in ['B1', 'B2']:
        x = a['summary'][m]
        lines.append(f"{m} & {x['n']} & {x['complete']} & {x['system_complete']} & "
                     f"{fmt(x['tokens_mean'])} & {fmt(x['calls_mean'], 2)} & "
                     f"{fmt(x['initial_tokens_mean'])} & {fmt(x['recovery_tokens_mean'])} & "
                     f"{fmt(x['recovery_seconds_mean'], 2)}\\\\\\")
    lines += [r'\bottomrule\end{tabular}',
              r'\caption{Supplement B: complete trajectories from a fresh start. B1 verifies from Q/E/B; B2 does not pre-verify and recovers with certified reuse after notification. Both use the same Guard.}',
              r'\label{tab:v5-b}\end{table}', '']
    return '\n'.join(lines)


def fmt(value, digits=0):
    if value is None:
        return '--'
    return f'{value:.{digits}f}'



def table_method_commit(rescore, analysis):
    lines = [r'\begin{table}[t]\centering\footnotesize', r'\begin{tabular}{lrrrrrr}\toprule',
             r'Method & $n$ & Complete & New system & Branch tokens & Calls & Recovery s\\\midrule']
    for m in ['M1', 'M2', 'M3', 'M3R']:
        r = rescore['summary']['methods'][m]
        a = analysis['aggregate'][m]
        lines.append(f"{m} & {r['n']} & {r['method_complete']} & {r['new_system_complete']} & "
                     f"{a['branch_tokens_mean']:.0f} & {a['recovery_calls_mean']:.2f} & "
                     f"{a['recovery_seconds_mean']:.2f}\\\\\\")
    lines += [r'\bottomrule\end{tabular}',
              r'\caption{v5 method summary with system-complete recomputed at commit time. Method-complete is unchanged from the original scorer; only the historical/system condition changes.}',
              r'\label{tab:v5-methods-commit}\end{table}', '']
    return '\n'.join(lines)


def table_irr_commit(rescore):
    s = rescore['summary']
    methods = s['methods']
    lines = [r'\begin{table}[t]\centering\footnotesize', r'\begin{tabular}{lr}\toprule',
             r'Quantity & Count\\\midrule',
             f"Physical prefixes with wrong action at commit & {s['physical_prefixes']['wrong_at_commit']}\\\\",
             f"Logical wrong-prefix outcomes (4 methods) & {sum(x['new_prefix_wrong'] for x in methods.values())}\\\\",
             f"Physical prefixes stale after event & {s['physical_prefixes']['stale_after_event']}\\\\",
             f"Logical stale outcomes & {sum(x['stale_after_event'] for x in methods.values())}\\\\",
             f"Physical prefixes masked by later event & {s['physical_prefixes']['masked_by_later_event']}\\\\",
             f"Logical masked outcomes & {sum(x['masked_by_later_event'] for x in methods.values())}\\\\",
             f"Branch wrong at commit & {sum(x['branch_wrong_at_commit'] for x in methods.values())}\\\\",
             f"Corrected follow-up (logical) & {sum(x['new_corrected_followup'] for x in methods.values())}\\\\",
             r'\bottomrule\end{tabular}',
             r'\caption{Commit-time irreversible accounting. The old 141-prefix/564-outcome count used the post-event answer; the revised physical count is 127, with 16 stale-after-event and 2 masked-by-later-event cases.}',
             r'\label{tab:v5-irreversible-commit}\end{table}', '']
    return '\n'.join(lines)

def fix_row_endings(path):
    """Normalize generated LaTeX row endings to exactly two backslashes."""
    bs = chr(92)
    two = bs + bs
    text = Path(path).read_text()
    text = re.sub(re.escape(bs) + '+midrule', lambda m: two + 'midrule', text)
    lines = []
    for line in text.splitlines():
        if len(line) - len(line.rstrip(bs)) > 2:
            line = line.rstrip(bs) + two
        lines.append(line)
    Path(path).write_text(chr(10).join(lines) + chr(10))


def main():
    commit = load(RESCORE)
    audit = load(AUDIT)
    supp = load(SUPP)
    analysis = load(ANALYSIS)
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / 'commit_rescore.tex').write_text(table_commit(commit))
    (OUT / 'method_summary_commit.tex').write_text(table_method_commit(commit, analysis))
    (OUT / 'irreversible_commit.tex').write_text(table_irr_commit(commit))
    (OUT / 'audit.tex').write_text(table_audit(audit))
    (OUT / 'a_guard.tex').write_text(table_a(supp['a']))
    (OUT / 'a_pairs.tex').write_text(table_a_pairs(supp['a']))
    (OUT / 'b_strategies.tex').write_text(table_b(supp['b']))
    for name in ('commit_rescore.tex', 'method_summary_commit.tex', 'irreversible_commit.tex',
                 'audit.tex', 'a_guard.tex', 'a_pairs.tex', 'b_strategies.tex'):
        fix_row_endings(OUT / name)
    print('supplementary tables written to', OUT)


if __name__ == '__main__':
    main()

