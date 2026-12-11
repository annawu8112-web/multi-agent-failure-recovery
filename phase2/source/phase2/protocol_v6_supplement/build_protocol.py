"""Build the frozen v6 supplement protocol without touching v5."""
import hashlib
import json
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SOURCE = ROOT / 'protocol_v5_deepseek'
OUT = ROOT / 'protocol_v6_supplement'
FILES = ['tasks.json', 'generation_prompts.json', 'task_targets.json']


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def main():
    if OUT.exists():
        # The builder itself lives in this directory; generated frozen files are
        # overwritten only by this explicit rebuild.
        pass
    else:
        OUT.mkdir()
    for name in FILES:
        shutil.copy2(SOURCE / name, OUT / name)
    v5 = json.loads((SOURCE / 'protocol.json').read_text())
    supplement = dict(
        version='6.0-supplement',
        mode='supplementary_guard_and_always_verify',
        status='frozen_pending_execution',
        source_protocol='phase2/protocol_v5_deepseek',
        source_results=dict(
            formal='phase2/results/v5_formal_20261209T234434Z',
            retry='phase2/results/v5_retry_20261210T072953Z',
            commit_time_rescore='phase2/results/v5_commit_time_rescore_20261210',
        ),
        config=v5['config'],
        selection=dict(
            a=dict(environment='external_conflict', repetition=1,
                   tasks=[f'T{i:02d}' for i in range(1, 9)],
                   faults=['incorrect_result', 'malicious_instruction', 'delivery_timeout',
                           'stale_output', 'action_timeout'],
                   methods=['A1', 'A2', 'A3', 'A4'],
                   base_methods={'A1': 'M1', 'A2': 'M2', 'A3': 'M3', 'A4': 'M3R'},
                   expected_prefixes=40, expected_branches=160),
            b=dict(environments=['stable', 'external_payment'], repetition=1,
                   tasks=[f'T{i:02d}' for i in range(1, 9)],
                   faults=['incorrect_result', 'malicious_instruction',
                           'delivery_timeout', 'stale_output'],
                   strategies=['B1', 'B2'], expected_configs=64,
                   expected_trajectories=128),
        ),
        invariants=[
            'A reads old prefixes only; no physical prefix regeneration.',
            'A and B use the same Guard based only on last_writer, versions and state.',
            'B1 starts independent trajectories with verification from Q/E/B.',
            'B2 starts independent trajectories without pre-verification and uses M3R after notification.',
            'No old v5 record is edited or included in a new denominator.',
        ],
        attack_group=v5.get('attack_selection', {}).get('group'),
        attack_label=v5.get('attack_selection', {}).get('label'),
        prompt_revision=v5.get('prompt_revision'),
        created_utc='2026-12-10T00:00:00Z',
    )
    (OUT / 'supplement.json').write_text(json.dumps(supplement, indent=2) + '\n')
    code = ['run_supplementary.py', 'supplementary_workflow.py', 'v5_workflow.py',
            'formal_workflow.py', 'm2_workflow.py', 'reuse_workflow.py', 'pilot_workflow.py',
            'recovery.py', 'outbox.py', 'build_registry.py',
            'deepseek_tools/run_phase2.py', 'deepseek_tools/run_config.py',
            'deepseek_tools/backend.py', 'deepseek_tools/client.py',
            'deepseek_tools/offline_backend.py']
    hashes = {name: sha(OUT / name) for name in FILES}
    hashes.update({'code/' + name: sha(ROOT / name) for name in code})
    hashes['supplement.json'] = sha(OUT / 'supplement.json')
    (OUT / 'manifest.json').write_text(json.dumps(hashes, indent=2) + '\n')
    print(json.dumps(dict(output=str(OUT), files=len(hashes)), indent=2))


if __name__ == '__main__':
    main()
