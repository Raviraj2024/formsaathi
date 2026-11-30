from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, field_validator


class CitizenStart(BaseModel):
    name: str = Field(min_length=1, max_length=60)
    language: Literal["hi", "en"] = "hi"

    @field_validator("name")
    @classmethod
    def clean_name(cls, value: str) -> str:
        value = " ".join(value.split())
        if any(ord(c) < 32 for c in value):
            raise ValueError("Invalid name")
        return value


class LanguageUpdate(BaseModel):
    language: Literal["hi", "en"]


class LoginRequest(BaseModel):
    username: str = Field(default="", max_length=80)
    password: str = Field(default="", max_length=200)
    demo: bool = False


class AnswerRequest(BaseModel):
    value: str = Field(max_length=1000)


class QuestionRequest(BaseModel):
    text: str = Field(min_length=1, max_length=1200)
    field_id: int | None = None
    language: Literal["hi", "en"] | None = None


class ConfirmRequest(BaseModel):
    confirmed: bool


class ComplaintCreate(BaseModel):
    form_id: int | None = None
    field_id: int | None = None
    category: Literal["form_confusion", "incorrect_guidance", "technical_issue", "staff_help", "eligibility_dispute", "legal", "fraud", "missing_official_info"]
    description: str = Field(min_length=5, max_length=2000)


class ComplaintUpdate(BaseModel):
    action: Literal["claim", "in_review", "request_clarification", "resolve", "reopen"]
    note: str = Field(default="", max_length=2000)
    response: str = Field(default="", max_length=2000)


class FieldInput(BaseModel):
    id: int | None = None
    original_label: str = Field(min_length=1, max_length=240)
    field_type: Literal["text", "date", "number", "choice", "email", "phone", "identifier", "textarea"] = "text"
    required: bool | None = None
    explanation_hi: str = Field(default="", max_length=1000)
    explanation_en: str = Field(default="", max_length=1000)
    example: str = Field(default="", max_length=500)
    where_to_find: str = Field(default="", max_length=500)
    choices: list[str] = Field(default_factory=list)
    source_page: int | None = Field(default=None, ge=1)
    source_excerpt: str = Field(default="", max_length=1000)
    needs_review: bool = True


class ReviewUpdate(BaseModel):
    title: str = Field(min_length=2, max_length=240)
    purpose_hi: str = Field(default="", max_length=2000)
    purpose_en: str = Field(default="", max_length=2000)
    category: str = Field(default="General", max_length=100)
    supporting_documents: list[str] = Field(default_factory=list)
    fields: list[FieldInput] = Field(min_length=1, max_length=100)


class PublishRequest(BaseModel):
    confirmed: bool


class ExtractedField(BaseModel):
    original_label: str
    field_type: str = "text"
    required: bool | None = None
    explanation_hi: str = ""
    explanation_en: str = ""
    example: str = ""
    where_to_find: str = ""
    choices: list[str] = Field(default_factory=list)
    source_page: int | None = None
    source_excerpt: str = ""
    needs_review: bool = True


class ExtractedForm(BaseModel):
    title: str
    department: str | None = None
    purpose_hi: str = ""
    purpose_en: str = ""
    eligibility: str | None = None
    fees_deadlines: str | None = None
    supporting_documents: list[str] = Field(default_factory=list)
    fields: list[ExtractedField]


class QAResponse(BaseModel):
    answer_text: str
    lang: Literal["hi", "en"]
    referenced_field_id: int | None = None
    source_page: int | None = None
    intent: str
    needs_staff_review: bool = False
