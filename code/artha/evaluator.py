"""Independent invariants: reconstruct arithmetic directly from source records."""
import math
from decimal import Decimal
from .evidence import ledger
from .metrics import D, compare, status

HEADER=['case_id','allocations_json','unallocated_budget_usd','decision_metrics_json','creative_recommendations_json','comparisons_json','evidence_refs_json','rationale']

def verify(bundle, output, plan=None):
    plan=plan or {};errors=[];req=bundle['request'];sources=ledger(bundle)
    def check(condition,message):
        if not condition:errors.append(message)
    check(output.get('case_id')==req['case_id'],'case ID mismatch')
    for key in HEADER:
        check(key in output,'missing '+key)
        if key.endswith('_json'):check(isinstance(output.get(key),list) and all(isinstance(x,dict) for x in output.get(key,[])),'invalid JSON array '+key)
    allocations=output.get('allocations_json',[]);metrics=output.get('decision_metrics_json',[])
    ds={d['delivery_id']:d for d in bundle['deliveries']}
    scopes={s['scope_id']:s for s in bundle['scopes']};ads={a['ad_id']:a for a in bundle['ads']}
    outcomes={(r['delivery_id'],r['event']):r for r in bundle['outcome_reports']}
    secondary={(r['delivery_id'],r['metric']):r for r in bundle['secondary_reports']}
    valid_metrics={}; seen=set()
    for m in metrics:
        key=(m['scope']['scope_id'],m['ad_variant_id']);deliveries=[d for d in ds.values() if (d['scope_id'],d['ad_id'])==key]
        check(key not in seen,'duplicate metric '+str(key));seen.add(key)
        check(bool(deliveries),'metric lacks exact delivery join')
        spend=sum(D(d['spend_usd']) for d in deliveries)
        ors=[outcomes.get((d['delivery_id'],req['success_event'])) for d in deliveries]
        srs=[secondary.get((d['delivery_id'],req['secondary_metric'])) for d in deliveries]
        q=sum(r['count'] for r in ors) if all(r and r['count'] is not None for r in ors) else None
        check(m.get('qualifying_outcomes')==q,'qualifying count mismatch '+str(key))
        check(abs(D(m['spend_usd'])-spend)<D('.000001'),'spend mismatch '+str(key))
        for name,rows,valuefield in [('primary',ors,'count'),('secondary',srs,'numerator')]:
            states=[status(r,req['as_of'],d) for r,d in zip(rows,deliveries)]
            expected=next((s for s in ('unavailable','pending','partial_window') if s in states),'confirmed')
            if name=='secondary':
                n=sum(r['numerator'] for r in rows) if all(r and r['numerator'] is not None for r in rows) else None
                den=sum(r['denominator'] for r in rows) if all(r and r['denominator'] is not None for r in rows) else None
                value=None if n is None or not den else D(n)*100/D(den)
                check(m[name].get('numerator')==n and m[name].get('denominator')==den,'secondary cohort mismatch '+str(key))
                meet=compare(n,den,req['secondary_operator'],req['secondary_limit_pct']) if expected=='confirmed' else None
                check(m[name].get('meets_limit')==meet,'guardrail mismatch '+str(key))
            else:
                if req['objective']=='cost_per_outcome':value=spend/D(q) if q else None
                elif req['objective']=='max_confirmed_outcomes':value=q
                else:
                    unit=D(req['outcome_value_usd']) if req['outcome_value_usd'] else None;incentive=D(req['incentive_cost_usd'] or 0)
                    terms=[t for t in plan.get('contribution_terms',[]) if t['ad_id']==key[1] and t['published_on']<=req['as_of'] and t['effective_on']<=req['as_of']]
                    if terms:
                        term=max(terms,key=lambda t:(t['effective_on'],t['published_on']));unit=D(term['value_usd']);incentive=D(0) if term.get('includes_incentives') else incentive
                    value=D(q)*(unit-incentive)-spend if q is not None and unit is not None else None
                if value is None and expected=='confirmed':expected='unavailable'
            actual=m[name]['value']
            check((value is None and actual is None) or (value is not None and actual is not None and abs(D(value)-D(actual))<D('.00001')),name+' arithmetic mismatch '+str(key))
            check(m[name]['status']==expected,name+' status mismatch '+str(key))
        valid_metrics[key]=m
    for collection in ('outcome_reports','secondary_reports','ad_limits','ab_tests','video_segment_metrics'):
        check(all(r['reported_on']<=req['as_of'] for r in bundle[collection]),'future report in evidence')
    check(all(r['effective_on']<=req['as_of'] for r in bundle['ad_limits']),'future effective limit')
    total=D(0);used={};used_ad={}
    for a in allocations:
        sid=a['scope']['scope_id'];aid=a['ad_variant_id'];key=(sid,aid);amount=D(a['allocation_usd'])
        check(amount.is_finite() and amount>0 and amount==amount.quantize(D('.01')),'invalid allocation amount')
        total+=amount;used[sid]=used.get(sid,D(0))+amount;used_ad[key]=used_ad.get(key,D(0))+amount
        check(sid in scopes and scopes[sid]['eligible']==1,'ineligible scope')
        check(aid in ads and ads[aid]['ad_source']=='campaign','nonclient ad allocation')
        m=valid_metrics.get(key)
        check(m is not None,'allocation lacks exact metric')
        if m:
            check(m['primary']['status']=='confirmed' and m['qualifying_outcomes'] is not None and m['qualifying_outcomes']>0,'unsupported primary allocation')
            check(m['secondary']['status']=='confirmed' and m['secondary']['meets_limit'] is True,'unqualified allocation')
            check(m['qualifying_outcomes'] is not None and m['qualifying_outcomes']>=plan.get('minimum_outcomes',0),'minimum evidence not met')
            for rule in plan.get('candidate_rules',[]):
                if (rule['scope_id'],rule['ad_id'])==key:
                    check(rule.get('allowed') is not False,'semantic restriction violated')
                    check(rule.get('max_spend_usd') is None or amount<=D(rule['max_spend_usd']),'semantic cap exceeded')
            for guard in plan.get('additional_guardrails',[]):
                rows=[secondary.get((did,guard['metric'])) for did in m['delivery_ids']]
                mature=all(status(r,req['as_of'],ds[did])=='confirmed' for r,did in zip(rows,m['delivery_ids']))
                check(mature,'additional audit not mature')
                if mature:check(compare(sum(r['numerator'] for r in rows),sum(r['denominator'] for r in rows),guard['operator'],guard['limit_pct']) is True,'additional audit fails')
    check(len(used_ad)==len(allocations),'duplicate allocation records')
    if plan.get('allocation_mode')=='exclusive_blocks':
        check(len(allocations)<=1,'mutually exclusive blocks violated')
        for a in allocations:
            check(any(b['ad_id']==a['ad_variant_id'] and b['scope_id']==a['scope']['scope_id'] and D(b['price_usd'])==D(a['allocation_usd']) for b in plan.get('blocks',[])),'partial or unsigned block')
    remaining=D(output.get('unallocated_budget_usd',-1))
    check(remaining>=0 and total+remaining==D(req['budget_usd']),'budget reconciliation')
    for sid,amount in used.items():
        cap=scopes.get(sid,{}).get('max_spend_usd');check(cap is None or amount<=D(cap),'shared scope cap exceeded')
    for lim in bundle['ad_limits']:
        key=(lim['scope_id'],lim['ad_id']);amount=used_ad.get(key,D(0));m=valid_metrics.get(key)
        check(lim['max_spend_usd'] is None or amount<=D(lim['max_spend_usd']),'ad cap exceeded')
        if amount and m and lim['remaining_capacity'] is not None:
            check(amount*D(m['qualifying_outcomes'])<=D(lim['remaining_capacity'])*D(m['spend_usd']),'fulfillment cap exceeded')
    for ref in output.get('evidence_refs_json',[]):check(ref.get('source_id') in sources,'unknown evidence ID '+str(ref.get('source_id')))
    comparisons={x['comparison_id'] for x in bundle['ab_tests']}
    reported={c.get('comparison_id') for c in output.get('comparisons_json',[]) if c.get('status')=='analyzed'}
    check(comparisons<=reported,'completed comparison omitted')
    for c in output.get('comparisons_json',[]):
        if c.get('status')=='analyzed':
            rows=[r for r in bundle['ab_tests'] if r['comparison_id']==c.get('comparison_id')]
            check(bool(rows),'unknown completed comparison')
            check({r['arm_id'] for r in rows}==set(c.get('arms',[])),'comparison arm coverage')
        elif c.get('status')=='proposed':
            check(c.get('comparison_id') is None and len(c.get('arms',[]))==2,'invalid proposed comparison')
            if 'estimated_cost_usd' in c:
                check(D(c.get('available_for_test_usd',-1))==remaining,'test balance mismatch')
                check(c.get('fits_budget')==(D(c['estimated_cost_usd'])<=remaining),'test affordability mismatch')
        else:check(False,'unknown comparison status')
    return {'passed':not errors,'errors':errors,'checks':['schema','exact joins','numerical reconstruction','temporal status','eligibility','budget','scope caps','ad caps','capacity','source IDs','comparison coverage']}
