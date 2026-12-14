from typing import Annotated, Literal
from uuid import UUID
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, HttpUrl, model_validator

ID=Annotated[str,StringConstraints(pattern=r'^[A-Za-z0-9:_-]{1,128}$')]
Label=Annotated[str,StringConstraints(strip_whitespace=True,min_length=1,max_length=160)]
Version=Annotated[str,StringConstraints(pattern=r'^\d{1,5}\.\d{1,5}\.\d{1,5}$')]
Engine=Literal['yt-dlp','pytubefix','ferrous-ytm','offline','other']

class Model(BaseModel):
    model_config=ConfigDict(extra='forbid')

class Consent(Model):
    analytics: bool=False
    live_listening: bool=False
    @model_validator(mode='after')
    def valid(self):
        if self.live_listening and not self.analytics: raise ValueError('Live listening requires analytics consent')
        return self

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
    minimum_app_version: Version='1.21.0'
    maximum_app_version: Version|None=None
    @model_validator(mode='after')
    def valid(self):
        if self.ends_at<=self.starts_at or self.ends_at-self.starts_at>366*86400: raise ValueError('Invalid announcement window')
        if self.action_url and (self.action_url.scheme!='https' or self.action_url.username or self.action_url.password): raise ValueError('HTTPS action URL required')
        if self.image_url:
            u=self.image_url
            host=u.host or ''
            if u.scheme!='https' or u.username or u.password or u.port not in (None,443) or not (host=='i.scdn.co' or host.endswith('.public.blob.vercel-storage.com')):
                raise ValueError('Use approved HTTPS campaign artwork hosting')
        if self.maximum_app_version and tuple(map(int,self.minimum_app_version.split('.')))>tuple(map(int,self.maximum_app_version.split('.'))):
            raise ValueError('Invalid campaign version range')
        return self

class RemoteConfig(Model):
    minimum_version: Version='1.21.0'
    latest_version: Version='1.21.0'
    update_url: HttpUrl|None=None
    maintenance_message: Annotated[str,StringConstraints(max_length=500)]=''
    features: dict[ID,bool]=Field(default_factory=dict,max_length=50)
    @model_validator(mode='after')
    def valid(self):
        if tuple(map(int,self.minimum_version.split('.')))>tuple(map(int,self.latest_version.split('.'))): raise ValueError('Minimum exceeds latest version')
        if self.update_url and (self.update_url.scheme!='https' or self.update_url.username or self.update_url.password): raise ValueError('HTTPS update URL required')
        return self
