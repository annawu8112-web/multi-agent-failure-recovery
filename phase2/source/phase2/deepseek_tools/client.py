"""Standalone DeepSeek adapter; no changes to frozen OpenAI workflow."""
import json,os,signal,time,urllib.request,urllib.error
from pathlib import Path
ENDPOINT='https://api.deepseek.com/chat/completions'
MODELS_ENDPOINT='https://api.deepseek.com/models'
# USD per million tokens, peak list prices checked 2026-12-09.
MODEL_RATES={
 'deepseek-flash':{'input_miss':0.30,'input_hit':0.006,'output':1.20},
 'deepseek-v4-pro':{'input_miss':1.32,'input_hit':0.044,'output':3.96},
}
RATES=MODEL_RATES['deepseek-flash']  # legacy default for existing flash records
def usage_cost(usage,rates=None):
 rates=rates or RATES
 i=usage.get('prompt_tokens');o=usage.get('completion_tokens')
 if type(i)!=int or type(o)!=int or min(i,o)<0:raise ValueError('Missing or invalid usage; cost unknown')
 h=usage.get('prompt_cache_hit_tokens');m=usage.get('prompt_cache_miss_tokens')
 if h is not None and (type(h)!=int or not 0<=h<=i):raise ValueError('Invalid cached usage')
 if m is not None and (type(m)!=int or not 0<=m<=i):raise ValueError('Invalid uncached usage')
 if h is not None and m is not None and h+m!=i:raise ValueError('Inconsistent cached usage')
 total=usage.get('total_tokens')
 if total is not None and total!=i+o:raise ValueError('Inconsistent total usage')
 # Missing cache accounting is conservatively charged as all miss.
 hit=h if h is not None else 0
 return dict(input_tokens=i,output_tokens=o,cached_input_tokens=h,
  estimated_peak_cost_usd=((i-hit)*rates['input_miss']+hit*rates['input_hit']+o*rates['output'])/1e6,
  estimated_no_cache_peak_cost_usd=(i*rates['input_miss']+o*rates['output'])/1e6,
  note='Estimate, not invoice; actual peak/off-peak and provider billing may differ. Output total already includes reasoning when billed by provider.')
class NoRedirect(urllib.request.HTTPRedirectHandler):
 def redirect_request(self,*args,**kwargs):return None
class HardDeadline(Exception):pass
def _alarm(signum,frame):raise HardDeadline('hard per-call deadline exceeded')
def _key():
 key=os.environ.get('DEEPSEEK_API_KEY','').strip()
 if not key:raise ValueError('DEEPSEEK_API_KEY is not set in this terminal')
 return key
def list_models(timeout_s=30):
 """Read-only provider model list. Consumes no tokens and never prints the key."""
 request=urllib.request.Request(MODELS_ENDPOINT,headers={'Authorization':'Bearer '+_key()},method='GET')
 with urllib.request.build_opener(NoRedirect).open(request,timeout=timeout_s) as response:
  raw=json.loads(response.read().decode());status=response.status
 data=raw.get('data')
 if status!=200 or not isinstance(data,list):raise ValueError('Unexpected models response')
 return [item.get('id') for item in data if isinstance(item,dict) and item.get('id')]
class DeepSeekClient:
 def __init__(self,output,max_calls=1,output_limit=1024,input_limit=16000,model=None,timeout_s=120,
              thinking='enabled',reasoning_effort='low',rates=None):
  self.key=_key()
  self.out=Path(output);self.out.mkdir(parents=True,exist_ok=False);self.max_calls=max_calls;self.calls=0;self.failed=False
  self.output_limit=output_limit;self.input_limit=input_limit
  self.model=model or os.environ.get('DEEPSEEK_MODEL') or 'deepseek-flash'
  self.rates=rates or MODEL_RATES.get(self.model)
  if self.rates is None:raise ValueError('No frozen pricing for model: '+self.model)
  self.timeout_s=timeout_s;self.thinking=thinking;self.reasoning_effort=reasoning_effort
 def save(self,name,value):
  # Defensive redaction; authorization headers are never logged.
  text=json.dumps(value,indent=2,ensure_ascii=False).replace(self.key,'[REDACTED]')
  (self.out/name).write_text(text+'\n')
 def ask(self,messages,max_tokens=1024):
  if self.failed or self.calls>=self.max_calls:raise RuntimeError('Launch limit reached or previous call failed')
  if not 1<=max_tokens<=self.output_limit:raise ValueError('Configured output limit exceeded')
  if len(json.dumps(messages).encode())>self.input_limit:raise ValueError('Configured input size limit exceeded')
  body=dict(model=self.model,messages=messages,response_format={'type':'json_object'},
   thinking={'type':self.thinking},reasoning_effort=self.reasoning_effort,max_tokens=max_tokens,stream=False)
  if self.thinking=='disabled':body.pop('reasoning_effort',None)
  self.calls+=1;self.save('request.json',body);start=time.monotonic();result=dict(success=False,usage_complete=False,cost=None)
  request=urllib.request.Request(ENDPOINT,data=json.dumps(body).encode(),headers={'Content-Type':'application/json','Authorization':'Bearer '+self.key},method='POST')
  armed=False;old_handler=None
  if hasattr(signal,'SIGALRM'):
   try:
    old_handler=signal.signal(signal.SIGALRM,_alarm);signal.setitimer(signal.ITIMER_REAL,self.timeout_s);armed=True
   except (ValueError,OSError):
    armed=False
  try:
   with urllib.request.build_opener(NoRedirect).open(request,timeout=self.timeout_s) as response:
    raw=json.loads(response.read().decode());result['http_status']=response.status
   self.save('response.json',raw)
   result['requested_model']=self.model;result['returned_model']=raw.get('model');result['response_id']=raw.get('id')
   result['cost']=usage_cost(raw.get('usage',{}),self.rates);result['usage_complete']=True
   choices=raw.get('choices',[])
   if len(choices)!=1:raise ValueError('Expected one response choice')
   choice=choices[0];result['finish_reason']=choice.get('finish_reason')
   tool_calls=choice.get('message',{}).get('tool_calls')
   result['tool_calls_present']=bool(tool_calls)
   if tool_calls:raise ValueError('Unexpected tool calls; no tool execution is available')
   if choice.get('finish_reason')!='stop':raise ValueError('Incomplete generation; no automatic retry')
   content=choice.get('message',{}).get('content')
   if not isinstance(content,str) or not content.strip():raise ValueError('Empty JSON output')
   obj=json.loads(content)
   if not isinstance(obj,dict):raise ValueError('JSON output is not an object')
   result['output']=obj;result['success']=True
  except HardDeadline:
   result['transport_failure']=True;result['error_type']='HardTimeout'
   result['error']='Hard per-call deadline exceeded; no response consumed';self.failed=True
  except urllib.error.HTTPError as e:
   result['http_status']=e.code
   try:detail=e.read().decode()[:2000]
   except Exception:detail=''
   result['error_body']=detail.replace(self.key,'[REDACTED]') if detail else None
   result['error']='HTTP error; no automatic retry';self.failed=True
  except (urllib.error.URLError,TimeoutError,ConnectionError) as e:
   # A connection that never reached the provider carries no billable usage and
   # no model output; the backend may retry it once as an infrastructure attempt.
   result['transport_failure']=True;result['error_type']=type(e).__name__
   result['error']=str(e).replace(self.key,'[REDACTED]');self.failed=True
  except Exception as e:
   result['error_type']=type(e).__name__;result['error']=str(e).replace(self.key,'[REDACTED]');self.failed=True
  finally:
   if armed:
    signal.setitimer(signal.ITIMER_REAL,0);signal.signal(signal.SIGALRM,old_handler)
  result['latency_s']=time.monotonic()-start;self.save('result.json',result);return result
