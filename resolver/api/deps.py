"""Shared API dependencies: the signed-in user, case visibility and request schemas."""
from typing import Literal

from fastapi import Depends, HTTPException
from pydantic import BaseModel, Field, field_validator

from resolver import access, auth, db

User = Depends(auth.current_user)


def visible_knowledge(user: dict, row: dict) -> bool:
    """Knowledge derived from a case (resolved-case summaries, lessons from feedback) quotes that case, so a
    requester only sees it for cases they may view. Policies, docs, past bugs and PRDs are organisation-wide."""
    return access.user_may_see_knowledge(user, row)


def visible_case(case_id: int, user: dict) -> dict:
    case = db.get_case(case_id)
    if not case:
        raise HTTPException(404, "case not found")
    if not auth.can_view_case(user, case):
        raise HTTPException(403, "not allowed to view this case")
    return case


class TextIn(BaseModel):
    text: str = Field(min_length=1, max_length=20_000)

    @field_validator("text")
    @classmethod
    def not_blank(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("text must not be blank")
        return v.strip()


class MessageIn(TextIn):
    version: str = Field(default="", max_length=64)   # the answer to confirm that the page showed, if any (see ConfirmIn)


class OptionalTextIn(BaseModel):
    text: str = Field(default="", max_length=5_000)


class ConfirmIn(OptionalTextIn):
    version: str = Field(default="", max_length=64)   # which answer the page showed: an older one cannot confirm a newer one


class DecisionIn(BaseModel):
    decision: Literal["approved", "rejected"]
    comment: str = Field(default="", max_length=5_000)


class ConflictIn(BaseModel):
    outcome: Literal["keep_existing", "accept_new", "custom"]
    statement: str = Field(default="", max_length=5_000)
    comment: str = Field(default="", max_length=5_000)


class DecisionConfirmIn(BaseModel):
    accept: bool
    statement: str | None = Field(default=None, max_length=20_000)  # the text the person saw when they answered
    comment: str = Field(default="", max_length=5_000)


class DuplicateIn(BaseModel):
    other: int
    different: bool
    comment: str = Field(default="", max_length=2_000)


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
