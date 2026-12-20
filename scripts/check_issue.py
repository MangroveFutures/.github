#!/usr/bin/env python3
"""Check an issue body against the ORG-0006 work-item standard.

The spec is the issue forms in ``org-dotgithub/ISSUE_TEMPLATE/*.yml`` (in MangroveFutures/home) or
``ISSUE_TEMPLATE/*.yml`` (in the synced MangroveFutures/.github). Nothing here restates the
standard: each form field's ``label`` is the ``### `` heading the checker looks for, and
``validations.required`` says whether it must be filled. GitHub renders a form-created issue in
exactly that shape (``### <label>`` then the answer, or ``_No response_``), and agents write the
same headings, so one checker reads both.

Three rules cannot be written in GitHub's form schema, so they live here, and only here:

1. "Context and links" must contain at least one link (a URL, a Markdown link, or a GitHub
   reference such as ``#12`` or ``owner/repo#12``), per home ``principles.md`` §1.
2. Task: "Decision records this relies on" is required when "Where to look" touches
   ``migrations/``, ``models.py`` or a dependency file (epoch RFC-0005 §4), unless the body already
   cites a decision record (``ADR-0038``, ``ORG-0006``, ``RFC-0005``) somewhere else.
3. Bet: "Predictions and measures" is required when the issue is labelled ``pdsa`` (ORG-0006).
4. Task and bet labelled ``ready``: the body links a PRD or spec (a ``docs/spec/...`` path, or a link
   whose text or address says PRD or spec), or gives a short plan (a ``Plan:`` line of five words or more; the check only catches a missing plan, not a poor one), or
   says ``PRD: none needed: <reason>`` (ORG-0036 as amended 11 Dec 2026, small now and big planned; home#2338).
6. Task labelled ``ready``: "Decisions and rules this relies on or works around" is filled in or says
   ``none: <reason>``; each ORG decision record it names is read (``decisions/``) and ``ready`` fails when
   the record's ``status`` is superseded; a past ``review_by`` only warns, naming the days overdue (home#3320; Definition of Ready plus the
   ADR lifecycle). An item created before 17 Dec 2026 only warns (no retrofit).
5. Task and bet labelled ``ready``: the body has one valid ``next:`` line or "Next" section
   (``scripts/next_field.py``; handbook/reference/next-field.md; home#1518), so the dispatcher can act on it.
6. Task and bet labelled ``ready``: a ``runs-on:`` field (``scripts/runs_on.py``; handbook/reference/runs-on.md). Warn-only
   here; ``scripts/tracker/pickup.py`` refuses an item without it.

Which form applies, in order: a ``<!-- form: NAME -->`` marker in the body; a label a form adds
(``bug``, ``decision``, ``bet``); the GitHub issue type ``Epic`` means "not checked" (ORG-0006 has no
epic form); the headings present (the form whose own headings appear); the issue type ``Bug``;
otherwise ``task``.

Usage:
    check_issue.py --body-file body.md [--label bug] [--issue-type Task] [--type decision] [--json]
    echo "$BODY" | check_issue.py --body-file -

Exit codes: 0 meets the standard (or is not checked), 1 does not, 2 usage error.
Standard library plus PyYAML only.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import date, datetime
from dataclasses import dataclass, field
from pathlib import Path

import yaml

import next_field
try:  # Lifecycle v1 (home#2403). Optional: the copy synced into .github lacks it until the sync workflow lists it.
    import stage_comments
except ImportError:  # pragma: no cover
    stage_comments = None
try:  # runs-on (home#3118, home#3158). Optional: the copy synced into .github lacks it until the sync workflow lists it.
    import runs_on
except ImportError:  # pragma: no cover
    runs_on = None
from capture_check import CAPTURE_TEMPLATE, capture_gaps  # noqa: F401  (re-exported for tests and callers)

NO_RESPONSE = "_no response_"
SKIPPED_ISSUE_TYPES = {"epic"}
ISSUE_TYPE_TO_FORM = {"bug": "bug"}
DEFAULT_FORM = "task"
SKILL_HINT = (
    "How to write it: the work-item-writing skill (MangroveFutures/home "
    ".claude/skills/work-item-writing/SKILL.md)."
)

# Conditional rules (see module docstring). Paths that mean "touches schema or dependencies".
SCHEMA_OR_DEPS = re.compile(
    r"(migrations/|models\.py|pyproject\.toml|requirements[\w.-]*\.txt|package\.json|uv\.lock|"
    r"poetry\.lock|package-lock\.json|pnpm-lock\.yaml)",
    re.IGNORECASE,
)
LINK = re.compile(
    r"(https?://\S+"  # a URL (Markdown links contain one too)
    r"|(?<![\w/])[\w.-]+/[\w.-]+#\d+"  # owner/repo#12
    r"|(?<![\w&/])#\d+\b)",  # #12 (GitHub autolinks it)
)
PRD_LINK = re.compile(  # a spec path (docs/spec/x.md, docs/programme/spec/feature-x.md), a PRD or spec link, or "PRD: <ref>"
    r"(?:^|[\s(`/])docs/(?:[\w.-]+/)*spec/[\w./-]+\.md"
    r"|\[[^\]]*\b(?:PRD|spec)\b[^\]]*\]\([^)]+\)"
    r"|https?://\S*/(?:spec|specs|prd)(?:/|-|\.)\S*"
    r"|^\s*PRD:\s*(?!none needed)(?:[\w.-]+/[\w.-]+|[\w.-]+)?#\d+"
    r"|^\s*PRD:\s*https?://\S+",
    re.IGNORECASE | re.MULTILINE,
)
ECRS_LINE = re.compile(r"^\s*ECRS:\s*(eliminate|combine\s+\S*#\d+|keep:\s*\S+)", re.IGNORECASE | re.MULTILINE)  # ORG-0052; warn-only
PLAN_LINE = re.compile(r"^\s*Plan:[ \t]*(\S+(?:[ \t]+\S+){4,})", re.IGNORECASE | re.MULTILINE)  # a short plan (Rosie, 11 Dec 2026)
PRD_NONE = re.compile(r"PRD:[ \t]*none needed:[ \t]*(\S+(?:[ \t]+\S+){2,})", re.IGNORECASE)
DASHES = "\u2010\u2011\u2012\u2013\u2014\u2212"  # hyphen look-alikes, including the non-breaking hyphen (Feynman item 16)
DECISION_REF = re.compile(rf"\b(ADR|ORG|RFC)[-{DASHES}]?\s?\d{{1,4}}\b", re.IGNORECASE)
# Rule 6 (home#3320). The field id is `adr`; its heading was "Decision records this relies on" until 17 Dec 2026.
RELIES_ON_OLD_LABEL = "decision records this relies on"
RELIES_ON_NONE = re.compile(r"^\s*none\s*:\s*\S+(?:\s+\S+){2,}", re.IGNORECASE)  # a reason of three words or more (item 18)
# The explicit escape for a deliberate reference to a record that is superseded, withdrawn or similar (item 17).
RELIES_ON_ESCAPE = re.compile(
    rf"relies-on-superseded:\s*((?:ADR|ORG|RFC)[-{DASHES}]?\s?\d{{1,4}})\s+because\s+(\S+(?:\s+\S+){{2,}})", re.IGNORECASE
)
DEAD_STATUSES = ("superseded", "withdrawn", "rejected", "deprecated")
RETROFIT_BEFORE = date(2026, 12, 17)  # items created earlier only warn: no retrofit
FRONT_MATTER = re.compile(r"\A---[ \t]*\r?\n(.*?)\r?\n---[ \t]*(?:\r?\n|\Z)", re.DOTALL)
MARKER = re.compile(r"<!--\s*form:\s*([\w-]+)\s*-->", re.IGNORECASE)
HEADING = re.compile(r"^ {0,3}(#{1,3})\s+(.*?)\s*#*\s*$")
FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})")
RULE = re.compile(r"^ {0,3}([-*_])( *\1){2,} *$")  # a thematic break, e.g. --- before a footer
COMMENT = re.compile(r"<!--.*?-->", re.DOTALL)


def default_forms_dir() -> Path:
    here = Path(__file__).resolve().parent
    for candidate in (here.parent / "org-dotgithub" / "ISSUE_TEMPLATE", here.parent / "ISSUE_TEMPLATE"):
        if candidate.is_dir():
            return candidate
    raise FileNotFoundError(
        "No ISSUE_TEMPLATE directory found next to this script; pass --forms-dir."
    )


@dataclass
class Field:
    id: str
    label: str
    required: bool
    description: str = ""


@dataclass
class Form:
    name: str
    labels: list[str]
    fields: list[Field]

    def field(self, field_id: str) -> Field | None:
        return next((f for f in self.fields if f.id == field_id), None)


@dataclass
class Problem:
    heading: str
    reason: str
    way_out: str

    def text(self) -> str:
        return f"`### {self.heading}`: {self.reason} {self.way_out}"


@dataclass
class Result:
    form: str | None
    how_found: str
    problems: list[Problem] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)  # advisory; never fails the check

    @property
    def checked(self) -> bool:
        return self.form is not None

    @property
    def ok(self) -> bool:
        return not self.problems

    def report(self) -> str:
        if not self.checked:
            return f"Not checked: {self.how_found}."
        warn = "".join("\nWarning: " + w for w in self.warnings)
        if self.ok:
            return f"Meets the {self.form} standard ({self.how_found})." + warn
        lines = [f"Does not meet the {self.form} standard ({self.how_found}). Missing or empty:"]
        lines += [f"- {p.text()}" for p in self.problems]
        lines.append(SKILL_HINT)
        return "\n".join(lines)

    def as_dict(self) -> dict:
        return {
            "form": self.form,
            "how_found": self.how_found,
            "checked": self.checked,
            "ok": self.ok,
            "problems": [p.__dict__ for p in self.problems],
            "warnings": list(self.warnings),
        }


# Files in the forms folder that are not part of the standard. `config` is GitHub's chooser settings.
# `capture` is the free-capture form (home #426): it adds the `needs-grooming` label, so reading it as a
# standard would make choose_form() match every needs-grooming issue to it and stop checking groomed ones.
NOT_STANDARDS = {"config", "capture", "request"}


def load_forms(forms_dir: Path) -> dict[str, Form]:
    forms: dict[str, Form] = {}
    for path in sorted(forms_dir.glob("*.y*ml")):
        if path.stem in NOT_STANDARDS:
            continue
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        fields = []
        for element in data.get("body", []):
            if element.get("type") == "markdown" or "id" not in element:
                continue
            attrs = element.get("attributes", {})
            fields.append(
                Field(
                    id=element["id"],
                    label=str(attrs.get("label", "")).strip(),
                    required=bool((element.get("validations") or {}).get("required", False)),
                    description=str(attrs.get("description", "")).strip(),
                )
            )
        labels = data.get("labels") or []
        if isinstance(labels, str):
            labels = [s.strip() for s in labels.split(",") if s.strip()]
        forms[path.stem] = Form(name=path.stem, labels=list(labels), fields=fields)
    if not forms:
        raise FileNotFoundError(f"No issue forms found in {forms_dir}")
    return forms


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().rstrip(":").strip().casefold()


def parse_sections(body: str) -> dict[str, str]:
    """Map each level-1 to level-3 heading (normalised) to the text under it.

    A section runs to the next heading of level 1-3, or to a thematic break (``---``), which is how
    agent bodies separate a "Generated by" footer. Headings inside fenced code blocks are text.
    If a heading appears twice, the first one wins (that is the one GitHub's form wrote).
    """
    sections: dict[str, str] = {}
    current: str | None = None
    buffer: list[str] = []
    fence: str | None = None
    for line in (body or "").replace("\r\n", "\n").split("\n"):
        fence_match = FENCE.match(line)
        if fence_match:
            marker = fence_match.group(1)[0]
            if fence is None:
                fence = marker
            elif fence == marker:
                fence = None
        outside = not (fence or fence_match)
        heading = HEADING.match(line) if outside else None
        if outside and RULE.match(line) and current is not None:
            if current not in sections:
                sections[current] = "\n".join(buffer)
            current, buffer = None, []
            continue
        if heading:
            if current is not None and current not in sections:
                sections[current] = "\n".join(buffer)
            current, buffer = _norm(heading.group(2)), []
        elif current is not None:
            buffer.append(line)
    if current is not None and current not in sections:
        sections[current] = "\n".join(buffer)
    return sections


def is_empty(content: str | None) -> bool:
    if content is None:
        return True
    text = COMMENT.sub("", content).strip()
    return not text or text.casefold() == NO_RESPONSE


def has_link(content: str) -> bool:
    return bool(LINK.search(COMMENT.sub("", content)))


def choose_form(
    body: str,
    labels: list[str],
    issue_type: str | None,
    forms: dict[str, Form],
    sections: dict[str, str],
) -> tuple[str | None, str]:
    marker = MARKER.search(body or "")
    if marker and marker.group(1).lower() in forms:
        return marker.group(1).lower(), f"marker <!-- form: {marker.group(1).lower()} -->"
    lowered = {label.casefold() for label in labels}
    for name, form in forms.items():
        if any(label.casefold() in lowered for label in form.labels):
            return name, f"label `{next(l for l in form.labels if l.casefold() in lowered)}`"
    itype = (issue_type or "").strip().casefold()
    if itype in SKIPPED_ISSUE_TYPES:
        return None, f"issue type {issue_type} is a container; ORG-0006 has no form for it"
    # Headings that belong to exactly one form identify it.
    owners: dict[str, set[str]] = {}
    for name, form in forms.items():
        for f in form.fields:
            owners.setdefault(_norm(f.label), set()).add(name)
    scores = {name: 0 for name in forms}
    for heading in sections:
        if len(owners.get(heading, ())) == 1:
            scores[next(iter(owners[heading]))] += 1
    best = max(scores.values(), default=0)
    leaders = [name for name, score in scores.items() if score == best]
    if best > 0 and len(leaders) == 1:
        return leaders[0], "its headings"
    if itype in ISSUE_TYPE_TO_FORM and ISSUE_TYPE_TO_FORM[itype] in forms:
        return ISSUE_TYPE_TO_FORM[itype], f"issue type {issue_type}"
    return DEFAULT_FORM, "default"


def default_decisions_dir() -> Path | None:
    d = Path(__file__).resolve().parent.parent / "decisions"
    return d if d.is_dir() else None


def _as_date(value) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    m = re.match(r"\s*(\d{4}-\d{2}-\d{2})", str(value or ""))
    return date.fromisoformat(m.group(1)) if m else None


def _rid(text: str) -> str:
    kind = re.match(r"[A-Za-z]+", text).group(0).upper()
    number = re.search(r"\d+", text).group(0)
    return f"{kind}-{number.zfill(4)}"


def record_problems(text: str, decisions_dir: Path | None, today: date) -> tuple[list[str], list[str], list[str]]:
    """Read each decision record the text names. Returns (reasons to fail, ids not readable here, warnings).

    Fails when a record is superseded, withdrawn, rejected or deprecated, or has `superseded_by` set, unless the field
    carries `relies-on-superseded: ORG-nnnn because <reason>` (then it is a warning that names the reason). Warns when
    the status says only part is superseded, when the front matter is missing or will not parse (never a crash), when
    one number belongs to several files, and when review_by is past (ORG-0062: a new control starts at tightened, not
    as a hard block; 28 of 51 records were overdue on 17 Dec 2026).
    """
    bad: list[str] = []
    notes: list[str] = []
    unread: list[str] = []
    seen: set[str] = set()
    escapes = {_rid(m.group(1)): m.group(2) for m in RELIES_ON_ESCAPE.finditer(text)}
    for m in DECISION_REF.finditer(text):
        rid = _rid(m.group(0))
        kind = rid.split("-")[0]
        if rid in seen:
            continue
        seen.add(rid)
        found = sorted(decisions_dir.glob(f"{rid}-*.md")) if (kind == "ORG" and decisions_dir) else []
        if not found:
            unread.append(rid)
            continue
        if len(found) > 1:
            notes.append(f"{rid} belongs to {len(found)} files ({', '.join(f.name for f in found)}); every one is checked, renumber one")
        for path in found:
            try:
                raw = path.read_bytes().decode("utf-8-sig")
            except (OSError, UnicodeDecodeError):
                notes.append(f"could not read {path.name}; check {rid} by hand")
                continue
            fm = FRONT_MATTER.match(raw)
            if not fm:
                notes.append(f"{rid} ({path.name}) has no readable front matter, so its status is unknown; check it by hand")
                continue
            try:
                data = yaml.safe_load(fm.group(1))
            except yaml.YAMLError:
                notes.append(f"could not parse the front matter of {rid} ({path.name}); check its status by hand")
                continue
            if not isinstance(data, dict):
                notes.append(f"could not parse the front matter of {rid} ({path.name}); check its status by hand")
                continue
            status = str(data.get("status") or "").strip()
            review_by = _as_date(data.get("review_by"))
            replaced_by = str(data.get("superseded_by") or "").strip()
            dead = next((d for d in DEAD_STATUSES if status.casefold().startswith(d)), None) or ("superseded" if replaced_by else None)
            if dead:
                by = f" by {replaced_by}" if replaced_by else ""
                why = f"{rid} is {dead}{by} ({path.name}); rely on its replacement, or write `relies-on-superseded: {rid} because <reason>`"
                if rid in escapes:
                    notes.append(f"{rid} is {dead} and the field says why it is still relied on: {escapes[rid]}")
                else:
                    bad.append(why)
            elif "superseded" in status.casefold():
                notes.append(f"{rid} is only partly superseded ({status}); check the section you rely on ({path.name})")
            elif review_by and review_by < today:
                notes.append(
                    f"{rid} is past its review_by {review_by.isoformat()}, {(today - review_by).days} day(s) overdue "
                    f"({path.name}); review or amend it (warn-only for now, home#3320)"
                )
    return bad, unread, notes


def _way_out(f: Field) -> str:
    hint = f" ({f.description})" if f.description else ""
    return f"Add a `### {f.label}` section with an answer{hint}."


def check(
    body: str,
    labels: list[str] | None = None,
    issue_type: str | None = None,
    forms: dict[str, Form] | None = None,
    form_name: str | None = None,
    decisions_dir: Path | None = None,
    today: date | None = None,
    created_at: str | None = None,
) -> Result:
    labels = labels or []
    forms = forms if forms is not None else load_forms(default_forms_dir())
    sections = parse_sections(body)
    if form_name:
        if form_name not in forms:
            raise ValueError(f"Unknown form {form_name!r}; known: {', '.join(sorted(forms))}")
        name, how = form_name, "given"
    else:
        name, how = choose_form(body, labels, issue_type, forms, sections)
    result = Result(form=name, how_found=how)
    if name is None:
        return result
    form = forms[name]
    lowered_labels = {label.casefold() for label in labels}

    required_ids = {f.id for f in form.fields if f.required}
    where = form.field("where")
    if name == "task" and form.field("adr") and where:
        touches = SCHEMA_OR_DEPS.search(sections.get(_norm(where.label), "") or "")
        # A decision record cited anywhere in the body satisfies the rule (the point is the citation).
        if touches and not DECISION_REF.search(COMMENT.sub("", body or "")):
            required_ids.add("adr")
    if name == "bet" and form.field("predictions") and "pdsa" in lowered_labels:
        required_ids.add("predictions")

    why_required = {
        "adr": ' Required because "Where to look" touches schema or dependencies (RFC-0005 §4).',
        "predictions": " Required because the issue is labelled `pdsa`.",
    }
    for f in form.fields:
        if f.id not in required_ids:
            continue
        content = sections.get(_norm(f.label))
        because = "" if f.required else why_required.get(f.id, "")
        if content is None:
            result.problems.append(Problem(f.label, "missing." + because, _way_out(f)))
        elif is_empty(content):
            result.problems.append(Problem(f.label, "empty." + because, _way_out(f)))
        elif f.id == "context" and not has_link(content):
            result.problems.append(
                Problem(
                    f.label,
                    "has no link.",
                    "Add at least one link (a URL, or a reference such as #12 or owner/repo#12), "
                    "each with a one-line summary beside it.",
                )
            )
    if name == "task" and "ready" in lowered_labels and form.field("adr"):
        _relies_on_rule(result, form, sections, decisions_dir, today, created_at)
    if name in ("task", "bet") and "ready" in lowered_labels:
        clean = COMMENT.sub("", body or "")
        if not (PRD_LINK.search(clean) or PRD_NONE.search(clean) or PLAN_LINE.search(clean)):
            result.problems.append(Problem(
                "PRD or spec", "missing before `ready` (ORG-0036, amended 11 Dec 2026).",
                "Write a `Plan:` line (what, how, done when; for an app, after the one short brief in the product-phases skill), link the PRD or spec "
                "(for example docs/spec/<name>.md), or write `PRD: none needed: <reason>`."))
        nxt = next_field.parse(body or "")
        if not nxt.ok:
            result.problems.append(Problem(
                "Next", f"{nxt.error} (needed before `ready`, home#1518).",
                "Add one line: `next: now`, `next: scheduled YYYY-MM-DD because <reason>`, "
                "`next: trigger <issue-closed|pr-merged|label|rosie-replied> <arg>` or `next: blocked <owner/repo#N>`."))
        if not ECRS_LINE.search(clean):
            result.warnings.append(
                "no `ECRS:` line (warn-only, ORG-0052). Add `ECRS: eliminate | combine #N | keep: <owner>` "
                "under What and why, after the grooming skill's step 2a.")
        if runs_on is not None:
            ro = runs_on.parse(body or "")
            if not ro.ok:  # warn-only here; pick-up refuses it (scripts/tracker/pickup.py)
                result.warnings.append(
                    f"no valid `runs-on:` field ({ro.error}). Add `runs-on: cloud|local|ci|ssh|rosie because <reason>` and what it "
                    "must reach (handbook/reference/runs-on.md); pick-up refuses an item without it.")
            elif ro.runner != "rosie" and not runs_on.tried(body or ""):
                result.warnings.append(
                    "the `### Runs on` section has no `Tried on <date>` line (warn-only, step 10 of the refinement routes): say what "
                    "was tried from the runner and what came back, or `Tried on <date>: nothing to reach beyond the checkout`. "
                    "A line is not proof the try was real.")
    # Work Lifecycle v1 (home#2403): warn-only, and only for an issue that carries a "Lifecycle: v1" block.
    if stage_comments is not None:
        result.warnings.extend(stage_comments.block_warnings(body or ""))
    return result


def _relies_on_rule(
    result: Result,
    form: Form,
    sections: dict[str, str],
    decisions_dir: Path | None,
    today: date | None,
    created_at: str | None,
) -> None:
    f = form.field("adr")
    content = sections.get(_norm(f.label))
    if content is None:
        content = sections.get(RELIES_ON_OLD_LABEL)
    clean = COMMENT.sub("", content).strip() if content is not None else ""
    found: list[Problem] = []
    if not clean or clean.casefold() == NO_RESPONSE:
        found.append(Problem(
            f.label, "missing or empty before `ready` (home#3320).",
            "Name the decision or rule this relies on or goes around (and whether it should be challenged), "
            "or write `none: <reason>`."))
    elif re.match(r"^\s*none\b", clean, re.IGNORECASE) and not RELIES_ON_NONE.match(clean):
        found.append(Problem(f.label, "says `none` without a real reason (three words or more).", "Write `none: <why nothing applies>`."))
    else:
        if not DECISION_REF.search(clean) and not RELIES_ON_NONE.match(clean):
            result.warnings.append(
                "the decisions and rules field names no record id (ORG-nnnn, ADR-nnnn or RFC-nnnn), so its status and review date "
                "could not be checked; name the record, or write `none: <reason>`.")
        decisions_dir = decisions_dir if decisions_dir is not None else default_decisions_dir()
        bad, unread, overdue = record_problems(clean, decisions_dir, today or date.today())
        result.warnings.extend(overdue)
        found.extend(
            Problem(f.label, reason + " (home#3320).", "Update the field, or amend the record first.") for reason in bad
        )
        if unread:
            result.warnings.append(
                f"could not read decision record(s) {', '.join(unread)} here (not in this repo's decisions/); "
                "check their status and review_by by hand.")
    created = _as_date(created_at)
    if found and created and created < RETROFIT_BEFORE:
        result.warnings.extend(f"{p.heading}: {p.reason} (created before 17 Dec 2026, so a warning)" for p in found)
        return
    result.problems.extend(found)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--created-at", help="When the issue was created (YYYY-MM-DD): earlier than 17 Dec 2026 only warns on rule 6.")
    parser.add_argument("--body-file", required=True, help="File with the issue body, or - for stdin.")
    parser.add_argument("--label", action="append", default=[], help="An issue label (repeatable).")
    parser.add_argument("--issue-type", help="The GitHub issue type, e.g. Task, Bug, Epic.")
    parser.add_argument("--type", dest="form", help="Force a form: task, bug, decision or bet.")
    parser.add_argument("--forms-dir", type=Path, help="Directory holding the issue form YAML files.")
    parser.add_argument("--json", action="store_true", help="Print the result as JSON.")
    args = parser.parse_args(argv)
    try:
        body = sys.stdin.read() if args.body_file == "-" else Path(args.body_file).read_text(encoding="utf-8")
        forms = load_forms(args.forms_dir or default_forms_dir())
        result = check(body, args.label, args.issue_type, forms, args.form, created_at=args.created_at)
    except (OSError, ValueError, yaml.YAMLError) as exc:
        print(f"check_issue: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result.as_dict(), indent=2) if args.json else result.report())
    return 0 if result.ok else 1


if __name__ == "__main__":
    sys.exit(main())
