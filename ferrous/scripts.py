# Atomic Redis operations. All inputs are validated server-side; no client-supplied Redis keys.
RATE='''local n=redis.call('INCRBY',KEYS[1],ARGV[1]); if n==tonumber(ARGV[1]) then redis.call('EXPIRE',KEYS[1],ARGV[2]) end; return n'''
REGISTER='''if redis.call('EXISTS',KEYS[1])==1 then return 0 end; redis.call('SET',KEYS[1],ARGV[1],'EX',ARGV[3]); redis.call('ZADD',KEYS[2],ARGV[4],ARGV[2]); redis.call('INCR',KEYS[3]); return 1'''
# Each installation has a random bearer secret; check it again atomically before writes.
AUTH='''local raw=redis.call('GET',KEYS[1]); if not raw then return false end; local p=cjson.decode(raw); if p.digest~=ARGV[1] then return false end; return raw'''
CONSENT='''local raw=redis.call('GET',KEYS[1]); if not raw then return 0 end; local p=cjson.decode(raw); if p.digest~=ARGV[1] then return 0 end; p.consent=cjson.decode(ARGV[2]); redis.call('SET',KEYS[1],cjson.encode(p),'KEEPTTL'); if not p.consent.analytics then redis.call('DEL',KEYS[2],KEYS[3]); redis.call('ZREM',KEYS[4],ARGV[3]); redis.call('ZREM',KEYS[6],ARGV[3]); end; if not p.consent.live_listening then redis.call('DEL',KEYS[3],KEYS[7]); redis.call('ZREM',KEYS[5],ARGV[3]); end; return 1'''
DELETE='''local raw=redis.call('GET',KEYS[1]); if not raw then return 0 end; local p=cjson.decode(raw); if p.digest~=ARGV[1] then return 0 end; if p.referral_code then redis.call('DEL',ARGV[3]..':referral-code:'..p.referral_code) end; redis.call('DEL',KEYS[1],KEYS[2],KEYS[3],KEYS[4],KEYS[9],KEYS[10]); for i=5,8 do redis.call('ZREM',KEYS[i],ARGV[2]) end; return 1'''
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
