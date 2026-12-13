import json
from . import prompts
from .evidence import ledger
from .metrics import reconstruct,counterfactuals
from .optimizer import optimize
from .planning import validate_plan,calculations,experiment_feasibility
from .media import inspect_media
from .evaluator import verify
from .llm import canonical,digest


def completed_comparisons(bundle,plan):
    result=[]
    for cid in sorted({r['comparison_id'] for r in bundle['ab_tests']}):
        rows=[r for r in bundle['ab_tests'] if r['comparison_id']==cid];arms=[]
        for aid in sorted({r['arm_id'] for r in rows}):
            ids=sorted({r['delivery_id'] for r in rows if r['arm_id']==aid})
            sub=dict(bundle);sub['deliveries']=[d for d in bundle['deliveries'] if d['delivery_id'] in ids]
            arms.append({'arm_id':aid,'delivery_ids':ids,'results':reconstruct(sub,plan)})
        result.append({'comparison_id':cid,'design_records':rows,'arm_results':arms})
    return result


def finalize_comparisons(proposed,computed,feasibility):
    """Keep model findings, but source comparison identity and arm data from evidence."""
    proposed=proposed if isinstance(proposed,list) else []
    by_id={x.get('comparison_id'):x for x in proposed if isinstance(x,dict) and x.get('status')=='analyzed'}
    result=[]
    for item in computed:
        cid=item['comparison_id'];note=by_id.get(cid,{})
        rows=item['design_records']
        varied=note.get('varied')
        if not isinstance(varied,list) or not all(isinstance(x,str) for x in varied):
            varied=sorted({r['changed_element'] for r in rows if isinstance(r.get('changed_element'),str)})
        held=note.get('held_fixed')
        if not isinstance(held,list) or not all(isinstance(x,str) for x in held):
            held=sorted({r['held_fixed'] for r in rows if isinstance(r.get('held_fixed'),str)})
        finding=note.get('finding')
        if not isinstance(finding,str) or not finding.strip():
            finding='Both evidence-linked arms and their reconstructed results are shown. Treat the outcome difference as causal only to the extent the recorded random assignment and held-fixed design support it.'
        result.append({'status':'analyzed','comparison_id':cid,
            'arms':[x['arm_id'] for x in item['arm_results']], 'varied':varied,
            'held_fixed':held,'finding':finding,'design_records':rows,
            'arm_results':item['arm_results']})
    for item in proposed:
        if isinstance(item,dict) and item.get('status')=='proposed' and item.get('comparison_id') is None and len(item.get('arms',[]))==2:
            copy=dict(item)
            if feasibility:copy.update(feasibility)
            result.append(copy)
    return result


class Agent:
    def __init__(self,store,client):self.store,self.client=store,client

    async def run(self,request):
        bundle=self.store.case(request);sources=ledger(bundle);cid=request['case_id']
        trace={'case_id':cid,'request':request,'evidence':bundle,'steps':[]}
        plan=None;failure=None
        for attempt in range(3):
            candidate=await self.client.ask('plan',prompts.PLANNER,{'evidence':bundle,'previous_error':failure},case_id=cid)
            try:plan=validate_plan(candidate,bundle);break
            except (ValueError,KeyError,TypeError) as e:failure=str(e);trace['steps'].append({'phase':'plan_validation','attempt':attempt,'error':failure})
        if plan is None:raise ValueError('Planner validation failed: '+str(failure))
        observations=await inspect_media(bundle,plan.get('media_requests',[]),self.store.root,self.client)
        # Revisit placement restrictions after visual evidence is actually available.
        if observations:
            for attempt in range(3):
                candidate=await self.client.ask('plan',prompts.PLANNER,{'evidence':bundle,'visual_observations':observations,'previous_plan':plan,'previous_error':failure},case_id=cid)
                try:plan=validate_plan(candidate,bundle);break
                except (ValueError,KeyError,TypeError) as e:failure=str(e)
            else:raise ValueError('Visual-plan validation failed')
        metrics=reconstruct(bundle,plan)
        for m in metrics:m['counterfactuals']=counterfactuals(m)
        allocation=optimize(bundle,metrics,plan);computed=calculations(plan,bundle)
        feasibility=experiment_feasibility(plan,request,allocation['unallocated_budget_usd'])
        comparisons=completed_comparisons(bundle,plan)
        context={'evidence':bundle,'plan':plan,'visual_observations':observations,'metrics':metrics,
                 'allocation':allocation,'calculations':computed,'experiment_feasibility':feasibility,'completed_comparisons':comparisons}
        trace.update(context);feedback=None
        for attempt in range(3):
            narrative=await self.client.ask('answer',prompts.NARRATOR,{'context':context,'repair_feedback':feedback},case_id=cid)
            proposed=narrative.get('comparisons',[])
            if not isinstance(proposed,list):proposed=[]
            proposed=[x for x in proposed if isinstance(x,dict)]
            claims=narrative.get('claims',[])
            if not isinstance(claims,list):claims=[]
            claims=[x for x in claims if isinstance(x,dict)]
            requirement_checks=narrative.get('requirement_checks',[])
            if not isinstance(requirement_checks,list):requirement_checks=[]
            requirement_checks=[x for x in requirement_checks if isinstance(x,dict)]
            creative=narrative.get('creative_recommendations',[])
            if not isinstance(creative,list):creative=[]
            creative=[x for x in creative if isinstance(x,dict)]
            final_comps=finalize_comparisons(proposed,comparisons,feasibility)
            ids={cid,bundle['brief']['source_id']}
            for m in metrics:ids.update(m['source_ids']);ids.add(m['ad_variant_id']);ids.add(m['scope']['scope_id'])
            ids.update(x['limit_id'] for x in bundle['ad_limits'])
            ids.update(x['comparison_id'] for x in bundle['ab_tests'])
            for claim in claims+requirement_checks:
                source_ids=claim.get('source_ids',[])
                if isinstance(source_ids,list):ids.update(x for x in source_ids if isinstance(x,str))
            refs=[{'source_id':sid,'detail':canonical(sources[sid])} for sid in sorted(ids) if sid in sources]
            output={'case_id':cid,'allocations_json':allocation['allocations'],'unallocated_budget_usd':allocation['unallocated_budget_usd'],
                'decision_metrics_json':metrics,'creative_recommendations_json':creative,
                'comparisons_json':final_comps,'evidence_refs_json':refs,
                'rationale':narrative.get('rationale','') if isinstance(narrative.get('rationale',''),str) else ''}
            checks=verify(bundle,output,plan)
            answered={x.get('requirement') for x in requirement_checks}
            missing=set(plan.get('requirements',[]))-answered
            if missing:checks['errors'].append('Unanswered requirements: '+str(sorted(missing)));checks['passed']=False
            if not claims:
                checks['errors'].append('Missing factual claim ledger');checks['passed']=False
            unknown=sorted(ids-set(sources))
            if unknown:checks['errors'].append('Unknown claim citations: '+str(unknown));checks['passed']=False
            review=await self.client.ask('review',prompts.REVIEWER,{'context':context,'output':output,'claim_ledger':claims,'requirement_checks':requirement_checks,'deterministic_verdict':checks},case_id=cid)
            trace['steps'].append({'phase':'evaluation','attempt':attempt,'deterministic':checks,'semantic':review})
            feedback={'deterministic':checks,'semantic':review}
            if checks['passed'] and review.get('passed') is True:break
        trace.update(output=output,claim_ledger=claims,requirement_checks=requirement_checks,verdict=feedback,
                     passed=checks['passed'] and review.get('passed') is True)
        return output,trace
