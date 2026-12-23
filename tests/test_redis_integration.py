"""Runs against an explicitly configured disposable Redis instance, never production."""
import os, json, time, uuid
import pytest
from fastapi.testclient import TestClient
from ferrous.api import create_app
from ferrous.config import Settings

URL=os.getenv('FERROUS_TEST_REDIS_URL')
pytestmark=pytest.mark.skipif(not URL,reason='Disposable Redis not configured')

class LocalRedis:
    def __init__(self):
        import redis
        self.r=redis.Redis.from_url(URL,decode_responses=True)
        self.ns='ferrous:integration:'+uuid.uuid4().hex
    def key(self,k):return self.ns+':'+k
    async def command(self,*args):return self.r.execute_command(*args)
    async def script(self,s,keys,*args):return self.r.eval(s,len(keys),*(self.key(k) for k in keys),*args)
    def close(self):
        for k in self.r.scan_iter(match=self.ns+':*'):self.r.delete(k)
        self.r.close()

@pytest.fixture
def fixture():
    db=LocalRedis();s=Settings('https://example.org','token',db.ns,'r'*40,'l'*40,'w'*40,'s'*40,True,())
    with TestClient(create_app(s,db)) as c:yield c,db,s
    db.close()

def headers(x):return {'Authorization':'Bearer '+x}

def test_atomic_lifecycle(fixture):
    c,db,s=fixture
    r=c.post('/api/v1/installations',json={'app_version':'1.21.0','consent':{'analytics':True,'live_listening':True}});assert r.status_code==201,r.text
    h=headers(r.json()['access_token']);uid=r.json()['installation_id'];now=int(time.time())
    track={'track_id':'spotify:track','artist_id':'spotify:artist','title':'Song','artist':'Artist'}
    b={'events':[{'event_id':str(uuid.uuid4()),'kind':'playback_started','occurred_at':now,'track':track,'engine':'yt-dlp'}]}
    for expected in [{'accepted':1,'duplicates':0},{'accepted':0,'duplicates':1}]:
        response=c.post('/api/v1/telemetry/events',json=b,headers=h);assert response.json()==expected,response.text
    assert c.get('/api/v1/admin/trending',headers=headers(s.read_key)).json()['items'][0]['starts']==1
    hb={'app_version':'1.21.0','sequence':1,'state':'playing','track':track}
    assert c.post('/api/v1/telemetry/heartbeat',json=hb,headers=h).json()['accepted']
    assert not c.post('/api/v1/telemetry/heartbeat',json=hb,headers=h).json()['accepted']
    assert c.get('/api/v1/admin/live',headers=headers(s.live_key)).json()['items'][0]['track']==track
    o=c.get('/api/v1/admin/overview',headers=headers(s.read_key)).json();assert (o['registered_installations'],o['active_installations'],o['playing_installations'])==(1,1,1)
    assert c.put('/api/v1/me/consent',json={'analytics':True,'live_listening':False},headers=h).status_code==200
    assert c.get('/api/v1/admin/live',headers=headers(s.live_key)).json()['items']==[]
    assert c.post('/api/v1/telemetry/heartbeat',json={**hb,'sequence':2},headers=h).status_code==200
    assert c.get('/api/v1/admin/overview',headers=headers(s.read_key)).json()['registered_installations']==1
    assert c.delete('/api/v1/me',headers=h).status_code==204
    assert not db.r.exists(db.key('user:'+uid),db.key('history:'+uid),db.key('seq:'+uid),db.key('dedupe:'+uid))
    assert c.get('/api/v1/admin/overview',headers=headers(s.read_key)).json()['registered_installations']==0

def test_campaign_and_config(fixture):
    c,db,s=fixture;now=int(time.time());path='/api/v1/admin/announcements/'+str(uuid.uuid4());h=headers(s.write_key)
    assert c.put(path,json={'title':'New','body':'Update','starts_at':now-1,'ends_at':now+600},headers=h).status_code==200
    assert c.put('/api/v1/admin/config',json={'latest_version':'1.22.0'},headers=h).status_code==200
    boot=c.get('/api/v1/bootstrap?app_version=1.21.0').json();assert boot['update_available'];assert len(boot['announcements'])==1
    assert c.delete(path,headers=h).status_code==204
    assert not c.get('/api/v1/bootstrap?app_version=1.21.0').json()['announcements']

def test_public_trending_rolling_ranks(fixture):
    from ferrous.api import periods
    c,db,s=fixture
    now=int(time.time())
    assert c.get('/api/v1/trending').json()['tracks']==[]
    # Use the disposable database only, including older dates outside upload retention.
    def add(days,track,artist,count):
        b='agg:'+periods(now-days*86400)['day']+':'
        db.r.zadd(db.key(b+'tracks'),{track:count})
        db.r.zincrby(db.key(b+'artists'),count,artist)
        db.r.hset(db.key(b+'trackmeta'),track,json.dumps({'title':track,'artist':artist}))
        db.r.hset(db.key(b+'artistmeta'),artist,artist)
    add(0,'song:a','artist:a',2)
    add(0,'song:b','artist:b',4)
    add(1,'song:a','artist:a',5)
    add(8,'song:c','artist:c',12)
    add(30,'song:old','artist:old',99)
    assert [x['id'] for x in c.get('/api/v1/trending?window=day').json()['tracks']]==['song:b','song:a']
    week=c.get('/api/v1/trending?window=week').json()
    assert week['tracks'][0]['id']=='song:a' and week['tracks'][0]['starts']==7
    month=c.get('/api/v1/trending?window=month').json()
    assert [x['id'] for x in month['tracks']]==['song:c','song:a','song:b']
    assert month['artists'][0]['name']=='artist:c'
    for i in range(15): add(0,'song:extra'+str(i),'artist:extra'+str(i),1)
    assert len(c.get('/api/v1/trending').json()['tracks'])==10

def test_public_trending_artist_collaborations(fixture):
    from ferrous.api import periods
    c,db,s=fixture
    base='agg:'+periods(int(time.time()))['day']+':'
    for track,credits,score in [('song:a','Artist A, Artist B',4),('song:b','Artist A',3),('song:c','Artist B, Artist B',2)]:
        db.r.zadd(db.key(base+'tracks'),{track:score})
        db.r.hset(db.key(base+'trackmeta'),track,json.dumps({'title':track,'artist':credits}))
    artists=c.get('/api/v1/trending').json()['artists']
    assert [(x['name'],x['starts']) for x in artists]==[('Artist A',7),('Artist B',6)]

def test_control_v2_atomic_config_and_credentials(fixture,monkeypatch):
    from cryptography.fernet import Fernet
    from ferrous import scripts as S
    c,db,s=fixture;h=headers(s.write_key);read=headers(s.read_key)
    monkeypatch.setenv('FERROUS_ASSISTANT_MASTER_KEY',Fernet.generate_key().decode())
    config='/api/v1/admin/config'
    first=c.put(config,headers=h,json={'latest_version':'1.30.4','maintenance_enabled':True,
        'maintenance_title':'Service pause','features':{'assistant':False,'downloads_enabled':False}})
    assert first.status_code==200,first.text
    old=db.r.get(db.key('config'))
    second=c.put(config,headers=h,json={'features':{'lyrics':False},'maintenance_enabled':False})
    assert second.status_code==200,second.text
    assert second.json()['features']=={'assistant':False,'downloads':False,'downloads_enabled':False,
                                       'lyrics':False,'lyrics_enabled':False}
    assert db.r.eval(S.CONFIG_CAS,2,db.key('config'),db.key('audit'),old,'{}','{}')==0
    assert c.get(config,headers=read).json()['latest_version']=='1.30.4'
    assert not c.get(config,headers=read).json()['maintenance_enabled']
    secret='not-a-real-provider-key'
    path='/api/v1/admin/assistant/credential'
    assert c.put(path,headers=h,json={'provider':'gemini','api_key':secret}).status_code==200
    assert secret not in db.r.get(db.key('assistant:credential:gemini'))
    assert c.get('/api/v1/admin/assistant/status',headers=read).json()['providers']['gemini']
    assert all(secret not in row for row in db.r.lrange(db.key('audit'),0,-1))
    assert c.delete(path+'?provider=gemini',headers=h).status_code==204
    assert not db.r.exists(db.key('assistant:credential:gemini'))

def test_control_v21_named_presence_real_redis(fixture):
    c,db,s=fixture
    p='/api/v1'
    hread=headers(s.read_key);hlive=headers(s.live_key)
    r=c.post(p+'/installations',json={'app_version':'1.31.4','consent':{'analytics':True,'live_listening':True}})
    h=headers(r.json()['access_token']);uid=r.json()['installation_id']
    track={'track_id':'track:1','artist_id':'artist:1','title':'Song','artist':'Artist'}
    hb={'app_version':'1.31.4','sequence':1,'state':'playing','track':track}
    assert c.post(p+'/telemetry/heartbeat',json=hb,headers=h).status_code==200
    rows=c.get(p+'/admin/live',headers=hlive).json()['items']
    assert len(rows)==1 and 'display_name' not in rows[0]
    opt=c.put(p+'/me/live-name',headers=h,json={'enabled':True,'display_name':'Listener 42'})
    assert opt.status_code==200,opt.text
    key=db.key('live-name:'+uid)
    ttl=db.r.ttl(key);assert 0<ttl<=900
    assert 'Listener 42' not in db.r.get(db.key('live:'+uid))
    assert 'Listener 42' not in db.r.get(db.key('user:'+uid))
    assert c.get(p+'/admin/live',headers=hlive).json()['items'][0]['display_name']=='Listener 42'
    assert c.get(p+'/admin/live',headers=hread).status_code==403
    assert 'Listener 42' not in c.get(p+'/me/history',headers=h).text
    assert 'Listener 42' not in c.get(p+'/admin/overview',headers=hread).text
    assert 'Listener 42' not in c.get(p+'/bootstrap?app_version=1.31.4').text
    # A heartbeat never renews the name lease.
    db.r.expire(key,3)
    c.post(p+'/telemetry/heartbeat',headers=h,json={**hb,'sequence':2})
    assert db.r.ttl(key)<=3
    # Physical expiry removes name even though live row remains active.
    db.r.expire(key,1);time.sleep(1.2)
    assert c.get(p+'/me/live-name',headers=h).json()=={'enabled':False}
    assert 'display_name' not in c.get(p+'/admin/live',headers=hlive).json()['items'][0]
    c.put(p+'/me/live-name',headers=h,json={'enabled':True,'display_name':'New name'})
    assert c.delete(p+'/me/live-name',headers=h).status_code==204
    assert not db.r.exists(key)
    assert 'display_name' not in c.get(p+'/admin/live',headers=hlive).json()['items'][0]
    c.put(p+'/me/live-name',headers=h,json={'enabled':True,'display_name':'Revoked'})
    assert c.put(p+'/me/consent',headers=h,json={'analytics':True,'live_listening':False}).status_code==200
    assert not db.r.exists(key)
    assert c.get(p+'/admin/live',headers=hlive).json()['items']==[]
    c.put(p+'/me/consent',headers=h,json={'analytics':True,'live_listening':True})
    assert c.get(p+'/me/live-name',headers=h).json()=={'enabled':False}
    c.put(p+'/me/live-name',headers=h,json={'enabled':True,'display_name':'Removed'})
    assert c.delete(p+'/me',headers=h).status_code==204
    assert not db.r.exists(key)

def test_control_v21_campaign_transform_legacy_merge(fixture):
    c,db,s=fixture
    path='/api/v1/admin/announcements/'+str(uuid.uuid4());h=headers(s.write_key)
    now=int(time.time());base={'title':'Old','body':'News','starts_at':now-1,'ends_at':now+600}
    # Existing pre-v2.1 records gain defaults on read without mutation.
    legacy_id=str(uuid.uuid4())
    db.r.hset(db.key('announcements'),legacy_id,json.dumps({**base,'enabled':True,'priority':0}))
    boot=c.get('/api/v1/bootstrap?app_version=1.31.4').json()['announcements']
    old=next(x for x in boot if x['id']==legacy_id)
    assert (old['artwork_scale'],old['artwork_offset_x'],old['artwork_offset_y'],old['palette'])==(1.0,0.0,0.0,'auto')
    v={**base,'title':'New','artwork_scale':2.2,'artwork_offset_x':-.6,'artwork_offset_y':.7,'palette':'rose'}
    r=c.put(path,headers=h,json=v);assert r.status_code==200,r.text
    # Edits from older controllers omit new fields but must retain the art treatment.
    r=c.put(path,headers=h,json={**base,'title':'Legacy editor'})
    assert r.status_code==200,r.text
    for k in ('artwork_scale','artwork_offset_x','artwork_offset_y','palette'):assert r.json()[k]==v[k]
    r=c.put(path,headers=h,json={**base,'title':'Reset','artwork_scale':1.0,'artwork_offset_x':0,'artwork_offset_y':0,'palette':'auto'})
    assert r.status_code==200 and r.json()['artwork_scale']==1.0 and r.json()['palette']=='auto'

def test_referral_privacy_and_single_claim(fixture):
    from concurrent.futures import ThreadPoolExecutor
    c,db,s=fixture
    path='/api/v1/me/referral'
    def register():
        r=c.post('/api/v1/installations',json={'app_version':'1.30.1','consent':{'analytics':False,'live_listening':False}})
        assert r.status_code==201,r.text
        return headers(r.json()['access_token']),r.json()['installation_id']
    a,aid=register();b,bid=register();d,did=register()
    assert c.get(path).status_code==401
    first=c.get(path,headers=a).json();code=first['code']
    assert first['contributions']==0 and len(code)==16
    assert first['member_since']==c.get('/api/v1/me',headers=a).json()['created_at']
    assert c.get(path,headers=a).json()==first
    before=set(db.r.scan_iter(match=db.ns+':*'))
    page=c.get('/invite/'+code)
    assert page.status_code==200 and code in page.text and 'https://ferrous-music.vercel.app/' in page.text and 'ferrous://invite/'+code in page.text
    assert aid not in page.text and 'Content-Security-Policy' in page.headers and 'Set-Cookie' not in page.headers
    assert set(db.r.scan_iter(match=db.ns+':*'))==before
    assert c.get('/invite/not-a-code').status_code==404
    assert c.post(path+'/claim',headers=a,json={'code':code}).json()['status']=='self_invite'
    assert c.post(path+'/claim',headers=b,json={'code':'bad'}).json()['status']=='invalid_code'
    def claim():
        return c.post(path+'/claim',headers=b,json={'code':code.lower()}).json()['status']
    with ThreadPoolExecutor(max_workers=3) as pool:
        results=list(pool.map(lambda _:claim(),range(3)))
    assert sorted(results)==['accepted','already_claimed','already_claimed']
    assert c.get(path,headers=a).json()['contributions']==1
    assert c.get(path,headers=b).json()['contributions']==0
    p=json.loads(db.r.get(db.key('user:'+bid)))
    assert p['referral_claimed'] is True and code not in json.dumps(p)
    assert 'referral_code' not in c.get('/api/v1/me',headers=b).json()
    # Old installation is ineligible, regardless of app version or analytics.
    old=json.loads(db.r.get(db.key('user:'+did)));old['created_at']=int(time.time())-7*86400
    db.r.set(db.key('user:'+did),json.dumps(old),keepttl=True)
    assert c.post(path+'/claim',headers=d,json={'code':code}).json()['status']=='expired'
    assert c.delete('/api/v1/me',headers=a).status_code==204
    assert not db.r.exists(db.key('referral-code:'+code))
    assert c.get(path,headers=a).status_code==401

def test_referral_invalid_deleted_rate_and_ttl(fixture):
    c,db,s=fixture;path='/api/v1/me/referral'
    def reg():
        r=c.post('/api/v1/installations',json={'app_version':'1.30.1'})
        assert r.status_code==201,r.text
        return headers(r.json()['access_token']),r.json()['installation_id']
    a,aid=reg();b,bid=reg()
    code=c.get(path,headers=a).json()['code']
    assert 89*86400<db.r.ttl(db.key('referral-code:'+code))<=90*86400
    assert c.delete('/api/v1/me',headers=a).status_code==204
    for _ in range(5):
        assert c.post(path+'/claim',headers=b,json={'code':code}).json()['status']=='invalid_code'
    assert c.post(path+'/claim',headers=b,json={'code':code}).status_code==429
    assert c.post(path+'/claim',headers=b,json={'code':'X'*65}).json()=={'detail':'Invalid private request'}
    own=c.get(path,headers=b).json()['code']
    # User deletion removes both per-account referral state and lookup index.
    assert c.delete('/api/v1/me',headers=b).status_code==204
    assert not db.r.exists(db.key('user:'+bid),db.key('referral-code:'+own))

def test_avatar_rate_and_maintenance(fixture,monkeypatch):
    from ferrous import avatar
    c,db,s=fixture
    monkeypatch.setenv('POLLINATIONS_API_KEY','fixture-only-not-real-credential')
    calls=[]
    async def fake(prompt,key):
        calls.append(prompt)
        return 'image/jpeg',b'\xff\xd8\xfffixture\xff\xd9'
    monkeypatch.setattr(avatar,'request_avatar',fake)
    p='/api/v1/avatar/generate'
    assert c.post(p,json={'prompt':'a'}).status_code==200
    assert c.post(p,json={'prompt':'b'}).status_code==200
    assert c.post(p,json={'prompt':'c'}).status_code==429
    assert calls==['a','b']
    assert c.put('/api/v1/admin/config',headers=headers(s.write_key),json={'features':{'avatar':False}}).status_code==200
    assert c.post(p,json={'prompt':'d'}).status_code==503
    assert c.put('/api/v1/admin/config',headers=headers(s.write_key),json={'features':{'avatar':True},'maintenance_enabled':True}).status_code==200
    assert c.post(p,json={'prompt':'e'}).status_code==503
    assert calls==['a','b']

def test_membership_grant_auth_and_rooms(fixture):
    c,db,s=fixture
    def reg():
        r=c.post('/api/v1/installations',json={'app_version':'1.31.6'})
        assert r.status_code==201,r.text
        return headers(r.json()['access_token']),r.json()['installation_id']
    a,aid=reg();b,bid=reg();d,did=reg()
    path='/api/v1/me/membership'
    p=c.get(path,headers=a).json()
    assert p['tier']==0 and p['earned_tier']==0 and p['granted_tier']==0 and p['contributions']==0
    assert aid not in json.dumps(p)
    code=p['code'];admin='/api/v1/admin/membership/'+code
    read,write=headers(s.read_key),headers(s.write_key)
    assert c.get(admin,headers=a).status_code==403
    assert c.put(admin,headers=read,json={'tier':4}).status_code==403
    assert c.get(admin,headers=read).json()==p
    assert c.get('/api/v1/admin/membership/AAAAAAAAAAAAAAAA',headers=read).status_code==404
    assert c.put(admin,headers=write,json={'tier':6}).status_code==422
    assert c.post('/api/v1/rooms',headers=a,json={}).status_code==403
    assert c.put(admin,headers=write,json={'tier':4}).json()['tier']==4
    assert c.get(path,headers=a).json()['tier']==4
    room=c.post('/api/v1/rooms',headers=a,json={'title':'Private listening room'})
    assert room.status_code==201,room.text
    data=room.json();assert data['host'] and data['queue']==[] and data['member_count']==1 and aid not in room.text
    r='/api/v1/rooms/'+data['code']
    assert c.get(r,headers=b).status_code==404
    assert c.post(r+'/join',headers=b,json={}).json()['member_count']==2
    assert c.get(r,headers=b).json()['host'] is False
    assert c.get(r,headers=d).status_code==404
    queue={'queue':[{'track_id':'spotify:track','title':'Song','artist':'Artist'}]}
    assert c.put(r+'/queue',headers=b,json=queue).status_code==403
    assert c.put(r+'/queue',headers=a,json=queue).json()['queue']==queue['queue']
    assert c.get(r,headers=b).json()['queue']==queue['queue']
    assert c.post('/api/v1/rooms',headers=a,json={}).status_code==409
    assert c.delete(r+'/membership',headers=b).status_code==204
    assert c.get(r,headers=b).status_code==404
    assert c.post(r+'/join',headers=b,json={}).status_code==200
    assert c.delete('/api/v1/me',headers=b).status_code==204
    assert c.get(r,headers=a).json()['member_count']==1
    assert c.put(admin,headers=write,json={'tier':0}).json()['tier']==0
    assert c.get(r,headers=a).status_code==404
    assert c.delete(r+'/membership',headers=a).status_code==204
    assert not db.r.exists(db.key('room:'+data['code']))
    # Earned rank can't be lowered by admin.
    profile=json.loads(db.r.get(db.key('user:'+aid)));profile['referral_contributions']=25
    db.r.set(db.key('user:'+aid),json.dumps(profile),keepttl=True)
    assert c.put(admin,headers=write,json={'tier':1}).json()['tier']==4
    assert c.get(path,headers=a).json()['earned_tier']==4
    assert c.put(admin,headers=write,json={'tier':0}).json()['tier']==4
    # Host deletion removes the room and guest membership immediately.
    data=c.post('/api/v1/rooms',headers=a,json={}).json();r='/api/v1/rooms/'+data['code']
    assert c.post(r+'/join',headers=d,json={}).status_code==200
    assert c.delete('/api/v1/me',headers=a).status_code==204
    assert c.get(r,headers=d).status_code==404
    assert not db.r.exists(db.key('room-member:'+did))
    assert c.get(admin,headers=read).status_code==404

def test_cloud_v25_room_sync_and_diamond_vote(fixture):
    c,db,s=fixture
    def reg():
        r=c.post('/api/v1/installations',json={'app_version':'1.31.6'})
        assert r.status_code==201,r.text
        return headers(r.json()['access_token']),r.json()['installation_id']
    a,aid=reg();b,bid=reg()
    ap='/api/v1/me/membership'
    code=c.get(ap,headers=a).json()['code']
    adm='/api/v1/admin/membership/'+code
    write,read=headers(s.write_key),headers(s.read_key)
    assert c.put(adm,headers=write,json={'tier':5}).status_code==200
    rr=c.post('/api/v1/rooms',headers=a,json={}).json()
    assert rr['sync'] is None
    r='/api/v1/rooms/'+rr['code']
    assert c.post(r+'/join',headers=b,json={}).status_code==200
    cue={'track_id':'spotify:one','position_ms':12345,'playing':True}
    assert c.put(r+'/sync',headers=a,json=cue).status_code==409
    queue={'queue':[{'track_id':'spotify:one','title':'Song','artist':'Artist'}]}
    assert c.put(r+'/queue',headers=a,json=queue).status_code==200
    assert c.put(r+'/sync',headers=b,json=cue).status_code==403
    assert c.put(r+'/sync',headers=a,json={**cue,'position_ms':86400001}).status_code==422
    assert c.put(r+'/sync',headers=a,json={**cue,'playing':'true'}).status_code==422
    updated=c.put(r+'/sync',headers=a,json=cue)
    assert updated.status_code==200,updated.text
    sync=updated.json()['sync']
    assert {k:sync[k] for k in cue}==cue and abs(sync['updated_at']-int(time.time()*1000))<3000
    assert c.get(r,headers=b).json()['sync']==sync
    assert c.delete(r+'/sync',headers=b).status_code==403
    assert c.delete(r+'/sync',headers=a).json()['sync'] is None
    assert c.put(r+'/sync',headers=a,json=cue).status_code==200
    assert c.put(r+'/queue',headers=a,json={'queue':[]}).json()['sync'] is None
    # Vote gates and aggregation.
    v='/api/v1/me/member-votes';admin='/api/v1/admin/member-votes'
    assert c.get(v,headers=b).status_code==403
    assert c.put(v,headers=b,json={'choice':'playback'}).status_code==403
    assert c.get(v,headers=a).json()['choice'] is None
    assert c.put(v,headers=a,json={'choice':'not-an-option'}).status_code==422
    for _ in range(2):
        vote=c.put(v,headers=a,json={'choice':'playback'}).json()
        assert vote['choice']=='playback' and vote['options'][0]['votes']==1
    vote=c.put(v,headers=a,json={'choice':'offline'}).json()
    assert vote['options'][0]['votes']==0 and vote['options'][2]['votes']==1
    assert c.get(admin,headers=b).status_code==403
    result=c.get(admin,headers=read).json()
    assert 'choice' not in result and aid not in json.dumps(result)
    assert result['options'][2]['votes']==1
    assert c.put(adm,headers=write,json={'tier':4}).json()['tier']==4
    assert c.get(admin,headers=read).json()['options'][2]['votes']==0
    assert c.get(v,headers=a).status_code==403
    assert c.put(adm,headers=write,json={'tier':5}).status_code==200
    assert c.put(v,headers=a,json={'choice':'assistant'}).json()['options'][4]['votes']==1
    assert c.delete('/api/v1/me',headers=a).status_code==204
    assert c.get(admin,headers=read).json()['options'][4]['votes']==0

def test_avatar_gold_budget_and_admin_status(fixture,monkeypatch):
    from ferrous import avatar
    c,db,s=fixture
    monkeypatch.setenv('POLLINATIONS_API_KEY','fixture-only-not-real-credential')
    called=[]
    async def fake(prompt,key):
        called.append(prompt)
        return 'image/jpeg',b'\xff\xd8\xfffixture\xff\xd9'
    monkeypatch.setattr(avatar,'request_avatar',fake)
    a=c.post('/api/v1/installations',json={'app_version':'1.31.6'}).json()
    h=headers(a['access_token'])
    code=c.get('/api/v1/me/membership',headers=h).json()['code']
    assert c.put('/api/v1/admin/membership/'+code,headers=headers(s.write_key),json={'tier':3}).status_code==200
    p='/api/v1/avatar/generate';status='/api/v1/admin/avatar/status'
    info=c.get(status,headers=headers(s.read_key)).json()
    assert info['configured'] and info['gold_daily_limit']==15 and info['global_daily_limit']==100
    assert 'fixture-only' not in json.dumps(info)
    assert c.get(status,headers=h).status_code==403
    # Preload the actual daily rate bucket as if 10 requests were made.
    import hashlib,hmac
    fingerprint=hmac.new(s.rate_secret.encode(),b'testclient',hashlib.sha256).hexdigest()[:32]
    key=db.key('rate:public:avatar-day:'+fingerprint+':'+str(int(time.time())//86400))
    db.r.set(key,9,ex=86400)
    assert c.post(p,json={'prompt':'first'}).status_code==200
    assert c.post(p,json={'prompt':'second'},headers=h).status_code==200
    assert called==['first','second']
    assert db.r.get(key)=='11'
    # Shared free/gold quota; no separate additive paid pool.
    assert int(db.r.get(db.key('rate:avatar-global-day:'+str(int(time.time())//86400))))==2
