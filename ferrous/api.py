import base64, hashlib, hmac, json, logging, re, secrets, time
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Literal
from uuid import UUID, uuid4
from fastapi import FastAPI, Depends, HTTPException, Request, Query, Response
from fastapi.responses import JSONResponse, HTMLResponse
from fastapi.middleware.cors import CORSMiddleware
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from fastapi.exceptions import RequestValidationError
from fastapi.exception_handlers import request_validation_exception_handler
from pydantic import ValidationError
from .config import Settings
from .store import RedisStore, StoreError
from .models import Register, Consent, Batch, Heartbeat, Announcement, RemoteConfig, AssistantCredential, AssistantChat, Provider, LiveNameConsent, ReferralClaim, AvatarPrompt, MembershipGrant, RoomCreate, RoomQueue, RoomSync, MemberVote
from . import scripts as S
from . import diagnostics, assistant, avatar

log=logging.getLogger('ferrous')
TTL=90*86400
LIVE_NAME_TTL=900
ARTWORK_DEFAULTS={'artwork_scale':1.0,'artwork_offset_x':0.0,'artwork_offset_y':0.0,'palette':'auto'}
PREFIX='/api/v1'
bearer=HTTPBearer(auto_error=False)

def dump(value):
    return json.dumps(value,separators=(',',':'),ensure_ascii=False)

def obj(value):
    return json.loads(value) if isinstance(value,str) else value

def mapping(value):
    if isinstance(value,dict): return value
    return dict(zip(value[::2],value[1::2])) if value else {}

def digest(value): return hashlib.sha256(value.encode()).hexdigest()
def clock(): return int(time.time())
def periods(ts):
    dt=datetime.fromtimestamp(ts,timezone.utc)
    iso=dt.isocalendar()
    return {'day':dt.strftime('%Y-%m-%d'),'week':f'{iso.year}-W{iso.week:02d}','month':dt.strftime('%Y-%m')}

def create_app(settings=None,store=None):
    settings=settings or Settings.load()
    @asynccontextmanager
    async def lifespan(app):
        yield
        if store is None: await app.state.store.close()
    app=FastAPI(title='Ferrous Cloud',version='2.5.0',docs_url='/docs' if settings.docs else None,redoc_url=None,openapi_url='/openapi.json' if settings.docs else None,lifespan=lifespan)
    app.state.store=store or RedisStore(settings)
    if settings.origins:
        app.add_middleware(CORSMiddleware,allow_origins=list(settings.origins),allow_methods=['GET','POST','PUT','DELETE'],allow_headers=['Authorization','Content-Type'],allow_credentials=False)
    db=app.state.store
    diagnostics.mount(app, db)

    @app.middleware('http')
    async def security(request,call_next):
        request_id=uuid4().hex
        request.state.request_id=request_id
        t=time.monotonic()
        try:
            if request.method in ('POST','PUT','PATCH'):
                size=request.headers.get('content-length')
                if size is not None and (not size.isdigit() or int(size)>131072):
                    return JSONResponse({'detail':'Request too large'},413)
                # Enforce actual streamed size even when Content-Length is missing or incorrect.
                original=request.receive
                total=0
                async def receive():
                    nonlocal total
                    msg=await original()
                    total+=len(msg.get('body',b''))
                    if total>131072: raise HTTPException(413,'Request too large')
                    return msg
                request._receive=receive
            response=await call_next(request)
        except Exception:
            log.error('request_failed id=%s',request_id)
            response=JSONResponse({'detail':'Internal service error'},500)
        response.headers['X-Request-ID']=request_id
        response.headers['X-Content-Type-Options']='nosniff'
        response.headers['Cache-Control']='no-store'
        response.headers['Referrer-Policy']='no-referrer'
        diagnostics.observe(db, request, response, (time.monotonic()-t)*1000)
        log.info('request id=%s status=%s duration_ms=%d',request_id,response.status_code,(time.monotonic()-t)*1000)
        return response

    @app.exception_handler(RequestValidationError)
    async def validation_error(request, exc):
        if request.url.path.startswith((PREFIX+'/admin/membership/',PREFIX+'/rooms',PREFIX+'/me/member-votes')) or request.url.path in (PREFIX+'/admin/assistant/credential',PREFIX+'/assistant/chat',PREFIX+'/me/live-name',PREFIX+'/me/referral/claim',PREFIX+'/avatar/generate'):
            # FastAPI validation normally echoes input; never echo keys or prompts.
            return JSONResponse({'detail':'Invalid private request'},422)
        return await request_validation_exception_handler(request,exc)

    @app.exception_handler(StoreError)
    async def unavailable(request,exc):
        return JSONResponse({'detail':'Storage temporarily unavailable'},503,headers={'Retry-After':'10'})

    async def limit(bucket,maximum,window=60,cost=1):
        n=await db.script(S.RATE,[f'rate:{bucket}:{clock()//window}'],cost,window+5)
        if int(n)>maximum: raise HTTPException(429,'Rate limit exceeded',headers={'Retry-After':str(window)})

    async def public_limit(request,kind,maximum=60,window=60):
        # Vercel overwrites this header. Outside Vercel use the direct connection IP.
        import os
        ip=request.headers.get('x-vercel-forwarded-for','').split(',')[0].strip() if os.getenv('VERCEL') else ''
        ip=ip or (request.client.host if request.client else 'unknown')
        fingerprint=hmac.new(settings.rate_secret.encode(),ip.encode(),hashlib.sha256).hexdigest()[:32]
        await limit(f'public:{kind}:{fingerprint}',maximum,window)

    def credentials(auth):
        if not auth: raise HTTPException(401,'Bearer credential required',headers={'WWW-Authenticate':'Bearer'})
        return auth.credentials

    async def user(auth:HTTPAuthorizationCredentials|None=Depends(bearer)):
        token=credentials(auth)
        try:
            uid,secret=token.split('.',1)
            if UUID(uid).hex!=uid or len(secret)!=43: raise ValueError()
        except ValueError: raise HTTPException(401,'Invalid installation credential')
        hashed=digest(secret)
        raw=await db.command('GET',db.key('user:'+uid))
        if not raw or not hmac.compare_digest(obj(raw)['digest'],hashed): raise HTTPException(401,'Invalid or expired installation credential')
        await limit('user:'+uid,120)
        return uid,hashed,obj(raw)

    def admin(scope):
        async def check(request:Request,auth:HTTPAuthorizationCredentials|None=Depends(bearer)):
            def record(reason):
                # Fixed labels only; never log headers, values, lengths or hashes.
                log.info('admin_auth id=%s scope=%s result=%s',
                         request.state.request_id,scope,reason)
            if not auth:
                record('missing_bearer')
                raise HTTPException(401,'Bearer credential required',headers={'WWW-Authenticate':'Bearer'})
            token=auth.credentials
            key=settings.admin_key(scope)
            if not settings.valid_admin_key(key):
                record('invalid_configuration')
                raise HTTPException(403,'Admin scope required')
            if not settings.valid_admin_key(token):
                record('invalid_credential_format')
                raise HTTPException(403,'Admin scope required')
            if not hmac.compare_digest(token.encode('ascii'),key.encode('ascii')):
                record('credential_mismatch')
                raise HTTPException(403,'Admin scope required')
            await limit('admin:'+scope,120)
            record('verified')
            return scope
        return check
    read=admin('read'); live=admin('live'); write=admin('write')

    # Non-mutating, scope-specific probes use exactly the same authorization
    # dependencies and rate limits as protected operations.
    @app.get(PREFIX+'/admin/auth/read',include_in_schema=False)
    async def verify_read(scope=Depends(read)): return {'scope':scope,'authenticated':True}

    @app.get(PREFIX+'/admin/auth/live',include_in_schema=False)
    async def verify_live(scope=Depends(live)): return {'scope':scope,'authenticated':True}

    @app.get(PREFIX+'/admin/auth/write',include_in_schema=False)
    async def verify_write(scope=Depends(write)): return {'scope':scope,'authenticated':True}


    def ensure_result(code):
        if code==-1: raise HTTPException(401,'Installation expired')
        if code==-2: raise HTTPException(403,'Analytics consent required')

    @app.get('/')
    async def root(): return {'service':'Ferrous Cloud','api_version':'v1','baseline':'1.21.0'}

    @app.get('/health/live')
    async def health(): return {'status':'ok'}

    @app.get('/health/ready')
    async def ready():
        pong=await db.command('PING')
        if pong!='PONG': raise StoreError('Unexpected health response')
        return {'status':'ready','storage':'redis'}

    @app.post(PREFIX+'/installations',status_code=201)
    async def register(body:Register,request:Request):
        await public_limit(request,'register',10)
        await limit('register:global',600)
        uid=uuid4().hex; secret=secrets.token_urlsafe(32); now=clock()
        profile={'digest':digest(secret),'created_at':now,'app_version':body.app_version,'consent':body.consent.model_dump()}
        n=await db.script(S.REGISTER,['user:'+uid,'installations','installations_total'],dump(profile),uid,TTL,now+TTL)
        if not n: raise HTTPException(503,'Retry registration')
        return {'installation_id':uid,'access_token':uid+'.'+secret,'token_type':'bearer','expires_after_inactivity_seconds':TTL,'consent':body.consent}

    @app.get(PREFIX+'/me')
    async def me(u=Depends(user)):
        uid,_,p=u
        return {'installation_id':uid,'created_at':p['created_at'],'consent':p['consent'],'registered_app_version':p['app_version']}

    @app.put(PREFIX+'/me/consent')
    async def consent(body:Consent,u=Depends(user)):
        uid,h,_=u
        n=await db.script(S.CONSENT,['user:'+uid,'history:'+uid,'live:'+uid,'active','live_index','playing','live-name:'+uid],h,dump(body.model_dump()),uid)
        if not n: raise HTTPException(401,'Installation expired')
        return body

    @app.delete(PREFIX+'/me',status_code=204)
    async def delete(u=Depends(user)):
        uid,h,_=u
        n=await db.script(S.DELETE,['user:'+uid,'history:'+uid,'live:'+uid,'dedupe:'+uid,'active','live_index','installations','playing','seq:'+uid,'live-name:'+uid],h,uid,settings.namespace)
        if not n: raise HTTPException(401,'Installation expired')
        return Response(status_code=204)

    @app.get(PREFIX+'/me/live-name')
    async def get_live_name(u=Depends(user)):
        uid,h,_=u
        code,raw=await db.script(S.LIVE_NAME_GET,['user:'+uid,'live-name:'+uid],h,clock())
        ensure_result(code)
        return {'enabled':True,**obj(raw)} if code==1 else {'enabled':False}

    async def revoke_live_name(uid,h):
        ensure_result(await db.script(S.LIVE_NAME_DELETE,['user:'+uid,'live-name:'+uid],h))

    @app.put(PREFIX+'/me/live-name')
    async def put_live_name(body:LiveNameConsent,u=Depends(user)):
        uid,h,_=u
        if not body.enabled:
            await revoke_live_name(uid,h)
            return {'enabled':False}
        await limit('live-name:'+uid,5,60)
        data={'display_name':body.display_name,'expires_at':clock()+LIVE_NAME_TTL}
        code=await db.script(S.LIVE_NAME_SET,['user:'+uid,'live-name:'+uid],h,dump(data),LIVE_NAME_TTL)
        if code==-2: raise HTTPException(403,'Live listening consent required before named sharing')
        ensure_result(code)
        return {'enabled':True,**data}

    @app.delete(PREFIX+'/me/live-name',status_code=204)
    async def delete_live_name(u=Depends(user)):
        uid,h,_=u
        await revoke_live_name(uid,h)
        return Response(status_code=204)

    def referral_response(profile):
        code=profile['referral_code']
        return {'code':code,'contributions':int(profile.get('referral_contributions',0)),
                'member_since':int(profile['created_at']),
                'invite_url':'https://ferrous-backend-liard.vercel.app/invite/'+code}

    async def referral_profile(uid,h):
        for _ in range(5):
            candidate=base64.b32encode(secrets.token_bytes(10)).decode('ascii')
            result,raw=await db.script(S.REFERRAL_GET,['user:'+uid,'installations'],
                h,candidate,settings.namespace,uid,TTL,clock()+TTL)
            ensure_result(result)
            if result==1: return obj(raw)
        raise HTTPException(503,'Referral service temporarily unavailable')

    @app.get(PREFIX+'/me/referral')
    async def get_referral(u=Depends(user)):
        uid,h,_=u
        await limit('referral-get:'+uid,20)
        return referral_response(await referral_profile(uid,h))

    @app.post(PREFIX+'/me/referral/claim')
    async def claim_referral(body:ReferralClaim,u=Depends(user)):
        uid,h,_=u
        await limit('referral-claim:'+uid,5)
        await limit('referral-claim-day:'+uid,30,86400)
        await limit('referral-claim-global',600)
        profile=await referral_profile(uid,h)
        code=body.code.upper()
        if not re.fullmatch(r'[A-Z2-7]{16}',code,flags=re.ASCII):
            return {**referral_response(profile),'status':'invalid_code'}
        result,raw=await db.script(S.REFERRAL_CLAIM,['user:'+uid,'referral-code:'+code],
            h,clock(),uid,settings.namespace,code)
        ensure_result(result)
        status={1:'accepted',2:'already_claimed',3:'invalid_code',4:'self_invite',5:'expired'}[result]
        return {**referral_response(obj(raw)),'status':status}

    @app.get('/invite/{code}',response_class=HTMLResponse)
    async def invite(code:str):
        # No lookup, counters, cookies, analytics, names, or external resources.
        code=code.upper()
        if not re.fullmatch(r'[A-Z2-7]{16}',code,flags=re.ASCII):
            return HTMLResponse('Invalid invite code.',status_code=404)
        return HTMLResponse(f'''<!doctype html><html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Ferrous invitation</title>
<style>body{{background:#18151e;color:#f5f2fc;font:18px system-ui;margin:0;padding:32px;max-width:540px;margin-inline:auto}}
main{{padding:28px;border-radius:28px;background:#26202f;margin-top:8vh}}h1{{font-size:36px;margin:0 0 16px}}
code{{display:block;background:#352e42;padding:20px;border-radius:14px;color:#d9c3ff;font-size:clamp(13px,4vw,24px);letter-spacing:1px;user-select:all}}
a{{display:block;text-align:center;border-radius:999px;background:#ceb5ff;color:#211632;padding:16px;text-decoration:none;font-weight:700}}
small{{color:#c6becf;display:block;margin-top:24px}}</style>
<main><h1>You're invited to Ferrous.</h1><p>Download Ferrous from the official website, then open Profile and paste this invite code into the invitation field within seven days of registering. If Ferrous is already installed, open it directly below.</p>
<code>{code}</code><p><a href="ferrous://invite/{code}">Open in Ferrous</a></p><p><a href="https://ferrous-music.vercel.app/" rel="noreferrer">Open official Ferrous website</a></p>
<small>Redeeming is voluntary. A successful redemption counts as a contribution for the inviter. Visiting this page or downloading alone does not count.</small></main></html>''',headers={'Content-Security-Policy':"default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; frame-ancestors 'none'",'X-Robots-Tag':'noindex, nofollow'})

    def membership_levels(p):
        age=max(0,clock()-int(p['created_at']))
        count=int(p.get('referral_contributions',0))
        earned=max(t for t,(years,referrals) in enumerate(zip((0,1,2,3,5,7),(0,1,5,10,25,50)))
                   if age>=years*31536000 or count>=referrals)
        granted=int(p.get('membership_grant',0))
        return earned,granted,max(earned,granted)

    def membership_response(p):
        earned,granted,effective=membership_levels(p)
        return {'code':p['referral_code'],'earned_tier':earned,'granted_tier':granted,'tier':effective,
                'contributions':int(p.get('referral_contributions',0)),'member_since':int(p['created_at'])}

    @app.get(PREFIX+'/me/membership')
    async def membership(u=Depends(user)):
        uid,h,_=u
        await limit('membership:'+uid,20)
        return membership_response(await referral_profile(uid,h))

    def normalized_code(code,length):
        if not code.isascii() or not re.fullmatch(r'[A-Z2-7]{'+str(length)+r'}',code.upper(),flags=re.ASCII):
            raise HTTPException(422,'Invalid code format')
        return code.upper()

    async def admin_membership(code,grant=None):
        code=normalized_code(code,16)
        raw=await db.script(S.MEMBERSHIP_ADMIN,['referral-code:'+code,'audit'],settings.namespace,code,
              '' if grant is None else str(grant),
              dump({'time':clock(),'scope':'write','action':'membership.grant','target':'tier:'+str(grant)}),clock())
        if not raw: raise HTTPException(404,'Member code not found')
        return membership_response(obj(raw))

    @app.get(PREFIX+'/admin/membership/{code}',dependencies=[Depends(read)])
    async def membership_lookup(code:str):
        return await admin_membership(code)

    @app.put(PREFIX+'/admin/membership/{code}',dependencies=[Depends(write)])
    async def membership_grant(code:str,body:MembershipGrant):
        return await admin_membership(code,body.tier)

    def room_response(r,uid):
        return {'code':r['code'],'title':r['title'],'host':r['host']==uid,
                'queue':r['queue'] or [],'expires_at':r['expires_at'],'member_count':len(r['members']),'sync':r.get('sync')}

    async def room_operation(u,mode,code,payload=''):
        uid,h,_=u
        if mode!='leave': available(await load_config(),'rooms')
        await limit('room:'+mode+':'+uid,20 if mode=='get' else 12 if mode in ('sync','sync-clear') else 5)
        result,raw=await db.script(S.ROOM,['user:'+uid,'room:'+code,'room-member:'+uid],
                    h,uid,mode,code,settings.namespace,clock(),payload)
        if result==-1: raise HTTPException(401,'Installation expired')
        if result==-2: raise HTTPException(403,'Required room entitlement or host authority missing')
        if result==-3: raise HTTPException(409,'Leave your current room first')
        if result==-4: raise HTTPException(404,'Room unavailable or membership required')
        if result==-5: raise HTTPException(409,'Room is full')
        if result==-6: raise HTTPException(409,'Track is not in the room queue')
        if result==0: return None
        if mode=='leave': return Response(status_code=204)
        return room_response(obj(raw),uid)

    @app.post(PREFIX+'/rooms',status_code=201)
    async def create_room(body:RoomCreate,u=Depends(user)):
        for _ in range(3):
            code=base64.b32encode(secrets.token_bytes(8)).decode('ascii')[:12]
            result=await room_operation(u,'create',code,body.title)
            if result: return result
        raise HTTPException(503,'Room service temporarily unavailable')

    @app.post(PREFIX+'/rooms/{code}/join')
    async def join_room(code:str,u=Depends(user)):
        return await room_operation(u,'join',normalized_code(code,12))

    @app.get(PREFIX+'/rooms/{code}')
    async def get_room(code:str,u=Depends(user)):
        return await room_operation(u,'get',normalized_code(code,12))

    @app.put(PREFIX+'/rooms/{code}/queue')
    async def update_room_queue(code:str,body:RoomQueue,u=Depends(user)):
        return await room_operation(u,'queue',normalized_code(code,12),dump([x.model_dump() for x in body.queue]))

    @app.put(PREFIX+'/rooms/{code}/sync')
    async def update_room_sync(code:str,body:RoomSync,u=Depends(user)):
        return await room_operation(u,'sync',normalized_code(code,12),dump({**body.model_dump(),'updated_at':time.time_ns()//1000000}))

    @app.delete(PREFIX+'/rooms/{code}/sync')
    async def clear_room_sync(code:str,u=Depends(user)):
        return await room_operation(u,'sync-clear',normalized_code(code,12))

    @app.delete(PREFIX+'/rooms/{code}/membership',status_code=204)
    async def leave_room(code:str,u=Depends(user)):
        return await room_operation(u,'leave',normalized_code(code,12))

    vote_options={'playback':'Playback quality & reliability','discovery':'Personalized discovery',
                  'offline':'Offline library','interface':'Appearance & accessibility','assistant':'Assistant & AI'}

    def vote_counts(counts):
        return [{'id':option,'label':label,'votes':int(count)} for (option,label),count in zip(vote_options.items(),counts)]

    async def member_vote(u,mode,choice=None):
        uid,h,_=u
        if mode!='set' or choice is not None: available(await load_config(),'member_votes')
        await limit('member-vote:'+uid,10)
        result,current,counts=await db.script(S.MEMBER_VOTE,['user:'+uid,'installations'],h,clock(),
                   settings.namespace,uid,mode,choice or '',dump(list(vote_options)))
        if result==-1: raise HTTPException(401,'Installation expired')
        if result==-2: raise HTTPException(403,'Diamond membership required')
        return {'choice':current or None,'options':vote_counts(counts)}

    @app.get(PREFIX+'/me/member-votes')
    async def get_member_vote(u=Depends(user)):
        return await member_vote(u,'get')

    @app.put(PREFIX+'/me/member-votes')
    async def set_member_vote(body:MemberVote,u=Depends(user)):
        return await member_vote(u,'set',body.choice)

    @app.get(PREFIX+'/admin/member-votes',dependencies=[Depends(read)])
    async def admin_member_votes():
        counts=await db.script(S.MEMBER_VOTE_COUNTS,['member-vote:'+x for x in vote_options],clock())
        return {'options':vote_counts(counts)}

    @app.get(PREFIX+'/me/history')
    async def history(u=Depends(user),limit_rows:int=Query(50,ge=1,le=200)):
        uid,_,p=u
        if not p['consent']['analytics']: raise HTTPException(403,'Analytics consent required')
        rows=await db.command('LRANGE',db.key('history:'+uid),0,limit_rows-1)
        return {'events':[obj(x) for x in rows if obj(x).get('received_at',0)>=clock()-30*86400]}

    @app.post(PREFIX+'/telemetry/events')
    async def events(body:Batch,u=Depends(user)):
        uid,h,p=u
        if not p['consent']['analytics']: raise HTTPException(403,'Analytics consent required')
        now=clock(); payload=[]
        for event in body.events:
            if not now-7*86400<=event.occurred_at<=now+60: raise HTTPException(422,'Event timestamp outside seven-day upload window')
            e=event.model_dump(mode='json',exclude_none=True)
            e['periods']=list(periods(min(now,event.occurred_at)).values()); payload.append(e)
        await limit('event-minute:'+uid,300,cost=len(payload))
        await limit('event-day:'+uid,10000,86400,len(payload))
        n,dup=await db.script(S.INGEST,['user:'+uid,'dedupe:'+uid,'history:'+uid,'installations'],h,dump(payload),now,settings.namespace,TTL,now+TTL,uid)
        ensure_result(n)
        return {'accepted':n,'duplicates':dup}

    @app.post(PREFIX+'/telemetry/heartbeat')
    async def heartbeat(body:Heartbeat,u=Depends(user)):
        uid,h,p=u
        if not p['consent']['analytics']: raise HTTPException(403,'Analytics consent required')
        await limit('heartbeat:'+uid,15)
        now=clock(); data=body.model_dump(mode='json',exclude_none=True)
        data['received_at']=now
        n=await db.script(S.HEARTBEAT,['user:'+uid,'seq:'+uid,'active','live_index','live:'+uid,'installations','playing'],h,dump(data),uid,now+120,TTL,now+TTL,settings.namespace)
        ensure_result(n)
        return {'accepted':n==1,'active_window_seconds':120,'recommended_interval_seconds':45}

    async def load_config():
        raw=await db.command('GET',db.key('config'))
        return RemoteConfig.model_validate(obj(raw)) if raw else RemoteConfig()

    def available(config,feature):
        if config.maintenance_enabled:
            raise HTTPException(503,config.maintenance_title,headers={'Retry-After':'60'})
        if config.features.get(feature,True) is False:
            raise HTTPException(503,'Feature temporarily unavailable',headers={'Retry-After':'60'})

    @app.post(PREFIX+'/avatar/generate',response_class=Response,
        responses={200:{'content':{kind:{'schema':{'type':'string','format':'binary'}}
                     for kind in ('image/jpeg','image/png','image/webp')},
                       'description':'Generated avatar image'}})
    async def generate_avatar(body:AvatarPrompt,request:Request,auth:HTTPAuthorizationCredentials|None=Depends(bearer)):
        key=avatar.configured_key()
        if not key: raise HTTPException(503,'Avatar generation is not configured')
        available(await load_config(),'avatar')
        await public_limit(request,'avatar-minute',2)
        daily=10
        if request.headers.get('authorization') is not None:
            _,_,profile=await user(auth)
            if membership_levels(profile)[2]>=3: daily=15
        await public_limit(request,'avatar-day',daily,86400)
        await limit('avatar-global-day',100,86400)
        kind,data,provider=await avatar.generate_avatar(body.prompt,key,lambda: limit('avatar-classic-global',1,60))
        return Response(content=data,media_type=kind,headers={'X-Ferrous-Avatar-Provider':provider})

    @app.get(PREFIX+'/admin/avatar/status',dependencies=[Depends(read)])
    async def avatar_status():
        config=await load_config()
        return {'configured':bool(avatar.configured_key()),'enabled':config.features.get('avatar',True),
                'maintenance':config.maintenance_enabled,'global_daily_limit':100,
                'normal_daily_limit':10,'gold_daily_limit':15,'classic_fallback':True}

    @app.get(PREFIX+'/bootstrap')
    async def bootstrap(request:Request,app_version:str=Query(pattern=r'^\d{1,5}\.\d{1,5}\.\d{1,5}$')):
        await public_limit(request,'bootstrap',120)
        now=clock(); config=await load_config()
        raw_ann=await db.command('HGETALL',db.key('announcements'))
        announcements=[{'id':k,**ARTWORK_DEFAULTS,**obj(v)} for k,v in mapping(raw_ann).items()] if config.features.get('announcements',True) else []
        announcements=[a for a in announcements if a['enabled'] and a['starts_at']<=now<a['ends_at']]
        v=lambda s:tuple(map(int,s.split('.')))
        version=v(app_version)
        announcements=[a for a in announcements if v(a.get('minimum_app_version','1.21.0'))<=version and (not a.get('maximum_app_version') or version<=v(a['maximum_app_version']))]
        announcements.sort(key=lambda a:(-a['priority'],-a['starts_at'],a['id']))
        return {'server_time':now,'config':config,'update_required':v(app_version)<v(config.minimum_version),'update_available':v(app_version)<v(config.latest_version),'announcements':announcements[:20]}

    @app.get(PREFIX+'/trending')
    async def public_trending(request:Request,window:Literal['day','week','month']='day'):
        await public_limit(request,'trending',30)
        available(await load_config(),'trending')
        now=clock()
        days={'day':1,'week':7,'month':30}[window]
        dates=[periods(now-i*86400)['day'] for i in range(days)]
        bases=['agg:'+d+':' for d in dates]
        keys=[base+suffix for suffix in ('tracks','trackmeta','artists','artistmeta') for base in bases]
        tracks,artists=await db.script(S.PUBLIC_TREND,keys,days)
        # Only catalog metadata and aggregate counts, never installation IDs or history.
        return {'window':window,'timezone':'UTC','from_date':dates[-1],'through_date':dates[0],
                'as_of':now,'metric':'playback_started',
                'tracks':[{'id':i,'starts':int(float(n)),'title':obj(m)['title'],'artist':obj(m)['artist']} for i,n,m in tracks],
                'artists':[{'id':'artist:'+digest(i),'starts':int(float(n)),'name':m} for i,n,m in artists]}

    @app.get(PREFIX+'/admin/overview',dependencies=[Depends(read)])
    async def overview():
        now=clock(); day=periods(now)['day']
        registered,active,playing,shared,total,counts=await db.script(S.OVERVIEW,['installations','active','playing','live_index','installations_total','agg:'+day+':counts'],now)
        return {'as_of':now,'registered_installations':int(registered),'active_installations':int(active),'playing_installations':int(playing),'sharing_live_listening':int(shared),'registrations_lifetime':int(total),'today_utc':{k:int(v) for k,v in mapping(counts).items()}}

    @app.get(PREFIX+'/admin/live',dependencies=[Depends(live)])
    async def live_rows(offset:int=Query(0,ge=0,le=10000),limit_rows:int=Query(50,ge=1,le=100)):
        rows=await db.script(S.LIVE,['live_index'],clock(),offset,limit_rows,settings.namespace)
        items=[]
        for uid,raw,name in rows:
            item={'installation_id':uid,**obj(raw)}
            # A name can only come from the separate expiring lease, never from
            # heartbeat payloads or installation metadata.
            item.pop('display_name',None)
            if name: item['display_name']=name
            items.append(item)
        return {'items':items,'offset':offset,'next_offset':offset+len(rows) if len(rows)==limit_rows else None}

    @app.get(PREFIX+'/admin/trending',dependencies=[Depends(read)])
    async def trending(kind:Literal['tracks','artists']='artists',window:Literal['day','week','month']='day',limit_rows:int=Query(20,ge=1,le=100)):
        period=periods(clock())[window]; base='agg:'+period+':'
        rows=await db.script(S.TREND,[base+kind,base+('trackmeta' if kind=='tracks' else 'artistmeta')],limit_rows)
        return {'period':period,'metric':'playback_started','items':[{'id':i,'starts':int(float(n)),'metadata':obj(m) if kind=='tracks' and m else m} for i,n,m in rows]}

    @app.get(PREFIX+'/admin/timeseries',dependencies=[Depends(read)])
    async def timeseries(days:int=Query(7,ge=1,le=31)):
        now=clock()
        keys=['agg:'+periods(now-i*86400)['day']+':counts' for i in reversed(range(days))]
        rows=await db.script("local out={}; for _,k in ipairs(KEYS) do table.insert(out,redis.call('HGETALL',k)) end; return out",keys)
        return {'timezone':'UTC','days':[{'date':k.split(':')[1],**{a:int(b) for a,b in mapping(row).items()}} for k,row in zip(keys,rows)]}

    @app.get(PREFIX+'/admin/announcements',dependencies=[Depends(read)])
    async def all_ann(): return {'items':[{'id':k,**ARTWORK_DEFAULTS,**obj(v)} for k,v in mapping(await db.command('HGETALL',db.key('announcements'))).items()]}

    def audit(action,target): return dump({'time':clock(),'scope':'write','action':action,'target':target})

    @app.put(PREFIX+'/admin/announcements/{announcement_id}',dependencies=[Depends(write)])
    async def publish(announcement_id:UUID,body:Announcement):
        aid=str(announcement_id)
        omitted=[k for k in ARTWORK_DEFAULTS if k not in body.model_fields_set]
        n=await db.script(S.PUBLISH_V21,['announcements','audit'],aid,dump(body.model_dump(mode='json')),
                          audit('announcement.upsert',aid),dump(omitted))
        if not n: raise HTTPException(409,'Campaign limit reached; remove old announcements')
        return {'id':aid,**obj(n)}

    @app.delete(PREFIX+'/admin/announcements/{announcement_id}',status_code=204,dependencies=[Depends(write)])
    async def unpublish(announcement_id:UUID):
        aid=str(announcement_id)
        await db.script(S.UNPUBLISH,['announcements','audit'],aid,audit('announcement.delete',aid))
        return Response(status_code=204)

    @app.get(PREFIX+'/admin/config',dependencies=[Depends(read)])
    async def get_config():
        return await load_config()

    @app.put(PREFIX+'/admin/config',dependencies=[Depends(write)])
    async def set_config(body:RemoteConfig):
        # PUT from legacy controllers omits new v2 fields. Merge explicit fields
        # over current config, preserving unrelated settings. Atomic CAS protects
        # concurrent writes and avoids silently resurrecting a disabled feature.
        raw=await db.command('GET',db.key('config'))
        current=RemoteConfig.model_validate(obj(raw)) if raw else RemoteConfig()
        try:
            changes=body.model_dump(mode='json',exclude_unset=True)
            if 'features' in changes:
                changes['features']={**current.features,**changes['features']}
            config=RemoteConfig.model_validate({**current.model_dump(mode='json'),**changes})
        except ValidationError:
            raise HTTPException(422,'Invalid combined remote config') from None
        if config.assistant_managed and ('assistant_managed' in body.model_fields_set or
               'assistant_provider' in body.model_fields_set or 'assistant_model' in body.model_fields_set):
            encrypted=await db.command('GET',db.key(assistant.key_name(config.assistant_provider)))
            if not assistant.decrypt(config.assistant_provider,encrypted):
                raise HTTPException(409,'Configure the selected Assistant provider credential first')
        old=raw if isinstance(raw,str) else (dump(raw) if raw else '')
        if not await db.script(S.CONFIG_CAS,['config','audit'],old,dump(config.model_dump(mode='json')),audit('config.update','global')):
            raise HTTPException(409,'Configuration changed; reload and retry')
        return config

    @app.get(PREFIX+'/admin/assistant/status',dependencies=[Depends(read)])
    async def assistant_status():
        configured={}
        for provider in assistant.PROVIDERS:
            value=await db.command('GET',db.key(assistant.key_name(provider)))
            configured[provider]=bool(assistant.decrypt(provider,value))
        return {'providers':configured,'encryption_ready':assistant.vault() is not None}

    @app.put(PREFIX+'/admin/assistant/credential',dependencies=[Depends(write)])
    async def assistant_credential(body:AssistantCredential):
        encoded=assistant.encrypt(body.provider,body.api_key.get_secret_value())
        await db.script(S.ASSISTANT_SET,[assistant.key_name(body.provider),'audit'],encoded,
                        audit('assistant.credential.rotate',body.provider))
        return {'provider':body.provider,'configured':True}

    @app.delete(PREFIX+'/admin/assistant/credential',status_code=204,dependencies=[Depends(write)])
    async def assistant_remove(provider:Provider=Query(...)):
        await db.script(S.ASSISTANT_DELETE,[assistant.key_name(provider),'audit'],
                        audit('assistant.credential.delete',provider))
        return Response(status_code=204)

    @app.post(PREFIX+'/assistant/chat')
    async def assistant_chat(body:AssistantChat,request:Request,u=Depends(user)):
        config=await load_config()
        available(config,'assistant')
        if not config.assistant_managed:
            raise HTTPException(503,'Managed Assistant disabled')
        provider=config.assistant_provider
        encoded=await db.command('GET',db.key(assistant.key_name(provider)))
        key=assistant.decrypt(provider,encoded)
        if not key:
            raise HTTPException(503,'Managed Assistant unavailable')
        uid,_,_=u
        await public_limit(request,'assistant',10)
        await limit('assistant:user:minute:'+uid,5)
        await limit('assistant:user:day:'+uid,30,86400)
        await limit('assistant:global:day',assistant.daily_limit(),86400)
        text=await assistant.request_ai(provider,config.assistant_model,key,body)
        return {'text':text,'provider':provider,'model':config.assistant_model}


    @app.get(PREFIX+'/admin/audit',dependencies=[Depends(read)])
    async def audit_log(limit_rows:int=Query(50,ge=1,le=100)):
        return {'items':[obj(x) for x in await db.command('LRANGE',db.key('audit'),0,limit_rows-1)]}

    return app
