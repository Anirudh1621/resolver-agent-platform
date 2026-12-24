"""Shared API dependencies: the signed-in user, case visibility and request schemas."""
from typing import Literal

from fastapi import Depends, HTTPException
from pydantic import BaseModel, Field

from resolver import auth, db

User = Depends(auth.current_user)


def visible_case(case_id: int, user: dict) -> dict:
    case = db.get_case(case_id)
    if not case:
        raise HTTPException(404, "case not found")
    if not auth.can_view_case(user, case):
        raise HTTPException(403, "not allowed to view this case")
    return case


class TextIn(BaseModel):
    text: str = Field(min_length=1, max_length=20_000)


class OptionalTextIn(BaseModel):
    text: str = Field(default="", max_length=5_000)


class DecisionIn(BaseModel):
    decision: Literal["approved", "rejected"]
    comment: str = Field(default="", max_length=5_000)


class ConflictIn(BaseModel):
    outcome: Literal["keep_existing", "accept_new", "custom"]
    statement: str = Field(default="", max_length=5_000)
    comment: str = Field(default="", max_length=5_000)


class TicketIn(BaseModel):
    status: Literal["todo", "in_progress", "blocked", "done", "wont_do"]
    blocked_reason: str = Field(default="", max_length=2_000)
    comment: str = Field(default="", max_length=5_000)


class FeedbackIn(BaseModel):
    target: Literal["classification", "response", "resolution"]
    verdict: Literal["correct", "incorrect"]
    correction: str = Field(default="", max_length=100)
    comment: str = Field(default="", max_length=5_000)


class FaultIn(BaseModel):
    name: str = Field(max_length=64)
    enabled: bool


class ModelIn(BaseModel):
    model: str = Field(min_length=1, max_length=120)
