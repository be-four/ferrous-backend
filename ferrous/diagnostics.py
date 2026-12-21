"""Bounded operational telemetry. Don't log URLs, headers, payloads or identities."""
import asyncio
import hmac
import json
import os
import time
from collections import Counter

from fastapi import HTTPException, Request
from starlette.background import BackgroundTask

GROUPS = {
    '/health/ready': 'readiness',
    '/health/live': 'liveness',
    '/api/v1/bootstrap': 'startup',
    '/api/v1/trending': 'charts',
    '/api/v1/telemetry/events': 'sync',
    '/api/v1/telemetry/heartbeat': 'sync',
    '/api/v1/installations': 'registration',
    '/api/v1/me': 'account',
    '/api/v1/me/history': 'account',
    '/api/v1/me/consent': 'account',
}
KEY = 'ops:v1:recent'
LIMIT = 2048
WRITE = """
redis.call('LPUSH',KEYS[1],ARGV[1])
redis.call('LTRIM',KEYS[1],0,tonumber(ARGV[2])-1)
redis.call('EXPIRE',KEYS[1],3600)
return 1
"""

def secret():
    token = os.getenv('FERROUS_DIAGNOSTICS_KEY', '')
    return token if token.isascii() and len(token) >= 40 else ''

async def record(db, row):
    try:
        await asyncio.wait_for(db.script(WRITE, [KEY], json.dumps(row), LIMIT), timeout=0.8)
    except Exception:
        # A diagnostics failure must not break playback, API calls or error handling.
        pass

def observe(db, request, response, duration):
    group = GROUPS.get(request.url.path)
    if not group or not secret() or request.method == 'OPTIONS':
        return
    row = [int(time.time()), group, int(response.status_code), min(600000, max(0, int(duration)))]
    prior = response.background
    async def after_send():
        try:
            if prior:
                await prior()
        finally:
            await record(db, row)
    response.background = BackgroundTask(after_send)

def summarize(raw, now):
    events = []
    for data in raw:
        try:
            ts, group, code, ms = json.loads(data)
            if (type(ts) is int and now - 3600 < ts <= now and group in GROUPS.values()
                and type(code) is int and 100 <= code < 600
                and type(ms) is int and 0 <= ms <= 600000):
                events.append((ts, group, code, ms))
        except (TypeError, ValueError):
            continue
    events.sort(reverse=True)
    def window(seconds):
        sample = [r for r in events if now-r[0] < seconds]
        times = sorted(r[3] for r in sample)
        counts = Counter(r[2] for r in sample)
        groups = {}
        for _, group, code, ms in sample:
            stats = groups.setdefault(group, {'requests':0, 'serverErrors':0, 'slow':0})
            stats['requests'] += 1
            stats['serverErrors'] += int(code >= 500)
            stats['slow'] += int(ms >= 2000)
        return {
            'requests':len(sample),
            'serverErrors':sum(n for c,n in counts.items() if c >= 500),
            'clientErrors':sum(n for c,n in counts.items() if 400 <= c < 500),
            'limited':counts[429],
            'p95Ms':times[(95*len(times)-1)//100] if times else None,
            'services':groups,
            'serverCodes':{str(k):v for k,v in counts.items() if k >= 500}
        }
    return {'asOf':now, 'atCapacity':len(raw)>=LIMIT, 'last5m':window(300),
            'last60m':window(3600), 'recent':[
                {'ageSec':now-ts, 'service':group, 'status':code, 'ms':ms}
                for ts,group,code,ms in events[:10]
            ]}

def mount(app, db):
    @app.get('/internal/support/diagnostics', include_in_schema=False)
    async def diagnostics(request: Request):
        token = secret()
        auth = request.headers.get('authorization', '')
        if not token or not auth.isascii() or not hmac.compare_digest(auth, 'Bearer '+token):
            raise HTTPException(404, 'Not found')
        raw = await db.command('LRANGE',db.key(KEY),0,LIMIT-1)
        return summarize(raw or [], int(time.time()))
