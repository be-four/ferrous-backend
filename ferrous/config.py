import os, re
from dataclasses import dataclass
from urllib.parse import urlsplit
from dotenv import load_dotenv
load_dotenv()

@dataclass(frozen=True)
class Settings:
    url: str
    token: str
    namespace: str
    read_key: str
    live_key: str
    write_key: str
    rate_secret: str
    docs: bool
    origins: tuple[str, ...]

    @classmethod
    def load(cls):
        env = os.getenv
        ns = env('FERROUS_NAMESPACE', 'ferrous:dev:v1')
        if not re.fullmatch(r'[a-zA-Z0-9:_-]{1,80}', ns):
            raise RuntimeError('Invalid Redis namespace')
        if env('VERCEL_ENV') == 'preview' and ns == 'ferrous:prod:v1':
            raise RuntimeError('Preview must use its own Redis namespace and database')
        return cls(env('UPSTASH_REDIS_REST_URL') or env('KV_REST_API_URL',''),
                   env('UPSTASH_REDIS_REST_TOKEN') or env('KV_REST_API_TOKEN',''), ns,
                   env('FERROUS_ADMIN_READ_KEY',''), env('FERROUS_ADMIN_LIVE_KEY',''),
                   env('FERROUS_ADMIN_WRITE_KEY',''), env('FERROUS_RATE_SECRET',''),
                   env('FERROUS_DOCS','false').lower()=='true',
                   tuple(x.strip() for x in env('FERROUS_CORS_ORIGINS','').split(',') if x.strip() and x.strip()!='*'))

    def admin_key(self, scope):
        return {'read': self.read_key, 'live': self.live_key, 'write': self.write_key}[scope]

    @staticmethod
    def valid_admin_key(value):
        # Bearer credentials must be printable ASCII without whitespace.
        # Never silently modify a configured credential.
        return len(value) >= 32 and all(33 <= ord(c) <= 126 for c in value)

    def ready(self):
        keys=(self.read_key,self.live_key,self.write_key,self.rate_secret)
        u=urlsplit(self.url)
        return bool(u.scheme=='https' and u.hostname and not u.username and not u.password and self.token and all(len(x)>=32 for x in keys) and len(set(keys))==4)
