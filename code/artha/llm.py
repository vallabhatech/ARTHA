"""Configurable chat-completions-compatible transport; actual provider usage only."""
import asyncio, hashlib, json, os, random, time, urllib.request, urllib.error
from pathlib import Path


def canonical(x): return json.dumps(x,sort_keys=True,separators=(',',':'),ensure_ascii=False,allow_nan=False)
def digest(x): return hashlib.sha256(canonical(x).encode()).hexdigest()

class ModelClient:
    def __init__(self, directory, concurrency=3):
        self.directory=Path(directory); self.directory.mkdir(parents=True,exist_ok=True)
        self.key=os.getenv('ARTHA_API_KEY')
        self.url=os.getenv('ARTHA_BASE_URL','').rstrip('/')
        self.model=os.getenv('ARTHA_MODEL')
        if not all((self.key,self.url,self.model)):
            raise RuntimeError('Configure ARTHA_API_KEY, ARTHA_BASE_URL and ARTHA_MODEL for actual agent execution. No simulated fallback.')
        if not self.url.startswith('https://'):
            raise ValueError('Model endpoint must use HTTPS')
        self.semaphore=asyncio.Semaphore(concurrency)
        try:self.min_request_interval=max(0.0,float(os.getenv('ARTHA_MIN_REQUEST_INTERVAL_SECONDS','0')))
        except ValueError as exc:raise ValueError('ARTHA_MIN_REQUEST_INTERVAL_SECONDS must be numeric') from exc
        self.rate_lock=asyncio.Lock();self.last_request_started=0.0
        self.calls=[]; self.events=[]; self.cache=self.directory/'cache'; self.cache.mkdir(exist_ok=True)
        # GitHub Actions variables that are unset are sometimes injected as an
        # empty string. Treat blank pricing as unavailable (not malformed JSON)
        # so sample runs can still exercise the real model. Scored packaging
        # separately requires an explicit price table.
        raw_rates=os.getenv('ARTHA_PRICING_JSON','').strip()
        try:
            self.rates=json.loads(raw_rates) if raw_rates else {}
        except json.JSONDecodeError as exc:
            raise ValueError('ARTHA_PRICING_JSON must be valid JSON, for example {"model":{"input_per_million":0,"output_per_million":0}}') from exc
        if not isinstance(self.rates,dict):
            raise ValueError('ARTHA_PRICING_JSON must be a JSON object keyed by model name')

    def _record_usage(self,raw,model,cache_key,role,case_id):
        usage=raw.get('usage')
        if not usage or 'prompt_tokens' not in usage or 'completion_tokens' not in usage:
            raise RuntimeError('Provider omitted actual usage; cannot certify token report')
        call={'case_id':case_id,'role':role,'model':raw.get('model',model),'requested_model':model,
              'usage':usage,'cache_key':cache_key,'time':time.time()}
        self.calls.append(call)
        with (self.directory/'usage.jsonl').open('a') as f:f.write(canonical(call)+'\n')
        return call

    async def _post_with_retries(self,payload):
        for attempt in range(4):
            try:
                async with self.rate_lock:
                    now=time.monotonic()
                    wait=max(0.0,self.min_request_interval-(now-self.last_request_started))
                    if wait:await asyncio.sleep(wait)
                    self.last_request_started=time.monotonic()
                return await asyncio.to_thread(self._post,payload)
            except urllib.error.HTTPError as e:
                try:detail=e.read().decode('utf-8','replace').replace(self.key,'[redacted]')[:500]
                except Exception:detail=''
                if e.code not in (429,500,502,503,504) or attempt==3:
                    suffix=f': {detail}' if detail else ''
                    raise RuntimeError(f'Model HTTP failure {e.code}{suffix}') from None
                try:delay=float(e.headers.get('Retry-After',min(2**attempt+random.random(),12)))
                except (TypeError,ValueError):delay=min(2**attempt+random.random(),12)
                if e.code==429 and 'per minute' in detail.lower():delay=max(delay,60.0)
                await asyncio.sleep(min(max(delay,0),60))
            except (urllib.error.URLError,TimeoutError):
                if attempt==3:raise RuntimeError('Model network request failed after retries') from None
                await asyncio.sleep(min(2**attempt+random.random(),12))
        raise RuntimeError('Model retries exhausted')

    async def ask(self, role, system, data, images=None, case_id=None):
        model=os.getenv('ARTHA_REVIEW_MODEL',self.model) if role=='review' else os.getenv('ARTHA_VISION_MODEL',self.model) if role=='vision' else os.getenv('ARTHA_PLANNER_MODEL',self.model) if role=='plan' else self.model
        content=[{'type':'text','text':canonical(data)}]
        for img in images or []: content.append({'type':'image_url','image_url':{'url':img}})
        payload={'model':model,'messages':[{'role':'system','content':system},{'role':'user','content':content}], 'response_format':{'type':'json_object'}}
        key=digest(payload); path=self.cache/(key+'.json')
        if path.exists():
            result=json.loads(path.read_text()); self.events.append({'case_id':case_id,'role':role,'cache_key':key,'cached':True})
            return result['answer']
        async with self.semaphore:
            raw=await self._post_with_retries(payload)
            call=self._record_usage(raw,model,key,role,case_id)
            response=raw['choices'][0]['message']['content']
            try:
                answer=json.loads(response)
            except (json.JSONDecodeError,TypeError) as exc:
                # A provider may occasionally violate JSON mode. Ask the same
                # configured model for a syntax-only repair, preserving the
                # original content and counting the additional tokens.
                repair_payload={'model':model,'messages':[
                    {'role':'system','content':'Repair the supplied text into exactly one valid JSON object. Preserve every field and value; change syntax only. Return JSON only.'},
                    {'role':'user','content':canonical({'invalid_json':response,'parse_error':str(exc)})}],
                    'response_format':{'type':'json_object'}}
                repair_raw=await self._post_with_retries(repair_payload)
                repair_key=digest(repair_payload)
                repair_call=self._record_usage(repair_raw,model,repair_key,role+'_json_repair',case_id)
                try:
                    answer=json.loads(repair_raw['choices'][0]['message']['content'])
                except (json.JSONDecodeError,TypeError) as repair_exc:
                    raise ValueError(f'Provider JSON remained invalid after one syntax repair: {repair_exc}') from None
                call=repair_call
            if not isinstance(answer,dict):raise ValueError('Model response must be a JSON object')
            result={'answer':answer,'call':call}
            tmp=path.with_suffix('.tmp');tmp.write_text(canonical(result));tmp.replace(path)
            self.events.append({'case_id':case_id,'role':role,'cache_key':key,'cached':False})
            return answer

    def _post(self,payload):
        req=urllib.request.Request(self.url+'/chat/completions',data=canonical(payload).encode(),headers={'Authorization':'Bearer '+self.key,'Content-Type':'application/json'})
        with urllib.request.urlopen(req,timeout=180) as response: return json.load(response)
