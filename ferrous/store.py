import httpx
from .config import Settings

class StoreError(Exception):
    pass

class RedisStore:
    """Upstash REST transport. No request-local or process-local persistent state."""
    def __init__(self, settings: Settings):
        self.settings=settings
        self.client=httpx.AsyncClient(timeout=httpx.Timeout(5,connect=2), limits=httpx.Limits(max_connections=40,max_keepalive_connections=20), follow_redirects=False)

    def key(self, suffix):
        return f'{self.settings.namespace}:{suffix}'

    async def command(self,*args):
        if not self.settings.ready():
            raise StoreError('Not configured')
        try:
            r=await self.client.post(self.settings.url.rstrip('/')+'/',json=list(args),headers={'Authorization':'Bearer '+self.settings.token})
            r.raise_for_status()
            d=r.json()
            if not isinstance(d,dict) or d.get('error') or 'result' not in d:
                raise StoreError('Redis command failed')
            return d['result']
        except (httpx.HTTPError,ValueError) as e:
            raise StoreError('Redis unavailable') from e

    async def script(self, script, keys, *args):
        return await self.command('EVAL',script,len(keys),*(self.key(k) for k in keys),*args)

    async def close(self):
        await self.client.aclose()
