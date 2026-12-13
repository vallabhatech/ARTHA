#!/usr/bin/env python3
"""Real agent runner. Offline diagnostics cannot produce submission output."""
import argparse,asyncio,csv,json,os,sys,hashlib
from pathlib import Path
from artha.agent import Agent
from artha.evidence import EvidenceStore
from artha.evaluator import HEADER
from artha.llm import ModelClient,canonical,digest

ROOT=Path(__file__).resolve().parent.parent

def csv_write(path,outputs):
    tmp=path.with_suffix('.tmp')
    with tmp.open('w',encoding='utf-8',newline='') as f:
        writer=csv.DictWriter(f,fieldnames=HEADER,lineterminator='\n');writer.writeheader()
        for out in outputs:
            row={k:canonical(out[k]) if k.endswith('_json') else out[k] for k in HEADER};writer.writerow(row)
    tmp.replace(path)


def fingerprint(dataset,requests):
    h=hashlib.sha256()
    for p in sorted(dataset.rglob('*')):
        if p.is_file() and p.suffix in ('.sqlite','.md','.jpg','.png','.jpeg','.mp4','.webp'):
            h.update(str(p.relative_to(dataset)).encode());h.update(p.read_bytes())
    for p in sorted(Path(__file__).parent.rglob('*.py')):
        h.update(str(p.relative_to(Path(__file__).parent)).encode());h.update(p.read_bytes())
    h.update(canonical(requests).encode());h.update(canonical({k:v for k,v in os.environ.items() if k.startswith('ARTHA_') and k!='ARTHA_API_KEY'}).encode())
    return h.hexdigest()


async def run(args):
    dataset=args.dataset.resolve();request_path=dataset/('sample_marketing_requests.csv' if args.samples else 'marketing_requests.csv')
    requests=list(csv.DictReader(request_path.open()))
    if len({r['case_id'] for r in requests})!=len(requests):raise ValueError('Duplicate request IDs')
    if args.limit:requests=requests[:args.limit]
    client=ModelClient(args.run_dir,args.concurrency)
    store=EvidenceStore(dataset);agent=Agent(store,client);checkpoint=args.run_dir/'traces';checkpoint.mkdir(exist_ok=True)
    manifest={'fingerprint':fingerprint(dataset,requests),'case_ids':[r['case_id'] for r in requests],'samples':args.samples}
    mp=args.run_dir/'manifest.json'
    if mp.exists() and json.loads(mp.read_text())!=manifest:raise ValueError('Run directory belongs to different data/code/config; use a fresh directory')
    mp.write_text(canonical(manifest));gate=asyncio.Semaphore(args.concurrency)
    async def one(req):
        path=checkpoint/(req['case_id']+'.json')
        if path.exists():return json.loads(path.read_text())['output']
        async with gate:
            out,trace=await agent.run(req)
            tmp=path.with_suffix('.tmp');tmp.write_text(canonical(trace));tmp.replace(path)
            print(req['case_id'], 'PASS' if trace['passed'] else 'FAIL',flush=True)
            return out
    results=await asyncio.gather(*(one(r) for r in requests),return_exceptions=True)
    failures=[{'case_id':requests[i]['case_id'],'error_type':type(r).__name__,'error':str(r)} for i,r in enumerate(results) if isinstance(r,BaseException)]
    completed=[r for i,r in enumerate(requests) if not isinstance(results[i],BaseException)]
    traces=[json.loads((checkpoint/(r['case_id']+'.json')).read_text()) for r in completed]
    report(args.run_dir,traces,client.rates)
    target=args.output or (ROOT/'sample_predictions.csv' if args.samples else ROOT/'output.csv')
    if args.limit and target.name=='output.csv':raise ValueError('Partial runs cannot write submission output.csv')
    if failures:
        (args.run_dir/'failures.json').write_text(canonical(failures))
        partial=target.with_name(target.name.replace('.csv','.partial.csv'))
        csv_write(partial,[results[i] for i in range(len(results)) if not isinstance(results[i],BaseException)])
        print(f'Generated partial CSV {partial} ({len(completed)}/{len(requests)} runtime completions). Failed cases are recorded in {args.run_dir / "failures.json"}.',flush=True)
        raise RuntimeError(f'{len(failures)} cases failed execution; partial CSV and checkpoint saved for resume.')
    if not args.samples and not args.limit:
        import shutil
        for filename in ('evaluation.md','usage_report.md'):
            shutil.copy2(args.run_dir/'evaluation'/filename,Path(__file__).parent/'evaluation'/filename)
    if any(not t['passed'] for t in traces):
        partial=target.with_name(target.name.replace('.csv','.review.csv'))
        csv_write(partial,results)
        print(f'Generated review CSV {partial}; at least one case needs evaluator review.',flush=True)
        raise RuntimeError('Evaluation failed; review CSV, traces and reports retained; no final CSV written')
    csv_write(target,results);print('Generated',target)
    partial=target.with_name(target.name.replace('.csv','.partial.csv'))
    if partial.exists():partial.unlink()


def report(run_dir,traces,rates):
    directory=run_dir/'evaluation';directory.mkdir(exist_ok=True)
    lines=['# ARTHA agent evaluation','',f'Cases: {len(traces)}. Actual model runs; no worked outputs supplied to runtime.','']
    for t in traces:lines.append(f"- {t['case_id']}: {'PASS' if t['passed'] else 'FAIL'} — {canonical(t['verdict'])}")
    (directory/'evaluation.md').write_text('\n'.join(lines)+'\n')
    usage=run_dir/'usage.jsonl';calls=[json.loads(s) for s in usage.read_text().splitlines()] if usage.exists() else []
    models={}
    for c in calls:
        m=models.setdefault(c['model'],{'calls':0,'input':0,'output':0,'cost':0 if c['requested_model'] in rates else None})
        m['calls']+=1;m['input']+=c['usage']['prompt_tokens'];m['output']+=c['usage']['completion_tokens']
        price=rates.get(c['requested_model'])
        if price is not None and m['cost'] is not None:m['cost']+=(c['usage']['prompt_tokens']*price['input_per_million']+c['usage']['completion_tokens']*price['output_per_million'])/1e6
    total=sum(m['input']+m['output'] for m in models.values());cost=sum(m['cost'] for m in models.values()) if all(m['cost'] is not None for m in models.values()) else None
    lines=['# Measured runtime usage','',f'Provider endpoint: {os.getenv("ARTHA_BASE_URL", "unspecified")}',f'Requests: {len(traces)}',f'Model calls: {len(calls)}',f'Actual tokens: {total}',f'Average tokens/request: {total/len(traces) if traces else 0}',f'Estimated USD: {cost if cost is not None else "unavailable: pricing not configured"}',f'Estimated USD/request: {cost/len(traces) if cost is not None and traces else "unavailable"}','',canonical(models),'','Usage includes successful paid repair attempts and vision calls in this isolated run directory. Failed network attempts may incur unreported provider charges. Cache hits incur no new calls. Prices are operator-supplied; verify against provider billing. Coding-assistant usage is separate.']
    (directory/'usage_report.md').write_text('\n'.join(lines)+'\n')


def main():
    p=argparse.ArgumentParser();p.add_argument('--dataset',type=Path,default=ROOT/'dataset');p.add_argument('--samples',action='store_true');p.add_argument('--limit',type=int);p.add_argument('--output',type=Path);p.add_argument('--run-dir',type=Path,default=Path(__file__).parent/'runs'/'scored');p.add_argument('--concurrency',type=int,default=3)
    args=p.parse_args()
    if not 1<=args.concurrency<=8:p.error('Concurrency must be 1..8')
    asyncio.run(run(args))
if __name__=='__main__':main()
