from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StringConstraints

from .strategies import Strategy


class Plan(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["return", "exchange", "cancel", "inquire", "handoff", "clarify"]
    order_id: str | None = None
    item_id: str | None = None
    quantity: int = Field(default=1, ge=1, le=99, strict=True)
    reason: Literal["quality", "change_mind", "unknown"] = "unknown"
    summary: str = Field(default="", max_length=400)
    question: str | None = Field(default=None, max_length=200)

    inquiry_scope: Literal["policy", "order"] | None = None


class CaseMessage(BaseModel):
    body: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]


class CreateRun(BaseModel):
    message: str = Field(min_length=1, max_length=2000)
    order_id: str | None = Field(default=None, max_length=32)
    strategy: Strategy = "multi"
    simulate_timeout: bool = False


class ResumeRun(BaseModel):
    revision: int | None = Field(default=None, ge=1)
    approve: StrictBool | None = None
    approval_token: str | None = Field(default=None, max_length=100)
    message: str | None = Field(default=None, min_length=1, max_length=2000)


class ModelEvaluationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    case_ids: list[str] = Field(min_length=1, max_length=12)
    max_calls: int = Field(default=64, ge=2, le=160, strict=True)
    strategy: Strategy = "multi"
