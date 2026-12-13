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
            for c in proposed:
                if c.get('status')=='proposed' and feasibility:c.update(feasibility)
                if c.get('status')=='analyzed':
                    source=next((x for x in comparisons if x['comparison_id']==c.get('comparison_id')),None)
                    if source:c['arm_results']=source['arm_results']
            ids={cid,bundle['brief']['source_id']}
            for m in metrics:ids.update(m['source_ids']);ids.add(m['ad_variant_id']);ids.add(m['scope']['scope_id'])
            ids.update(x['limit_id'] for x in bundle['ad_limits'])
            ids.update(x['comparison_id'] for x in bundle['ab_tests'])
            for claim in narrative.get('claims',[])+narrative.get('requirement_checks',[]):ids.update(claim.get('source_ids',[]))
            refs=[{'source_id':sid,'detail':canonical(sources[sid])} for sid in sorted(ids) if sid in sources]
            output={'case_id':cid,'allocations_json':allocation['allocations'],'unallocated_budget_usd':allocation['unallocated_budget_usd'],
                'decision_metrics_json':metrics,'creative_recommendations_json':narrative.get('creative_recommendations',[]),
                'comparisons_json':proposed,'evidence_refs_json':refs,'rationale':narrative.get('rationale','')}
            checks=verify(bundle,output,plan)
            answered={x.get('requirement') for x in narrative.get('requirement_checks',[])}
            missing=set(plan.get('requirements',[]))-answered
            if missing:checks['errors'].append('Unanswered requirements: '+str(sorted(missing)));checks['passed']=False
            if not narrative.get('claims'):
                checks['errors'].append('Missing factual claim ledger');checks['passed']=False
            unknown=sorted(ids-set(sources))
            if unknown:checks['errors'].append('Unknown claim citations: '+str(unknown));checks['passed']=False
            review=await self.client.ask('review',prompts.REVIEWER,{'context':context,'output':output,'claim_ledger':narrative.get('claims',[]),'requirement_checks':narrative.get('requirement_checks',[]),'deterministic_verdict':checks},case_id=cid)
            trace['steps'].append({'phase':'evaluation','attempt':attempt,'deterministic':checks,'semantic':review})
            feedback={'deterministic':checks,'semantic':review}
            if checks['passed'] and review.get('passed') is True:break
        trace.update(output=output,claim_ledger=narrative.get('claims',[]),requirement_checks=narrative.get('requirement_checks',[]),verdict=feedback,
                     passed=checks['passed'] and review.get('passed') is True)
        return output,trace
