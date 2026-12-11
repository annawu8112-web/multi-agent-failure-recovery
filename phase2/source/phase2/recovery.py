"""Dependency invalidation and transactional simulated-state compensation.

This module makes no model calls and performs no real external actions.
"""
import copy
import json
import sqlite3
from dataclasses import dataclass, field


@dataclass(frozen=True)
class Artifact:
    id: str
    parents: tuple = ()
    reads: dict = field(default_factory=dict)
    payload: object = None


class DependencyGraph:
    def __init__(self):
        self.artifacts = {}
        self.invalid = set()

    def add(self, artifact):
        if artifact.id in self.artifacts:
            raise ValueError('Artifact IDs are immutable and unique')
        if any(p not in self.artifacts for p in artifact.parents):
            raise ValueError('Unknown parent')
        self.artifacts[artifact.id] = copy.deepcopy(artifact)

    def invalidate(self, faulty_id, current_versions):
        if faulty_id not in self.artifacts:
            raise ValueError('Unknown faulty artifact')
        self.invalid.add(faulty_id)
        for key, artifact in self.artifacts.items():
            if any(current_versions.get(source) != version for source, version in artifact.reads.items()):
                self.invalid.add(key)
        changed = True
        while changed:
            changed = False
            for key, artifact in self.artifacts.items():
                if key not in self.invalid and any(p in self.invalid for p in artifact.parents):
                    self.invalid.add(key)
                    changed = True
        return set(self.invalid)

    def reusable(self, current_versions):
        valid = set()
        # add() enforces parents-before-children insertion order.
        for key, artifact in self.artifacts.items():
            if (key not in self.invalid and all(p in valid for p in artifact.parents)
                    and all(current_versions.get(s) == v for s, v in artifact.reads.items())):
                valid.add(key)
        return valid


class Conflict(RuntimeError):
    pass


class StateStore:
    """Stable rows, field versions, append-only effects and idempotent operations."""
    def __init__(self, path=':memory:'):
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.db.executescript('''
            CREATE TABLE IF NOT EXISTS cells (
                row_id TEXT, field TEXT, value TEXT NOT NULL, version INTEGER NOT NULL,
                owner TEXT NOT NULL, last_writer TEXT NOT NULL DEFAULT 'seed', PRIMARY KEY(row_id,field));
            CREATE TABLE IF NOT EXISTS agent_snapshots (
                tag TEXT, row_id TEXT, field TEXT, value TEXT NOT NULL, version INTEGER NOT NULL,
                PRIMARY KEY(tag,row_id,field));
            CREATE TABLE IF NOT EXISTS versions (key TEXT PRIMARY KEY, version INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS operations (id TEXT PRIMARY KEY, request TEXT NOT NULL, result TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS effects (
                sequence INTEGER PRIMARY KEY AUTOINCREMENT, artifact_id TEXT, operation_id TEXT,
                row_id TEXT, field TEXT, before_value TEXT, before_version INTEGER,
                after_value TEXT, after_version INTEGER, row_version INTEGER,
                irreversible INTEGER NOT NULL DEFAULT 0, compensated INTEGER NOT NULL DEFAULT 0);
            CREATE TABLE IF NOT EXISTS payments (id TEXT PRIMARY KEY, invoice_id TEXT, amount_cents INTEGER);
            CREATE TABLE IF NOT EXISTS audit (sequence INTEGER PRIMARY KEY AUTOINCREMENT, event TEXT NOT NULL);
        ''')

    def close(self):
        self.db.close()

    def _bump(self, key):
        self.db.execute('INSERT INTO versions VALUES (?,1) ON CONFLICT(key) DO UPDATE SET version=version+1',(key,))
        return self.version(key)

    def version(self, key):
        row = self.db.execute('SELECT version FROM versions WHERE key=?',(key,)).fetchone()
        return row[0] if row else 0

    def versions(self):
        return dict(self.db.execute('SELECT key,version FROM versions'))

    def _audit(self, event):
        self.db.execute('INSERT INTO audit(event) VALUES (?)',(json.dumps(event,sort_keys=True),))

    def seed(self, row_id, field, value, owner):
        if owner not in ('agent','external'):
            raise ValueError('Unknown owner')
        with self.db:
            self.db.execute('INSERT INTO cells VALUES (?,?,?,0,?,?)',(str(row_id),field,json.dumps(value),owner,'seed'))

    def seed_many(self, rows):
        """Insert stable initial cells in one transaction; same result as seed()."""
        values=[]
        for row_id,field,value,owner in rows:
            if owner not in ('agent','external'):
                raise ValueError('Unknown owner')
            values.append((str(row_id),field,json.dumps(value),owner,'seed'))
        if not values:
            return
        with self.db:
            self.db.executemany('INSERT INTO cells VALUES (?,?,?,0,?,?)',values)

    def cell(self, row_id, field):
        row = self.db.execute('SELECT * FROM cells WHERE row_id=? AND field=?',(str(row_id),field)).fetchone()
        if row is None:
            raise KeyError((row_id,field))
        result = dict(row)
        result['value'] = json.loads(result['value'])
        return result

    def snapshot_agent(self, tag):
        """Snapshot only agent-owned cells; external fields and payments are excluded."""
        with self.db:
            self.db.execute('DELETE FROM agent_snapshots WHERE tag=?',(tag,))
            self.db.execute("INSERT INTO agent_snapshots(tag,row_id,field,value,version) "
                            "SELECT ?,row_id,field,value,version FROM cells WHERE owner='agent'",(tag,))
        return self.db.execute('SELECT COUNT(*) FROM agent_snapshots WHERE tag=?',(tag,)).fetchone()[0]

    def restore_agent(self, tag):
        """Restore agent-owned cells to a snapshot, never overwriting external writes."""
        result = dict(restored=[], conflicts=[])
        try:
            self.db.execute('BEGIN IMMEDIATE')
            rows = self.db.execute('SELECT row_id,field,value,version FROM agent_snapshots WHERE tag=?',(tag,)).fetchall()
            if not rows:
                raise ValueError('Unknown agent snapshot tag')
            for row in rows:
                cell = self.cell(row['row_id'],row['field'])
                if cell['owner'] != 'agent':
                    raise PermissionError('Snapshot contains a non-agent field')
                if cell['last_writer'] == 'external':
                    result['conflicts'].append(dict(row_id=row['row_id'],field=row['field'],
                                                    reason='external_write_after_snapshot'))
                    continue
                if cell['version'] == row['version'] and json.loads(row['value']) == cell['value']:
                    continue
                self._write(row['row_id'],row['field'],json.loads(row['value']),'agent')
                result['restored'].append(dict(row_id=row['row_id'],field=row['field']))
            self._audit(dict(kind='agent_snapshot_restore',tag=tag,restored=len(result['restored']),
                             conflicts=len(result['conflicts'])))
            self.db.commit()
            return result
        except Exception:
            self.db.rollback()
            raise

    def _write(self, row_id, field, value, writer='agent'):
        self.db.execute('UPDATE cells SET value=?, version=version+1, last_writer=? WHERE row_id=? AND field=?',
                        (json.dumps(value),writer,str(row_id),field))
        self._bump('row:'+str(row_id))
        self._bump('field:'+str(row_id)+':'+field)

    def external_write(self, row_id, field, value):
        # The trusted event harness may simulate an external edit even to an agent field.
        with self.db:
            before = self.cell(row_id,field)
            self._write(row_id,field,value,'external')
            self._audit(dict(kind='external_write',row_id=str(row_id),field=field,before=before['value'],after=value))

    def payment(self, event_id, invoice_id, amount_cents):
        if type(amount_cents) is not int or amount_cents <= 0:
            raise ValueError('Payment must be positive integer cents')
        with self.db:
            old=self.db.execute('SELECT invoice_id,amount_cents FROM payments WHERE id=?',(event_id,)).fetchone()
            if old:
                if tuple(old)!=(str(invoice_id),amount_cents):
                    raise Conflict('Payment ID reused with a different payload')
                return False
            self.db.execute('INSERT INTO payments VALUES (?,?,?)',(event_id,str(invoice_id),amount_cents))
            self._bump('payments')
            self._bump('row:'+str(invoice_id))
            self._audit(dict(kind='payment',id=event_id,invoice_id=str(invoice_id),amount_cents=amount_cents))
        return True

    def commit(self, operation_id, artifact_id, writes, read_versions, irreversible=False):
        """Atomically check recorded sources and write only agent-owned fields."""
        request=json.dumps(dict(artifact_id=artifact_id,writes=writes,reads=read_versions,irreversible=irreversible),sort_keys=True)
        try:
            self.db.execute('BEGIN IMMEDIATE')
            old=self.db.execute('SELECT request,result FROM operations WHERE id=?',(operation_id,)).fetchone()
            if old:
                if old['request']!=request:
                    raise Conflict('Operation ID reused with a different payload')
                self.db.commit()
                return json.loads(old['result'])
            if any(self.version(k)!=v for k,v in read_versions.items()):
                raise Conflict('Source version changed before commit')
            effect_ids=[]
            for row_id, field, value in writes:
                before=self.cell(row_id,field)
                if before['owner']!='agent':
                    raise PermissionError('Cannot overwrite externally owned fields')
                self._write(row_id,field,value)
                after=self.cell(row_id,field)
                cur=self.db.execute('''INSERT INTO effects(artifact_id,operation_id,row_id,field,before_value,
                    before_version,after_value,after_version,row_version) VALUES (?,?,?,?,?,?,?,?,?)''',
                    (artifact_id,operation_id,str(row_id),field,json.dumps(before['value']),before['version'],
                     json.dumps(value),after['version'],self.version('row:'+str(row_id))))
                effect_ids.append(cur.lastrowid)
            if irreversible:
                cur=self.db.execute('INSERT INTO effects(artifact_id,operation_id,irreversible) VALUES (?,?,1)',(artifact_id,operation_id))
                effect_ids.append(cur.lastrowid)
            result=dict(effect_ids=effect_ids)
            self.db.execute('INSERT INTO operations VALUES (?,?,?)',(operation_id,request,json.dumps(result)))
            self._audit(dict(kind='commit',operation_id=operation_id,artifact_id=artifact_id,effects=effect_ids))
            self.db.commit()
            return result
        except Exception:
            self.db.rollback()
            raise

    def compensate(self, invalid_artifacts, granularity='field'):
        """Preserve conflicts; report irreversible effects. No hidden correct values used.

        A reverse chain can restore several prior writes to the same cell. A bridge
        records versions produced by our own compensation, never an external edit.
        """
        if granularity not in ('field','row'):
            raise ValueError('Unknown granularity')
        result=dict(restored=[],conflicts=[],irreversible=[])
        bridge={}
        row_bridge={}
        try:
            self.db.execute('BEGIN IMMEDIATE')
            effects=self.db.execute('SELECT * FROM effects WHERE compensated=0 ORDER BY sequence DESC').fetchall()
            for effect in effects:
                if effect['artifact_id'] not in invalid_artifacts:
                    continue
                ident=effect['sequence']
                if effect['irreversible']:
                    result['irreversible'].append(ident)
                    continue
                key=(effect['row_id'],effect['field'])
                cell=self.cell(*key)
                expected=effect['after_version']
                if key in bridge and bridge[key][0]==expected:
                    expected=bridge[key][1]
                matches=cell['version']==expected and cell['value']==json.loads(effect['after_value'])
                if granularity=='row':
                    expected_row=effect['row_version']
                    if effect['row_id'] in row_bridge and row_bridge[effect['row_id']][0]==expected_row:
                        expected_row=row_bridge[effect['row_id']][1]
                    matches=matches and self.version('row:'+effect['row_id'])==expected_row
                if not matches:
                    result['conflicts'].append(ident)
                    continue
                self._write(*key,json.loads(effect['before_value']))
                bridge[key]=(effect['before_version'],self.cell(*key)['version'])
                row_bridge[effect['row_id']]=(effect['row_version']-1,self.version('row:'+effect['row_id']))
                self.db.execute('UPDATE effects SET compensated=1 WHERE sequence=?',(ident,))
                result['restored'].append(ident)
            self._audit(dict(kind='compensation',granularity=granularity,**result))
            self.db.commit()
            return result
        except Exception:
            self.db.rollback()
            raise
