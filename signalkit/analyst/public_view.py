"""
signalkit/analyst/public_view.py
================================
The published copy of an audit entry.

The log on disk is the record. The public page and the public API show a copy of
it. That copy holds text Signal or its model wrote, and the offence and region a
visitor asked for, which had to match all or part of a known name. A visitor's own words, a reviewer's name
or reasons, and titles from an open-data portal are left out, including from entries
logged before this rule existed.

It works as an allow list: a part of an entry is shown because it is known to come
from one of those, never because nothing looked wrong with it.

The hashes are left out of every copy. They cover the full record, so with one of
them anyone could check a guess at the words that were left out.
``GET /decisions/verify`` checks the record itself.
"""

from __future__ import annotations

import re

from pydantic import Field

from signalkit.governance.decision_log import DecisionCategory, DecisionEntry

NOT_SHOWN = "Not shown here."
A_REVIEWER = "a named reviewer"
A_DATASET = "a public dataset"

# What the dashboard itself has sent as the question. These are Signal's words.
PAGE_LABELS = {"", "dashboard query", "dashboard comparison", "dashboard multi-step"}

# An answer's input line, as Analyst.ask, .compare and .ask_multi write it. Only the
# question can hold a visitor's own words: a filter value is part of a known name,
# or the query would have matched nothing and never been logged. Known names use only
# these characters, so a line with any other isn't shown.
_VALUE = r"[A-Za-z0-9 &.,()/-]*"
_ANSWER = re.compile(
    rf"(?P<kind>|compare |compound )source='(?P<source>sa|nyc)' question='(?P<question>.*)' "
    rf"(?P<scope>offense='{_VALUE}'(?: region='{_VALUE}')? months=\d{{1,2}}"
    rf"|offenses=\['{_VALUE}'(?:, '{_VALUE}')*\] region='{_VALUE}' months=\d{{1,2}})",
    re.DOTALL,
)
_REVIEW = re.compile(r"Human review of decision d-[0-9a-f]{8}")
# Every release has worded the decision behind an answer this way, and no visitor can
# set it. So it tells Signal's own entries apart when their input line isn't familiar.
_OWN_DECISION = re.compile(r"Returned [A-Za-z -]+\.")
# The ones behind a crime answer. Their data source is always Signal's own wording.
_CRIME_ANSWER = re.compile(
    r"Returned (?:(?:trend analysis|region comparison|borough comparison) to caller via Signal API"
    r"|a multi-step synthesis over linked sub-decisions)\."
)
_TAG = re.compile(
    r"(sa|nyc)-crime|trend-analysis|region-comparison|multi-step|faithfulness-fallback"
    r"|human-review|catalogue-preview|generic-analysis|multi-dataset|sa|nsw|vic|d-[0-9a-f]{8}"
)


class PublicEntry(DecisionEntry):
    """A DecisionEntry with everything Signal didn't write taken out."""

    withheld: list[str] = Field(
        default_factory=list, description="Fields left out of, or cut from, this public copy"
    )


def _cut_short_filters(scope: str) -> str:
    """Part of a name can be a single letter, and six of those can spell a word. So a
    filter with no run of four letters is cut from the line."""
    return re.sub(
        r"'([^']*)'",
        lambda m: m[0] if not m[1] or re.search(r"[A-Za-z]{4}", m[1]) else "'...'",
        scope,
    )


def public_view(entry: DecisionEntry) -> PublicEntry:
    """The copy of ``entry`` that may be published."""
    shown = {**entry.model_dump(), "entry_hash": None, "prev_hash": None}
    withheld: list[str] = []

    def withhold(field: str, instead) -> None:
        if shown.get(field) and field not in withheld:
            shown[field] = instead
            withheld.append(field)

    answer = _ANSWER.fullmatch(entry.input_summary)
    if answer:
        scope = _cut_short_filters(answer["scope"])
        shown["input_summary"] = f"{answer['kind']}source='{answer['source']}' {scope}"
        if scope != answer["scope"]:
            withheld.append("input_summary")
            withhold("model_output_summary", NOT_SHOWN)  # the answer repeats the filter
        if answer["question"] not in PAGE_LABELS:
            withheld.append("question")
            # The model was given the question, so anything it wrote can repeat it. A
            # note about a rejected answer quotes the figures the model gave.
            withhold("notes", NOT_SHOWN)
            if entry.model_provider:
                withhold("model_output_summary", NOT_SHOWN)
    elif entry.decision_category == DecisionCategory.review and _REVIEW.fullmatch(
        entry.input_summary
    ):
        shown["model_output_summary"] = entry.decision_made
        if entry.model_output_summary != entry.decision_made:
            withheld.append("model_output_summary")
        withhold("notes", NOT_SHOWN)
        withhold("data_sources", [A_DATASET])
    else:
        for field in ("input_summary", "model_output_summary", "notes"):
            withhold(field, NOT_SHOWN)
        if not _CRIME_ANSWER.fullmatch(entry.decision_made):
            withhold("data_sources", [A_DATASET])
        if not _OWN_DECISION.fullmatch(entry.decision_made):
            # Not something Signal is known to write, so only the bare facts are shown.
            for field in (
                "use_case", "decision_made", "legislative_basis", "agency", "tenant_id",
                "model_name", "model_version", "model_provider",
            ):
                withhold(field, NOT_SHOWN)

    withhold("human_reviewer", A_REVIEWER)
    withhold("override_reason", NOT_SHOWN)
    withhold("officer_id", NOT_SHOWN)
    tags = [t for t in entry.tags if _TAG.fullmatch(t)]
    if tags != entry.tags:
        shown["tags"] = tags
        withheld.append("tags")

    return PublicEntry(**shown, withheld=withheld)
