from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

ProjectType = Literal["website", "general"]
NonBlank = Annotated[str, Field(pattern=r"\S")]


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class AnalysisRequest(Contract):
    text: str = Field(min_length=1, max_length=10_000)
    mode: Literal["auto", "website", "general"] = "auto"

    @field_validator("text")
    @classmethod
    def require_content(cls, text: str) -> str:
        if not text.strip():
            raise ValueError("Enter a client request.")
        # Evidence must refer to the exact original text.
        return text


class Finding(Contract):
    id: NonBlank
    label: NonBlank
    status: Literal["confirmed", "unclear", "missing"]
    value: NonBlank | None
    reason: NonBlank


class ModelFinding(Finding):
    quotes: list[NonBlank]


class Question(Contract):
    text: NonBlank
    finding_ids: list[NonBlank] = Field(min_length=1)
    priority: Literal["high", "medium", "low"]


class ModelAnalysis(Contract):
    detected_type: ProjectType
    findings: list[ModelFinding]
    questions: list[Question]


class Evidence(Contract):
    quote: NonBlank
    start: int = Field(ge=0)
    end: int = Field(gt=0)

    @model_validator(mode="after")
    def validate_range(self) -> Self:
        if self.end <= self.start:
            raise ValueError("Evidence end must follow its start.")
        return self


class ReviewedFinding(Finding):
    evidence: list[Evidence]


class Readiness(Contract):
    confirmed: int = Field(ge=0, le=6)
    total: Literal[6]
    percent: float = Field(ge=0, le=100)


class ChecklistItem(Contract):
    id: NonBlank
    text: NonBlank
    checked: bool


class Draft(Contract):
    brief: NonBlank
    checklist: list[ChecklistItem]


class AnalysisResponse(Contract):
    detected_type: ProjectType
    effective_type: ProjectType
    findings: list[ReviewedFinding]
    questions: list[Question]
    readiness: Readiness | None
    draft: Draft

    @model_validator(mode="after")
    def validate_readiness_type(self) -> Self:
        if (self.effective_type == "website") != (self.readiness is not None):
            raise ValueError("Only website results require a readiness score.")
        return self


class ErrorResponse(Contract):
    code: str
    message: str
    retry_after_seconds: int | None = Field(default=None, ge=0)
