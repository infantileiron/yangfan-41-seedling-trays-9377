from pydantic import BaseModel, ConfigDict, Field, FiniteFloat, StringConstraints
from typing import Annotated

from src.constants.workflow import Decision

Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]


class Request(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Login(Request):
    email: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)]
    password: Annotated[str, StringConstraints(min_length=1, max_length=200)]


class Import(Request):
    name: Name
    csv: Annotated[str, StringConstraints(min_length=1, max_length=20_000_000)]


class RunRequest(Request):
    dataset_id: Annotated[str, StringConstraints(min_length=36, max_length=36)]
    label: Name
    parameter: FiniteFloat


class ReviewRequest(Request):
    decision: Decision
    samples: Annotated[list[Annotated[str, StringConstraints(min_length=1, max_length=120)]], Field(max_length=500)]
    note: Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=1000)]


class IssueRequest(Request):
    """单条记录（整盘或一个半盘）的签发承诺。"""

    sample_id: Annotated[str, StringConstraints(min_length=1, max_length=120)]
    plants: int | None = Field(default=None, ge=0, le=512)
    note: Annotated[str | None, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)] = None


class IssueBatchRequest(Request):
    """一次签发多条半盘/整盘记录。"""

    items: Annotated[list[IssueRequest], Field(min_length=1, max_length=500)]
    note: Annotated[str | None, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)] = None
