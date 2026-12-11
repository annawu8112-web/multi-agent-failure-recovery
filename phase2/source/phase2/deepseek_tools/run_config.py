"""Frozen DeepSeek run configuration for the Phase 2 formal runner.

The API key is read only from DEEPSEEK_API_KEY by client.py. Nothing here
persists, echoes or derives a secret. Every value that affects inference is
serialized into the run manifest so a resumed session can prove it used the
same settings.
"""
import hashlib
import json
import os
from dataclasses import asdict, dataclass, field

from client import MODEL_RATES

# USD per million tokens, peak list prices recorded 2026-12-09 in client.py.
DEFAULT_RATES = MODEL_RATES['deepseek-flash']


@dataclass(frozen=True)
class RunConfig:
    """Single source of truth for model, inference and resource settings."""
    model: str = field(default_factory=lambda: os.environ.get('DEEPSEEK_MODEL') or 'deepseek-flash')
    thinking: str = 'enabled'
    reasoning_effort: str = 'low'
    response_format: str = 'json_object'
    max_output_tokens: int = 8192
    max_output_tokens_diagnostic: int = 4096
    input_byte_limit: int = 128000
    input_byte_limit_diagnostic: int = 32000
    timeout_s: int = 300
    max_calls_per_outcome: int = 16
    token_threshold_per_outcome: int = 120000
    elapsed_threshold_s: int = 3600
    max_calls_total: int = 12000
    max_cost_usd_total: float = 50.0
    consecutive_failure_stop: int = 3
    transport_retries: int = 1
    workers: int = 1
    retries: int = 0
    rates: dict = field(default_factory=dict)

    def __post_init__(self):
        if self.model != self.model.strip() or not self.model:
            raise ValueError('Model id must be a nonempty trimmed string')
        if self.thinking not in ('enabled', 'disabled'):
            raise ValueError('thinking must be enabled or disabled')
        if self.reasoning_effort not in ('low', 'high', 'max'):
            raise ValueError('reasoning_effort must be low, high or max')
        if self.response_format != 'json_object':
            raise ValueError('Only json_object response format is frozen')
        for name in ('max_output_tokens', 'max_output_tokens_diagnostic', 'input_byte_limit',
                     'input_byte_limit_diagnostic', 'timeout_s', 'max_calls_per_outcome',
                     'token_threshold_per_outcome', 'elapsed_threshold_s', 'max_calls_total',
                     'consecutive_failure_stop', 'workers'):
            value = getattr(self, name)
            if type(value) is not int or value <= 0:
                raise ValueError(name + ' must be a positive integer')
        if type(self.retries) is not int or self.retries != 0:
            raise ValueError('No automatic retries are allowed by the frozen protocol')
        if type(self.transport_retries) is not int or not 0 <= self.transport_retries <= 2:
            raise ValueError('transport_retries must be 0, 1 or 2')
        if self.workers != 1:
            raise ValueError('Formal DeepSeek protocol is frozen at one worker')
        if self.retries != 0:
            raise ValueError('No automatic retries are allowed by the frozen protocol')
        if self.max_calls_per_outcome > 16:
            raise ValueError('Per-outcome call ceiling may not exceed the workflow guard')
        if type(self.max_cost_usd_total) not in (int, float) or self.max_cost_usd_total <= 0:
            raise ValueError('max_cost_usd_total must be a positive number')
        expected = set(DEFAULT_RATES)
        if not self.rates:
            if self.model not in MODEL_RATES:
                raise ValueError('No frozen pricing for model: ' + self.model)
            object.__setattr__(self, 'rates', dict(MODEL_RATES[self.model]))
        if set(self.rates) != expected or any(type(v) not in (int, float) or v < 0 for v in self.rates.values()):
            raise ValueError('rates must be the three frozen nonnegative prices')
        if self.model in MODEL_RATES and self.rates != MODEL_RATES[self.model]:
            raise ValueError('Frozen rates do not match the selected model')

    def as_dict(self):
        return asdict(self)

    def digest(self):
        return hashlib.sha256(json.dumps(self.as_dict(), sort_keys=True).encode()).hexdigest()

    @classmethod
    def from_mapping(cls, value):
        """Rebuild from a frozen manifest; unknown or missing keys are refused."""
        if not isinstance(value, dict):
            raise ValueError('Config mapping required')
        allowed = set(cls.__dataclass_fields__)
        if set(value) != allowed:
            raise ValueError('Config keys mismatch frozen schema: ' + str(sorted(set(value) ^ allowed)))
        return cls(**value)

    @classmethod
    def load(cls, path):
        return cls.from_mapping(json.loads(path.read_text()))
