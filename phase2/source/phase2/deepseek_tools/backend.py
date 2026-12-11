"""Workflow-compatible DeepSeek API backend. Root workflow sources remain immutable."""
import json,time,os
from pathlib import Path
from client import DeepSeekClient
from schema_validation import validate
from run_config import RunConfig

class DeepSeekBackend:
    provider='deepseek'
    def __init__(self,out,shared,timeout_s=None,config=None):
        self.config=config or RunConfig()
        self.timeout_s=self.config.timeout_s if timeout_s is None else timeout_s
        self.out=Path(out);self.shared=shared;self.calls=0;self.known_tokens=0
        self.estimated_cost_usd=0.0
        self.usage_complete=True;self.abort=False;self.schemas={}

    def log(self,event):
        with (self.out/'calls.jsonl').open('a') as f:
            f.write(json.dumps(event)+'\n');f.flush();os.fsync(f.fileno())

    def ask(self,run,role,messages):
        if self.calls>=self.config.max_calls_per_outcome or not self.usage_complete or self.abort:
            raise RuntimeError('Workflow launch guard reached')
        ident='call-'+str(self.shared.begin());self.calls+=1
        directory=self.out/'api'/ident
        schema=self.schemas[role]
        actual=[dict(m) for m in messages]
        schema_text=json.dumps(schema)
        keys=', '.join(schema.get('required',[])) if schema.get('type')=='object' else ''
        actual[0]['content']+=('\nReturn exactly one JSON object with only these required keys ('+keys+
            '); do not copy schema metadata such as "type". Schema: '+schema_text)
        self.log(dict(event='call_started',call_id=ident,run_id=run,role=role,start_epoch=time.time(),request=dict(model=self.config.model,messages=actual,output_schema=schema),native_trace=str(directory.relative_to(self.out))))
        attempt=0
        while True:
            target=directory if attempt==0 else directory.with_name(directory.name+'-transport'+str(attempt))
            client=DeepSeekClient(target,output_limit=self.config.max_output_tokens,
                input_limit=self.config.input_byte_limit,model=self.config.model,timeout_s=self.timeout_s,
                thinking=self.config.thinking,reasoning_effort=self.config.reasoning_effort,rates=self.config.rates)
            result=client.ask(actual,max_tokens=self.config.max_output_tokens)
            if result.get('transport_failure') and attempt<self.config.transport_retries:
                self.log(dict(event='transport_retry',call_id=ident,attempt=attempt+1,
                              native_trace=str(target.relative_to(self.out)),error=result.get('error'),
                              note='No provider response; unbilled infrastructure retry; no model output was replaced.'))
                attempt+=1
                continue
            result['transport_attempts']=attempt+1
            break
        if result['success']:
            try:validate(result['output'],schema)
            except ValueError as exc:result['success']=False;result['schema_error']=str(exc)
        self.usage_complete=result['usage_complete'];cost=result['cost']
        # Zero placeholders in legacy accounting are never evidence of zero cost;
        # native result retains null cost and the unknown flag stops further calls.
        i=cost['input_tokens'] if cost else 0;o=cost['output_tokens'] if cost else 0
        self.known_tokens+=i+o
        self.estimated_cost_usd+=cost['estimated_peak_cost_usd'] if cost else 0.0
        self.abort=not result['success']
        record=dict(call_id=ident,run_id=run,role=role,success=result['success'],usage_complete=self.usage_complete,input_tokens=i,output_tokens=o,
            cached_input_tokens=(cost['cached_input_tokens'] or 0) if cost else 0,latency_s=result['latency_s'],
            isolation_violation=bool(result.get('tool_calls_present')),provider=self.provider,
            requested_model=self.config.model,returned_model=result.get('returned_model'),http_status=result.get('http_status'),
            finish_reason=result.get('finish_reason'),error=result.get('error') or result.get('schema_error'),
            transport_attempts=result.get('transport_attempts',1),
            estimated_peak_cost_usd=cost['estimated_peak_cost_usd'] if cost else None)
        self.shared.finish(record)
        self.log(dict(event='call_completed' if result['success'] else 'call_failed',**record))
        client.save('workflow_result.json',result)
        if not result['success']:raise RuntimeError('DeepSeek call failed; inspect preserved API trace')
        return result['output']

