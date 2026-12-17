"""Shared types for the source layer.

The planner (route_and_plan) hands out Tasks. Each source module turns one Task
into a TaskResult: the pages or records it found (Found), plus what it could
not get (blocked, skipped by robots.txt, errors) so the eval can see why a
source came back empty.

Task is a pydantic model because the LLM writes it: route_and_plan validates
the planner's JSON straight into Tasks, and a bad task fails there instead of
deep inside a source. Found and TaskResult are made by our own code, so they
are plain dataclasses.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Awaitable, Callable, Literal

from pydantic import BaseModel, Field, field_validator

TaskKind = Literal["company_site", "job_board", "github_org", "openalex", "web_query"]

MAX_TARGET = 200
MAX_GOAL = 300
MAX_HINTS = 5
MAX_HINT = 40


class Task(BaseModel):
    """One unit of work from the planner.

    target depends on kind:
      company_site -> a domain ("nvidia.com") or a company name ("Nvidia")
      job_board    -> a company name or board token ("stripe")
      github_org   -> a GitHub org login ("NVIDIA")
      openalex     -> an institution name ("NVIDIA")
      web_query    -> plain search text
    """

    kind: TaskKind
    target: str = Field(min_length=1, max_length=MAX_TARGET)
    goal: str = Field(default="", max_length=MAX_GOAL)   # passed on to extraction
    hints: list[str] = Field(default_factory=list)       # e.g. ["machine learning", "UMD"]

    @field_validator("target")
    @classmethod
    def _clean_target(cls, v: str) -> str:
        v = " ".join(v.split())
        if not v:
            raise ValueError("target cannot be blank")
        return v

    @field_validator("hints")
    @classmethod
    def _clean_hints(cls, v: list[str]) -> list[str]:
        # The LLM may send duplicates, blanks or long phrases: keep a few short, unique ones.
        out: list[str] = []
        for h in v:
            h = " ".join(str(h).split())[:MAX_HINT]
            if h and h.lower() not in (o.lower() for o in out):
                out.append(h)
        return out[:MAX_HINTS]


@dataclass
class PersonRecord:
    """Structured fields when a source gives them directly (GitHub, OpenAlex, JSON-LD).

    Still unverified: Phase 2 checks it against the page before it becomes a lead.
    """

    name: str
    title: str = ""
    company: str = ""
    email: str | None = None       # only when it literally appears in the source
    profile_url: str | None = None


@dataclass
class Found:
    """A page or record that may contain leads, with where it came from."""

    url: str
    source: str                     # "crawl", "commoncrawl", "greenhouse", "github", "openalex", "web", "index"
    title: str = ""
    text: str = ""                  # main page text, filled in by the fetcher
    person: PersonRecord | None = None
    fetched: bool = True            # False for search snippets: the page itself was never read
    logo: str | None = None         # the site's own logo (sources/images.py), https only
    photo: str | None = None        # a picture of one person: GitHub avatar, or og:image on their own page
    social: list = field(default_factory=list)   # sources/social.SocialLink: LinkedIn/X/ORCID links the page shows


@dataclass
class TaskResult:
    """What one source did with one task. Sources return this; they never raise."""

    task: Task
    found: list[Found] = field(default_factory=list)
    blocked: list[str] = field(default_factory=list)   # URLs that answered with a block (403/429/CAPTCHA)
    skipped: list[str] = field(default_factory=list)   # URLs not fetched because robots.txt disallows them
    error: str | None = None        # error type only, never page or user text
    seconds: float = 0.0

    @property
    def ok(self) -> bool:
        return self.error is None

    def summary(self) -> str:
        """One log line for the eval, e.g. 'company_site nvidia.com: 6 found, 1 blocked, 2 skipped, 3.4s'."""
        line = (
            f"{self.task.kind} {self.task.target}: {len(self.found)} found, "
            f"{len(self.blocked)} blocked, {len(self.skipped)} skipped, {self.seconds:.1f}s"
        )
        return line if self.ok else f"{line} (error: {self.error})"


# Every source module exposes one function with this shape.
SourceFn = Callable[[Task], Awaitable[TaskResult]]
