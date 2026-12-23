# Atomic Redis operations. All inputs are validated server-side; no client-supplied Redis keys.
RATE='''local n=redis.call('INCRBY',KEYS[1],ARGV[1]); if n==tonumber(ARGV[1]) then redis.call('EXPIRE',KEYS[1],ARGV[2]) end; return n'''
REGISTER='''if redis.call('EXISTS',KEYS[1])==1 then return 0 end; redis.call('SET',KEYS[1],ARGV[1],'EX',ARGV[3]); redis.call('ZADD',KEYS[2],ARGV[4],ARGV[2]); redis.call('INCR',KEYS[3]); return 1'''
# Each installation has a random bearer secret; check it again atomically before writes.
AUTH='''local raw=redis.call('GET',KEYS[1]); if not raw then return false end; local p=cjson.decode(raw); if p.digest~=ARGV[1] then return false end; return raw'''
CONSENT='''local raw=redis.call('GET',KEYS[1]); if not raw then return 0 end; local p=cjson.decode(raw); if p.digest~=ARGV[1] then return 0 end; p.consent=cjson.decode(ARGV[2]); redis.call('SET',KEYS[1],cjson.encode(p),'KEEPTTL'); if not p.consent.analytics then redis.call('DEL',KEYS[2],KEYS[3]); redis.call('ZREM',KEYS[4],ARGV[3]); redis.call('ZREM',KEYS[6],ARGV[3]); end; if not p.consent.live_listening then redis.call('DEL',KEYS[3],KEYS[7]); redis.call('ZREM',KEYS[5],ARGV[3]); end; return 1'''
DELETE='''local raw=redis.call('GET',KEYS[1]); if not raw then return 0 end; local p=cjson.decode(raw); if p.digest~=ARGV[1] then return 0 end; if p.referral_code then redis.call('DEL',ARGV[3]..':referral-code:'..p.referral_code) end; if p.member_vote then redis.call('ZREM',ARGV[3]..':member-vote:'..p.member_vote,ARGV[2]) end; local memberkey=ARGV[3]..':room-member:'..ARGV[2]; local code=redis.call('GET',memberkey); if code then local rk=ARGV[3]..':room:'..code; local rr=redis.call('GET',rk); if rr then local r=cjson.decode(rr); if r.host==ARGV[2] then for uid,_ in pairs(r.members) do local mk=ARGV[3]..':room-member:'..uid; if redis.call('GET',mk)==code then redis.call('DEL',mk) end end; redis.call('DEL',rk) else r.members[ARGV[2]]=nil; redis.call('SET',rk,cjson.encode(r),'KEEPTTL') end end; redis.call('DEL',memberkey) end; redis.call('DEL',KEYS[1],KEYS[2],KEYS[3],KEYS[4],KEYS[9],KEYS[10]); for i=5,8 do redis.call('ZREM',KEYS[i],ARGV[2]) end; return 1'''
HEARTBEAT='''local raw=redis.call('GET',KEYS[1]); if not raw then return -1 end; local p=cjson.decode(raw); if p.digest~=ARGV[1] then return -1 end; if not p.consent.analytics then return -2 end; local h=cjson.decode(ARGV[2]); local old=tonumber(redis.call('GET',KEYS[2]) or '-1'); if h.sequence<=old then return 0 end; redis.call('SET',KEYS[2],h.sequence,'EX',ARGV[5]); redis.call('EXPIRE',KEYS[1],ARGV[5]); if p.referral_code then redis.call('EXPIRE',ARGV[7]..':referral-code:'..p.referral_code,ARGV[5]) end; redis.call('ZADD',KEYS[6],ARGV[6],ARGV[3]); if h.state=='offline' then redis.call('ZREM',KEYS[3],ARGV[3]); else redis.call('ZADD',KEYS[3],ARGV[4],ARGV[3]); end; if h.state=='playing' then redis.call('ZADD',KEYS[7],ARGV[4],ARGV[3]) else redis.call('ZREM',KEYS[7],ARGV[3]) end; if h.state=='playing' and p.consent.live_listening and h.track then redis.call('SET',KEYS[5],ARGV[2],'EX',120); redis.call('ZADD',KEYS[4],ARGV[4],ARGV[3]); else redis.call('DEL',KEYS[5]); redis.call('ZREM',KEYS[4],ARGV[3]); end; return 1'''
# Event IDs are held in a per-installation sorted set for a seven-day retry window.
# Aggregate counters contain no installation identifiers. Track titles are client supplied.
INGEST='''local raw=redis.call('GET',KEYS[1]); if not raw then return {-1,0} end; local p=cjson.decode(raw); if p.digest~=ARGV[1] then return {-1,0} end; if not p.consent.analytics then return {-2,0} end; local batch=cjson.decode(ARGV[2]); local accepted=0; local duplicates=0; local now=tonumber(ARGV[3]); local ns=ARGV[4]; redis.call('ZREMRANGEBYSCORE',KEYS[2],'-inf',now-8*86400); for _,e in ipairs(batch) do
if redis.call('ZADD',KEYS[2],'NX',now,e.event_id)==1 then
 accepted=accepted+1
 for _,period in ipairs(e.periods) do
  local base=ns..':agg:'..period; local counts=base..':counts'; redis.call('HINCRBY',counts,e.kind,1); redis.call('EXPIRE',counts,400*86400)
  if e.listened_seconds>0 then redis.call('HINCRBY',counts,'listened_seconds',e.listened_seconds) end
  if e.engine then redis.call('HINCRBY',counts,'engine:'..e.engine..':'..e.kind,1) end
  if e.kind=='playback_started' and e.track then
   local t=base..':tracks'; local a=base..':artists'; local tm=base..':trackmeta'; local am=base..':artistmeta'
   redis.call('ZINCRBY',t,1,e.track.track_id); redis.call('ZINCRBY',a,1,e.track.artist_id); redis.call('HSET',tm,e.track.track_id,cjson.encode({title=e.track.title,artist=e.track.artist})); redis.call('HSET',am,e.track.artist_id,e.track.artist)
   for _,k in ipairs({t,a,tm,am}) do redis.call('EXPIRE',k,400*86400) end
  end
 end
 e.received_at=now; redis.call('LPUSH',KEYS[3],cjson.encode(e)); redis.call('LTRIM',KEYS[3],0,199)
else duplicates=duplicates+1 end end; redis.call('EXPIRE',KEYS[2],8*86400); local hist=redis.call('LRANGE',KEYS[3],0,199); local keep=0; for _,item in ipairs(hist) do if cjson.decode(item).received_at>=now-30*86400 then keep=keep+1 else break end end; if keep==0 then redis.call('DEL',KEYS[3]) else redis.call('LTRIM',KEYS[3],0,keep-1); redis.call('EXPIRE',KEYS[3],30*86400) end; redis.call('EXPIRE',KEYS[1],ARGV[5]); if p.referral_code then redis.call('EXPIRE',ARGV[4]..':referral-code:'..p.referral_code,ARGV[5]) end; redis.call('ZADD',KEYS[4],ARGV[6],ARGV[7]); return {accepted,duplicates}'''
OVERVIEW='''local now=tonumber(ARGV[1]); for i=1,4 do redis.call('ZREMRANGEBYSCORE',KEYS[i],'-inf',now) end; return {redis.call('ZCARD',KEYS[1]),redis.call('ZCARD',KEYS[2]),redis.call('ZCARD',KEYS[3]),redis.call('ZCARD',KEYS[4]),redis.call('GET',KEYS[5]) or '0',redis.call('HGETALL',KEYS[6])}'''
# Named presence is a separate, expiring opt-in. Never put names in telemetry,
# user profiles, historical events, or aggregate indexes.
LIVE_NAME_SET='''local raw=redis.call('GET',KEYS[1]); if not raw then return -1 end
local p=cjson.decode(raw); if p.digest~=ARGV[1] then return -1 end
if not p.consent.analytics or not p.consent.live_listening then return -2 end
redis.call('SET',KEYS[2],ARGV[2],'EX',ARGV[3]); return 1'''
LIVE_NAME_GET='''local raw=redis.call('GET',KEYS[1]); if not raw then return {-1,''} end
local p=cjson.decode(raw); if p.digest~=ARGV[1] then return {-1,''} end
if not p.consent.analytics or not p.consent.live_listening then return {0,''} end
local lease=redis.call('GET',KEYS[2])
if not lease then return {0,''} end
local v=cjson.decode(lease)
if tonumber(v.expires_at)<=tonumber(ARGV[2]) then return {0,''} end
return {1,lease}'''
LIVE_NAME_DELETE='''local raw=redis.call('GET',KEYS[1]); if not raw then return -1 end
local p=cjson.decode(raw); if p.digest~=ARGV[1] then return -1 end
redis.call('DEL',KEYS[2]); return 1'''
LIVE='''local now=tonumber(ARGV[1]); redis.call('ZREMRANGEBYSCORE',KEYS[1],'-inf',now)
local ids=redis.call('ZREVRANGE',KEYS[1],ARGV[2],tonumber(ARGV[2])+tonumber(ARGV[3])-1); local out={}
for _,id in ipairs(ids) do
 local raw=redis.call('GET',ARGV[4]..':live:'..id)
 local profile=redis.call('GET',ARGV[4]..':user:'..id)
 if raw and profile then
  local p=cjson.decode(profile)
  if p.consent.analytics and p.consent.live_listening then
   local name=''; local lease=redis.call('GET',ARGV[4]..':live-name:'..id)
   if lease then local v=cjson.decode(lease); if tonumber(v.expires_at)>now then name=v.display_name end end
   table.insert(out,{id,raw,name})
  end
 end
end; return out'''
TREND='''local rows=redis.call('ZREVRANGE',KEYS[1],0,tonumber(ARGV[1])-1,'WITHSCORES'); local out={}; for i=1,#rows,2 do table.insert(out,{rows[i],rows[i+1],redis.call('HGET',KEYS[2],rows[i]) or ''}) end; return out'''
# Bounded campaign catalog; atomic audit entries with no bearer tokens.
PUBLISH='''if redis.call('HEXISTS',KEYS[1],ARGV[1])==0 and redis.call('HLEN',KEYS[1])>=200 then return 0 end; redis.call('HSET',KEYS[1],ARGV[1],ARGV[2]); redis.call('LPUSH',KEYS[2],ARGV[3]); redis.call('LTRIM',KEYS[2],0,999); return 1'''
UNPUBLISH='''local n=redis.call('HDEL',KEYS[1],ARGV[1]); if n==1 then redis.call('LPUSH',KEYS[2],ARGV[2]); redis.call('LTRIM',KEYS[2],0,999) end; return n'''
CONFIG='''redis.call('SET',KEYS[1],ARGV[1]); redis.call('LPUSH',KEYS[2],ARGV[2]); redis.call('LTRIM',KEYS[2],0,999); return 1'''

# Sum complete daily rankings across the requested UTC dates before selecting the top ten.
# ZUNION is read-only; do not create temporary keys or expose individual events.
PUBLIC_TREND="""local days=tonumber(ARGV[1])
local args={days}
for j=1,days do table.insert(args,KEYS[j]) end
table.insert(args,'WITHSCORES')
local rows=redis.call('ZUNION',unpack(args))
local tracks={}
local artists={}
for j=#rows-1,1,-2 do
 local id=rows[j]
 if not string.match(id,'^demo:') and id~='private' then
  local meta=false
  for d=1,days do
   meta=redis.call('HGET',KEYS[days+d],id)
   if meta then break end
  end
  if meta then
   local score=tonumber(rows[j+1])
   local song=cjson.decode(meta)
   if #tracks<10 then table.insert(tracks,{id,rows[j+1],meta}) end
   local seen={}
   for credit in string.gmatch(song.artist or '', '[^,]+') do
    local name=string.match(credit,'^%s*(.-)%s*$')
    local key=string.lower(name)
    if key~='' and key~='unknown artist' and not seen[key] then
     seen[key]=true
     if not artists[key] then artists[key]={name=name,starts=0} end
     artists[key].starts=artists[key].starts+score
    end
   end
  end
 end
end
local ranked={}
for key,value in pairs(artists) do table.insert(ranked,{key,value.starts,value.name}) end
table.sort(ranked,function(a,b) if a[2]==b[2] then return a[1]<b[1] else return a[2]>b[2] end end)
local top={}
for j=1,math.min(10,#ranked) do table.insert(top,ranked[j]) end
return {tracks,top}"""

# Configuration CAS prevents an old controller from overwriting concurrently
# changed v2 fields. Audit entries include action/target only.
CONFIG_CAS="""local previous=redis.call('GET',KEYS[1]) or ''
if previous~=ARGV[1] then return 0 end
redis.call('SET',KEYS[1],ARGV[2]);redis.call('LPUSH',KEYS[2],ARGV[3]);redis.call('LTRIM',KEYS[2],0,999);return 1"""
ASSISTANT_SET="""redis.call('SET',KEYS[1],ARGV[1]);redis.call('LPUSH',KEYS[2],ARGV[2]);redis.call('LTRIM',KEYS[2],0,999);return 1"""
ASSISTANT_DELETE="""redis.call('DEL',KEYS[1]);redis.call('LPUSH',KEYS[2],ARGV[1]);redis.call('LTRIM',KEYS[2],0,999);return 1"""

PUBLISH_V21="""local previous=redis.call('HGET',KEYS[1],ARGV[1])
if not previous and redis.call('HLEN',KEYS[1])>=200 then return false end
local payload=cjson.decode(ARGV[2])
if previous then
 local old=cjson.decode(previous)
 for _,k in ipairs(cjson.decode(ARGV[4])) do
  if old[k]~=nil then payload[k]=old[k] end
 end
end
local encoded=cjson.encode(payload)
redis.call('HSET',KEYS[1],ARGV[1],encoded);redis.call('LPUSH',KEYS[2],ARGV[3]);redis.call('LTRIM',KEYS[2],0,999)
return encoded"""

# Referral identity is a random code separate from bearer credentials. The
# claimant stores only a boolean; no invitee list or persistent social graph.
REFERRAL_GET="""local raw=redis.call('GET',KEYS[1])
if not raw then return {-1,''} end
local p=cjson.decode(raw)
if p.digest~=ARGV[1] then return {-1,''} end
local code=p.referral_code or ARGV[2]
local key=ARGV[3]..':referral-code:'..code
local owner=redis.call('GET',key)
if owner and owner~=ARGV[4] then return {0,''} end
p.referral_code=code
redis.call('SET',KEYS[1],cjson.encode(p),'EX',ARGV[5])
redis.call('SET',key,ARGV[4],'EX',ARGV[5])
redis.call('ZADD',KEYS[2],ARGV[6],ARGV[4])
return {1,cjson.encode(p)}"""

REFERRAL_CLAIM="""local raw=redis.call('GET',KEYS[1])
if not raw then return {-1,''} end
local p=cjson.decode(raw)
if p.digest~=ARGV[1] then return {-1,''} end
if p.referral_claimed then return {2,raw} end
local age=tonumber(ARGV[2])-tonumber(p.created_at)
if age<0 or age>=604800 then return {5,raw} end
local owner=redis.call('GET',KEYS[2])
if not owner then return {3,raw} end
if owner==ARGV[3] then return {4,raw} end
local inviter_key=ARGV[4]..':user:'..owner
local inviter_raw=redis.call('GET',inviter_key)
if not inviter_raw then return {3,raw} end
local inviter=cjson.decode(inviter_raw)
if inviter.referral_code~=ARGV[5] then return {3,raw} end
inviter.referral_contributions=(inviter.referral_contributions or 0)+1
p.referral_claimed=true
redis.call('SET',inviter_key,cjson.encode(inviter),'KEEPTTL')
redis.call('SET',KEYS[1],cjson.encode(p),'KEEPTTL')
return {1,cjson.encode(p)}"""

# Shared entitlement formula, evaluated inside Redis for privileged writes.
TIER_LUA="""local function tier(p,now)
 local years={0,1,2,3,5,7}; local referrals={0,1,5,10,25,50}; local earned=0
 local age=math.max(0,now-tonumber(p.created_at))
 local n=tonumber(p.referral_contributions or 0)
 for i=2,6 do if age>=years[i]*31536000 or n>=referrals[i] then earned=i-1 end end
 return math.max(earned,tonumber(p.membership_grant or 0))
end
"""
MEMBERSHIP_ADMIN=TIER_LUA+"""local owner=redis.call('GET',KEYS[1])
if not owner then return false end
local k=ARGV[1]..':user:'..owner
local raw=redis.call('GET',k)
if not raw then return false end
local p=cjson.decode(raw)
if p.referral_code~=ARGV[2] then return false end
if ARGV[3]~='' then
 p.membership_grant=tonumber(ARGV[3])
 if tier(p,tonumber(ARGV[5]))<5 and p.member_vote then
  redis.call('ZREM',ARGV[1]..':member-vote:'..p.member_vote,owner)
  p.member_vote=nil; p.member_vote_expires=nil
 end
 raw=cjson.encode(p); redis.call('SET',k,raw,'KEEPTTL')
 redis.call('LPUSH',KEYS[2],ARGV[4]); redis.call('LTRIM',KEYS[2],0,999)
end
return raw"""
# Rooms are private, opt-in, fixed lifetime, with no exposed installation IDs.
# Each account may be in one room. Only host mutates queue. Deletion and grant
# loss prevent future room mutations; account deletion also removes membership.
ROOM=TIER_LUA+"""local raw=redis.call('GET',KEYS[1])
if not raw then return {-1,''} end
local p=cjson.decode(raw)
if p.digest~=ARGV[1] then return {-1,''} end
local uid=ARGV[2]; local mode=ARGV[3]; local code=ARGV[4]; local ns=ARGV[5]
local now=tonumber(ARGV[6]); local link=redis.call('GET',KEYS[3])
local roomraw=redis.call('GET',KEYS[2])
if mode=='create' then
 if tier(p,now)<4 then return {-2,''} end
 if link and redis.call('EXISTS',ns..':room:'..link)==1 then return {-3,''} end
 if roomraw then return {0,''} end
 local r={code=code,title=ARGV[7],host=uid,members={[uid]=true},queue={},expires_at=now+7200}
 local data=cjson.encode(r)
 redis.call('SET',KEYS[2],data,'EX',7200); redis.call('SET',KEYS[3],code,'EX',7200)
 return {1,data}
end
if not roomraw then return {-4,''} end
local r=cjson.decode(roomraw)
if r.expires_at<=now then return {-4,''} end
if mode=='leave' then
 if not r.members[uid] then return {-4,''} end
 if r.host==uid then
  for member,_ in pairs(r.members) do
   local k=ns..':room-member:'..member
   if redis.call('GET',k)==code then redis.call('DEL',k) end
  end
  redis.call('DEL',KEYS[2])
 else
  r.members[uid]=nil; redis.call('SET',KEYS[2],cjson.encode(r),'KEEPTTL')
  if link==code then redis.call('DEL',KEYS[3]) end
 end
 return {1,''}
end
local hostraw=redis.call('GET',ns..':user:'..r.host)
if not hostraw or tier(cjson.decode(hostraw),now)<4 then return {-4,''} end
if mode=='join' then
 if link and link~=code and redis.call('EXISTS',ns..':room:'..link)==1 then return {-3,''} end
 local n=0
 for member,_ in pairs(r.members) do n=n+1 end
 if not r.members[uid] and n>=20 then return {-5,''} end
 r.members[uid]=true; redis.call('SET',KEYS[2],cjson.encode(r),'KEEPTTL')
 redis.call('SET',KEYS[3],code,'EX',math.max(1,r.expires_at-now))
elseif not r.members[uid] then return {-4,''}
elseif mode=='queue' then
 if r.host~=uid then return {-2,''} end
 r.queue=cjson.decode(ARGV[7])
 if r.sync then
  local found=false
  for _,track in ipairs(r.queue) do if track.track_id==r.sync.track_id then found=true end end
  if not found then r.sync=nil end
 end
 redis.call('SET',KEYS[2],cjson.encode(r),'KEEPTTL')
elseif mode=='sync' or mode=='sync-clear' then
 if r.host~=uid then return {-2,''} end
 if mode=='sync-clear' then r.sync=nil
 else
  local cue=cjson.decode(ARGV[7]); local found=false
  for _,track in ipairs(r.queue) do if track.track_id==cue.track_id then found=true end end
  if not found then return {-6,''} end
  r.sync=cue
 end
 redis.call('SET',KEYS[2],cjson.encode(r),'KEEPTTL')
end
return {1,cjson.encode(r)}"""

# Diamond votes are stored as expiring aggregate membership sets. Do not
# expose their internal installation IDs or individual choices to admins.
MEMBER_VOTE=TIER_LUA+"""local raw=redis.call('GET',KEYS[1])
if not raw then return {-1,'', {}} end
local p=cjson.decode(raw); if p.digest~=ARGV[1] then return {-1,'',{}} end
local now=tonumber(ARGV[2]); if tier(p,now)<5 then return {-2,'',{}} end
local ns=ARGV[3]; local uid=ARGV[4]; local mode=ARGV[5]; local choice=ARGV[6]
if p.member_vote and tonumber(p.member_vote_expires or 0)<=now then
 redis.call('ZREM',ns..':member-vote:'..p.member_vote,uid)
 p.member_vote=nil; p.member_vote_expires=nil
 redis.call('SET',KEYS[1],cjson.encode(p),'KEEPTTL')
end
if mode=='set' then
 if p.member_vote then redis.call('ZREM',ns..':member-vote:'..p.member_vote,uid) end
 if choice=='' then p.member_vote=nil; p.member_vote_expires=nil
 else
  p.member_vote=choice; p.member_vote_expires=now+7776000
  redis.call('ZADD',ns..':member-vote:'..choice,p.member_vote_expires,uid)
  redis.call('EXPIRE',ns..':member-vote:'..choice,7776000)
 end
 -- Keep the account and lookup alive no longer than normal account activity.
 redis.call('SET',KEYS[1],cjson.encode(p),'EX',7776000)
 if p.referral_code then redis.call('EXPIRE',ns..':referral-code:'..p.referral_code,7776000) end
 redis.call('ZADD',KEYS[2],now+7776000,uid)
end
local counts={}
for _,opt in ipairs(cjson.decode(ARGV[7])) do
 local k=ns..':member-vote:'..opt
 redis.call('ZREMRANGEBYSCORE',k,'-inf',now)
 table.insert(counts,redis.call('ZCARD',k))
end
return {1,p.member_vote or '',counts}"""
MEMBER_VOTE_COUNTS="""local counts={}
for _,key in ipairs(KEYS) do
 redis.call('ZREMRANGEBYSCORE',key,'-inf',ARGV[1])
 table.insert(counts,redis.call('ZCARD',key))
end
return counts"""
