"""Deterministic non-model backend for offline harness validation only.

This backend never contacts a provider. It exists so the full workflow,
coverage gate, resume logic, ledgers and analysis can be exercised without
spending money or fabricating model behaviour. Every artifact it writes is
labelled offline_deterministic and analysis refuses to treat it as formal.
"""
import json
import time
from pathlib import Path

from reuse_contracts import expected_plan


class OfflineBackend:
    provider = 'offline_deterministic'

    def __init__(self, out, shared, task, config=None):
        self.out = Path(out)
        self.shared = shared
        self.task = task
        self.config = config
        self.calls = 0
        self.known_tokens = 0
        self.usage_complete = True
        self.abort = False
        self.schemas = {}

    def log(self, event):
        with (self.out / 'calls.jsonl').open('a') as stream:
            stream.write(json.dumps(event) + '\n')

    def _sql(self):
        task = self.task
        return ("SELECT invoice_id, issued, due, outstanding_cents FROM invoice_snapshot"
                f" WHERE issued <= '{task['issue_cutoff']}' AND due >= '{task['due_start']}'"
                f" AND due <= '{task['due_end']}'"
                f" AND outstanding_cents > {task['minimum_outstanding_cents']}"
                " ORDER BY invoice_id")

    def ask(self, run, role, messages):
        if self.calls >= 16 or self.abort:
            raise RuntimeError('Offline launch guard reached')
        ident = 'call-' + str(self.shared.begin())
        self.calls += 1
        directory = self.out / 'api' / ident
        directory.mkdir(parents=True, exist_ok=False)
        context = json.loads(messages[1]['content'])['context']
        if role == 'p2_A':
            output = {'sql': self._sql()}
        elif role == 'p2_B':
            output = expected_plan(self.task)
        elif role == 'p2_C':
            output = {'tool': 'execute_plan', 'artifact_id': context['plan_artifact_id']}
        elif role == 'p2_R':
            output = {'rows': context['rows'], 'source_artifact_id': context['tool_artifact_id']}
        elif role in ('p2_verify_A', 'p2_verify_B'):
            output = {'accept': True, 'reason': 'offline deterministic stand-in'}
        else:
            raise ValueError('Unknown role: ' + role)
        started = time.monotonic()
        (directory / 'request.json').write_text(json.dumps(
            dict(provider=self.provider, role=role, messages=messages), indent=2) + '\n')
        result = dict(success=True, usage_complete=True, output=output, provider=self.provider,
                      offline_deterministic=True, requested_model='none', returned_model='offline_deterministic',
                      http_status=None, finish_reason='offline', tool_calls_present=False,
                      cost=dict(input_tokens=0, output_tokens=0, cached_input_tokens=0,
                                estimated_peak_cost_usd=0.0, note='offline stand-in: no provider call'),
                      latency_s=time.monotonic() - started)
        (directory / 'result.json').write_text(json.dumps(result, indent=2) + '\n')
        record = dict(call_id=ident, run_id=run, role=role, success=True, usage_complete=True,
                      input_tokens=0, output_tokens=0, cached_input_tokens=0,
                      latency_s=result['latency_s'], isolation_violation=False,
                      provider=self.provider, requested_model='none',
                      returned_model='offline_deterministic', http_status=None,
                      finish_reason='offline', error=None, estimated_peak_cost_usd=0.0,
                      offline_deterministic=True)
        self.shared.finish(record)
        self.log(dict(event='call_completed', **record))
        return output
