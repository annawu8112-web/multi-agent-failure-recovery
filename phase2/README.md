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

## Results and interpretation

- Main matrix: 320 shared faulty prefixes × four methods + 64 clean controls = 1,344 outcomes after retained prefix replacement attempts. These are conditional recovery results, not first-attempt success. M1/M2 lack the external-write protection used by M3/M3-R in this matrix.
- The conflict-control batch in Study A has 160 branches with equal external-write protection; the two-policy batch in Study B has 128 fresh prevention/recovery trajectories.
- Study A, four-environment control: 48 branches, 12 paired configurations across four environments with equal protection. M1/M2/M3 complete 12/12 each; M3-R completes 11/12. M3-R uses 18.8% fewer recovery tokens than M3, but mean recovery time is higher (14.21 vs 12.56 seconds). The schema-validation failure is retained.
- Study B, three-policy comparison: 36 trajectories, 12 per policy. B3 combines initial verification and M3-R recovery. B1/B2/B3 all complete 12/12; historical system-complete counts are 12/4/12 and unauthorized executions 0/4/0. B3 uses 24.9% fewer total tokens than B1. Initial-generation variation contributes to total-cost differences; in stable conditions B1 and B3 both use zero recovery calls.
- Study C, audit of the two controlled batches: 96/96 retained-artifact and 22/22 certificate checks pass on the tested states. Fourteen extra-repetition outcomes and seven prechecks are separate from the 84 primary outcomes.

This remains a within-family evaluation, with one primary repetition in the four-environment and three-policy batches. It does not establish held-out task generalization, arbitrary malicious-agent protection, or recovery through a second concurrent environment change.

## Evidence and reproduction

All three archives below are required for the complete Phase 2 evidence. Earlier-study archives retain experiment attempts and original protocols; their embedded report copies match the final report.

1. `phase2_submission.zip`: main implementations, protocols, traces and failed/replacement attempts.
2. `phase2_supplement.zip`: Studies A–C, independent validation scripts and component controls.
3. `deadline_extension_evidence.tar.xz`: four-environment/three-policy implementation, exact subset specification, all primary traces, extra repetitions, usage and independent reanalysis.

From this directory, extract into an empty working directory:

```bash
mkdir reproduction
unzip phase2_submission.zip -d reproduction
unzip -o phase2_supplement.zip -d reproduction
cd reproduction
python3 reproduce_phase2.py --extract --analyze
python3 phase2/report_validation/extract_supplement.py
python3 phase2/report_validation/reproduce_report.py
```

See the extracted validation README for supported arguments and independent raw-data rescoring. Aggregation launches no model inference. The standard-library scripts require Python 3.10+ with LZMA support; expanded traces need several GB.

For the four-environment and three-policy batches, extract the tar archive into the same `reproduction/` directory. Read `deadline_extension/README.txt`, set `PHASE2_ROOT` to the extracted `phase2/`, and run `analyze_priority.py` followed by `make_report_tables.py` to regenerate `controlled_comparisons.tex`. Archive run IDs and protocol names remain unchanged for traceability; the README maps them to the final studies. Semantic rescoring requires separately authorized BookSQL data at `usage_pilot_10/data/accounting.sqlite`; the data is not included. Recorded aggregate results remain inspectable without it.

The formal controlled-batch attempts, including extra repetitions and counting copied results once, used 464 calls and an estimated $0.8920. Seven separate prechecks used 31 calls and approximately $0.0698. These are token-ledger estimates, not invoices. Remote model inference was used; laptop CPU execution refers to orchestration and simulated tools.

No editing logs, temporary reports, or process-control scripts are included in the controlled-batch release. Sampling amendments, failed trials and audit traces are retained because they are necessary scientific evidence.
