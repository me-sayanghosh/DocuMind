import uuid
from datetime import datetime
from typing import List, Optional

from pydantic import BaseModel, ConfigDict, Field


class ConversationCreate(BaseModel):
    # DB column is VARCHAR(255): longer titles would fail with a 500 on Postgres
    title: Optional[str] = Field(default="New Chat", max_length=255)
    doc_ids: Optional[List[uuid.UUID]] = None


class ConversationUpdate(BaseModel):
    title: Optional[str] = Field(default=None, min_length=1, max_length=255)
    doc_scope: Optional[List[uuid.UUID]] = None


class ConversationRead(BaseModel):
    id: uuid.UUID
    workspace_id: uuid.UUID
    title: str
    doc_scope: Optional[List[str]] = None
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)
