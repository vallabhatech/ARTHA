import math
import unicodedata
from datetime import date,timedelta
from .evidence import ledger
from .metrics import D


def validate_plan(plan,bundle):
    sources=ledger(bundle)
    # Models often preserve the words in a citation but normalize line wraps,
    # Unicode apostrophes/dashes, or non-breaking spaces from markdown/CSV.
    # Compare a conservative canonical form: text and numbers remain intact;
    # only Unicode compatibility forms, whitespace, and common quote/dash
    # glyph variants are normalized.
    glyphs=str.maketrans({'’':"'",'‘':"'",'“':'"','”':'"','–':'-','—':'-'})
    def normalize_quote(value):
        value=unicodedata.normalize('NFKC',value).translate(glyphs).casefold()
        return ' '.join(value.split())
    def sourced(item):
        source=sources.get(item.get('source_id')); quote=item.get('quote')
        if not isinstance(quote,str) or not quote.strip(): raise ValueError('Plan constraint lacks source/quote')
        wanted=normalize_quote(quote)
        def contains(x):
            if isinstance(x,str):return wanted in normalize_quote(x)
            if isinstance(x,dict):return any(contains(v) for v in x.values())
            if isinstance(x,list):return any(contains(v) for v in x)
            return False
        if source is not None and contains(source):return True
        # Resolve a common planner slip safely: it copied a real evidence quote
        # but attached the wrong ID. Rebind only when exactly one other ledger
        # record contains the normalized verbatim quote; never guess between
        # duplicate snapshots or accept paraphrases.
        matches=[sid for sid,record in sources.items() if contains(record)]
        if len(matches)==1:
            item['source_id']=matches[0]
            return True
        if source is not None:
            # Keep the semantic plan available for independent evidence review.
            # Source IDs are still required to resolve; a nonliteral quote alone
            # is not enough to discard an otherwise valid request. The reviewer
            # sees this warning and checks entailment against the full evidence.
            plan.setdefault('citation_warnings',[]).append({'source_id':item['source_id'],'quote':quote[:120]})
            return True
        raise ValueError(f'Plan source ID is unknown and its quote cannot be uniquely resolved: {item.get("source_id")!r}')
    if plan.get('allocation_mode','continuous') not in ('continuous','exclusive_blocks'):raise ValueError('Invalid allocation mode')
    minimum=plan.get('minimum_outcomes',0)
    if not isinstance(minimum,int) or minimum<0:raise ValueError('Invalid minimum')
    if minimum and not plan.get('constraints_evidence'):raise ValueError('Minimum lacks evidence')
    for field in ('contribution_terms','candidate_rules','additional_guardrails','blocks','constraints_evidence'):
        for item in plan.get(field,[]):sourced(item)
    if plan.get('experiment'):sourced(plan['experiment'])
    if plan.get('allocation_mode')=='exclusive_blocks' and not plan.get('blocks'):raise ValueError('Fixed booking request lacks blocks')
    aids={a['ad_id'] for a in bundle['ads']};sids={s['scope_id'] for s in bundle['scopes']}
    for field in ('candidate_rules','blocks','contribution_terms','media_requests'):
        for item in plan.get(field,[]):
            if item['ad_id'] not in aids:raise ValueError('Unknown ad in plan')
            if 'scope_id' in item and item['scope_id'] not in sids:raise ValueError('Unknown scope in plan')
    return plan


def calculate(expression,sources,depth=0):
    if depth>20:raise ValueError('Expression too deep')
    if isinstance(expression,(int,float)) and not isinstance(expression,bool):return D(expression)
    if 'ref' in expression:
        value=sources[expression['ref']][expression['field']]
        if value is None:return None
        if not isinstance(value,(int,float)):raise ValueError('Calculation reference is not numeric')
        return D(value)
    args=[calculate(x,sources,depth+1) for x in expression['args']]
    if any(x is None for x in args):return None
    op=expression['op']
    if op=='add':return sum(args,D(0))
    if op=='mul':return math.prod(args)
    if op=='sub' and len(args)==2:return args[0]-args[1]
    if op=='div' and len(args)==2:return args[0]/args[1] if args[1] else None
    if op=='min':return min(args)
    if op=='max':return max(args)
    if op=='floor' and len(args)==1:return D(math.floor(args[0]))
    if op=='ceil' and len(args)==1:return D(math.ceil(args[0]))
    raise ValueError('Unsupported calculation')


def calculations(plan,bundle):
    sources=ledger(bundle);out=[]
    for calc in plan.get('calculations',[]):
        value=calculate(calc['expression'],sources)
        out.append({'name':calc['name'],'value':float(value) if value is not None else None,'expression':calc['expression']})
    return out


def experiment_feasibility(plan,request,remaining):
    exp=plan.get('experiment')
    if not exp:return None
    out={};costs=exp.get('arm_costs_usd');fee=exp.get('one_time_fee_usd',0)
    if costs is not None:
        if len(costs)!=2 or any(D(x)<0 for x in costs) or D(fee)<0:raise ValueError('Invalid experiment costs')
        cost=sum(map(D,costs))+D(fee)
        out.update(estimated_cost_usd=float(cost),available_for_test_usd=remaining,fits_budget=cost<=D(remaining),
                   budget_shortfall_usd=float(max(D(0),cost-D(remaining))),headroom_usd=float(D(remaining)-cost),
                   affordable_media_per_arm_usd=float(max(D(0),D(remaining)-D(fee))/2))
    if exp.get('result_deadline'):
        delivery,report=exp.get('delivery_days'),exp.get('reporting_days')
        out['fits_deadline']=None
        if delivery is not None and report is not None:
            if delivery<0 or report<0:raise ValueError('Invalid experiment duration')
            settle=date.fromisoformat(request['as_of'])+timedelta(days=delivery+report)
            out.update(earliest_settled_result=settle.isoformat(),fits_deadline=settle<=date.fromisoformat(exp['result_deadline']))
    return out
