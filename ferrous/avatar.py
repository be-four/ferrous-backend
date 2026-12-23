"""Server-side image generation. Provider credentials never leave the backend."""
import asyncio
import logging
import os
from urllib.parse import quote

import httpx
from fastapi import HTTPException

ENDPOINT = 'https://gen.pollinations.ai/image/'
MODEL = 'black-forest-labs/flux.1-schnell'
CLASSIC = 'https://image.pollinations.ai/prompt/'

class TemporaryAvatarError(HTTPException):
    pass
MAX_BYTES = 2_500_000
# HTTPX logs complete request URLs at INFO; here the user prompt is in the path.
# Suppress URL-level HTTP client logs, including wire-level header debug logs.
logging.getLogger('httpx').setLevel(logging.WARNING)
logging.getLogger('httpcore').setLevel(logging.WARNING)
logging.getLogger('httpcore.connection').setLevel(logging.WARNING)
logging.getLogger('httpcore.http11').setLevel(logging.WARNING)
logging.getLogger('httpcore.http2').setLevel(logging.WARNING)

def configured_key():
    value = os.getenv('POLLINATIONS_API_KEY', '')
    if len(value) < 20 or not value.isascii() or any(not 33 <= ord(c) <= 126 for c in value):
        return None
    return value

def valid_image(kind, data):
    if kind == 'image/jpeg':
        return len(data) >= 4 and data.startswith(b'\xff\xd8\xff') and data.endswith(b'\xff\xd9')
    if kind == 'image/png':
        return len(data) >= 33 and data.startswith(b'\x89PNG\r\n\x1a\n') and data[12:16] == b'IHDR'
    if kind == 'image/webp':
        return (len(data) >= 16 and data[:4] == b'RIFF' and data[8:12] == b'WEBP'
                and int.from_bytes(data[4:8],'little') + 8 == len(data))
    return False

async def _request_avatar(prompt,key,classic=False):
    # Prefix keeps the path segment from ever being '.' or '..'; percent encode
    # all user punctuation, including slash, anchor, query and percent.
    encoded = quote('Square profile avatar, '+prompt, safe='')
    url = (CLASSIC if classic else ENDPOINT)+encoded
    headers={'Accept':'image/jpeg, image/png, image/webp','Accept-Encoding':'identity'}
    params={'width':'512','height':'512'}
    if not classic:
        headers['Authorization']='Bearer '+key
        params['model']=MODEL
    try:
        async with asyncio.timeout(15 if classic else 25), httpx.AsyncClient(
                timeout=httpx.Timeout(12 if classic else 22,connect=5),follow_redirects=False,trust_env=False) as client:
            async with client.stream('GET',url,params=params,
                                     headers=headers) as response:
                if response.headers.get('x-error-type'):
                    raise HTTPException(502,'Image provider rejected response')
                if response.status_code in (400,422):
                    raise HTTPException(400,'Image provider rejected this prompt')
                if response.status_code in (402,429,502,503,504):
                    raise TemporaryAvatarError(503,'Image provider temporarily unavailable',
                                        headers={'Retry-After':'60'})
                if response.status_code!=200:
                    raise HTTPException(502,'Image provider request failed')
                kind=response.headers.get('content-type','').split(';',1)[0].strip().lower()
                declared=response.headers.get('content-length')
                if kind not in ('image/jpeg','image/png','image/webp'):
                    raise HTTPException(502,'Image provider returned an unsupported format')
                if declared is not None and (not declared.isdigit() or int(declared)>MAX_BYTES):
                    raise HTTPException(502,'Image response exceeded limit')
                raw=bytearray()
                async for chunk in response.aiter_bytes(chunk_size=65536):
                    if len(raw)+len(chunk)>MAX_BYTES:
                        raise HTTPException(502,'Image response exceeded limit')
                    raw.extend(chunk)
                data=bytes(raw)
        if not valid_image(kind,data):
            raise HTTPException(502,'Image provider returned invalid image data')
        return kind,data
    except HTTPException:
        raise
    except (httpx.HTTPError,TimeoutError):
        # Do not attach upstream exception strings or cause, since they may
        # include a private prompt, upstream URL or credential.
        raise TemporaryAvatarError(502,'Image provider unavailable',headers={'Retry-After':'60'}) from None
    except (ValueError,UnicodeError):
        raise HTTPException(502,'Image provider unavailable') from None

async def request_avatar(prompt,key):
    return await _request_avatar(prompt,key)

async def generate_avatar(prompt,key,fallback_gate=None):
    """Use at most one documented keyless Classic fallback on availability
    failures. Never retry policy/authorization errors or bad image data."""
    try:
        kind,data=await request_avatar(prompt,key)
        return kind,data,'managed'
    except TemporaryAvatarError:
        try:
            if fallback_gate is not None: await fallback_gate()
            kind,data=await _request_avatar(prompt,None,classic=True)
            return kind,data,'classic'
        except HTTPException as exc:
            if exc.status_code==400:
                raise
            raise HTTPException(503,'Image generation temporarily unavailable',
                                headers={'Retry-After':'60','X-Ferrous-Error':'avatar_temporarily_unavailable'}) from None
