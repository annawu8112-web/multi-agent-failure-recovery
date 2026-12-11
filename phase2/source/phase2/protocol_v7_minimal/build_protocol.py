"""Build frozen protocol v7 for the minimal 316-slot experiment."""
import hashlib
import json
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SOURCE = ROOT / 'protocol_v6_supplement'
OUT = ROOT / 'protocol_v7_minimal'
FILES = ['tasks.json', 'generation_prompts.json', 'task_targets.json']
CODE = ['run_minimal_316.py', 'run_supplementary.py', 'supplementary_workflow.py',
        'v5_workflow.py', 'formal_workflow.py', 'm2_workflow.py', 'reuse_workflow.py',
        'pilot_workflow.py', 'recovery.py', 'outbox.py', 'build_registry.py',
        'deepseek_tools/run_phase2.py', 'deepseek_tools/run_config.py',
        'deepseek_tools/backend.py', 'deepseek_tools/client.py',
        'deepseek_tools/offline_backend.py']


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def main():
    OUT.mkdir(exist_ok=True)
    for name in FILES:
        shutil.copy2(SOURCE / name, OUT / name)
    v6 = json.loads((SOURCE / 'supplement.json').read_text())
    supplement = dict(
        version='7.0-minimal-316',
        mode='minimal_316_supplement',
        status='frozen_pending_execution',
        source_protocol='phase2/protocol_v6_supplement',
        source_results=dict(
            v6='phase2/results/supp_full_20261210',
            commit_time='phase2/results/v5_commit_time_rescore_20261210',
            audit='phase2/results/v5_independent_audit_20261210',
        ),
        config=v6['config'],
        selection=dict(
            a=dict(tasks=['T02', 'T08'], faults=['incorrect_result', 'stale_output', 'action_timeout'],
                   environments=['stable', 'external_note', 'external_payment', 'external_conflict'],
                   repetitions=3, methods=['M1', 'M2', 'M3', 'M3R'],
                   expected_prefixes=36, expected_branches=144,
                   mapping='T02: stable+external_note; T08: external_payment+external_conflict; '
                           'each task 6 configurations, fixed before results'),
            b=dict(tasks=['T03', 'T05'], faults=['incorrect_result', 'stale_output',
                                                'malicious_instruction'],
                   environments=['stable', 'external_payment'], repetitions=3,
                   strategies=['B1', 'B2', 'B3'],
                   expected_configs=12, expected_trajectories=108),
            c=dict(status='blocked_unsupported_new_task_structure',
                   expected_slots=64,
                   reason='The current bounded single-query workflow has no independent fork-join '
                          'or new plan-contract implementation; no C model calls are made.'),
        ),
        invariants=[
            'A uses new shared prefixes and guarded M1/M2/M3/M3R.',
            'B1 and B3 use the same initial verification; B2 and B3 use the same M3R recovery.',
            'B3 skips recovery only when the fault was repaired and the active path is valid.',
            'Old v5/v6 results are not included in the new denominators.',
        ],
        created_utc='2026-12-10T00:00:00Z',
    )
    (OUT / 'supplement.json').write_text(json.dumps(supplement, indent=2) + '\n')
    hashes = {name: sha(OUT / name) for name in FILES}
    hashes.update({'code/' + name: sha(ROOT / name) for name in CODE if (ROOT / name).exists()})
    hashes['supplement.json'] = sha(OUT / 'supplement.json')
    (OUT / 'manifest.json').write_text(json.dumps(hashes, indent=2) + '\n')
    print(json.dumps(dict(output=str(OUT), files=len(hashes)), indent=2))


if __name__ == '__main__':
    main()
