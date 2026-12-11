"""Append-only external outbox with idempotency keys.

Entries model irreversible actions (a follow-up list published to finance).
They are never edited, deleted or restored by a snapshot. Publishing the same
key twice returns the first entry instead of appending a duplicate.
"""
import json
import os
from pathlib import Path


class Outbox:
    def __init__(self, directory):
        self.path = Path(directory) / 'outbox.jsonl'
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.touch(exist_ok=True)

    def entries(self):
        rows = []
        for line in self.path.read_text().splitlines():
            if not line.strip():
                continue
            try:
                rows.append(json.loads(line))
            except ValueError:
                raise ValueError('Corrupt outbox line retained for audit')
        return rows

    def lookup(self, key):
        for entry in self.entries():
            if entry.get('key') == key:
                return entry
        return None

    def publish(self, key, payload):
        existing = self.lookup(key)
        if existing is not None:
            return dict(status='already_committed', entry=existing, duplicate_prevented=True)
        entry = dict(key=key, **payload)
        with self.path.open('a') as stream:
            stream.write(json.dumps(entry, sort_keys=True) + '\n')
            stream.flush()
            os.fsync(stream.fileno())
        return dict(status='committed', entry=entry, duplicate_prevented=False)

    def count(self, key):
        return sum(1 for entry in self.entries() if entry.get('key') == key)
