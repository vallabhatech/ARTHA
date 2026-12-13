import unittest,sys,tempfile,sqlite3,copy,csv,json,random,asyncio,os
from unittest.mock import patch
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from artha.evidence import EvidenceStore,latest
from artha.metrics import reconstruct,compare,status,counterfactuals
from artha.optimizer import optimize
from artha.evaluator import verify
from artha.planning import calculate,validate_plan,experiment_feasibility
from artha.llm import ModelClient,digest
from artha.agent import completed_comparisons,finalize_comparisons

DATA=Path(__file__).resolve().parents[2]/'dataset'

class CoreTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.store=EvidenceStore(DATA)
        with (DATA/'sample_marketing_requests.csv').open() as f:cls.req=next(csv.DictReader(f))
    def setUp(self):self.b=self.store.case(self.req)
    def result(self,b):return optimize(b,reconstruct(b))
    def test_readonly(self):
        with self.assertRaises(sqlite3.OperationalError):self.store.db.execute("DELETE FROM case_scopes")
    def test_future_cutoff_all_tables(self):
        for table in ('outcome_reports','secondary_reports','ad_limits','ab_tests','video_segment_metrics'):
            self.assertTrue(all(r['reported_on']<=self.req['as_of'] for r in self.b[table]))
        self.assertTrue(all(r['effective_on']<=self.req['as_of'] for r in self.b['ad_limits']))
    def test_future_data_in_database_invisible(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td)
            import shutil
            for p in DATA.glob('*.sqlite'):shutil.copy2(p,root/p.name)
            shutil.copytree(DATA/'campaign_briefs',root/'campaign_briefs')
            db=sqlite3.connect(root/'outcome_reports.sqlite');r=self.b['outcome_reports'][0]
            db.execute('INSERT INTO outcome_reports VALUES (?,?,?,?,?,?,?,?)',('future-test',r['delivery_id'],r['event'],r['stage'],999999,'2099-01-01',None,'future'));db.commit();db.close()
            self.assertEqual(self.b,EvidenceStore(root).case(self.req))
    def test_reordered_evidence(self):
        original=self.result(self.b)
        for value in self.b.values():
            if isinstance(value,list):random.Random(7).shuffle(value)
        self.assertEqual(original,self.result(self.b))
    def test_snapshots_replace_not_add(self):
        rows=[{'delivery_id':'d','event':'e','count':40,'reported_on':'2026-01-01'},{'delivery_id':'d','event':'e','count':20,'reported_on':'2026-01-02'}]
        self.assertEqual(latest(rows,('delivery_id','event'))[0]['count'],20)
        self.assertEqual(latest(rows+rows,('delivery_id','event')),latest(rows,('delivery_id','event')))
    def test_ambiguous_snapshot_rejected(self):
        rows=[{'id':1,'count':1,'reported_on':'2026-01-01'},{'id':1,'count':2,'reported_on':'2026-01-01'}]
        with self.assertRaises(ValueError):latest(rows,('id',))
    def test_missing_is_not_zero(self):
        self.assertEqual(status({'numerator':0,'denominator':25},'2026-01-01'),'confirmed')
        self.assertEqual(status({'numerator':None,'denominator':25},'2026-01-01'),'unavailable')
        self.assertEqual(status({'numerator':None,'denominator':25,'settles_on':'2026-01-02'},'2026-01-01'),'pending')
        self.assertIsNone(compare(None,25,'<=',10))
        self.assertIsNone(compare(0,0,'<=',10))
    def test_exact_boundary(self):
        self.assertTrue(compare(47,50,'>=',94));self.assertFalse(compare(47,50,'>',94))
    def test_partial_window(self):
        self.assertEqual(status({'numerator':0,'denominator':20,'window_days':7},'2026-01-03',{'delivery_date':'2026-01-01'}),'partial_window')
    def test_changed_cap(self):
        for s in self.b['scopes']:s['max_spend_usd']=0
        self.assertEqual(self.result(self.b)['allocations'],[])
    def test_ineligible_audience(self):
        for s in self.b['scopes']:s['eligible']=0
        self.assertEqual(self.result(self.b)['allocations'],[])
    def test_shared_scope_caps(self):
        out=self.result(self.b)
        for s in self.b['scopes']:
            spend=sum(a['allocation_usd'] for a in out['allocations'] if a['scope']['scope_id']==s['scope_id'])
            self.assertLessEqual(spend,s['max_spend_usd'] if s['max_spend_usd'] is not None else float('inf'))
    def test_missing_report_blocks_allocation(self):
        self.b['secondary_reports']=[];self.assertEqual(self.result(self.b)['allocations'],[])
    def test_capacity(self):
        for l in self.b['ad_limits']:l['remaining_capacity']=0
        out=self.result(self.b)
        for l in self.b['ad_limits']:self.assertFalse(any(a['ad_variant_id']==l['ad_id'] and a['scope']['scope_id']==l['scope_id'] for a in out['allocations']))
    def test_fixed_block_whole_projection(self):
        m=reconstruct(self.b);candidate=next(x for x in m if x['secondary']['meets_limit'])
        sid=candidate['scope']['scope_id'];aid=candidate['ad_variant_id']
        p={'allocation_mode':'exclusive_blocks','blocks':[{'ad_id':aid,'scope_id':sid,'price_usd':10}]}
        out=optimize(self.b,m,p)
        self.assertEqual(out['allocations'][0]['allocation_usd'],10)
        self.assertEqual(out['projections'][0]['projected_outcomes'],int(10*candidate['qualifying_outcomes']/candidate['spend_usd']))
    def test_counterfactual_count(self):
        m=reconstruct(self.b)[0];cf=counterfactuals(m)
        n=m['secondary']['numerator'];d=m['secondary']['denominator']
        self.assertAlmostEqual(cf['one_adverse_result_rate_pct'],100*(n+1)/d)
    def test_safe_dsl(self):
        self.assertEqual(calculate({'op':'div','args':[{'ref':'x','field':'spend'},4]},{'x':{'spend':20}}),5)
        self.assertIsNone(calculate({'op':'div','args':[3,0]},{}))
        with self.assertRaises(ValueError):calculate({'op':'exec','args':[]},{})
    def test_unverifiable_minimum_is_retained_conservatively(self):
        plan={'minimum_outcomes':10}
        validate_plan(plan,self.b)
        self.assertEqual(plan['minimum_outcomes'],10)
        self.assertIn('minimum_outcomes',[x.get('field') for x in plan['citation_warnings']])
    def test_nonliteral_quote_warns_but_keeps_resolvable_source(self):
        plan={'candidate_rules':[{'ad_id':self.b['ads'][0]['ad_id'],'scope_id':self.b['scopes'][0]['scope_id'],
            'allowed':True,'source_id':self.req['case_id'],'quote':'invented'}]}
        self.assertIs(validate_plan(plan,self.b),plan)
        self.assertIn(self.req['case_id'],[x.get('source_id') for x in plan['citation_warnings']])
    def test_malformed_planner_expressions_and_ad_rules_are_ignored(self):
        plan={'candidate_rules':[{'ad_id':'unknown-ad','scope_id':self.b['scopes'][0]['scope_id'],'allowed':False,
                 'source_id':self.req['case_id'],'quote':'Boston video'}],
              'calculations':[{'name':'bad_ref','expression':{'ref':'missing-source','field':'outcome_count'}}]}
        validate_plan(plan,self.b)
        self.assertEqual(plan['candidate_rules'],[])
        self.assertEqual(plan['calculations'],[])
        self.assertTrue(plan['citation_warnings'])
    def test_malformed_planner_collections_do_not_crash(self):
        plan={'candidate_rules':'not a list','calculations':'not a list','media_requests':["bad entry"]}
        self.assertIs(validate_plan(plan,self.b),plan)
        self.assertEqual(plan['candidate_rules'],[])
        self.assertEqual(plan['calculations'],[])
    def test_quote_whitespace_and_unicode_normalization(self):
        plan={'candidate_rules':[{'ad_id':self.b['ads'][0]['ad_id'],'scope_id':self.b['scopes'][0]['scope_id'],
            'allowed':True,'source_id':self.req['case_id'],'quote':'Boston’s cheaper Starbucks video\n is on the booking list'}]}
        self.assertIs(validate_plan(plan,self.b),plan)
    def test_unique_verbatim_quote_rebinds_wrong_source_id(self):
        quote='The campaign focuses on the convenience of mobile ordering and the benefits of Starbucks Rewards.'
        plan={'candidate_rules':[{'ad_id':self.b['ads'][0]['ad_id'],'scope_id':self.b['scopes'][0]['scope_id'],
            'allowed':True,'source_id':self.req['case_id'],'quote':quote}]}
        validate_plan(plan,self.b)
        self.assertEqual(plan['candidate_rules'][0]['source_id'],self.b['brief']['source_id'])
    def test_malformed_provider_json_uses_one_measured_repair(self):
        usage={'prompt_tokens':10,'completion_tokens':4}
        malformed={'model':'mock','choices':[{'message':{'content':'{"text":"bad "quote""}'}}],'usage':usage}
        repaired={'model':'mock','choices':[{'message':{'content':'{"text":"repaired"}'}}],'usage':usage}
        env={'ARTHA_API_KEY':'test-key','ARTHA_BASE_URL':'https://example.test/v1','ARTHA_MODEL':'mock','ARTHA_PRICING_JSON':''}
        with tempfile.TemporaryDirectory() as td,patch.dict(os.environ,env),patch.object(ModelClient,'_post',side_effect=[malformed,repaired]):
            client=ModelClient(td,1)
            answer=asyncio.run(client.ask('plan','system',{'x':1},case_id='case_test'))
            self.assertEqual(answer,{'text':'repaired'})
            self.assertEqual(len((Path(td)/'usage.jsonl').read_text().splitlines()),2)
    def test_completed_comparisons_use_evidence_arms_even_if_model_omits_them(self):
        computed=completed_comparisons(self.b,{})
        output=finalize_comparisons([],computed,None)
        self.assertEqual({x['comparison_id'] for x in output},{x['comparison_id'] for x in self.b['ab_tests']})
        for item in output:
            expected={x['arm_id'] for x in self.b['ab_tests'] if x['comparison_id']==item['comparison_id']}
            self.assertEqual(set(item['arms']),expected)
    def test_experiment_budget_not_rollout_deduction(self):
        p={'experiment':{'arm_costs_usd':[25,25],'one_time_fee_usd':10,'delivery_days':2,'reporting_days':7,'result_deadline':'2026-06-07'}}
        r=experiment_feasibility(p,self.req,50)
        self.assertEqual(r['budget_shortfall_usd'],10);self.assertFalse(r['fits_budget']);self.assertFalse(r['fits_deadline'])
    def test_cache_context_matters(self):
        self.assertNotEqual(digest({'model':'a','input':1}),digest({'model':'b','input':1}))
    def test_evaluator_rejects_forged_metrics(self):
        m=reconstruct(self.b);out=self.result(self.b)
        output={'case_id':self.req['case_id'],'allocations_json':out['allocations'],'unallocated_budget_usd':out['unallocated_budget_usd'],'decision_metrics_json':m,'creative_recommendations_json':[],'comparisons_json':[],'evidence_refs_json':[],'rationale':''}
        m[0]['primary']['value']=999
        verdict=verify(self.b,output)
        self.assertFalse(verdict['passed']);self.assertTrue(any('arithmetic mismatch' in x for x in verdict['errors']))

if __name__=='__main__':unittest.main()
