import time
from cryptography.fernet import Fernet
from fastapi import HTTPException
from ferrous.models import Announcement, RemoteConfig, AssistantChat
from ferrous import assistant
from test_api import setup, hdr, reg, SET
import pytest

P='/api/v1'
READ=hdr(SET.read_key)
WRITE=hdr(SET.write_key)
KEY='sk-test-only-not-a-real-secret'

def test_artwork_public_https_any_host_and_layout():
    now=int(time.time())
    base={'title':'New','body':'News','starts_at':now,'ends_at':now+60}
    a=Announcement(**base,image_url='https://cdn.example.org/album.webp',action_url='https://example.org/path',layout='banner',artwork_fit='contain')
    assert a.layout=='banner' and a.artwork_fit=='contain'
    for url in ['http://example.org/a','https://localhost/a','https://192.168.1.5/a',
      'https://127.0.0.1/a','https://[::1]/a','https://100.64.0.1/a','https://user:pass@example.org/a',
      'https://router.local/a','https://0x7f000001/a','https://example.org:444/a','https://169.254.169.254/a']:
        with pytest.raises(ValueError): Announcement(**base,image_url=url)
    with pytest.raises(ValueError): Announcement(**base,layout='invalid')

def test_config_preserving_existing_and_aliases():
    c,_=setup()
    p=P+'/admin/config'
    assert c.put(p,headers=WRITE,json={'latest_version':'1.40.0','features':{'assistant':False,'lyrics_enabled':False},'maintenance_enabled':True,'maintenance_message':'Temporarily unavailable'}).status_code==200
    r=c.put(p,headers=WRITE,json={'features':{'downloads_enabled':False},'maintenance_title':'Back soon'})
    assert r.status_code==200,r.text
    cfg=r.json()
    assert cfg['latest_version']=='1.40.0' and cfg['maintenance_enabled'] is True
    assert cfg['maintenance_message']=='Temporarily unavailable' and cfg['features']=={
       'assistant':False,'lyrics':False,'lyrics_enabled':False,'downloads':False,'downloads_enabled':False}
    assert c.get(P+'/trending').status_code==503
    b=c.get(P+'/bootstrap?app_version=1.30.4').json()['config']
    assert b['maintenance_enabled'] and b['maintenance_title']=='Back soon'
    assert c.put(p,headers=WRITE,json={'maintenance_enabled':False}).status_code==200
    assert c.get(P+'/trending').status_code==200

def test_credential_auth_encrypt_and_redaction(monkeypatch):
    c,f=setup()
    endpoint=P+'/admin/assistant/credential'
    assert c.put(endpoint,json={'provider':'gemini','api_key':KEY}).status_code==401
    assert c.put(endpoint,headers=READ,json={'provider':'gemini','api_key':KEY}).status_code==403
    monkeypatch.delenv('FERROUS_ASSISTANT_MASTER_KEY',raising=False)
    assert c.put(endpoint,headers=WRITE,json={'provider':'gemini','api_key':KEY}).status_code==503
    monkeypatch.setenv('FERROUS_ASSISTANT_MASTER_KEY',Fernet.generate_key().decode())
    result=c.put(endpoint,headers=WRITE,json={'provider':'gemini','api_key':KEY})
    assert result.status_code==200,result.text
    assert KEY not in result.text and KEY not in str(f.values) and KEY not in str(f.calls)
    assert c.get(P+'/admin/assistant/status',headers=READ).json()['providers']['gemini']
    assert KEY not in c.get(P+'/bootstrap?app_version=1.30.4').text
    invalid=c.put(endpoint,headers=WRITE,json={'provider':'unsupported','api_key':KEY})
    assert invalid.status_code==422 and KEY not in invalid.text
    assert c.delete(endpoint+'?provider=gemini',headers=WRITE).status_code==204
    assert not c.get(P+'/admin/assistant/status',headers=READ).json()['providers']['gemini']

def test_managed_proxy_no_analytics_and_disabled_gates(monkeypatch):
    monkeypatch.setenv('FERROUS_ASSISTANT_MASTER_KEY',Fernet.generate_key().decode())
    c,_=setup()
    path=P+'/assistant/chat'
    request={'messages':[{'role':'user','content':'Suggest a melody'}]}
    h=reg(c)
    assert c.post(path,json=request).status_code==401
    assert c.post(path,headers=h,json=request).status_code==503
    assert c.put(P+'/admin/config',headers=WRITE,json={'assistant_managed':True,'assistant_provider':'gemini','assistant_model':'gemini-test'}).status_code==409
    c.put(P+'/admin/assistant/credential',headers=WRITE,json={'provider':'gemini','api_key':KEY})
    r=c.put(P+'/admin/config',headers=WRITE,json={'assistant_managed':True,'assistant_provider':'gemini','assistant_model':'gemini-test'})
    assert r.status_code==200,r.text
    calls=[]
    async def fake(provider,model,key,body):
        calls.append((provider,model,key,body))
        return 'Try a quiet instrumental.'
    monkeypatch.setattr(assistant,'request_ai',fake)
    response=c.post(path,headers=h,json=request)
    assert response.status_code==200,response.text
    assert response.json()=={'text':'Try a quiet instrumental.','provider':'gemini','model':'gemini-test'}
    assert calls[0][2]==KEY
    # Consent remains false; managed chat has not enabled history collection.
    assert c.get(P+'/me',headers=h).json()['consent']=={'analytics':False,'live_listening':False}
    c.put(P+'/admin/config',headers=WRITE,json={'features':{'assistant':False}})
    assert c.post(path,headers=h,json=request).status_code==503
    c.put(P+'/admin/config',headers=WRITE,json={'features':{'assistant':True},'maintenance_enabled':True})
    assert c.post(path,headers=h,json=request).status_code==503
    assert len(calls)==1

def test_chat_and_model_limits():
    with pytest.raises(ValueError): AssistantChat(messages=[{'role':'system','content':'bad'}])
    with pytest.raises(ValueError): AssistantChat(messages=[{'role':'user','content':'x'*4001}])
    with pytest.raises(ValueError): AssistantChat(messages=[{'role':'user','content':'x'*4000}]*4)
    with pytest.raises(ValueError): AssistantChat(messages=[{'role':'user','content':'ok'}],max_tokens=769)
    with pytest.raises(ValueError): RemoteConfig(assistant_managed=True,assistant_provider='gemini',assistant_model='../../hack')
