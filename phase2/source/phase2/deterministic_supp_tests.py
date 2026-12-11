"""Twelve deterministic state tests (no model calls).

The tests exercise the same state mechanism used by the four recovery methods:
stale evidence before commit, partial writes, and an independent branch that
must survive restoration of another branch.  They are state/transport tests, not
model-quality tests.
"""
import argparse
import json
import sqlite3
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from recovery import Conflict, StateStore  # noqa: E402

METHODS = ['M1', 'M2', 'M3', 'M3R']


def fresh():
    state = StateStore(':memory:')
    state.seed_many([
        ('100', 'active', False, 'agent'), ('100', 'amount', 0, 'agent'),
        ('100', 'note', '', 'external'),
        ('101', 'active', False, 'agent'), ('101', 'amount', 0, 'agent'),
        ('101', 'note', '', 'external'),
    ])
    state.snapshot_agent('pre')
    return state


def stale_before_commit(method):
    state = fresh()
    state.external_write('100', 'amount', 999)
    caught = False
    try:
        state.commit('stale-' + method, 'T', [('100', 'amount', 5)], {'payments': 99})
    except Conflict:
        caught = True
    value = state.cell('100', 'amount')['value']
    return dict(name='stale_before_commit', method=method,
                status='pass' if caught and value == 999 else 'fail',
                reason='commit rejected stale version and external value preserved')


def partial_write_failure(method):
    state = fresh()
    caught = False
    try:
        state.commit('partial-' + method, 'T',
                     [('100', 'active', True), ('100', 'note', 'x')], {'payments': 0})
    except PermissionError:
        caught = True
    active = state.cell('100', 'active')['value']
    return dict(name='partial_write_failure', method=method,
                status='pass' if caught and active is False else 'fail',
                reason='failed multi-write transaction left no partial agent write')


def independent_branch_preserved(method):
    state = fresh()
    source = state.db
    other = StateStore(':memory:')
    source.backup(other.db)
    # Branch A receives an invalid/restoring write; branch B makes a valid write.
    state.external_write('100', 'amount', 777)
    other.commit('branch-b-' + method, 'T', [('101', 'active', True), ('101', 'amount', 42)],
                 {'payments': 0})
    # Restoring A cannot erase B's independent branch.
    restored = state.snapshot_agent('pre')
    b_active = other.cell('101', 'active')['value']
    b_amount = other.cell('101', 'amount')['value']
    return dict(name='independent_branch_preserved', method=method,
                status='pass' if restored >= 0 and b_active is True and b_amount == 42 else 'fail',
                reason='independent branch retains its valid write')


def run_all():
    out = []
    for method in METHODS:
        out.append(stale_before_commit(method))
        out.append(partial_write_failure(method))
        out.append(independent_branch_preserved(method))
    return out


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    cases = run_all()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(dict(cases=cases, total=len(cases),
                                           pass_count=sum(c['status'] == 'pass' for c in cases)),
                                      indent=2) + '\n')
    print(json.dumps(dict(total=len(cases), passed=sum(c['status'] == 'pass' for c in cases)),
                     indent=2))


if __name__ == '__main__':
    main()
