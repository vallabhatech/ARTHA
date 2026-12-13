"""Arithmetic on qualifying counts; snapshots are never summed over time."""
from decimal import Decimal, ROUND_FLOOR
from datetime import date, timedelta
import operator

OPS = {'<=': operator.le, '>=': operator.ge, '<': operator.lt, '>': operator.gt, '==': operator.eq}
def D(value):
    return Decimal(str(value))
def compare(n, d, op, limit):
    return None if n is None or not d else OPS[op](D(n)*100, D(limit)*D(d))
def ratio(n, d, scale=1):
    return None if n is None or d is None or not d else float(D(n)*D(scale)/D(d))
def status(row, cutoff, delivery=None):
    if row is None:
        return 'unavailable'
    value = row.get('count') if 'count' in row else row.get('numerator')
    if value is None:
        return 'pending' if row.get('settles_on') else 'unavailable'
    if 'denominator' in row and not row['denominator']:
        return 'unavailable'
    if delivery and 'window_days' in row and date.fromisoformat(delivery['delivery_date']) + timedelta(days=row['window_days']) > date.fromisoformat(cutoff):
        return 'partial_window'
    if 'partial' in (row.get('measurement_definition') or '').lower():
        return 'partial_window'
    return 'confirmed'


def reconstruct(bundle, plan=None):
    plan = plan or {}
    req = bundle['request']; cutoff = req['as_of']
    outcomes = {(r['delivery_id'], r['event']): r for r in bundle['outcome_reports']}
    secondary = {(r['delivery_id'], r['metric']): r for r in bundle['secondary_reports']}
    groups = {}
    for delivery in bundle['deliveries']:
        groups.setdefault((delivery['scope_id'], delivery['ad_id']), []).append(delivery)
    result = []
    for (sid, aid), deliveries in sorted(groups.items()):
        spend = sum(D(d['spend_usd']) for d in deliveries)
        ors = [outcomes.get((d['delivery_id'], req['success_event'])) for d in deliveries]
        srs = [secondary.get((d['delivery_id'], req['secondary_metric'])) for d in deliveries]
        ps = [status(r, cutoff, d) for r,d in zip(ors,deliveries)]
        ss = [status(r, cutoff, d) for r,d in zip(srs,deliveries)]
        def combined(states):
            return next((s for s in ('unavailable','pending','partial_window') if s in states), 'confirmed')
        pstate, sstate = combined(ps), combined(ss)
        count = sum(r['count'] for r in ors) if all(r is not None and r['count'] is not None for r in ors) else None
        num = sum(r['numerator'] for r in srs) if all(r is not None and r['numerator'] is not None for r in srs) else None
        den = sum(r['denominator'] for r in srs) if all(r is not None and r['denominator'] is not None for r in srs) else None
        terms = [t for t in plan.get('contribution_terms', []) if t['ad_id']==aid and t['published_on']<=cutoff and t['effective_on']<=cutoff]
        unit = D(req['outcome_value_usd']) if req.get('outcome_value_usd') else None
        incentive = D(req['incentive_cost_usd'] or 0)
        if terms:
            term = max(terms, key=lambda t:(t['effective_on'],t['published_on']))
            unit = D(term['value_usd']); incentive = D(0) if term.get('includes_incentives') else incentive
        net = None if count is None or unit is None else D(count)*(unit-incentive)-spend
        objective = req['objective']
        primary = ratio(spend,count) if objective=='cost_per_outcome' else (float(net) if net is not None else None) if objective=='net_value' else count
        if primary is None and pstate=='confirmed': pstate='unavailable'
        refs = [d['delivery_id'] for d in deliveries] + [r['report_id'] for r in ors+srs if r]
        result.append({'ad_variant_id':aid,'scope':{'scope_id':sid},'delivery_ids':[d['delivery_id'] for d in deliveries],
            'spend_usd':float(spend),'qualifying_outcomes':count,
            'primary':{'name':objective,'value':primary,'unit':'count' if objective=='max_confirmed_outcomes' else 'USD','status':pstate},
            'secondary':{'name':req['secondary_metric'],'value':ratio(num,den,100),'numerator':num,'denominator':den,
             'status':sstate,'operator':req['secondary_operator'],'limit':float(req['secondary_limit_pct']),
             'meets_limit':compare(num,den,req['secondary_operator'],req['secondary_limit_pct']) if sstate=='confirmed' else None},
            'source_ids':refs,'outcomes_per_dollar':ratio(count,spend),
            'net_value_per_dollar':ratio(net,spend),'net_unit_value_usd':float(unit-incentive) if unit is not None else None,
            'settles_on':sorted({r['settles_on'] for r in ors+srs if r and r.get('settles_on')})})
    return result


def counterfactuals(metric):
    sec = metric['secondary']; n,d=sec['numerator'],sec['denominator']; limit=D(sec['limit']); op=sec['operator']
    out = {'outcomes_per_100_usd':None if metric['outcomes_per_dollar'] is None else metric['outcomes_per_dollar']*100}
    if n is not None and d:
        adverse = n+1 if op in ('<=','<') else n-1
        out['one_adverse_result_rate_pct']=ratio(adverse,d,100) if 0<=adverse<=d else None
        out['one_adverse_result_passes']=compare(adverse,d,op,limit) if 0<=adverse<=d else None
        out['margin_percentage_points']=float(limit-D(sec['value'])) if op in ('<=','<') else float(D(sec['value'])-limit)
        bound=limit*D(d)/100
        out['maximum_adverse_count']=int(bound.to_integral_value(rounding=ROUND_FLOOR)) if op=='<=' else int(bound.to_integral_value(rounding='ROUND_CEILING'))-1 if op=='<' else d-int(bound.to_integral_value(rounding='ROUND_CEILING')) if op=='>=' else d-int(bound.to_integral_value(rounding=ROUND_FLOOR))-1
    q=metric['qualifying_outcomes']; spend=metric['spend_usd']; v=metric['net_unit_value_usd']
    if q:
        out['break_even_net_unit_contribution_usd']=ratio(spend,q)
    if v is not None:
        out['one_reversed_outcome_value_loss_usd']=v
    return out
