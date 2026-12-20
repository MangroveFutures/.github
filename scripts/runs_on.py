#!/usr/bin/env python3
"""Read and check the `runs-on:` field on a work item (Rosie, 15 Dec 2026; home#3118, home#3158; handbook/reference/runs-on.md).

Interim starting point (v0.1, 15 Dec 2026), not the finished version; it changes on each pick-up's feedback and each review.

The term is GitHub Actions' `runs-on` (the key that names the runner a job runs on). A groomed item names one runner, with
a one-line reason, and what that runner must reach:

    ### Runs on
    runs-on: cloud because it needs only GitHub and the read-only database connector
    - repos: MangroveFutures/home
    - connectors: Supabase live read-only
    - database: read-only
    - secrets: none

Runners: cloud (a Claude Code cloud session; the default), local (Rosie's laptop), ci (GitHub Actions), ssh (a remote host,
if one is registered), rosie (a step only she can do). One item, one runner, as one Actions job has one `runs-on`: an item
whose parts need different runners is split. The four reach keys are required for every runner except `rosie`; "none" is a
valid answer. Secrets are written by name only: a value that looks like a credential is refused.

Standard library only. Pure functions; no network.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

RUNNERS = ("cloud", "local", "ci", "ssh", "rosie")
REACH_KEYS = ("repos", "connectors", "database", "secrets")
LINE = re.compile(r"^\s*(?:[-*]\s+)?(?:\*\*)?runs-on:(?:\*\*)?\s*(.*?)\s*$", re.MULTILINE)  # lower case only, as `next:`
SECTION = re.compile(r"^ {0,3}#{1,3}\s+Runs on\s*$", re.IGNORECASE | re.MULTILINE)
HEADING = re.compile(r"^ {0,3}#{1,3}\s+\S")
REACH = re.compile(r"^\s*[-*]\s+(repos|connectors|database|secrets)\s*:\s*(.*?)\s*$", re.IGNORECASE)
FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})")
COMMENT = re.compile(r"<!--.*?-->", re.DOTALL)
NONE = {"none", "nothing", "n/a", "-", "no"}
# A value, not a name: known token prefixes, a JWT, or one unbroken run of 32+ token characters.
SECRET_VALUE = re.compile(r"(gh[pousr]_|github_pat_|sk-|xox[abpr]-|AKIA|sb_secret_|eyJ[\w-]+\.)|[A-Za-z0-9_\-+/=]{32,}")

# What forces `local` (the decision rule; handbook/reference/runs-on.md). Anything else runs in the cloud.
LOCAL_SIGNALS = (
    (re.compile(r"\blocal\s+(?:postgres|database|db|copy|supabase)\b|\bpg_restore\b|\blocalhost:5432\b", re.I), "the local Postgres copy"),
    (re.compile(r"\b(?:local\s+)?(?:neo4j|memgraph|kuzu)\b|\blocal\s+graph\b", re.I), "a local graph database"),
    (re.compile(r"C:\\+data|C:/data\b", re.I), "files under C:\\data"),
    (re.compile(r"credential manager|\bkeyring\b|key(?:s)? (?:kept|stored) on the laptop|laptop-stored key", re.I), "a key stored on the laptop"),
    (re.compile(r"\bchrome\b.{0,40}\bsign(?:ed)?[- ]?in|her (?:browser|chrome) (?:session|login)", re.I), "Rosie's Chrome sign-ins"),
)
LAPTOP_CAP = "the laptop runs at most 3 agents and one heavy job at a time (about 1 GB of free memory)"


@dataclass
class RunsOn:
    runner: str | None
    raw: str = ""
    reason: str = ""
    reaches: dict[str, list[str]] = field(default_factory=dict)
    error: str = ""

    @property
    def ok(self) -> bool:
        return self.runner is not None and not self.error


def _lines(body: str) -> list[str]:
    out, fenced = [], False
    for line in COMMENT.sub("", body or "").replace("\r\n", "\n").split("\n"):
        if FENCE.match(line):
            fenced = not fenced
            continue
        if not fenced:
            out.append(line)
    return out


def _section(lines: list[str]) -> list[str]:
    for i, line in enumerate(lines):
        if SECTION.match(line):
            rest = []
            for nxt in lines[i + 1:]:
                if HEADING.match(nxt) or re.match(r"^ {0,3}-{3,}\s*$", nxt):
                    break
                rest.append(nxt)
            return rest
    return []


TRIED = re.compile(
    r"^\s*(?:[-*]\s+)?(?:\*\*)?tried on\s+(?:\d{1,2}\s+[A-Za-z]{3,9}\s+\d{4}|\d{4}-\d{2}-\d{2})\b(.*)$", re.IGNORECASE)


def tried(body: str) -> bool:
    """Does the `### Runs on` section carry a "Tried on <date>" line with something after it (step 10 of the refinement
    routes; home#3687)? The text may follow on the same line or on the lines after. This checks the line exists, not that
    the try was real. Comments and fenced code are ignored."""
    section = _section(_lines(body))
    for i, line in enumerate(section):
        m = TRIED.match(line)
        if not m:
            continue
        if re.sub(r"[\s*:.,;\-–—]+", "", m.group(1)):
            return True
        if any(l.strip() for l in section[i + 1:]):
            return True
    return False


def _split(value: str) -> list[str]:
    if value.strip().casefold().rstrip(".") in NONE:
        return []
    return [p.strip() for p in re.split(r",(?![^()]*\))", value) if p.strip()]


def parse(body: str) -> RunsOn:
    lines = _lines(body)
    text = "\n".join(lines)
    section = _section(lines)
    found = LINE.findall(text)
    if not found:  # an issue made from the form: "### Runs on" then the answer, without the `runs-on:` key
        first = next((l.strip() for l in section if l.strip() and not REACH.match(l)), "")
        if first and first.casefold() != "_no response_":
            found = [first]
    if not found:
        return RunsOn(None, error="missing: no `runs-on:` line")
    if len(found) > 1:
        return RunsOn(None, raw=found[0], error=f"{len(found)} `runs-on:` lines; an item has exactly one (split an item whose parts need different runners)")
    raw = found[0]
    m = re.match(r"^`?([\w-]+)`?\s*(.*)$", raw)
    word = (m.group(1) if m else "").lower()
    if word not in RUNNERS:
        return RunsOn(None, raw=raw, error=f"unknown runner {word!r}; use one of {', '.join(RUNNERS)}")
    reason = re.sub(r"(?i)^\s*(because|reason:|—|–|-|:|,)\s*", "", m.group(2)).strip()
    if len(reason.split()) < 3:
        return RunsOn(None, raw=raw, error=f"`runs-on: {word}` needs a one-line reason (`runs-on: {word} because ...`)")
    reaches: dict[str, list[str]] = {}
    for line in section or lines:
        r = REACH.match(line)
        if r and r.group(1).lower() not in reaches:
            reaches[r.group(1).lower()] = _split(r.group(2))
    result = RunsOn(word, raw=raw, reason=reason, reaches=reaches)
    if word != "rosie":
        missing = [k for k in REACH_KEYS if k not in reaches]
        if missing:
            result.error = f"`runs-on: {word}` needs what the runner must reach: add `- {': none'.join(missing)}: ...` lines (\"none\" is an answer); missing {', '.join(missing)}"
            return result
    for s in reaches.get("secrets", []):
        if SECRET_VALUE.search(s):
            result.error = "the secrets line holds what looks like a secret value; write secrets by names only, never a value"
            return result
    return result


def suggest(text: str) -> tuple[str, list[str]]:
    """The decision rule: `local` if the text names something only the laptop has; otherwise `cloud`. Matches words, not proof."""
    why = [label for rx, label in LOCAL_SIGNALS if rx.search(text or "")]
    return ("local" if why else "cloud"), why


def mismatch(r: RunsOn, text: str) -> str:
    """A warning when an item says cloud but its text names something only the laptop has (never a refusal)."""
    runner, why = suggest(text)
    if r.ok and r.runner == "cloud" and runner == "local":
        return f"the item says `runs-on: cloud` but names {', '.join(why)}, which only the laptop has (the rule says `local`): check the runs-on value before you start"
    return ""


def start_path(r: RunsOn, repo: str, number: int, agent: str, ssh_hosts: list[str] | None = None) -> list[str]:
    """The steps to start the work on its runner. Lines of Markdown, no trailing blank."""
    name = repo.split("/")[-1]
    branch = f"{agent}/{number}"
    check = ("Before any work, check each line under \"must reach\" from inside the runner (the repos clone, the connector "
             "tools are listed, the database tool answers, each secret name is configured). If one is missing, stop: comment "
             f"on {repo}#{number} \"capability missing: <what>\" and end the run. Report it; never fake it with a stand-in, "
             "a guess or made-up data.")
    if r.runner == "cloud":
        return [
            f"1. Start a Claude Code cloud session on `{repo}` (claude.ai/code, or `create_session` with source_url "
            f"`https://github.com/{repo}`), in {agent}'s own cloud environment where one exists "
            "(handbook/reference/agent-environments.yaml); paste this brief as the first message.",
            f"2. In the session: `python scripts/tracker/pickup.py {repo}#{number} --agent {agent} --claim` (the session's checkout is the worktree).",
            f"3. {check}",
            "4. Push the session's branch; open the PR with `AGENT_GH_VIA_PROXY=1 python scripts/agent_gh.py pr-create " + agent + " -- ...` "
            "(auto-merge if green tier). That needs the agent's own environment: the token Worker's host allowed and its network "
            "secret set. Without them the PR is opened under the session's GitHub connection, and the PR body says so.",
            "Capacity: cloud runs are not limited by the laptop; they draw on Rosie's weekly usage allowance.",
        ]
    if r.runner == "local":
        return [
            f"1. Capacity first: {LAPTOP_CAP}. Count what is running; if the laptop is full, wait, and say so on the item.",
            f"2. `git -C C:/dev/_main/{name} fetch origin main`, then "
            f"`git -C C:/dev/_main/{name} worktree add C:/dev/_wt/{name}-{number} -b {branch} origin/main`.",
            f"3. `python scripts/tracker/pickup.py {repo}#{number} --agent {agent} --claim --worktree C:/dev/_wt/{name}-{number}`.",
            f"4. {check}",
            "5. Open the PR with `python scripts/agent_gh.py pr-create " + agent + " -- ...`; close the worktree after merge.",
        ]
    if r.runner == "ci":
        return [
            "1. The work is a GitHub Actions workflow (scheduled or mechanical). It is built and reviewed in a cloud session, "
            "then run once now by hand (`workflow_dispatch`) with a named owner and consumer before any schedule: hard rule 5, "
            "and the trial-readiness skill.",
            "2. A workflow file is red tier: its PR waits for Rosie's yes.",
            f"3. {check}",
        ]
    if r.runner == "ssh":
        if not ssh_hosts:
            return ["Stop: no remote host is registered (handbook/reference/environments-register.yaml has no ssh host). "
                    f"Comment on {repo}#{number} \"capability missing: ssh host\" and hand the runner choice back to Doug. Never invent a host."]
        return [f"1. Hosts registered: {', '.join(ssh_hosts)}. Connect with the host's own documented route.", f"2. {check}"]
    if r.runner == "rosie":
        return ["Not an agent start: only Rosie can do this step. It goes on her plate (`needs-rosie` and a plate card), "
                "ready for Rosie (grooming skill, step 5b); the agent's part waits on `next: trigger rosie-replied`."]
    return []


def brief_section(r: RunsOn, repo: str, number: int, agent: str, text: str = "", ssh_hosts: list[str] | None = None) -> list[str]:
    """The brief package's "Where it runs" section."""
    if not r.ok:
        return ["## Where it runs (runs-on: not set)", f"- {r.error}. Hand it back to Doug to groom (handbook/reference/runs-on.md)."]
    out = [f"## Where it runs (runs-on: {r.runner})", f"Reason: {r.reason}", "", "Must reach (names only, never values):"]
    out += [f"- {k}: {', '.join(r.reaches[k]) or 'none'}" for k in REACH_KEYS if k in r.reaches] or ["- (not listed)"]
    warn = mismatch(r, text)
    out += ["", f"Warning: {warn}."] if warn else []
    out += ["", "Start path:", *start_path(r, repo, number, agent, ssh_hosts)]
    return out
