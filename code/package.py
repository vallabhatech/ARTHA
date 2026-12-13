#!/usr/bin/env python3
"""Build code.zip only from a complete validated real scored run."""
import argparse,csv,json,shutil,sys,tempfile,zipfile
from pathlib import Path
from artha.evidence import EvidenceStore
from artha.evaluator import HEADER,verify
from artha.llm import canonical

ROOT=Path(__file__).resolve().parent.parent

def main():
    p=argparse.ArgumentParser();p.add_argument('--run-dir',required=True,type=Path);p.add_argument('--dataset',type=Path,default=ROOT/'dataset');p.add_argument('--output',type=Path,default=ROOT/'output.csv');args=p.parse_args()
    with (args.dataset/'marketing_requests.csv').open() as f:requests=list(csv.DictReader(f))
    with args.output.open() as f:
        reader=csv.DictReader(f)
        if reader.fieldnames!=HEADER:raise ValueError('Invalid CSV header')
        rows=list(reader)
    if len(rows)!=500 or {r['case_id'] for r in rows}!={r['case_id'] for r in requests}:raise ValueError('Expected exact 500 scored cases')
    store=EvidenceStore(args.dataset);lookup={r['case_id']:r for r in requests};usage=args.run_dir/'usage.jsonl'
    if not usage.is_file() or not usage.stat().st_size:raise ValueError('Measured usage missing')
    for row in rows:
        out={k:json.loads(v) if k.endswith('_json') else float(v) if k=='unallocated_budget_usd' else v for k,v in row.items()}
        trace=json.loads((args.run_dir/'traces'/(row['case_id']+'.json')).read_text())
        if not trace['passed'] or canonical(trace['output'])!=canonical(out):raise ValueError('Output not identical to passed agent trace')
        verdict=verify(store.case(lookup[row['case_id']]),out,trace['plan'])
        if not verdict['passed']:raise ValueError(str(verdict))
    for filename in ('evaluation.md','usage_report.md'):
        if not (args.run_dir/'evaluation'/filename).is_file():raise ValueError('Evaluation report missing')
    if 'unavailable: pricing' in (args.run_dir/'evaluation'/'usage_report.md').read_text():raise ValueError('Configure pricing before packaging')
    with tempfile.TemporaryDirectory() as td:
        stage=Path(td)
        for path in Path(__file__).parent.rglob('*'):
            rel=path.relative_to(Path(__file__).parent)
            if any(x in ('__pycache__','runs','.cache','.venv') for x in rel.parts) or not path.is_file():continue
            if path.name in ('evaluation.md','usage_report.md') or path.suffix=='.pyc' or path.name.startswith('.env'):continue
            dest=stage/rel;dest.parent.mkdir(parents=True,exist_ok=True);shutil.copy2(path,dest)
        shutil.copytree(args.run_dir/'traces',stage/'traces')
        for filename in ('evaluation.md','usage_report.md'):shutil.copy2(args.run_dir/'evaluation'/filename,stage/'evaluation'/filename)
        shutil.copy2(usage,stage/'evaluation'/'usage.jsonl')
        target=ROOT/'code.zip'
        if target.exists():raise FileExistsError('Move existing code.zip aside first')
        with zipfile.ZipFile(target,'w',zipfile.ZIP_DEFLATED) as z:
            for path in sorted(stage.rglob('*')):
                if path.is_file():z.write(path,path.relative_to(stage))
        with zipfile.ZipFile(target) as z:
            if z.testzip():raise ValueError('ZIP integrity failed')
            if not {'main.py','README.md','evaluation/evaluation.md','evaluation/usage_report.md'}<=set(z.namelist()):raise ValueError('ZIP layout invalid')
    print(target)
if __name__=='__main__':main()
