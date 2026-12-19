from typing import Literal, Optional

from pydantic import BaseModel, Field, field_validator


class ChatRequest(BaseModel):
    message: str
    # no control characters (log injection) and a sane length; the frontend sends uuids / "session_<ts>_<rand>"
    session_id: Optional[str] = Field(default="default_user", max_length=128, pattern=r"^[^\x00-\x1f\x7f]*$")

    @field_validator("session_id", mode="before")
    @classmethod
    def _default_when_blank(cls, value):
        # null / "" would make the history query ignore the session and mix every conversation of the user into the prompt
        return value if isinstance(value, str) and value.strip() else "default_user"


class FeedbackRequest(BaseModel):
    trace_id: str
    value: Literal[0, 1]
    comment: Optional[str] = None
    session_id: Optional[str] = None
