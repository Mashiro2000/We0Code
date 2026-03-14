from typing import Optional

from pydantic import BaseModel, Field


class LoopInput(BaseModel):
    session_id: str
    resume_existing: Optional[bool] = Field(default=None)
