# Browse the experiment implementation

These are unpacked source files from the distributed experiment archives. `SOURCE_INDEX.json` identifies the archive and SHA-256 of each file. The controlled-batch snapshot takes precedence when a file occurs in several archives. The runtime schema validator is exposed as a standalone module so imports do not require an unshipped development diagnostic; its validation logic is unchanged. Historical main/supplement snapshots remain preserved in their archives; do not overwrite them before checking their manifests.

| Entry | Purpose |
|---|---|
| `phase2/v5_workflow.py`, `recovery.py`, `reuse_contracts.py` | Shared-prefix execution, dependency invalidation and restricted plan certification |
| `phase2/outbox.py` | Simulated publication and idempotency |
| `phase2/supplementary_workflow.py`, `verified_recovery_study.py` | Common-protection and verification-policy comparisons |
| `phase2/run_v5_formal.py` | Main matrix driver |
| `phase2/run_minimal_316.py` | Controlled-batch driver; original default includes extra repetitions |
| `phase2/protocol_v5_deepseek/` | Main tasks, prompts, fault blocks and model configuration |
| `phase2/protocol_v6_supplement/`, `protocol_v7_minimal/` | Supplementary/controlled task and policy configuration |
| `phase2/deepseek_tools/` | Model adapter, request logging and resource budgets |
| `phase2/analysis_tools/` | Aggregation, commit-time scoring and independent reuse audit |
| `phase2/report_validation/` | Offline report aggregation and bookkeeping controls |
| `deadline_extension/amendment.json` | Exact 48-branch / 36-trajectory primary subset |

Files named `pilot_workflow.py`, `m2_workflow.py`, or `protocol_v2/` remain because the final workflow imports their implementation. They are dependencies, not additional report experiments.

## Reproduce existing results first

From the repository root:

```bash
python3 phase2/reproduce.py --output /tmp/recovery-reproduction
```

Use a new output directory. Python 3.10+ with SQLite and LZMA is sufficient. This verifies archive hashes, unpacks the exact snapshots in order, recomputes 1,344 main and 288 supplementary outcomes, then checks coverage and completion for the separate 84 controlled outcomes. It launches no model calls and requires no API key or source database. It reads archived historical-safety and audit labels; that is not an independent raw-data oracle rerun.

## Independent raw-data rescoring

Obtain authorized BookSQL `accounting.sqlite` separately. From the generated reproduction directory:

```bash
python3 prepare_phase2_data.py --database /absolute/path/to/accounting.sqlite
python3 phase2/analysis_tools/commit_time_scoring.py --formal phase2/results/v5_formal_20261209T234434Z --retry phase2/results/v5_retry_20261210T072953Z --output raw_rescore
PHASE2_ROOT="$PWD/phase2" STUDY_ROOT="$PWD/deadline_extension" python3 deadline_extension/analyze_priority.py
```

The database checksum is verified by the preparation script. The source database is not distributed. Consult `phase2/report_validation/README.txt` in the generated directory for audit details and historical absolute-path limitations.

## Fresh model experiments

These are new paid stochastic runs, not exact replay of published outputs. Set `DEEPSEEK_API_KEY` locally. macOS/Linux are intended because the runner uses Unix signal deadlines. From the generated reproduction directory after data preparation:

```bash
python3 phase2/run_v5_formal.py --protocol phase2/protocol_v5_deepseek --backend deepseek --coverage --output fresh_coverage
```

Use `--formal` instead of `--coverage` for the full matrix. Inspect configuration and budgets before launching. For the report's **48 guarded branches + 36 policy trajectories**, use the dedicated entry point from the repository root (no manual subset selection):

```bash
# Preview exact cases and frozen budgets; no database, API key or model calls.
python3 phase2/run_report84.py

# Fresh paid replication; supply the authorized database and a new output path.
# Set DEEPSEEK_API_KEY in your local environment first.
python3 phase2/run_report84.py --execute \
  --database /absolute/path/to/accounting.sqlite \
  --output /tmp/report84-new-run
```

The entry point consumes the exact repetition-1 `a_specs` and `b_specs` in `deadline_extension/amendment.json`. It runs B's 36 trajectories first, then A's 12 shared prefixes with four recovery branches each. It preserves each recorded method/strategy order, the common ownership guard and outbox, and the frozen model/resource configuration. It does not launch repetitions 2–3, seven prechecks, or the 64 unimplemented new-task slots. In the final report, these batches belong to Study A §5.1.2 and Study B §5.2.1; Study C is the reuse/overhead audit, not the old unimplemented C schedule.

`run_manifest.json` records the selected cases, frozen budgets, database hash and current source hashes. `summary.json` is updated after every case, including unsuccessful outcomes, with usage and elapsed time. Native case directories contain request/response records, artifacts and action traces. An interruption retains completed results; existing output directories are rejected. No outcome-based replacement is performed. A failed prefix may leave planned branches unreached: 84 is the planned sample, not a guarantee of 84 completed tasks.

This is a **new serial replication of the published primary configurations**, not a reconstruction of historical concurrency, inherited runs, service load, or the original deadline. It does not reproduce the broader 160/128/1,344 batches, extra repetitions, or all independent audits. Stochastic scores, latency and usage can differ from the report. The protocol's $50 estimated-cost and 12,000-call global launch limits are ceilings inherited from its larger schedule, not an estimate for this 84-outcome run; per-outcome limits and all settings are printed in preview mode. Recorded prices are historical accounting assumptions. Do not use the old `run_minimal_316.py --mode all` command for this subset.

Offline verification of the entry point:

```bash
python3 -m unittest discover -s phase2 -p test_report84.py
```

These tests compare the selection with the original runner, check B-before-A execution and retention of failures, and exercise interruption accounting. They do not call a model or count as new experimental results.

Historical model names and pricing are recorded configuration, not promises of current availability or prices.
