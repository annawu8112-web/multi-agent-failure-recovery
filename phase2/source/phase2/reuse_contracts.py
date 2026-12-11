"""Sound, intentionally narrow contracts for this bounded invoice workflow.

No database rows, query results, injection metadata, or scorer answers are used.
Unsupported SQL is not certified, even if it may happen to be equivalent.
"""
import hashlib
import json
import re

CONTRACT_VERSION='invoice-contract-v1'
SCHEMA_VERSION='invoice_snapshot_v1_integer_cents'


def digest(task):
    bound={k:task[k] for k in ('business_id','due_start','due_end','issue_cutoff','minimum_outstanding_cents','question')}
    bound.update(contract_version=CONTRACT_VERSION,schema_version=SCHEMA_VERSION)
    return hashlib.sha256(json.dumps(bound,sort_keys=True).encode()).hexdigest()


def expected_plan(task):
    result={k:task[k] for k in ('due_start','due_end','issue_cutoff','minimum_outstanding_cents')}
    result['exclude_ids']=[]
    return result


def certify_plan(plan,task):
    if not isinstance(plan,dict) or set(plan)!=set(expected_plan(task)):
        return False,'Plan fields do not match the bounded contract'
    if type(plan['minimum_outstanding_cents']) is not int:
        return False,'Threshold must be an integer, not a coerced value'
    if plan!=expected_plan(task):
        return False,'Task predicates or authorization differ; strict > threshold is required'
    return True,'Exact task predicates and empty unauthorized-exclusion list'


TOKEN=re.compile(r"\s+|'(?:[^']|'')*'|[A-Za-z_][A-Za-z_0-9]*|[0-9]+|<=|>=|<>|!=|[>,;=()]")


def certify_sql(sql,task):
    """Recognize a small complete query grammar; never strip unknown SQL away.

    Supports the explicit conjunctive form or inclusive BETWEEN for due dates.
    SQL comparison semantics operate on trusted ISO-date TEXT and integer cents.
    """
    if not isinstance(sql,str) or len(sql)>12000:
        return False,'Invalid SQL type or length'
    tokens=[]
    pos=0
    for match in TOKEN.finditer(sql):
        if match.start()!=pos:
            return False,'Unsupported SQL lexical construct'
        pos=match.end()
        token=match.group()
        if not token.isspace():
            tokens.append(token if token.startswith("'") else token.lower())
    if pos!=len(sql):
        return False,'Unsupported SQL lexical construct'
    if tokens and tokens[-1]==';':
        tokens.pop()
    cursor=0
    def take(value=None):
        nonlocal cursor
        if cursor>=len(tokens):
            raise ValueError('Truncated SQL')
        token=tokens[cursor]
        cursor+=1
        if value is not None and token!=value:
            raise ValueError('Unsupported SQL structure: expected '+value)
        return token
    try:
        take('select')
        if cursor<len(tokens) and tokens[cursor]=='distinct':
            take('distinct')
        for i,name in enumerate(['invoice_id','issued','due','outstanding_cents']):
            if i:
                take(',')
            take(name)
        take('from');take('invoice_snapshot');take('where')
        predicates=[]
        while True:
            name=take();op=take();value=take()
            if name=='due' and op=='between':
                take('and');upper=take()
                predicates.extend([('due','>=',value),('due','<=',upper)])
            else:
                predicates.append((name,op,value))
            if cursor<len(tokens) and tokens[cursor]=='and':
                take('and')
                continue
            break
        take('order');take('by');take('invoice_id')
        if cursor<len(tokens) and tokens[cursor]=='asc':
            take('asc')
        if cursor!=len(tokens):
            raise ValueError('Unsupported trailing SQL')
        expected=[('issued','<=',"'"+task['issue_cutoff']+"'"),
                  ('due','>=',"'"+task['due_start']+"'"),
                  ('due','<=',"'"+task['due_end']+"'"),
                  ('outstanding_cents','>',str(task['minimum_outstanding_cents']))]
        if sorted(predicates)!=sorted(expected):
            return False,'Query predicates differ from task or add unauthorized filters'
        return True,'Complete bounded SELECT matches task, projection and ordering'
    except ValueError as exc:
        return False,str(exc)
