"""Small shared response shapes."""
from pydantic import BaseModel


class StatusResponse(BaseModel):
    """Acknowledgement for a fire-and-forget background job."""

    status: str
