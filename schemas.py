from datetime import datetime
from pydantic import BaseModel, Field
from typing import Literal

class AuthExchange(BaseModel):
    init_data: str

class PromiseCreate(BaseModel):
    type: Literal["personal", "person"]
    title: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=5000)
    deadline: datetime
    promisee_id: str | None = None

class PromiseAction(BaseModel):
    note: str = Field(default="", max_length=2000)
    version: int | None = None

class CounterAction(BaseModel):
    deadline: datetime
    note: str = Field(default="", max_length=2000)
    version: int | None = None

class RenegotiateAction(BaseModel):
    deadline: datetime
    note: str = Field(default="", max_length=2000)
    version: int | None = None
