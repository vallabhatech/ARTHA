#!/usr/bin/env python3
"""Development-only comparison with worked outputs. Never imported by agent."""
import argparse,csv,json,sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from artha.evidence import EvidenceStore
from artha.metrics import reconstruct
from artha.optimizer import optimize
from artha.evaluator import verify

def normalize(xs):return sorted((x['ad_variant_id'],x['scope']['scope_id'],round(x['allocation_usd'],2)) for x in xs)

def main():
    p=argparse.ArgumentParser();p.add_argument('--dataset',type=Path,default=Path(__file__).resolve().parents[2]/'dataset');p.add_argument('--predictions',type=Path);p.add_argument('--report',type=Path,default=Path(__file__).with_name('sample_baseline.md'));args=p.parse_args()
    requests=list(csv.DictReader((args.dataset/'sample_marketing_requests.csv').open()))
    expected={r['case_id']:r for r in csv.DictReader((args.dataset/'sample_output.csv').open())}
    actual={r['case_id']:r for r in csv.DictReader(args.predictions.open())} if args.predictions else None
    store=EvidenceStore(args.dataset);lines=['# Sample development evaluation','', 'Actual agent predictions.' if actual else 'DETERMINISTIC COMPONENT CHECK ONLY. No LLM calls, visual interpretation or semantic verdicts. Not a submission quality score.',''];allocation_pass=0;metric_pass=0
    for req in requests:
        b=store.case(req);metrics=reconstruct(b);plan=optimize(b,metrics)
        exp=expected[req['case_id']]
        allocation=json.loads(actual[req['case_id']]['allocations_json']) if actual else plan['allocations']
        ok=normalize(allocation)==normalize(json.loads(exp['allocations_json']));allocation_pass+=ok
        em=json.loads(exp['decision_metrics_json']);lookup={(m['scope']['scope_id'],m['ad_variant_id']):m for m in metrics};errors=[]
        # Worked plans may omit irrelevant ineligible candidates. Compare all reported expected metrics.
        for e in em:
            m=lookup.get((e['scope']['scope_id'],e['ad_variant_id']))
            if m is None:errors.append('missing metric');continue
            for field in ('primary','secondary'):
                v,w=m[field]['value'],e[field]['value']
                if not (v is None and w is None) and (v is None or w is None or abs(v-w)>.011):errors.append(field+' value')
                if m[field]['status']!=e[field]['status']:errors.append(field+' status')
            if m['secondary']['meets_limit']!=e['secondary']['meets_limit']:errors.append('guardrail')
        metric_pass+=not errors
        # Parse every worked output field for contract inspection, strictly in development evaluator.
        for key,value in exp.items():
            if key.endswith('_json'):
                parsed=json.loads(value)
                if not isinstance(parsed,list) or not all(isinstance(x,dict) for x in parsed):raise ValueError('Invalid worked output contract')
        lines.append(f"- {req['case_id']}: allocation {'PASS' if ok else 'FAIL'}; expected metric reconstruction {'PASS' if not errors else 'FAIL '+str(errors)}")
    lines.extend(['',f'Allocation matches: {allocation_pass}/{len(requests)}',f'Expected metric matches: {metric_pass}/{len(requests)}','Creative recommendations, semantic relevance, comparison attribution, test design and citations require the actual agent run and independent model review.'])
    args.report.write_text('\n'.join(lines)+'\n');print('\n'.join(lines))
    if allocation_pass!=len(requests) or metric_pass!=len(requests):raise SystemExit(1)
if __name__=='__main__':main()
