"""Response schema for signed narration playback tokens."""
from pydantic import BaseModel


class AudioUrlResponse(BaseModel):
    token: str
    expires_at: int
