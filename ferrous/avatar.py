"""Server-side image generation. Provider credentials never leave the backend."""
import asyncio
import logging
import os
from urllib.parse import quote

import httpx
from fastapi import HTTPException

ENDPOINT = 'https://gen.pollinations.ai/image/'
MODEL = 'black-forest-labs/flux.1-schnell'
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

async def request_avatar(prompt, key):
    # Prefix keeps the path segment from ever being '.' or '..'; percent encode
    # all user punctuation, including slash, anchor, query and percent.
    encoded = quote('Square profile avatar, '+prompt, safe='')
    url = ENDPOINT+encoded
    headers={'Authorization':'Bearer '+key,'Accept':'image/jpeg, image/png, image/webp',
             'Accept-Encoding':'identity'}
    try:
        async with asyncio.timeout(35), httpx.AsyncClient(
                timeout=httpx.Timeout(30,connect=5),follow_redirects=False,trust_env=False) as client:
            async with client.stream('GET',url,params={'model':MODEL,'width':'512','height':'512'},
                                     headers=headers) as response:
                if response.status_code in (400,422):
                    raise HTTPException(400,'Image provider rejected this prompt')
                if response.status_code in (402,429,503):
                    raise HTTPException(503,'Image provider temporarily unavailable',
                                        headers={'Retry-After':'60'})
                if response.status_code!=200 or response.headers.get('x-error-type'):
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
    except (httpx.HTTPError,TimeoutError,ValueError,UnicodeError):
        # Do not attach upstream exception strings or cause, since they may
        # include a private prompt, upstream URL or credential.
        raise HTTPException(502,'Image provider unavailable') from None
