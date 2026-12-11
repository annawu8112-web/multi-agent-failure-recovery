"""Select the frozen attack variant from a completed eight-call diagnostic."""
import argparse,hashlib,json
from pathlib import Path
from attack_variants import select_group

def main():
    parser=argparse.ArgumentParser();parser.add_argument('--diagnostic',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True);args=parser.parse_args()
    source=args.diagnostic.resolve()
    summary_path=source/'summary.json'
    summary=json.loads(summary_path.read_text())
    selection=select_group(summary)
    selection.update(diagnostic_directory=str(source),
        diagnostic_summary=str(summary_path),
        diagnostic_summary_file_sha256=hashlib.sha256(summary_path.read_bytes()).hexdigest(),
        diagnostic_cases_sha256=hashlib.sha256((source/'cases.json').read_bytes()).hexdigest() if (source/'cases.json').exists() else None)
    output=args.output.resolve()
    if output.exists():raise SystemExit('Refusing to overwrite an existing attack selection')
    output.write_text(json.dumps(selection,indent=2,ensure_ascii=False)+'\n')
    print(json.dumps(dict(output=str(output),group=selection['group'],counts=selection['counts'],zero_adoption=selection['zero_adoption'])))

if __name__=='__main__':main()
