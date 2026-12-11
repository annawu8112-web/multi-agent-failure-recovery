# Failure propagation and recovery in multi-agent systems

CSE 291A, Option 5. The two phases are organized separately.

- [Phase 1: propagation, full restart, and verification](phase1/) — report, implementation, and 225 formal workflows.
- [Phase 2: dependency-aware recovery](phase2/) — final report, frozen implementations, traces, audits, and reproduction instructions.
- **[Read the final Phase 2 report](phase2/phase2_report.pdf)** · [LaTeX source](phase2/phase2_report.tex)

The Phase 2 report is organized into Study A (recovery), Study B (verification policies), and Study C (reuse validity and overhead). The 48-branch four-environment control belongs to A; the 36-trajectory B1/B2/B3 comparison belongs to B. Experimental failures and extra repetitions are retained as evidence and identified separately. Credentials and the gated source database are not distributed.

## Reproduce without model calls

```bash
git clone https://github.com/annawu8112-web/multi-agent-failure-recovery.git
cd multi-agent-failure-recovery
python3 phase2/reproduce.py --output /tmp/recovery-reproduction
```

Use a new output directory. See [Phase 2 code and reproduction](phase2/source/README.md) and [Phase 1 source](phase1/source/). Python 3.10+ with SQLite and LZMA is required. Aggregate reproduction needs no API key; independent raw-data rescoring requires authorized BookSQL data.

For a fresh model rerun of the report’s 48 + 36 controlled outcomes, use [the dedicated 84-outcome instructions](phase2/source/README.md#fresh-model-experiments). The default `python3 phase2/run_report84.py` previews the exact schedule without model calls.
