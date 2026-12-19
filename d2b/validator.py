"""Validator agent (R-02): deterministic check of the Author's draft. No LLM.

Returns a short list of error strings. An empty list means DONE. The list is capped and terse
because it is the only thing sent back to the Author on a revision (token budget, R-15).
"""
import re
from typing import Any

from pydantic import ValidationError

from d2b.models import BacklogDraft

MAX_ERRORS = 20
DEFAULT_MAX_ISSUES = 30
_GWT = re.compile(r"^\s*given\b.+\bwhen\b.+\bthen\b.+", re.IGNORECASE | re.DOTALL)


def _cap(errors: list[str]) -> list[str]:
    if len(errors) <= MAX_ERRORS:
        return errors
    return errors[: MAX_ERRORS - 1] + [f"... and {len(errors) - MAX_ERRORS + 1} more errors"]


def _schema_errors(exc: ValidationError) -> list[str]:
    return [f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}"[:160] for e in exc.errors()]


def validate(raw: Any, screen_ids: set[str], max_issues: int = DEFAULT_MAX_ISSUES) -> list[str]:
    try:
        draft = BacklogDraft.model_validate(raw)
    except ValidationError as exc:
        return _cap(_schema_errors(exc))

    errors: list[str] = []
    covered: set[str] = set()
    seen_titles: set[str] = set()
    duplicates: set[str] = set()

    def note_title(title: str) -> None:
        key = " ".join(title.lower().split())
        (duplicates if key in seen_titles else seen_titles).add(key)

    total = 0
    for epic in draft.epics:
        total += 1
        note_title(epic.title)
        for story in epic.stories:
            total += 1
            note_title(story.title)
            for i, criterion in enumerate(story.acceptance_criteria, 1):
                if not _GWT.match(criterion):
                    errors.append(f"{story.key}: criterion {i} is not Given/When/Then")
            for sid in story.screen_ids:
                if sid in screen_ids:
                    covered.add(sid)
                else:
                    errors.append(f"{story.key}: unknown screen_id {sid}")

    errors += [f"screen {sid} not covered by any story" for sid in sorted(screen_ids - covered)]
    errors += [f"duplicate title '{t[:40]}'" for t in sorted(duplicates)]
    if total > max_issues:
        errors.append(f"too many issues: {total} > max {max_issues}")
    return _cap(errors)
