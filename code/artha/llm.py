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
            for attempt in range(4):
                try:
                    raw=await asyncio.to_thread(self._post,payload)
                    usage=raw.get('usage')
                    if not usage or 'prompt_tokens' not in usage or 'completion_tokens' not in usage:
                        raise RuntimeError('Provider omitted actual usage; cannot certify token report')
                    call={'case_id':case_id,'role':role,'model':raw.get('model',model),'requested_model':model,'usage':usage,'cache_key':key,'time':time.time()}
                    self.calls.append(call)
                    with (self.directory/'usage.jsonl').open('a') as f: f.write(canonical(call)+'\n')
                    answer=json.loads(raw['choices'][0]['message']['content'])
                    if not isinstance(answer,dict): raise ValueError('Model response must be a JSON object')
                    result={'answer':answer,'call':call}
                    tmp=path.with_suffix('.tmp');tmp.write_text(canonical(result));tmp.replace(path)
                    self.events.append({'case_id':case_id,'role':role,'cache_key':key,'cached':False})
                    return answer
                except urllib.error.HTTPError as e:
                    # Preserve a short provider diagnostic so exhausted free-tier
                    # quota, invalid model names, and transient throttling can be
                    # distinguished from one another in failures.json.
                    try:
                        detail=e.read().decode('utf-8','replace').replace(self.key,'[redacted]')[:500]
                    except Exception:
                        detail=''
                    retryable=e.code in (429,500,502,503,504)
                    if not retryable or attempt==3:
                        suffix=f': {detail}' if detail else ''
                        raise RuntimeError(f'Model HTTP failure {e.code}{suffix}') from None
                    try:
                        delay=float(e.headers.get('Retry-After',min(2**attempt+random.random(),12)))
                    except (TypeError,ValueError):
                        delay=min(2**attempt+random.random(),12)
                    await asyncio.sleep(min(max(delay,0),60))
                    continue
                except (urllib.error.URLError,TimeoutError):
                    if attempt==3: raise RuntimeError('Model network request failed after retries') from None
                await asyncio.sleep(min(2**attempt+random.random(),12))
        raise RuntimeError('Model retries exhausted')

    def _post(self,payload):
        req=urllib.request.Request(self.url+'/chat/completions',data=canonical(payload).encode(),headers={'Authorization':'Bearer '+self.key,'Content-Type':'application/json'})
        with urllib.request.urlopen(req,timeout=180) as response: return json.load(response)
