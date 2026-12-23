import asyncio
import httpx
import pytest
from fastapi import HTTPException
from ferrous import avatar
from test_api import setup

# Intentionally synthetic fixture credential, never a real provider key.
TEST_KEY='fixture-only-not-real-credential'
JPEG=b'\xff\xd8\xfffixture\xff\xd9'
PATH='/api/v1/avatar/generate'

def test_avatar_route_privacy_and_no_key(monkeypatch):
    c,_=setup()
    monkeypatch.delenv('POLLINATIONS_API_KEY',raising=False)
    assert c.post(PATH,json={'prompt':'purple avatar'}).status_code==503
    assert c.post(PATH,json={'prompt':' '}).status_code==422
    assert c.post(PATH,json={'prompt':'secret-private-input'*30}).json()=={'detail':'Invalid private request'}
    assert c.post(PATH,json={'prompt':'test','key':'private'}).status_code==422
    monkeypatch.setenv('POLLINATIONS_API_KEY',TEST_KEY)
    called=[]
    async def fake(prompt,key):
        called.append((prompt,key))
        return 'image/jpeg',JPEG
    monkeypatch.setattr(avatar,'request_avatar',fake)
    r=c.post(PATH,json={'prompt':'  lavender avatar  '})
    assert r.status_code==200 and r.content==JPEG
    assert r.headers['content-type']=='image/jpeg' and r.headers['cache-control']=='no-store'
    assert TEST_KEY not in str(r.headers)
    assert called==[('lavender avatar',TEST_KEY)]

@pytest.mark.parametrize('status,headers,body,expected',[
    (200,{'content-type':'image/jpeg'},JPEG,200),
    (200,{'content-type':'image/png'},b'not an image',502),
    (200,{'content-type':'text/html'},b'<script>secret</script>',502),
    (200,{'content-type':'image/jpeg','content-length':'2500001'},JPEG,502),
    (200,{'content-type':'image/jpeg'},b'x'*2500001,502),
    (200,{'content-type':'image/jpeg','x-error-type':'unsafe'},JPEG,502),
    (302,{'location':'https://evil.invalid/secret'},b'',502),
    (400,{},b'raw prompt and secret',400),
    (422,{},b'raw prompt and secret',400),
    (401,{},b'raw prompt and secret',502),
    (402,{},b'raw prompt and secret',503),
    (429,{},b'raw prompt and secret',503)
])
def test_fixed_provider_and_bounded_sanitized_response(monkeypatch,status,headers,body,expected):
    requests=[]
    def send(r):
        requests.append(r)
        assert r.url.host=='gen.pollinations.ai'
        assert r.url.scheme=='https'
        assert r.url.path.startswith('/image/Square profile avatar, ')
        assert r.url.params['model']=='black-forest-labs/flux.1-schnell'
        assert r.url.params['width']=='512' and r.url.params['height']=='512'
        assert r.headers['authorization']=='Bearer '+TEST_KEY
        assert TEST_KEY not in str(r.url)
        assert '%2F' in r.url.raw_path.decode() and '%3F' in r.url.raw_path.decode()
        return httpx.Response(status,headers=headers,content=body)
    real=httpx.AsyncClient
    def make(**kwargs):
        assert kwargs['follow_redirects'] is False and kwargs['trust_env'] is False
        return real(transport=httpx.MockTransport(send),**kwargs)
    monkeypatch.setattr(avatar.httpx,'AsyncClient',make)
    if expected==200:
        assert asyncio.run(avatar.request_avatar('../?key=ignored#x',TEST_KEY))==('image/jpeg',JPEG)
    else:
        with pytest.raises(HTTPException) as e:
            asyncio.run(avatar.request_avatar('../?key=ignored#x',TEST_KEY))
        assert e.value.status_code==expected
        assert 'secret' not in e.value.detail and 'ignored' not in e.value.detail
    assert len(requests)==1

def test_classic_fallback_only_for_upstream_unavailability(monkeypatch):
    seen=[]
    def send(r):
        seen.append(r)
        if r.url.host=='gen.pollinations.ai':
            assert r.headers['authorization']=='Bearer '+TEST_KEY
            return httpx.Response(503)
        assert r.url.host=='image.pollinations.ai' and r.url.path.startswith('/prompt/')
        assert 'authorization' not in r.headers and 'model' not in r.url.params
        return httpx.Response(200,headers={'content-type':'image/jpeg'},content=JPEG)
    real=httpx.AsyncClient
    monkeypatch.setattr(avatar.httpx,'AsyncClient',lambda **kw:real(transport=httpx.MockTransport(send),**kw))
    assert asyncio.run(avatar.generate_avatar('abstract',TEST_KEY))==('image/jpeg',JPEG,'classic')
    assert len(seen)==2
    def reject(r):
        seen.append(r)
        return httpx.Response(400)
    monkeypatch.setattr(avatar.httpx,'AsyncClient',lambda **kw:real(transport=httpx.MockTransport(reject),**kw))
    with pytest.raises(HTTPException) as e:
        asyncio.run(avatar.generate_avatar('abstract',TEST_KEY))
    assert e.value.status_code==400 and len(seen)==3
