import asyncio
import io
import json
import zipfile
from types import SimpleNamespace
from backend import app as api
from backend.app import Payload, GeneratePayload
from backend.worker import failure_code

request = SimpleNamespace(client=SimpleNamespace(host="127.0.0.1"))
def invoke(coro): return asyncio.run(coro)
PROFILE='''[person]\nname="Example Person"\nsocial_insurance_number="1234"\nbirth_date="1990-02-03"\naddress="Street 1"\n[organization]\nname="Club"\n[role_tags]\ncoach="Training"\n[[recurring_events]]\nweekdays=[2]\nrole="practice"\nkm=0\n'''
MONTH='''wage=120\n[[work]]\nday=3\nrole="coach"\n'''

def data(**kw): return {"profile_toml":PROFILE,"monthly_toml":MONTH,"month":"2026-10",**kw}

def test_health_is_minimal():
    assert invoke(api.health())=={"status":"ok"}

def test_validate_and_bad_monthly():
    assert invoke(api.validate(Payload(**data()),request))['ok']
    r=invoke(api.validate(Payload(**data(monthly_toml='wage=-3')),request));assert r.status_code==422 and json.loads(r.body)['errors'][0]['field']=='monthly_toml' and b'Example Person' not in r.body

def test_generation_zip_options(monkeypatch):
    destinations=[]
    def fake(doc,dest,export_pdf=False):
        destinations.append(dest.name)
        dest.mkdir(parents=True,exist_ok=True)
        for i in (1,2):
            (dest/f'Prae_2026-10_{i}.ods').write_bytes(b'ods')
            if export_pdf:(dest/f'Prae_2026-10_{i}.pdf').write_bytes(b'%PDF-')
    monkeypatch.setattr('backend.app.generate',fake)
    monkeypatch.setattr(api, 'Response', lambda content, **kwargs: SimpleNamespace(body=content,headers=kwargs['headers']))
    r=api._generate_zip(GeneratePayload(**data(include_pdf=True)))
    assert r.headers['Cache-Control']=='no-store'
    with zipfile.ZipFile(io.BytesIO(r.body)) as z: assert sorted(z.namelist())==['Prae_2026-10_1.ods','Prae_2026-10_1.pdf','Prae_2026-10_2.ods','Prae_2026-10_2.pdf']
    r=api._generate_zip(GeneratePayload(**data(include_ods=False,include_pdf=True)))
    with zipfile.ZipFile(io.BytesIO(r.body)) as z: assert sorted(z.namelist())==['Prae_2026-10_1.pdf','Prae_2026-10_2.pdf']
    assert destinations==['Prae_2026-10','Prae_2026-10']

def test_no_output_rejected():
    r=invoke(api.create(GeneratePayload(**data(include_ods=False)),request));assert r.status_code==422

def test_safe_filename_is_server_derived(monkeypatch):
    monkeypatch.setattr(api,'generate',lambda doc,dest,export_pdf=False: (dest.mkdir(parents=True,exist_ok=True),[(dest/f'Prae_2026-10_{i}.ods').write_bytes(b'ods') for i in (1,2)]))
    monkeypatch.setattr(api,'Response',lambda content, **kwargs: SimpleNamespace(body=content,headers=kwargs['headers']))
    payload=GeneratePayload(**data(month='2026-10'))
    r=api._generate_zip(payload)
    assert 'filename="Prae_2026-10.zip"' in r.headers['Content-Disposition']

def test_rate_limit_and_busy_worker():
    api._hits.clear()
    for _ in range(api.RATE_LIMIT): assert api._check_rate(request) is None
    assert api._check_rate(request).status_code==429
    api._hits.clear()
    async def busy():
        await api._jobs.acquire()
        try: return await api.create(GeneratePayload(**data()),request)
        finally: api._jobs.release()
    assert invoke(busy()).status_code==503

def test_temporary_job_directory_removed_on_success_and_failure(monkeypatch):
    import tempfile
    real_tempdir=tempfile.TemporaryDirectory
    paths=[]
    class TrackedTempDir:
        def __init__(self,*args,**kwargs): self.inner=real_tempdir(*args,**kwargs);paths.append(self.inner.name)
        def __enter__(self): return self.inner.__enter__()
        def __exit__(self,*args): return self.inner.__exit__(*args)
    monkeypatch.setattr(api.tempfile,'TemporaryDirectory',TrackedTempDir)
    monkeypatch.setattr(api,'Response',lambda content,**kwargs: SimpleNamespace(body=content,headers=kwargs['headers']))
    monkeypatch.setattr(api,'generate',lambda doc,dest,export_pdf=False:(dest.mkdir(parents=True,exist_ok=True),[(dest/f'Prae_2026-10_{i}.ods').write_bytes(b'ods') for i in (1,2)]))
    api._generate_zip(GeneratePayload(**data()))
    monkeypatch.setattr(api,'generate',lambda *args,**kwargs: (_ for _ in ()).throw(RuntimeError('private failure')))
    try: api._generate_zip(GeneratePayload(**data()))
    except RuntimeError: pass
    else: raise AssertionError('generation failure should propagate to route sanitizer')
    assert len(paths)==2 and all(not __import__('os').path.exists(path) for path in paths)

def test_request_size_limit_rejects_before_body_read():
    middleware=api.RequestLimitMiddleware(lambda *args: None)
    seen=[]
    async def receive(): raise AssertionError('oversized request body should not be read')
    async def send(message): seen.append(message)
    scope={'type':'http','headers':[(b'content-length',str(api.MAX_BODY+1).encode())],'path':'/api/v1/generate'}
    invoke(middleware(scope,receive,send))
    assert seen[0]['status']==413 and b'profile' not in seen[1]['body']

def test_request_middleware_preserves_streaming_response_body():
    from starlette.responses import StreamingResponse
    async def endpoint(scope,receive,send):
        async def chunks(): yield b'zip-content'
        response=StreamingResponse(chunks(),media_type='application/zip')
        await response(scope,receive,send)
    middleware=api.RequestLimitMiddleware(endpoint)
    sent=[]
    body_sent=asyncio.Event()
    received=False
    async def receive():
        nonlocal received
        if not received:
            received=True
            return {'type':'http.request','body':b'{}','more_body':False}
        await asyncio.Event().wait()
    async def send(message):
        sent.append(message)
        if message['type']=='http.response.body' and not message.get('more_body',False): body_sent.set()
    scope={'type':'http','headers':[(b'content-length',b'2')],'path':'/api/v1/generate'}
    async def run():
        await asyncio.wait_for(middleware(scope,receive,send),timeout=1)
    invoke(run())
    assert body_sent.is_set()
    assert b''.join(message.get('body',b'') for message in sent if message['type']=='http.response.body')==b'zip-content'

def test_generation_timeout_kills_process_group(monkeypatch):
    class StuckProcess:
        pid=987654
        returncode=None
        async def communicate(self, input=None): await asyncio.sleep(10)
        async def wait(self): self.returncode=-9; return self.returncode
    process=StuckProcess(); killed=[]
    async def spawn(*args,**kwargs): return process
    monkeypatch.setattr(api.asyncio,'create_subprocess_exec',spawn)
    monkeypatch.setattr(api.os,'killpg',lambda pid,sig:killed.append((pid,sig)))
    monkeypatch.setattr(api,'GENERATION_TIMEOUT',0.01)
    response=invoke(api.create(GeneratePayload(**data()),request))
    assert response.status_code==503 and killed==[(process.pid,api.signal.SIGKILL)]

def test_worker_failure_diagnostics_are_fixed_categories():
    assert failure_code(RuntimeError('UNO connection failed'))=='RUNTIME_UNAVAILABLE'
    assert failure_code(RuntimeError('private input dependent failure'))=='GENERATION_FAILED'
