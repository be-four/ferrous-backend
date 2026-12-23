import time, uuid, json
from fastapi.testclient import TestClient
from ferrous.api import create_app, periods
from ferrous.config import Settings
from ferrous.store import StoreError
from ferrous import scripts as S

SET=Settings('https://redis.example','token','ferrous:test','r'*40,'l'*40,'w'*40,'s'*40,True,())
class Fake:
    """Route contract double; does not claim to implement Redis or Lua."""
    def __init__(self): self.values={};self.calls=[];self.fail=False
    def key(self,k): return 'ferrous:test:'+k
    async def command(self,*args):
        self.calls.append(args)
        if self.fail: raise StoreError()
        if args[0]=='PING':return 'PONG'
        if args[0]=='GET':return self.values.get(args[1])
        if args[0]=='HGETALL':return []
        if args[0]=='LRANGE':return []
        raise AssertionError(args)
    async def script(self,s,keys,*args):
        self.calls.append((s,keys,args))
        if self.fail: raise StoreError()
        if s==S.RATE:return 1
        if s==S.REGISTER:self.values[self.key(keys[0])]=args[0];return 1
        if s==S.CONSENT:
            p=json.loads(self.values[self.key(keys[0])]);p['consent']=json.loads(args[1]);self.values[self.key(keys[0])]=json.dumps(p)
            if not p['consent']['live_listening']:self.values.pop(self.key(keys[6]),None)
            return 1
        if s==S.DELETE:self.values.pop(self.key(keys[0]),None);self.values.pop(self.key(keys[9]),None);return 1
        if s in (S.LIVE_NAME_SET,S.LIVE_NAME_GET,S.LIVE_NAME_DELETE):
            raw=self.values.get(self.key(keys[0]))
            if not raw or json.loads(raw)['digest']!=args[0]:
                return [-1,''] if s==S.LIVE_NAME_GET else -1
            p=json.loads(raw);k=self.key(keys[1])
            if s==S.LIVE_NAME_DELETE:self.values.pop(k,None);return 1
            if not (p['consent']['analytics'] and p['consent']['live_listening']):
                return [0,''] if s==S.LIVE_NAME_GET else -2
            if s==S.LIVE_NAME_SET:self.values[k]=args[1];return 1
            lease=self.values.get(k)
            return [1,lease] if lease and json.loads(lease)['expires_at']>args[1] else [0,'']
        if s==S.PUBLISH_V21:return args[1]
        if s==S.INGEST:return [len(json.loads(args[1])),0]
        if s==S.HEARTBEAT:return 1
        if s==S.OVERVIEW:return [2,1,1,0,3,['playback_started','5']]
        if s==S.TREND:return [['a','3','Artist']]
        if s==S.PUBLIC_TREND:return [[['song:1','5',json.dumps({'title':'Song','artist':'Artist'})]],[['artist:1','5','Artist']]]
        if s==S.LIVE:return []
        if s==S.CONFIG_CAS:
            key=self.key(keys[0]);old=self.values.get(key,'')
            if old!=args[0]:return 0
            self.values[key]=args[1];return 1
        if s==S.ASSISTANT_SET:
            self.values[self.key(keys[0])]=args[0];return 1
        if s==S.ASSISTANT_DELETE:
            self.values.pop(self.key(keys[0]),None);return 1
        if s in (S.PUBLISH,S.UNPUBLISH,S.CONFIG):return 1
        if 'HGETALL' in s:return [[] for _ in keys]
        raise AssertionError(s)

def setup():
    f=Fake();return TestClient(create_app(SET,f)),f

def hdr(token):return {'Authorization':'Bearer '+token}
def reg(c,analytics=False,live=False):
    r=c.post('/api/v1/installations',json={'app_version':'1.21.0','consent':{'analytics':analytics,'live_listening':live}});assert r.status_code==201,r.text;return hdr(r.json()['access_token'])
def event(**kw):return {'event_id':str(uuid.uuid4()),'occurred_at':int(time.time()),'kind':'app_opened',**kw}
def track():return {'track_id':'spotify:1','artist_id':'artist:1','title':'Test song','artist':'Test artist'}

def test_health_and_spec():
    c,f=setup();assert c.get('/health/live').status_code==200;assert c.get('/health/ready').status_code==200;assert len(c.get('/openapi.json').json()['paths'])==27
    f.fail=True;assert c.get('/health/ready').status_code==503

def test_no_default_analytics():
    c,_=setup();h=reg(c);assert c.post('/api/v1/telemetry/events',headers=h,json={'events':[event()]}).status_code==403
    assert c.post('/api/v1/telemetry/heartbeat',headers=h,json={'app_version':'1.21.0','sequence':1,'state':'idle'}).status_code==403

def test_consent_update_and_delete():
    c,_=setup();h=reg(c);assert c.put('/api/v1/me/consent',headers=h,json={'analytics':True,'live_listening':True}).status_code==200
    assert c.get('/api/v1/me',headers=h).json()['consent']['analytics'];assert c.delete('/api/v1/me',headers=h).status_code==204;assert c.get('/api/v1/me',headers=h).status_code==401

def test_invalid_consent():
    c,_=setup();assert c.post('/api/v1/installations',json={'app_version':'1.21.0','consent':{'live_listening':True}}).status_code==422

def test_event_ingestion_and_utc_periods():
    c,f=setup();h=reg(c,True);r=c.post('/api/v1/telemetry/events',headers=h,json={'events':[event(kind='playback_started',track=track(),engine='yt-dlp')]});assert r.status_code==200,r.text;assert r.json()['accepted']==1
    payload=json.loads(next(x for x in f.calls if x[0]==S.INGEST)[2][1]);assert len(payload[0]['periods'])==3

def test_batch_limit_and_timestamp():
    c,_=setup();h=reg(c,True);assert c.post('/api/v1/telemetry/events',headers=h,json={'events':[event() for _ in range(51)]}).status_code==422
    assert c.post('/api/v1/telemetry/events',headers=h,json={'events':[event(occurred_at=1)]}).status_code==422

def test_invalid_progress_and_track():
    c,_=setup();h=reg(c,True);assert c.post('/api/v1/telemetry/events',headers=h,json={'events':[event(kind='playback_progress',track=track(),listened_seconds=61)]}).status_code==422
    assert c.post('/api/v1/telemetry/events',headers=h,json={'events':[event(kind='playback_started')]}).status_code==422

def test_heartbeat_validation():
    c,_=setup();h=reg(c,True,True);b={'app_version':'1.21.0','sequence':1,'state':'playing'};assert c.post('/api/v1/telemetry/heartbeat',headers=h,json=b).status_code==422
    assert c.post('/api/v1/telemetry/heartbeat',headers=h,json={**b,'track':track()}).json()['active_window_seconds']==120

def test_admin_scopes():
    c,_=setup();h=reg(c,True);assert c.get('/api/v1/admin/overview',headers=h).status_code==403
    assert c.get('/api/v1/admin/overview').status_code==401;assert c.get('/api/v1/admin/live',headers=hdr(SET.read_key)).status_code==403
    assert c.get('/api/v1/admin/live',headers=hdr(SET.live_key)).status_code==200
    assert c.get('/api/v1/admin/overview',headers=hdr(SET.read_key)).json()['today_utc']['playback_started']==5

def test_trending_and_timeseries():
    c,_=setup();assert c.get('/api/v1/admin/trending',headers=hdr(SET.read_key)).json()['items'][0]['starts']==3
    assert len(c.get('/api/v1/admin/timeseries?days=3',headers=hdr(SET.read_key)).json()['days'])==3

def test_campaigns_validation_and_auth():
    c,_=setup();path='/api/v1/admin/announcements/'+str(uuid.uuid4());now=int(time.time());b={'title':'New','body':'News','starts_at':now,'ends_at':now+60}
    assert c.put(path,headers=hdr(SET.read_key),json=b).status_code==403
    assert c.put(path,headers=hdr(SET.write_key),json={**b,'ends_at':now}).status_code==422
    assert c.put(path,headers=hdr(SET.write_key),json={**b,'action_url':'http://example.org'}).status_code==422
    assert c.put(path,headers=hdr(SET.write_key),json=b).status_code==200
    assert c.delete(path,headers=hdr(SET.write_key)).status_code==204

def test_config_and_bootstrap():
    c,_=setup();p='/api/v1/admin/config';assert c.put(p,headers=hdr(SET.write_key),json={'minimum_version':'2.0.0'}).status_code==422
    assert c.put(p,headers=hdr(SET.write_key),json={'latest_version':'2.0.0'}).status_code==200
    assert c.get('/api/v1/bootstrap?app_version=1.20.0').json()['update_required'] is True

def test_request_size():
    c,_=setup();assert c.post('/api/v1/installations',content='x'*140000).status_code==413

def test_utc_periods():
    assert periods(0)=={'day':'1970-01-01','week':'1970-W01','month':'1970-01'}


def test_admin_auth_probes_scope_matrix_and_no_mutation():
    c,f=setup()
    keys={'read':SET.read_key,'live':SET.live_key,'write':SET.write_key}
    for scope in keys:
        path='/api/v1/admin/auth/'+scope
        assert c.get(path).status_code==401
        for supplied,key in keys.items():
            response=c.get(path,headers=hdr(key))
            assert response.status_code==(200 if supplied==scope else 403)
            if supplied==scope:
                assert response.json()=={'scope':scope,'authenticated':True}
            else:
                assert response.json()=={'detail':'Admin scope required'}
        assert c.get(path,headers=hdr('*'*40)).status_code==403
        assert c.get(path,headers=hdr('wrong')).status_code==403
    assert len(f.calls)==3
    assert all(call[0]==S.RATE for call in f.calls)


def test_admin_auth_diagnostics_no_secret_leak(caplog):
    import logging
    from dataclasses import replace
    caplog.set_level(logging.INFO,logger='ferrous')
    c,f=setup()
    path='/api/v1/admin/auth/read'
    candidate='x'*40
    bad=c.get(path,headers=hdr(candidate))
    assert bad.status_code==403
    assert 'id='+bad.headers['x-request-id']+' scope=read result=credential_mismatch' in caplog.text
    assert c.get(path).status_code==401
    assert 'result=missing_bearer' in caplog.text
    # ASGI header bytes can contain Latin-1 even when browser input normally cannot.
    assert c.get(path,headers=[(b'authorization',b'Bearer '+b'\xe9'*40)]).status_code==403
    assert 'result=invalid_credential_format' in caplog.text
    assert c.get(path,headers=hdr(SET.read_key)).status_code==200
    assert 'result=verified' in caplog.text
    for value in (candidate,SET.read_key,SET.live_key,SET.write_key,SET.rate_secret):
        assert value not in caplog.text and value not in bad.text
    with TestClient(create_app(replace(SET,read_key=' '+SET.read_key),f)) as invalid:
        assert invalid.get(path,headers=hdr(SET.read_key)).status_code==403
    assert 'result=invalid_configuration' in caplog.text


def test_rich_campaign_metadata_validation():
    from ferrous.models import Announcement
    from pydantic import ValidationError
    import pytest
    base=dict(title='New',body='Artwork',starts_at=1,ends_at=60)
    campaign=Announcement(**base,image_url='https://i.scdn.co/image/example',action_label='Listen',placement='home',minimum_app_version='1.23.0')
    assert campaign.placement=='home'
    assert campaign.action_label=='Listen'
    assert Announcement(**base,image_url='https://example.org/image.png').image_url is not None
    with pytest.raises(ValidationError): Announcement(**base,minimum_app_version='2.0.0',maximum_app_version='1.0.0')

def test_public_trending_contract():
    c,f=setup()
    for window,days in [('day',1),('week',7),('month',30)]:
        r=c.get('/api/v1/trending',params={'window':window})
        assert r.status_code==200,r.text
        data=r.json()
        assert data['window']==window and data['timezone']=='UTC'
        assert data['metric']=='playback_started'
        assert data['tracks']==[{'id':'song:1','starts':5,'title':'Song','artist':'Artist'}]
        assert data['artists'][0]['id'].startswith('artist:')
        assert data['artists'][0]['starts']==5 and data['artists'][0]['name']=='Artist'
        call=next(x for x in reversed(f.calls) if x[0]==S.PUBLIC_TREND)
        assert len(call[1])==4*days and call[2]==(days,)
    assert c.get('/api/v1/trending?window=year').status_code==422
