# Phase 2 — Dependency-aware recovery

## Final report

[PDF](phase2_report.pdf) · [Self-contained LaTeX](phase2_report.tex) · [Overleaf source ZIP](report_source.zip)

Compile `phase2_report.tex` directly; it includes all results in one source file.

| Report section | Study | Separate evidence batches |
|---|---|---|
| §5.1 | A: Recovery correctness and efficiency | Conflict control: 160 branches; four-environment control: 48 branches; full matrix: 1,344 outcomes |
| §5.2 | B: Verification and recovery policies | Three-policy comparison: 36 trajectories; two-policy comparison: 128 trajectories; model-verifier ablation: 16 outcomes |
| §5.3 | C: Reuse validity and tracking overhead | Independent replay and certificate audits; boundary/component checks; overhead microbenchmark |
| §6 | Reproducibility | Artifact access, sampling, cost accounting, and environment provenance |

Batches retain separate denominators. Audit checks are not additional agent trials.

Each study ends with an interpretation section: §5.1.4 explains what selective recovery saves and why token savings do not imply reliability; §5.2.4 explains prevention versus recovery and environmental cost differences using descriptive policy names; §5.3.3 explains what the independent checks establish and what tracking overhead excludes.

## Rerun the report's 48 + 36 controlled outcomes

Preview with `python3 phase2/run_report84.py` from the repository root. To start new paid inference after setting `DEEPSEEK_API_KEY`:

```bash
python3 phase2/run_report84.py --execute \
  --database /absolute/path/to/accounting.sqlite \
  --output /tmp/report84-new-run
```

This runs the exact primary subset from `amendment.json`: B36 followed by A48, repetition 1 only. It preserves the frozen protocol and records failures without replacing them. Use a new output directory. See [prerequisites, outputs, budget ceilings and scope](source/README.md#fresh-model-experiments). This is a new stochastic replication, not a promise to match historical scores or timing, and does not modify archived evidence or the report.

## Results and interpretation

- Main matrix: 320 shared faulty prefixes × four methods + 64 clean controls = 1,344 outcomes after retained prefix replacement attempts. These are conditional recovery results, not first-attempt success. M1/M2 lack the external-write protection used by M3/M3-R in this matrix.
- The conflict-control batch in Study A has 160 branches with equal external-write protection; the two-policy batch in Study B has 128 fresh prevention/recovery trajectories.
- Study A, four-environment control: 48 branches, 12 paired configurations across four environments with equal protection. M1/M2/M3 complete 12/12 each; M3-R completes 11/12. M3-R uses 18.8% fewer recovery tokens than M3, but mean recovery time is higher (14.21 vs 12.56 seconds). The schema-validation failure is retained.
- Study B, three-policy comparison: 36 trajectories, 12 per policy. B3 combines initial verification and M3-R recovery. B1/B2/B3 all complete 12/12; historical system-complete counts are 12/4/12 and unauthorized executions 0/4/0. B3 uses 24.9% fewer total tokens than B1. Initial-generation variation contributes to total-cost differences; in stable conditions B1 and B3 both use zero recovery calls.
- Study C, audit of the two controlled batches: 96/96 retained-artifact and 22/22 certificate checks pass on the tested states. Fourteen extra-repetition outcomes and seven prechecks are separate from the 84 primary outcomes.

This remains a within-family evaluation, with one primary repetition in the four-environment and three-policy batches. It does not establish held-out task generalization, arbitrary malicious-agent protection, or recovery through a second concurrent environment change.

## Code and quick reproduction

[Browse implementation and protocols](source/) · [Reproduction guide](source/README.md) · [Offline entry point](reproduce.py)

From a fresh clone, run:

```bash
python3 phase2/reproduce.py --output /tmp/recovery-reproduction
```

Choose a new output directory. No API key or source database is needed for aggregate reproduction. The script verifies and extracts the archived snapshots in the required order, then recomputes main/supplement aggregates and checks the separate controlled-batch coverage. Independent raw-data scoring and fresh inference have additional requirements documented in the guide.

## Evidence and reproduction

All three archives below are required for the complete Phase 2 evidence. Earlier-study archives retain experiment attempts and original protocols; their embedded report copies match the final report.

1. `phase2_submission.zip`: main implementations, protocols, traces and failed/replacement attempts.
2. `phase2_supplement.zip`: Studies A–C, independent validation scripts and component controls.
3. `deadline_extension_evidence.tar.xz`: four-environment/three-policy implementation, exact subset specification, all primary traces, extra repetitions, usage and independent reanalysis.

The offline entry point above automates extraction and preserves original snapshots. Python 3.10+ with SQLite and LZMA is required; expanded traces need several GB. Raw trace files remain compressed to keep browsing usable. The source code, protocols, prompts, analysis and runtime adapters are directly browsable under `source/`.

For independent semantic rescoring, obtain authorized BookSQL data and follow [the reproduction guide](source/README.md). This is distinct from recomputing aggregates using archived oracle labels. Archive run IDs retain their original names and map to the three final studies above.

The formal controlled-batch attempts, including extra repetitions and counting copied results once, used 464 calls and an estimated $0.8920. Seven separate prechecks used 31 calls and approximately $0.0698. These are token-ledger estimates, not invoices. Remote model inference was used; laptop CPU execution refers to orchestration and simulated tools.

No editing logs, temporary reports, or process-control scripts are included in the controlled-batch release. Sampling amendments, failed trials and audit traces are retained because they are necessary scientific evidence.
