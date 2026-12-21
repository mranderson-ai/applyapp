"""Pydantic shapes: queue rows, model structured output, and document block kinds.

Each LLM step is asked to return JSON matching these models (`with_structured_output`),
whichever provider that step uses. That keeps analyze / write / critique / format
from emitting free-form prose we cannot write into a Doc or .docx. `JobRow` stores
0-based column indexes so later writes hit the headers ingest discovered. The
Sheet and jobs.xlsx share that mapping.
"""

import json
import re
from typing import Literal

from pydantic import BaseModel, Field, field_validator

# A sentence the model filed under gaps, but which says the candidate meets or beats the ask.
_MATCH_CLAIM = re.compile(
    r"\b(?:this is a match|valid match|strong match|clear match|direct match|is a match|"
    r"meets or exceeds|meets the requirement|exceeds the requirement|exceeds this requirement)\b",
    re.IGNORECASE,
)
# A real miss. If both appear in one line, keep it as a gap.
_GAP_CLAIM = re.compile(
    r"\b(?:not a match|no match|does not match|doesn't match|do not match|is not a match|"
    r"isn't a match|not supported|do not fabricate|don't fabricate|must not invent|"
    r"no evidence|cannot claim|can't claim)\b",
    re.IGNORECASE,
)


class JobRow(BaseModel):
    """One application queue row plus the column indexes used to write back."""

    sheet_row: int
    job_url: str
    company: str = ""
    role: str = ""
    # Full job description pasted by hand when the page cannot be read.
    posting_text: str = ""
    status: str = ""
    processed_at: str = ""
    output_folder_url: str = ""
    error: str = ""
    # Values already written into the Resume and Cover Letter cells.
    resume_doc_url: str = ""
    cover_letter_doc_url: str = ""
    # The Applied column is the human's own record that they submitted this one.
    applied: str = ""
    # Success (first interview): Yes counts, No is a declined interview, TBD is unknown.
    interview: str = ""
    # Step dates. Stored as UTC timestamps in the matching sheet columns.
    date_added: str = ""
    date_completed: str = ""
    date_applied: str = ""
    # Column indexes are None when that header is absent from the Sheet.
    resume_col: int | None = None
    cover_col: int | None = None
    status_col: int | None = None
    error_col: int | None = None
    output_col: int | None = None
    processed_col: int | None = None
    company_col: int | None = None
    role_col: int | None = None
    applied_col: int | None = None
    interview_col: int | None = None
    date_added_col: int | None = None
    date_completed_col: int | None = None
    date_applied_col: int | None = None


class JobAnalysis(BaseModel):
    """Posting vs seeds. `gaps_do_not_fabricate` is only what the seeds do not support."""

    company: str
    role_title: str
    must_have_skills: list[str] = Field(default_factory=list)
    nice_to_have: list[str] = Field(default_factory=list)
    keywords_for_ats: list[str] = Field(default_factory=list)
    overlap_with_seeds: list[str] = Field(
        default_factory=list,
        description=(
            "Posting requirements the candidate meets or exceeds, each with the supporting fact. "
            "More years, a larger deal, or a broader role than the posting asks is a match, not a gap."
        ),
    )
    gaps_do_not_fabricate: list[str] = Field(
        default_factory=list,
        description=(
            "Posting requirements with no support in accomplishments or prior resumes. "
            "These must not be invented. Never put a met or exceeded requirement here."
        ),
    )
    posting_tone: str = ""
    summary: str = ""


def reads_as_match(text: str) -> bool:
    """True when a fit line says the candidate meets or exceeds the ask."""
    if _GAP_CLAIM.search(text):
        return False
    return _MATCH_CLAIM.search(text) is not None


def rehome_match_gaps(analysis: dict) -> dict:
    """Move self-described matches out of the gap list and into overlap.

    The review page prints `gaps_do_not_fabricate` under "Gaps, do not fabricate".
    A line that says the requirement is met is overlap, even if the model filed it as a gap.
    """
    gaps = [item for item in _fit_lines(analysis.get("gaps_do_not_fabricate")) if item]
    overlap = [item for item in _fit_lines(analysis.get("overlap_with_seeds")) if item]
    seen = {item.casefold() for item in overlap}
    kept: list[str] = []
    moved: list[str] = []
    for item in gaps:
        if not reads_as_match(item):
            kept.append(item)
            continue
        if item.casefold() not in seen:
            moved.append(item)
            seen.add(item.casefold())
    if not moved and len(kept) == len(gaps):
        return analysis
    updated = dict(analysis)
    updated["gaps_do_not_fabricate"] = kept
    updated["overlap_with_seeds"] = overlap + moved
    return updated


def _fit_lines(value: object) -> list[str]:
    if not isinstance(value, list):
        return []
    return [str(item).strip() for item in value if str(item).strip()]


class TailoredDocument(BaseModel):
    """Resume or cover letter draft before typesetting."""

    title: str
    full_text: str
    grounded_claims: list[str] = Field(default_factory=list)
    omitted_requirements: list[str] = Field(
        default_factory=list,
        description="Job requirements not supported by accomplishments or prior resumes, left out on purpose.",
    )


class Critique(BaseModel):
    """A 1–10 grade. Only unsupported facts fail a document and send it back to the writer."""

    score: int = Field(
        default=5,
        description="Integer from 1 to 10. 10 is the highest and means an exceptional fit for this posting. Formatting can lower it by one point and does not fail the document.",
    )
    resume_failures: list[str] = Field(
        default_factory=list,
        description='Unsupported facts in the resume. Each item starts with "Resume:". Empty when the resume is accurate.',
    )
    cover_failures: list[str] = Field(
        default_factory=list,
        description='Unsupported facts in the cover letter. Each item starts with "Cover letter:". Empty when the letter is accurate.',
    )
    practice_notes: list[str] = Field(
        default_factory=list,
        description="Formatting or craft notes. Together they account for at most one point. Accuracy failures stay in the failure lists.",
    )
    resume_pass: bool = True
    cover_letter_pass: bool = True
    grammar_notes: str = ""
    accuracy_notes: str = ""
    relevance_notes: str = ""
    tone_notes: str = ""
    resume_feedback: str = ""
    cover_letter_feedback: str = ""


# These kinds are the only visual vocabulary Google Docs styling understands.
BlockKind = Literal[
    "name",
    "contact",
    "target_title",
    "section",
    "job_header",
    "meta",
    "paragraph",
    "bullet",
    "spacer",
]


class DocBlock(BaseModel):
    """One paragraph in the typesetter schema. `kind` picks a style in design.py."""

    kind: BlockKind
    text: str = ""


class FormattedDocument(BaseModel):
    blocks: list[DocBlock] = Field(default_factory=list)

    @field_validator("blocks", mode="before")
    @classmethod
    def _blocks_may_arrive_as_json(cls, value: object) -> object:
        """Sonnet 5 sometimes returns the block list as a JSON string."""
        if not isinstance(value, str):
            return value
        parsed = json.loads(value)
        if isinstance(parsed, dict) and "blocks" in parsed:
            return parsed["blocks"]
        return parsed


class JobChatReply(BaseModel):
    """One turn on a completed job. Empty document fields mean leave that file alone."""

    message: str = Field(
        default="",
        description="What to show the applicant. Answer the question, or say what you changed.",
    )
    resume: str = Field(
        default="",
        description="The complete replacement resume. An empty string leaves the resume as it is.",
    )
    cover_letter: str = Field(
        default="",
        description="The complete replacement cover letter. An empty string leaves the letter as it is.",
    )
