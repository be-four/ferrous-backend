from typing import Annotated, Literal
from ipaddress import ip_address
import unicodedata
from uuid import UUID
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, HttpUrl, SecretStr, model_validator

ID=Annotated[str,StringConstraints(pattern=r'^[A-Za-z0-9:_-]{1,128}$')]
Label=Annotated[str,StringConstraints(strip_whitespace=True,min_length=1,max_length=160)]
Version=Annotated[str,StringConstraints(pattern=r'^\d{1,5}\.\d{1,5}\.\d{1,5}$')]
Engine=Literal['yt-dlp','pytubefix','ferrous-ytm','offline','other']
Provider=Literal['openai','groq','gemini','openrouter']
ModelName=Annotated[str,StringConstraints(strip_whitespace=True,max_length=120,pattern=r'^[A-Za-z0-9_:/.-]*$')]

def public_https(url, label):
    """Validate link syntax without fetching or resolving arbitrary hosts."""
    if not url: return
    host=(url.host or '').rstrip('.').lower().strip('[]')
    if url.scheme!='https' or url.username is not None or url.password is not None or url.port not in (None,443) or not host:
        raise ValueError(f'{label}: public HTTPS URL required')
    try:
        address=ip_address(host)
    except ValueError:
        # Pydantic canonicalizes encoded/numeric IP addresses; reject local
        # names, single labels and known non-public DNS domains. DNS rebinding
        # cannot be ruled out by syntax alone; never fetch these URLs server-side.
        if '.' not in host or host.endswith(('.local','.localhost','.internal','.home','.lan','.test','.invalid','.onion','.arpa')):
            raise ValueError(f'{label}: local/private host prohibited')
    else:
        if not address.is_global or address.is_multicast:
            raise ValueError(f'{label}: local/private host prohibited')


class Model(BaseModel):
    model_config=ConfigDict(extra='forbid')

class Consent(Model):
    analytics: bool=False
    live_listening: bool=False
    @model_validator(mode='after')
    def valid(self):
        if self.live_listening and not self.analytics: raise ValueError('Live listening requires analytics consent')
        return self

class LiveNameConsent(Model):
    enabled: bool
    display_name: Annotated[str,StringConstraints(strip_whitespace=True,min_length=1,max_length=40)]|None=None
    @model_validator(mode='after')
    def valid(self):
        if self.enabled:
            if not self.display_name:
                raise ValueError('A self-chosen display name is required')
            # No invisible controls, bidi overrides, line breaks, or fake
            # layout markup. Names may contain Unicode letters and marks.
            if any(not c.isprintable() or unicodedata.category(c).startswith('C') for c in self.display_name):
                raise ValueError('Display name contains unsupported characters')
        elif self.display_name is not None:
            raise ValueError('Do not send a name when revoking sharing')
        return self

class AvatarPrompt(Model):
    prompt: Annotated[str,StringConstraints(strip_whitespace=True,min_length=1,max_length=240)]
    @model_validator(mode="after")
    def clean(self):
        if any(not c.isprintable() for c in self.prompt): raise ValueError("Prompt contains unsupported characters")
        return self

class ReferralClaim(Model):
    code: Annotated[str,StringConstraints(strip_whitespace=True,min_length=1,max_length=64)]

class Register(Model):
    app_version: Version
    consent: Consent=Field(default_factory=Consent)

class Track(Model):
    track_id: ID
    title: Label
    artist_id: ID
    artist: Label

class Event(Model):
    event_id: UUID
    occurred_at: int=Field(ge=0)
    kind: Literal['app_opened','playback_started','playback_completed','playback_paused','track_skipped','track_liked','playback_progress','playback_error','download_completed']
    track: Track|None=None
    engine: Engine|None=None
    listened_seconds: int=Field(default=0,ge=0,le=60)
    error_code: ID|None=None
    @model_validator(mode='after')
    def valid(self):
        if self.kind in ('playback_started','playback_completed','playback_paused','track_skipped','track_liked','playback_progress') and self.track is None: raise ValueError('Track required')
        if self.kind=='playback_progress' and self.listened_seconds==0: raise ValueError('Positive listened_seconds required')
        if self.kind!='playback_progress' and self.listened_seconds: raise ValueError('Seconds only allowed for progress')
        if self.error_code is not None and self.kind!='playback_error': raise ValueError('Error code only allowed for playback_error')
        return self

class Batch(Model):
    events: list[Event]=Field(min_length=1,max_length=50)

class Heartbeat(Model):
    app_version: Version
    sequence: int=Field(ge=0,le=9007199254740991)
    state: Literal['idle','playing','paused','offline']
    track: Track|None=None
    @model_validator(mode='after')
    def valid(self):
        if self.state=='playing' and not self.track: raise ValueError('Playing requires a track')
        if self.state!='playing' and self.track: raise ValueError('Track only allowed while playing')
        return self

class Announcement(Model):
    title: Annotated[str,StringConstraints(strip_whitespace=True,min_length=1,max_length=100)]
    body: Annotated[str,StringConstraints(strip_whitespace=True,min_length=1,max_length=1000)]
    category: Literal['news','promotion','maintenance','update']='news'
    starts_at: int=Field(ge=0)
    ends_at: int=Field(gt=0)
    priority: int=Field(default=0,ge=0,le=100)
    enabled: bool=True
    action_url: HttpUrl|None=None
    image_url: HttpUrl|None=None
    action_label: Annotated[str,StringConstraints(strip_whitespace=True,min_length=1,max_length=40)]='Learn more'
    placement: Literal['startup','home','both']='both'
    layout: Literal['hero','banner','compact']='hero'
    artwork_fit: Literal['cover','contain']='cover'
    artwork_scale: float=Field(default=1.0,ge=1.0,le=3.0,allow_inf_nan=False)
    artwork_offset_x: float=Field(default=0.0,ge=-1.0,le=1.0,allow_inf_nan=False)
    artwork_offset_y: float=Field(default=0.0,ge=-1.0,le=1.0,allow_inf_nan=False)
    palette: Literal['auto','lavender','copper','glacier','emerald','rose','gold','obsidian']='auto'
    minimum_app_version: Version='1.21.0'
    maximum_app_version: Version|None=None
    @model_validator(mode='after')
    def valid(self):
        if self.ends_at<=self.starts_at or self.ends_at-self.starts_at>366*86400: raise ValueError('Invalid announcement window')
        public_https(self.action_url, 'Action')
        public_https(self.image_url, 'Artwork')
        if self.maximum_app_version and tuple(map(int,self.minimum_app_version.split('.')))>tuple(map(int,self.maximum_app_version.split('.'))):
            raise ValueError('Invalid campaign version range')
        return self

class RemoteConfig(Model):
    minimum_version: Version='1.21.0'
    latest_version: Version='1.21.0'
    update_url: HttpUrl|None=None
    maintenance_enabled: bool=False
    maintenance_title: Annotated[str,StringConstraints(strip_whitespace=True,min_length=1,max_length=100)]='Ferrous is under maintenance'
    maintenance_message: Annotated[str,StringConstraints(max_length=500)]=''
    maintenance_url: HttpUrl|None=None
    assistant_managed: bool=False
    assistant_provider: Provider='openai'
    assistant_model: ModelName=''
    features: dict[ID,bool]=Field(default_factory=dict,max_length=50)
    @model_validator(mode='after')
    def valid(self):
        if tuple(map(int,self.minimum_version.split('.')))>tuple(map(int,self.latest_version.split('.'))): raise ValueError('Minimum exceeds latest version')
        public_https(self.update_url, 'Update')
        public_https(self.maintenance_url, 'Maintenance')
        # Older APKs read the *_enabled flags. Canonical settings win when
        # both are provided; inject aliases only for fields that are present.
        for key in ('downloads','lyrics','announcements'):
            alias=key+'_enabled'
            if key in self.features:
                self.features[alias]=self.features[key]
            elif alias in self.features:
                self.features[key]=self.features[alias]
        if len(self.features)>50:
            raise ValueError('Too many feature flags including compatibility aliases')
        if self.assistant_managed and not self.assistant_model: raise ValueError('Managed Assistant requires a model')
        if self.assistant_model and ('..' in self.assistant_model or self.assistant_model.startswith(('/',':'))):
            raise ValueError('Invalid model identifier')
        if self.assistant_provider=='gemini' and self.assistant_model and not all(c.isalnum() or c in '-_.' for c in self.assistant_model):
            raise ValueError('Gemini model must be a bare model name')
        return self

class AssistantCredential(Model):
    provider: Provider
    api_key: SecretStr
    @model_validator(mode='after')
    def valid(self):
        key=self.api_key.get_secret_value()
        if not 8<=len(key)<=1024 or not key.isascii() or any(ord(c)<33 or ord(c)>126 for c in key):
            raise ValueError('Invalid provider credential')
        return self

class ChatMessage(Model):
    role: Literal['user','assistant']
    content: Annotated[str,StringConstraints(strip_whitespace=True,min_length=1,max_length=4000)]

class AssistantChat(Model):
    messages: list[ChatMessage]=Field(min_length=1,max_length=16)
    max_tokens: int=Field(default=384,ge=1,le=768)
    @model_validator(mode='after')
    def valid(self):
        if sum(len(x.content) for x in self.messages)>12000:
            raise ValueError('Conversation exceeds input budget')
        if self.messages[-1].role!='user':
            raise ValueError('Last message must be from the user')
        return self

class MembershipGrant(Model):
    tier: Annotated[int, Field(strict=True,ge=0,le=5)]

class RoomCreate(Model):
    title: Annotated[str,StringConstraints(strip_whitespace=True,min_length=1,max_length=80)]='Ferrous listening room'
    @model_validator(mode='after')
    def clean(self):
        if any(not c.isprintable() for c in self.title): raise ValueError('Invalid room title')
        return self

class RoomTrack(Model):
    track_id: ID
    title: Label
    artist: Label
    @model_validator(mode='after')
    def clean(self):
        if any(not c.isprintable() for c in self.title+self.artist): raise ValueError('Invalid catalog metadata')
        return self

class RoomQueue(Model):
    queue: list[RoomTrack]=Field(max_length=30)

class RoomSync(Model):
    track_id: ID
    position_ms: Annotated[int,Field(strict=True,ge=0,le=86400000)]
    playing: Annotated[bool,Field(strict=True)]

class MemberVote(Model):
    choice: Literal['playback','discovery','offline','interface','assistant']|None
