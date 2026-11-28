"""Response models for the gateway's public health and root probes."""
from pydantic import BaseModel, ConfigDict


class TtsState(BaseModel):
    provider: str
    configured: bool


class HealthResponse(BaseModel):
    # `model_loaded` is a payload field, not a Pydantic model attribute.
    model_config = ConfigDict(protected_namespaces=())

    status: str
    service: str
    version: str
    environment: str
    database: str
    redis: str
    elasticsearch: str
    model_loaded: bool
    model_path: str
    tts: TtsState


class RootResponse(BaseModel):
    message: str
