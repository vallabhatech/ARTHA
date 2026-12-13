import math
import unicodedata
from datetime import date,timedelta
from .evidence import ledger
from .metrics import D


def validate_plan(plan,bundle):
    if not isinstance(plan,dict):raise ValueError('Planner must return a JSON object')
    sources=ledger(bundle)
    warnings=[]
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
        if not isinstance(quote,str) or not quote.strip():
            warnings.append({'source_id':item.get('source_id'),'reason':'missing source quote'})
            return False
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
            warnings.append({'source_id':item.get('source_id'),'quote':quote[:120],'reason':'quote is not a literal source excerpt'})
            return False
        warnings.append({'source_id':item.get('source_id'),'quote':quote[:120],'reason':'source ID is unknown and quote cannot be uniquely resolved'})
        return False

    def object_list(field):
        raw=plan.get(field,[])
        if not isinstance(raw,list):
            warnings.append({'field':field,'reason':'expected a list; ignored malformed planner value'})
            return []
        rows=[x for x in raw if isinstance(x,dict)]
        if len(rows)!=len(raw):warnings.append({'field':field,'reason':'ignored malformed non-object entries'})
        return rows

    if plan.get('allocation_mode','continuous') not in ('continuous','exclusive_blocks'):raise ValueError('Invalid allocation mode')
    minimum=plan.get('minimum_outcomes',0)
    if not isinstance(minimum,int) or isinstance(minimum,bool) or minimum<0:
        warnings.append({'field':'minimum_outcomes','reason':'invalid threshold ignored'});minimum=0
    plan['minimum_outcomes']=minimum
    if not isinstance(plan.get('requirements',[]),list):
        warnings.append({'field':'requirements','reason':'malformed requirements ignored'});plan['requirements']=[]
    else:plan['requirements']=[x for x in plan.get('requirements',[]) if isinstance(x,str)]

    # Sanitize model-produced optional records before they reach deterministic
    # tools. A single malformed planner field must not abort every request.
    schemas={
        'contribution_terms':lambda x: all(k in x for k in ('ad_id','value_usd','published_on','effective_on')),
        'candidate_rules':lambda x: all(k in x for k in ('ad_id','scope_id','allowed')),
        'additional_guardrails':lambda x: all(k in x for k in ('metric','operator','limit_pct')) and x.get('operator') in ('<=','<','>=','>','=='),
        'blocks':lambda x: all(k in x for k in ('ad_id','scope_id','price_usd')),
        'constraints_evidence':lambda x: True,
        'media_requests':lambda x: 'ad_id' in x and isinstance(x.get('timestamps_ms',[]),list),
    }
    for field,valid in schemas.items():
        kept=[]
        for item in object_list(field):
            if not valid(item):warnings.append({'field':field,'reason':'incomplete record ignored'});continue
            if field!='media_requests' and not sourced(item):continue
            kept.append(item)
        plan[field]=kept
    if minimum and not plan['constraints_evidence']:
        warnings.append({'field':'minimum_outcomes','reason':'threshold retained conservatively but lacks a verifiable supporting quote'})
    exp=plan.get('experiment')
    if exp is not None:
        if not isinstance(exp,dict) or not sourced(exp):
            warnings.append({'field':'experiment','reason':'unsupported or malformed experiment omitted'});plan['experiment']=None
        else:
            costs=exp.get('arm_costs_usd')
            if costs is not None and (not isinstance(costs,list) or len(costs)!=2 or any(not isinstance(v,(int,float)) or isinstance(v,bool) or v<0 for v in costs)):
                warnings.append({'field':'experiment','reason':'invalid arm costs omitted'});exp['arm_costs_usd']=None
            fee=exp.get('one_time_fee_usd',0)
            if not isinstance(fee,(int,float)) or isinstance(fee,bool) or fee<0:exp['one_time_fee_usd']=0
            if not isinstance(exp.get('delivery_days'),(int,float)) or isinstance(exp.get('delivery_days'),bool):exp['delivery_days']=None
            if not isinstance(exp.get('reporting_days'),(int,float)) or isinstance(exp.get('reporting_days'),bool):exp['reporting_days']=None
            for key in ('delivery_days','reporting_days'):
                if exp[key] is not None and exp[key]<0:exp[key]=None
            if isinstance(exp.get('result_deadline'),str):
                try:date.fromisoformat(exp['result_deadline'])
                except ValueError:exp['result_deadline']=None
            else:exp['result_deadline']=None

    aids={a['ad_id'] for a in bundle['ads']};sids={s['scope_id'] for s in bundle['scopes']}
    for field in ('candidate_rules','blocks','contribution_terms','media_requests'):
        kept=[]
        for item in plan[field]:
            if item['ad_id'] not in aids or ('scope_id' in item and item['scope_id'] not in sids):
                warnings.append({'field':field,'reason':'unknown ad or scope ignored'});continue
            kept.append(item)
        plan[field]=kept
    valid_terms=[]
    for item in plan['contribution_terms']:
        valid_dates=True
        for key in ('published_on','effective_on'):
            try:date.fromisoformat(item[key])
            except (ValueError,TypeError):valid_dates=False
        if isinstance(item.get('value_usd'),(int,float)) and not isinstance(item.get('value_usd'),bool) and valid_dates:
            valid_terms.append(item)
        else:warnings.append({'field':'contribution_terms','reason':'invalid value/date omitted'})
    plan['contribution_terms']=valid_terms
    plan['blocks']=[x for x in plan['blocks'] if isinstance(x.get('price_usd'),(int,float)) and not isinstance(x.get('price_usd'),bool) and x['price_usd']>0]
    valid_metrics={r['metric'] for r in bundle['secondary_reports']}
    plan['additional_guardrails']=[x for x in plan['additional_guardrails'] if x['metric'] in valid_metrics and isinstance(x['limit_pct'],(int,float)) and not isinstance(x['limit_pct'],bool)]
    plan['media_requests']=[x for x in plan['media_requests'] if all(isinstance(t,int) and not isinstance(t,bool) and t>=0 for t in x.get('timestamps_ms',[]))]
    def expression_supported(expr,depth=0):
        if depth>20:return False
        if isinstance(expr,(int,float)) and not isinstance(expr,bool):return True
        if not isinstance(expr,dict):return False
        if 'ref' in expr:
            source=sources.get(expr.get('ref'));field=expr.get('field')
            return isinstance(source,dict) and isinstance(field,str) and isinstance(source.get(field),(int,float)) and not isinstance(source.get(field),bool)
        op=expr.get('op');args=expr.get('args')
        if op not in ('add','sub','mul','div','min','max','floor','ceil') or not isinstance(args,list):return False
        if op in ('sub','div','floor','ceil') and len(args)!=(1 if op in ('floor','ceil') else 2):return False
        return bool(args) and all(expression_supported(x,depth+1) for x in args)
    calculations=[]
    for item in object_list('calculations'):
        if isinstance(item.get('name'),str) and expression_supported(item.get('expression')):calculations.append(item)
        else:warnings.append({'field':'calculations','reason':'unsupported source or malformed expression ignored'})
    plan['calculations']=calculations
    if warnings:plan['citation_warnings']=warnings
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
