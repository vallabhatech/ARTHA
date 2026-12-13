"""Exact cents allocation for linear returns and shared scope caps.

Fixed mutually exclusive reservations use whole-outcome projections instead.
No projected value is labelled confirmed; no pending guardrail is approved.
"""
from decimal import ROUND_FLOOR
from .metrics import D, compare, status


def cents(x): return int((D(x)*100).to_integral_value(rounding=ROUND_FLOOR))


def optimize(bundle, metrics, plan=None):
    plan = plan or {}; req=bundle['request']; budget=cents(req['budget_usd'])
    scopes={s['scope_id']:s for s in bundle['scopes']}; ads={a['ad_id']:a for a in bundle['ads']}
    limits={(x['scope_id'],x['ad_id']):x for x in bundle['ad_limits']}
    rules={(x['scope_id'],x['ad_id']):x for x in plan.get('candidate_rules',[])}
    sreports={(x['delivery_id'],x['metric']):x for x in bundle['secondary_reports']}
    ds={x['delivery_id']:x for x in bundle['deliveries']}
    ranked=[]; exclusions=[]
    for m in metrics:
        sid=m['scope']['scope_id']; aid=m['ad_variant_id']; key=(sid,aid)
        scope=scopes[sid]; rule=rules.get(key,{}); lim=limits.get(key,{})
        reasons=[]
        if scope['eligible']!=1 or ads[aid]['ad_source']!='campaign': reasons.append('ineligible audience or peer ad')
        if m['primary']['status']!='confirmed' or not m['qualifying_outcomes']: reasons.append('qualifying outcome not confirmed and positive')
        if m['secondary']['meets_limit'] is not True: reasons.append('secondary limit not established')
        if m['qualifying_outcomes'] is not None and m['qualifying_outcomes']<plan.get('minimum_outcomes',0): reasons.append('minimum evidence threshold')
        if rule.get('allowed') is False: reasons.append(rule.get('reason','semantic placement restriction'))
        for extra in plan.get('additional_guardrails',[]):
            rows=[sreports.get((did,extra['metric'])) for did in m['delivery_ids']]
            if not all(status(r,req['as_of'],ds[did])=='confirmed' for r,did in zip(rows,m['delivery_ids'])):
                reasons.append('additional audit unavailable: '+extra['metric'])
            elif not compare(sum(r['numerator'] for r in rows),sum(r['denominator'] for r in rows),extra['operator'],extra['limit_pct']):
                reasons.append('additional audit failed: '+extra['metric'])
        cap=min(budget,cents(scope['max_spend_usd']) if scope['max_spend_usd'] is not None else budget)
        if lim.get('max_spend_usd') is not None: cap=min(cap,cents(lim['max_spend_usd']))
        if rule.get('max_spend_usd') is not None: cap=min(cap,cents(rule['max_spend_usd']))
        if lim.get('remaining_capacity') is not None:
            if m['outcomes_per_dollar']:
                cap=min(cap,cents(D(lim['remaining_capacity'])*D(m['spend_usd'])/D(m['qualifying_outcomes'])))
            else: cap=0
        if cap<=0: reasons.append('no spend or fulfillment capacity')
        utility=m['net_value_per_dollar'] if req['objective']=='net_value' else m['outcomes_per_dollar']
        if utility is None or utility<=0: reasons.append('no supported positive marginal value')
        if reasons: exclusions.append({'ad_id':aid,'scope_id':sid,'reasons':reasons}); continue
        ranked.append({'scope_id':sid,'ad_id':aid,'cap_cents':cap,'utility':utility,'metric':m})
    ranked.sort(key=lambda x:(-x['utility'],x['scope_id'],x['ad_id']))
    allocations=[]; remaining=budget; used={}; projections=[]
    if plan.get('allocation_mode')=='exclusive_blocks':
        choices=[]
        for block in plan.get('blocks',[]):
            match=next((r for r in ranked if r['scope_id']==block['scope_id'] and r['ad_id']==block['ad_id']),None)
            amount=cents(block['price_usd'])
            if not match or amount<=0 or amount>match['cap_cents']: continue
            m=match['metric']; q=int((D(amount)/100*D(m['qualifying_outcomes'])/D(m['spend_usd'])).to_integral_value(rounding=ROUND_FLOOR))
            utility=D(q)*D(m['net_unit_value_usd'])-D(amount)/100 if req['objective']=='net_value' else D(q)
            projections.append({'ad_id':block['ad_id'],'scope_id':block['scope_id'],'projected_outcomes':q,'projected_objective':float(utility),'price_usd':amount/100,'status':'projected'})
            if utility>0: choices.append((utility, -amount,block['scope_id'],block['ad_id'],amount))
        if choices:
            _,_,sid,aid,amount=max(choices)
            allocations=[{'ad_variant_id':aid,'scope':{'scope_id':sid},'allocation_usd':amount/100}]; remaining-=amount
    else:
        for row in ranked:
            sid=row['scope_id']; scope=scopes[sid]
            total_cap=cents(scope['max_spend_usd']) if scope['max_spend_usd'] is not None else budget
            amount=min(remaining,row['cap_cents'],total_cap-used.get(sid,0))
            if amount<=0: continue
            allocations.append({'ad_variant_id':row['ad_id'],'scope':{'scope_id':sid},'allocation_usd':amount/100})
            remaining-=amount; used[sid]=used.get(sid,0)+amount
    return {'allocations':allocations,'unallocated_budget_usd':remaining/100,'exclusions':exclusions,'projections':projections}
