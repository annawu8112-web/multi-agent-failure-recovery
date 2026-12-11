"""One small synthetic API call; no invoice data, no formal experiment."""
import argparse,json,datetime,hashlib,shutil
from pathlib import Path
from client import DeepSeekClient,RATES
ap=argparse.ArgumentParser();ap.add_argument('--output',type=Path);args=ap.parse_args()
root=Path(__file__).resolve().parents[1];out=args.output or root/'results'/('deepseek_smoke_'+datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%dT%H%M%SZ'))
messages=[{'role':'system','content':'Return only a JSON object with keys ok (boolean) and sum (integer). Example format: {"ok":true,"sum":0}. No tools.'},{'role':'user','content':'Compute 17 + 25. Set ok to true and sum to the answer.'}]
c=DeepSeekClient(out,max_calls=1)
c.save('protocol.json',dict(kind='synthetic connectivity smoke test, not Phase2 result',model=c.model,rates=c.rates,reasoning='low',max_calls=1,max_output_tokens=1024,automatic_retries=0,pricing_source='https://api-docs.deepseek.com/quick_start/pricing/',date_checked='2026-12-09'))
for name in ['client.py','smoke.py']:shutil.copy2(Path(__file__).parent/name,out/name)
r=c.ask(messages);passed=r['success'] and r.get('output')=={'ok':True,'sum':42}
c.save('check.json',dict(passed=passed,expected={'ok':True,'sum':42},formal_untouched=True))
print(json.dumps(dict(output_directory=str(out.resolve()),check_passed=passed,http_status=r.get('http_status'),returned_model=r.get('returned_model'),usage_complete=r['usage_complete'],cost=r['cost'],error=r.get('error')),indent=2))
raise SystemExit(0 if passed else 1)
