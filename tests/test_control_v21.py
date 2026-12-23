import time
import uuid
import json
import pytest
from ferrous.models import Announcement, LiveNameConsent
from test_api import setup, hdr, reg, SET
P='/api/v1'
WRITE=hdr(SET.write_key)
READ=hdr(SET.read_key)
LIVE=hdr(SET.live_key)

def test_artwork_transform_validation_defaults():
    now=int(time.time())
    base={'title':'New','body':'News','starts_at':now,'ends_at':now+300}
    a=Announcement(**base)
    assert (a.artwork_scale,a.artwork_offset_x,a.artwork_offset_y,a.palette)==(1.0,0.0,0.0,'auto')
    valid=Announcement(**base,artwork_scale=3,artwork_offset_x=-1,artwork_offset_y=1,palette='obsidian')
    assert valid.artwork_scale==3
    for key,val in [('artwork_scale',0.99),('artwork_scale',3.01),('artwork_scale',float('inf')),
                    ('artwork_offset_x',-1.01),('artwork_offset_y',1.01),('artwork_offset_y',float('nan')),
                    ('palette','invalid')]:
        with pytest.raises(ValueError): Announcement(**base,**{key:val})

def test_named_sharing_is_separate_and_revocable():
    c,_=setup(); path=P+'/me/live-name';h=reg(c)
    assert c.get(path).status_code==401
    assert c.put(path,headers=READ,json={'enabled':True,'display_name':'A name'}).status_code==401
    assert c.get(path,headers=h).json()=={'enabled':False}
    assert c.put(path,headers=h,json={'enabled':True,'display_name':'Sujal'}).status_code==403
    assert c.put(P+'/me/consent',headers=h,json={'analytics':True,'live_listening':True}).status_code==200
    assert c.get(path,headers=h).json()=={'enabled':False}
    now=int(time.time())
    r=c.put(path,headers=h,json={'enabled':True,'display_name':'  Sujal संगीत  '})
    assert r.status_code==200,r.text
    assert r.json()['enabled'] is True and r.json()['display_name']=='Sujal संगीत'
    assert now+900<=r.json()['expires_at']<=int(time.time())+900
    assert c.get(path,headers=h).json()==r.json()
    assert c.get(P+'/me',headers=h).json()['consent']['live_listening']
    assert 'display_name' not in c.get(P+'/me',headers=h).json()
    assert 'Sujal संगीत' not in c.get(P+'/bootstrap?app_version=1.31.4').text
    assert c.put(path,headers=h,json={'enabled':False}).json()=={'enabled':False}
    assert c.get(path,headers=h).json()=={'enabled':False}
    assert c.put(path,headers=h,json={'enabled':True,'display_name':'Listener'}).status_code==200
    assert c.delete(path,headers=h).status_code==204
    assert c.get(path,headers=h).json()=={'enabled':False}
    c.put(path,headers=h,json={'enabled':True,'display_name':'Listener'})
    c.put(P+'/me/consent',headers=h,json={'analytics':True,'live_listening':False})
    assert c.get(path,headers=h).json()=={'enabled':False}
    c.put(P+'/me/consent',headers=h,json={'analytics':True,'live_listening':True})
    assert c.get(path,headers=h).json()=={'enabled':False}
    c.put(path,headers=h,json={'enabled':True,'display_name':'Listener'})
    assert c.delete(P+'/me',headers=h).status_code==204
    assert c.get(path,headers=h).status_code==401

def test_named_validation_does_not_echo_private_input():
    string='private-example\u202e'
    with pytest.raises(ValueError): LiveNameConsent(enabled=True,display_name=string)
    c,_=setup();h=reg(c,True,True)
    r=c.put(P+'/me/live-name',headers=h,json={'enabled':True,'display_name':string})
    assert r.status_code==422 and 'private-example' not in r.text
    assert c.put(P+'/me/live-name',headers=h,json={'enabled':True}).status_code==422
    assert c.put(P+'/me/live-name',headers=h,json={'enabled':False,'display_name':'not sent'}).status_code==422
    assert c.get(P+'/admin/live',headers=READ).status_code==403
    assert c.get(P+'/admin/live').status_code==401
