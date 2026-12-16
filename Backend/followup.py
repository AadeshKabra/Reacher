"""E2: one bounded follow-up round after the sources run.

    round 1 tasks ─► run_tasks ─► assess() ─► enough? ── yes ──► done (no extra LLM call)
                                                 │
                                                 no
                                                 ▼
                                   code_fallbacks()  (fixed rules, no LLM)
                                                 │ nothing to try?
                                                 ▼
                                   llm_followup()    (one LLM call, ≤3 tasks)
                                                 ▼
                                   round 2 tasks ─► run_tasks ─► done

Second trigger (pipeline.search): if round 2 didn't run, but after synthesize → verify the
answer has 0 leads, the same planner runs with REASON_NO_LEADS, the new tasks run, and the
synthesizer reads the pages from both rounds once more.

Everything here is bounded: at most one follow-up round, at most MAX_FOLLOWUP_TASKS new
tasks, at most one extra LLM call. A failure anywhere in this module never fails the query;
the pipeline just keeps round 1's results (see pipeline.gather_results).

What the follow-up LLM sees: the query, the user memory, and for each round-1 task its kind,
target, error code, counts and the hosts it read. It never sees page text, so a scraped page
can't steer the planner (prompt injection), and the call stays small.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from urllib.parse import urlparse

from pydantic import BaseModel

from llm_provider import claude_code_invoke
from planner import drop_job_boards
from sources import Task, TaskResult, parse_tasks

# "Enough evidence" thresholds. Round 1 is enough when it found at least MIN_PEOPLE distinct
# people records OR MIN_PAGES distinct read pages, AND fewer than half of the tasks failed.
MIN_PEOPLE = 6
MIN_PAGES = 4

MAX_FOLLOWUP_TASKS = 3
ROUND2_DEADLINE_S = 60.0     # round 1 slower than this: skip round 2, the user is already waiting
RETRY_DEADLINE_S = 90.0      # zero-lead retry: skip it if the search already took this long

# web_query is the last resort and is often blocked (DuckDuckGo rate limits). Nothing can
# replace it, so a failed web_query doesn't count as a failure and gets no fallback.
NOT_COUNTED = ("web_query",)

# Errors that mean "this source can't help with this target"; a fallback source may.
# Other errors (timeouts, HTTP errors) also count as failed: the task found nothing.
RATE_LIMITED = "RateLimited"


# ---------------------------------------------------------------------------
# 1. Assess (code only)
# ---------------------------------------------------------------------------

@dataclass
class Assessment:
    people: int                                  # distinct people records (by name)
    pages: int                                   # distinct pages actually read
    failed: list[TaskResult] = field(default_factory=list)
    counted: int = 0                             # tasks that count (all but web_query)
    enough: bool = False

    def log(self) -> str:
        """Counts only: no targets or names, they come from the user's query."""
        verdict = "enough" if self.enough else "follow up"
        return (f"{self.people} people, {self.pages} pages, "
                f"{len(self.failed)}/{self.counted} tasks failed -> {verdict}")


def task_failed(result: TaskResult) -> bool:
    """A task failed if it errored or read nothing (search snippets alone don't count)."""
    return result.error is not None or not any(f.fetched for f in result.found)


def assess(results: list[TaskResult]) -> Assessment:
    people: set[str] = set()
    pages: set[str] = set()
    for r in results:
        for f in r.found:
            if not f.fetched:
                continue
            pages.add(f.url)
            if f.person and f.person.name.strip():
                people.add(" ".join(f.person.name.lower().split()))
    counted = [r for r in results if r.task.kind not in NOT_COUNTED]
    failed = [r for r in counted if task_failed(r)]
    found_enough = len(people) >= MIN_PEOPLE or len(pages) >= MIN_PAGES
    few_failures = len(failed) * 2 < len(counted) if counted else True
    return Assessment(
        people=len(people), pages=len(pages), failed=failed, counted=len(counted),
        enough=found_enough and few_failures,
    )


# ---------------------------------------------------------------------------
# 2. Code fallbacks (fixed rules, no LLM)
# ---------------------------------------------------------------------------

_SECOND_LEVEL = {"co", "com", "ac", "org", "net", "gov", "edu"}   # e.g. example.co.uk
_DOMAIN = re.compile(r"^[a-z0-9-]+(\.[a-z0-9-]+)+$")


def company_name(target: str) -> str:
    """'blog.cloudflare.com' -> 'cloudflare', 'NVIDIA' -> 'NVIDIA', 'example.co.uk' -> 'example'.

    Targets that aren't domains are returned as they are.
    """
    t = target.strip()
    host = urlparse(t).hostname if "://" in t else t.lower()
    if not host or not _DOMAIN.match(host):
        return t
    labels = [x for x in host.split(".") if x and x != "www"]
    if len(labels) >= 3 and labels[-2] in _SECOND_LEVEL:
        return labels[-3]
    return labels[-2] if len(labels) >= 2 else labels[0]


def _key(kind: str, target: str) -> tuple[str, str]:
    """Two tasks are 'the same' if they send the same source to the same company.

    Letters and digits only, so 'agilityrobotics.com', 'Agility Robotics' and
    'agility-robotics' all count as one company.
    """
    return kind, re.sub(r"[^a-z0-9]", "", company_name(target).lower())


def _fallbacks_for(result: TaskResult, mode: str) -> list[Task]:
    """The rule table: which other sources to try when one comes back empty."""
    t = result.task
    name = company_name(t.target)
    hints = list(t.hints)
    if t.kind == "company_site":
        # Site blocked, unreachable or no people pages: researchers and engineers live elsewhere.
        if mode != "PERSON":
            return [Task(kind="job_board", target=name, goal="roles that show the company is hiring", hints=hints)]
        return [
            Task(kind="openalex", target=name, goal="researchers publishing with this company", hints=hints),
            Task(kind="github_org", target=name, goal="engineers on this company's GitHub repos", hints=hints),
        ]
    if t.kind == "github_org":
        # Wrong org login or no matching repos: the company's own site may still list people.
        return [Task(kind="company_site", target=name, goal="team, blog-author or speaker pages", hints=hints)]
    if t.kind == "openalex":
        return [Task(kind="company_site", target=name, goal="team, blog-author or speaker pages", hints=hints)]
    if t.kind == "job_board" and mode == "COMPANY":
        # No Greenhouse/Lever/Ashby board: the company site still shows what it does.
        return [Task(kind="company_site", target=name, goal="what the company does and where", hints=hints)]
    return []


def code_fallbacks(results: list[TaskResult], mode: str) -> list[Task]:
    """New tasks for the sources that failed, never repeating a source + company pair
    that already ran, and never using a source that was rate limited in round 1."""
    tried = {_key(r.task.kind, r.task.target) for r in results}
    limited = {r.task.kind for r in results if r.error == RATE_LIMITED}
    out: list[Task] = []
    for r in results:
        if r.task.kind in NOT_COUNTED or not task_failed(r):
            continue
        for task in _fallbacks_for(r, mode):
            key = _key(task.kind, task.target)
            if task.kind in limited or key in tried:
                continue
            tried.add(key)
            out.append(task)
    return out[:MAX_FOLLOWUP_TASKS]


# ---------------------------------------------------------------------------
# 3. LLM follow-up (only when the code rules have nothing to try)
# ---------------------------------------------------------------------------

class FollowUpPlan(BaseModel):
    """Loose on purpose, like RoutedPlan: parse_tasks drops bad tasks one by one."""
    tasks: list[dict] = []


def _hosts(result: TaskResult, limit: int = 5) -> list[str]:
    hosts: list[str] = []
    for f in result.found:
        if not f.fetched:
            continue
        host = (urlparse(f.url).hostname or "").lower()
        if host and host not in hosts:
            hosts.append(host)
        if len(hosts) >= limit:
            break
    return hosts


def report(results: list[TaskResult]) -> str:
    """What round 1 did, one line per task. Hosts only: no page text, titles or names."""
    lines = []
    for r in results:
        people = sum(1 for f in r.found if f.fetched and f.person)
        read = len({f.url for f in r.found if f.fetched})
        status = f"error {r.error}" if r.error else ("nothing read" if not read else "ok")
        hosts = ", ".join(_hosts(r)) or "-"
        lines.append(
            f"- {r.task.kind} target={r.task.target!r} hints={r.task.hints}: {status}; "
            f"{read} pages read, {people} people records, {len(r.blocked)} blocked; hosts: {hosts}"
        )
    return "\n".join(lines)


REASON_THIN = "It did not find enough."
REASON_NO_LEADS = ("It read pages, but after checking them NONE of the results matched the query "
                   "(wrong roles, wrong people, or nothing usable). Look in different places, not more of the same.")

FOLLOWUP_PROMPT = """You are the follow-up planner for Reacher, which finds {what} for job-search cold outreach.
Round 1 ran the tasks below. {reason} Plan up to {max_tasks} NEW tasks for one more round.

TASK KINDS (same as round 1):
- company_site: crawl a company's site or blog host. target = domain ("nvidia.com", "blog.cloudflare.com") or name.
- job_board: the company's Greenhouse/Lever/Ashby board; names no people. target = company name.
  For people queries only when the query asks about hiring or jobs.
- openalex: researchers who published with a company or school. target = institution name;
  hints = research topics or ONE school.
- github_org: contributors to a GitHub org's repos. target = exact org login ("NVIDIA", "facebookresearch");
  hints = technical topics.
- web_query: one general web search. target = plain words. Often blocked: use only if nothing else fits.

RULES:
- Never repeat a task from round 1 (same kind and same company), and never retry a kind that was RateLimited.
- Use what round 1 learned: a source that failed for a company usually fails again; try a different
  source for that company, a better target (the right GitHub org login, the company's blog host,
  the company's real domain), or, if the query names no company, 1-2 other companies that fit.
- A host round 1 read that looks like a blog or team page may be worth its own company_site task.
- Follow USER MEMORY: never plan a task for anything it excludes.
- If nothing new is worth trying, return "tasks": [].

User query: {query}

ROUND 1:
{report}

{memory}

Respond with ONLY valid JSON, no markdown:
{{"tasks": [{{"kind": "...", "target": "...", "goal": "...", "hints": ["..."]}}]}}"""


async def llm_followup(query: str, mode: str, results: list[TaskResult], memory: str = "",
                       reason: str = REASON_THIN) -> list[Task]:
    """One LLM call. Raises whatever the LLM raises; the pipeline decides what to do."""
    reply = await claude_code_invoke(
        system="You are a research follow-up planner. Respond with only valid JSON.",
        user=FOLLOWUP_PROMPT.format(
            what="companies" if mode == "COMPANY" else "people",
            reason=reason,
            max_tasks=MAX_FOLLOWUP_TASKS,
            query=query,
            report=report(results),
            memory=memory or "No memory yet",
        ),
        schema=FollowUpPlan,
    )
    tried = {_key(r.task.kind, r.task.target) for r in results}
    limited = {r.task.kind for r in results if r.error == RATE_LIMITED}
    out = []
    for task in drop_job_boards(parse_tasks(reply.tasks), mode, query):
        key = _key(task.kind, task.target)
        if task.kind in limited or key in tried:
            continue
        tried.add(key)
        out.append(task)
    return out[:MAX_FOLLOWUP_TASKS]


async def plan_followup(query: str, mode: str, results: list[TaskResult], memory: str = "",
                        reason: str = REASON_THIN) -> tuple[list[Task], str]:
    """Code fallbacks first; the LLM only when they have nothing to try.

    reason tells the LLM why we are following up: REASON_THIN (assess said too little) or
    REASON_NO_LEADS (enough pages, but verify kept no leads).
    Returns (tasks, how) where how is "fallbacks", "llm" or "none", for the log.
    """
    tasks = code_fallbacks(results, mode)
    if tasks:
        return tasks, "fallbacks"
    if not query:
        return [], "none"
    tasks = await llm_followup(query, mode, results, memory, reason)
    return tasks, ("llm" if tasks else "none")
