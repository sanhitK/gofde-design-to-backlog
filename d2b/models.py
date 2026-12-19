"""Typed contracts passed between agents."""
import unicodedata
from typing import Annotated

from pydantic import AfterValidator, BaseModel, ConfigDict, Field


def _no_control_chars(value: str) -> str:
    for ch in value:
        if ch not in "\n\t" and unicodedata.category(ch) in ("Cc", "Cf"):
            raise ValueError("control characters are not allowed")
    return value


Text = Annotated[str, AfterValidator(_no_control_chars)]


class Screen(BaseModel):
    """A design frame as seen by the Scout, reduced to what the Author needs."""
    id: str
    name: str
    page: str
    frame_url: str
    texts: list[str] = Field(default_factory=list)


class Flag(BaseModel):
    """One suspected-injection finding. Never stores the offending text."""
    screen_id: str
    field: str
    reason: str


class SanitizeReport(BaseModel):
    flagged: list[Flag] = Field(default_factory=list)


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Story(_Strict):
    key: Annotated[Text, Field(max_length=40)]
    title: Annotated[Text, Field(max_length=120)]
    as_a: Annotated[Text, Field(max_length=300)]
    i_want: Annotated[Text, Field(max_length=300)]
    so_that: Annotated[Text, Field(max_length=300)]
    acceptance_criteria: list[Annotated[Text, Field(max_length=400)]] = Field(min_length=2)
    screen_ids: list[str] = Field(min_length=1)


class Epic(_Strict):
    key: Annotated[Text, Field(max_length=40)]
    title: Annotated[Text, Field(max_length=120)]
    summary: Annotated[Text, Field(max_length=500)]
    stories: list[Story] = Field(min_length=1)


class BacklogDraft(_Strict):
    epics: list[Epic] = Field(min_length=1)
