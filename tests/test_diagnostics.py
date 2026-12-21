import json
from fastapi.testclient import TestClient
from ferrous.api import create_app
from ferrous.config import Settings
from ferrous import diagnostics as d

class Store:
    def __init__(self):
        self.rows = []
    def key(self, name):
        return 'test:'+name
    async def command(self,*args):
        if args[0]=='PING':
            return 'PONG'
        assert args == ('LRANGE','test:ops:v1:recent',0,d.LIMIT-1)
        return self.rows
    async def script(self,script,keys,row,limit):
        assert script == d.WRITE and keys == [d.KEY]
        self.rows.insert(0,row)

def test_private_reader(monkeypatch):
    store=Store()
    client=TestClient(create_app(Settings('https://example.org','token','test','a'*48,'b'*48,'c'*48,'d'*48,True,()),store))
    route='/internal/support/diagnostics'
    headers={'Authorization':'Bearer '+'z'*48}
    monkeypatch.delenv('FERROUS_DIAGNOSTICS_KEY',raising=False)
    assert client.get(route,headers=headers).status_code==404
    monkeypatch.setenv('FERROUS_DIAGNOSTICS_KEY','z'*48)
    assert client.get(route).status_code==404
    assert client.get(route,headers={'Authorization':'Bearer '+'a'*48}).status_code==404
    assert route not in client.get('/openapi.json').text
    assert client.get('/health/ready?song=private', headers={'Authorization':'Bearer dont-record-this'}).status_code==200
    assert len(store.rows)==1
    assert 'private' not in store.rows[0] and 'dont-record-this' not in store.rows[0]
    r=client.get(route,headers=headers)
    assert r.status_code==200 and r.headers['cache-control']=='no-store'
    assert r.json()['last5m']['requests']==1 and r.json()['recent'][0]['status']==200
    assert len(store.rows)==1
    async def broken(*args):
        raise RuntimeError('log store outage')
    store.script=broken
    assert client.get('/health/ready').status_code==200

def test_summary_windows():
    rows=[[10000,'startup',200,22],[9910,'charts',503,3100],[9000,'sync',429,30],
          [6300,'charts',500,5],[9999,'sensitive/path',500,5],[10001,'account',404,30]]
    s=d.summarize([json.dumps(r) for r in rows]+['invalid'],10000)
    assert s['last5m']['requests']==2 and s['last5m']['p95Ms']==3100
    assert s['last60m']['limited']==1 and s['last60m']['serverCodes']=={'503':1}
    assert s['last5m']['services']['charts']['slow']==1
    assert len(s['recent'])==3
