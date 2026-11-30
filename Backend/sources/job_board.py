"""job_board source: what a company is hiring for, from its public job board.

Greenhouse, Lever and Ashby publish each customer's open jobs as public JSON, so the
company can show them on its own careers page. One request returns all of its jobs.

Steps:
  1. find the board   links to the board on the company's own careers page (most reliable),
                      else guesses from the name ("Hugging Face" -> huggingface, hugging-face),
                      confirmed against the board's company name where the API gives one
  2. load the jobs    one API call, parsed into Job records (one pure parser per provider)
  3. report           a summary (how many roles, which teams, where), the jobs that best match
                      the task's hints, and "you'll report to..." sentences from descriptions

Run one task by hand from Backend/:
    .\\venv\\Scripts\\python.exe -m sources.job_board stripe "machine learning"
"""
from __future__ import annotations

import asyncio
import re
import time
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Literal

from bs4 import BeautifulSoup

from sources.base import Found, Task, TaskResult
from sources.client import MAX_API_BYTES, Site, new_client
from sources.company_site import as_domain, extract_links, resolve_domain

BUDGET_S = 20.0
API_TIMEOUT = 15.0           # large boards are several MB
MAX_JOBS = 15                # job records returned besides the summary
MAX_GUESSES = 4              # name guesses tried when the careers page doesn't link a board

Provider = Literal["greenhouse", "lever", "ashby"]

API = {
    "greenhouse": "https://boards-api.greenhouse.io/v1/boards/{token}",
    "lever": "https://api.lever.co/v0/postings/{token}",
    "ashby": "https://api.ashbyhq.com/posting-api/job-board/{token}",
}
PUBLIC = {
    "greenhouse": "https://job-boards.greenhouse.io/{token}",
    "lever": "https://jobs.lever.co/{token}",
    "ashby": "https://jobs.ashbyhq.com/{token}",
}
LABEL = {"greenhouse": "Greenhouse", "lever": "Lever", "ashby": "Ashby"}


@dataclass
class Job:
    title: str
    department: str = ""
    team: str = ""
    location: str = ""
    url: str = ""
    posted: str = ""          # ISO date, "2026-11-05"
    remote: bool = False
    description: str = ""     # plain text when the provider sends it (Lever, Ashby)


@dataclass
class Board:
    provider: Provider
    token: str
    found_by: Literal["careers page", "name guess"]

    @property
    def public_url(self) -> str:
        return PUBLIC[self.provider].format(token=self.token)


# ---------------------------------------------------------------------------
# 1. Finding the board (pure parts)
# ---------------------------------------------------------------------------

_BOARD_PATTERNS: list[tuple[Provider, re.Pattern]] = [
    ("greenhouse", re.compile(r"greenhouse\.io/embed/job_board(?:/js)?\?(?:[^\"'\s]*&)?for=([A-Za-z0-9_-]+)", re.I)),
    ("greenhouse", re.compile(r"(?:boards|job-boards)(?:\.eu)?\.greenhouse\.io/([A-Za-z0-9_-]+)", re.I)),
    ("lever", re.compile(r"jobs\.(?:eu\.)?lever\.co/([A-Za-z0-9_.-]+)", re.I)),
    ("ashby", re.compile(r"jobs\.ashbyhq\.com/([A-Za-z0-9_.-]+)", re.I)),
]
_NOT_TOKENS = {"embed", "job_board", "jobs", "api", "v1", "boards", "static", "assets"}


def find_boards(html: str) -> list[tuple[Provider, str]]:
    """Job boards a page links to or embeds, in page order, without duplicates."""
    hits: list[tuple[int, Provider, str]] = []
    for provider, pattern in _BOARD_PATTERNS:
        for m in pattern.finditer(html):
            token = m.group(1).strip(".-")
            if token and token.lower() not in _NOT_TOKENS:
                hits.append((m.start(), provider, token))
    out: list[tuple[Provider, str]] = []
    for _pos, provider, token in sorted(hits):
        if (provider, token.lower()) not in {(p, t.lower()) for p, t in out}:
            out.append((provider, token))
    return out


_SUFFIXES = {"inc", "llc", "ltd", "corp", "corporation", "co", "company", "gmbh", "plc"}


def _name_words(name: str) -> list[str]:
    words = re.findall(r"[a-z0-9]+", name.lower())
    while len(words) > 1 and words[-1] in _SUFFIXES:
        words.pop()
    return words


def name_slugs(name: str, domain: str | None = None) -> list[str]:
    """Board tokens a company probably uses: 'Hugging Face' -> huggingface, hugging-face."""
    words = _name_words(name)
    slugs = []
    if words:
        slugs += ["".join(words), "-".join(words)]
    if domain:
        slugs.append(domain.split(".")[0])
    seen, out = set(), []
    for s in slugs:
        if s and s not in seen:
            seen.add(s)
            out.append(s)
    return out[:MAX_GUESSES]


def names_match(a: str, b: str) -> bool:
    """'Stripe' vs 'Stripe, Inc.' -> True; 'Apple' vs 'Applebee's' -> False."""
    x, y = "".join(_name_words(a)), "".join(_name_words(b))
    return bool(x) and x == y


# ---------------------------------------------------------------------------
# 2. Parsing each provider (pure)
# ---------------------------------------------------------------------------

def _date(value) -> str:
    if isinstance(value, (int, float)):               # Lever: milliseconds since 1970
        return datetime.fromtimestamp(value / 1000, tz=timezone.utc).date().isoformat()
    if isinstance(value, str) and len(value) >= 10:
        return value[:10]
    return ""


def _clean_department(name: str) -> str:
    # Greenhouse departments are often cost centers: "1130 Global Sales Development Mgrs".
    return re.sub(r"^\d+\s+", "", (name or "").strip())


def _plain(html: str) -> str:
    return BeautifulSoup(html or "", "html.parser").get_text(" ", strip=True)


def parse_greenhouse(data: dict) -> list[Job]:
    """From /v1/boards/{token}/departments: departments with their jobs nested.

    A job can sit in a department and its parent; the department without children wins.
    """
    best: dict[int, tuple[bool, Job]] = {}
    for dep in (data or {}).get("departments", []):
        leaf = not dep.get("child_ids")
        dname = _clean_department(dep.get("name", ""))
        if dname.lower() == "no department":
            dname = ""
        for j in dep.get("jobs", []):
            jid = j.get("id")
            if jid is None or (jid in best and best[jid][0] and not leaf):
                continue
            best[jid] = (leaf, Job(
                title=(j.get("title") or "").strip(),
                department=dname,
                location=((j.get("location") or {}).get("name") or "").strip(),
                url=j.get("absolute_url") or "",
                posted=_date(j.get("first_published") or j.get("updated_at")),
            ))
    return [job for _leaf, job in best.values() if job.title]


def parse_lever(data: list) -> list[Job]:
    jobs = []
    for p in data or []:
        if not isinstance(p, dict) or not p.get("text"):
            continue
        cats = p.get("categories") or {}
        parts = [p.get("descriptionPlain") or ""]
        for block in p.get("lists") or []:
            parts.append(f"{block.get('text', '')}: {_plain(block.get('content', ''))}")
        parts.append(p.get("additionalPlain") or "")
        jobs.append(Job(
            title=p["text"].strip(),
            department=(cats.get("department") or "").strip(),
            team=(cats.get("team") or "").strip(),
            location=(cats.get("location") or "").strip(),
            url=p.get("hostedUrl") or "",
            posted=_date(p.get("createdAt")),
            remote=(p.get("workplaceType") or "").lower() == "remote",
            description="\n".join(x for x in parts if x.strip()),
        ))
    return jobs


def parse_ashby(data: dict) -> list[Job]:
    jobs = []
    for j in (data or {}).get("jobs", []):
        if not j.get("title") or j.get("isListed") is False:
            continue
        jobs.append(Job(
            title=j["title"].strip(),
            department=(j.get("department") or "").strip(),
            team=(j.get("team") or "").strip(),
            location=(j.get("location") or "").strip(),
            url=j.get("jobUrl") or "",
            posted=_date(j.get("publishedAt")),
            remote=bool(j.get("isRemote")),
            description=j.get("descriptionPlain") or "",
        ))
    return jobs


# ---------------------------------------------------------------------------
# 3. Choosing and reporting (pure)
# ---------------------------------------------------------------------------

_STOP = {"the", "and", "for", "with", "at", "of", "in", "a", "an", "to", "on", "who", "find",
         "pages", "page", "people", "jobs", "job", "roles", "role", "hiring", "team", "teams"}

# Where "DC" jobs are actually listed (Shift5: "Rosslyn, VA").
_DC_AREA = ["arlington", "rosslyn", "alexandria", "reston", "mclean", "tysons", "herndon", "chantilly",
            "bethesda", "rockville", "silver spring", "columbia md", "hanover md", "fort meade"]

# Short forms planners and users type, matched against how job titles spell them out.
_EXPAND = {
    "ml": ["machine learning", "ml"], "machine learning": ["machine learning", "ml"],
    "ai": ["ai", "artificial intelligence"], "artificial intelligence": ["artificial intelligence", "ai"],
    "swe": ["software engineer", "swe"], "sre": ["site reliability", "sre"],
    # Locations as planners write them vs. how job boards write them ("Washington, D.C.").
    "dc": ["washington", "dc", *_DC_AREA], "washington dc": ["washington", *_DC_AREA],
    "dmv": ["washington", "virginia", "maryland", *_DC_AREA],
    "nyc": ["new york", "nyc"], "sf": ["san francisco"], "la": ["los angeles"],
    "bay area": ["san francisco", "bay area", "palo alto", "mountain view", "menlo park", "sunnyvale", "san jose"],
}


def _hint_phrases(hints: list[str]) -> list[str]:
    phrases = []
    for h in hints:
        h = " ".join(_name_words(h)) if h else ""
        if not h or h in _STOP:
            continue
        phrases += _EXPAND.get(h, [h])
    return phrases


def score_job(job: Job, phrases: list[str]) -> float:
    """How well a job matches the hints: title counts most, then team, then location.

    The parts add up, so a research engineer in the Research team (3 + 2) outranks a
    sourcing lead whose title merely mentions research (3).
    """
    def has(field: str, phrase: str) -> bool:
        # Both sides as plain lowercase words, so "Washington, D.C." reads "washington d c".
        text = " ".join(re.findall(r"[a-z0-9]+", field.lower()))
        return re.search(rf"\b{re.escape(phrase)}\b", text) is not None

    score = 0.0
    for ph in phrases:
        if has(job.title, ph):
            score += 3
        if has(f"{job.department} {job.team}", ph):
            score += 2
        if has(job.location, ph) or (ph == "remote" and job.remote):
            score += 2
    return score


_REPORTS_TO = re.compile(
    r"[^.!?\n]*\b(?:report(?:s|ing)?\s+(?:directly\s+)?(?:in)?to|hiring manager|"
    r"work(?:ing)?\s+(?:closely\s+)?(?:with|alongside)\s+(?:our\s+)?(?:head|director|vp|lead|manager|chief)|"
    r"led by)\b[^.!?\n]*[.!?]?",
    re.I,
)


def reports_to(description: str, limit: int = 2) -> list[str]:
    """Sentences that say who the role reports to or works with: often a real person or title."""
    out = []
    for m in _REPORTS_TO.finditer(description or ""):
        sentence = " ".join(m.group(0).split())
        if 15 <= len(sentence) <= 250 and sentence not in out:
            out.append(sentence)
        if len(out) >= limit:
            break
    return out


def job_line(job: Job) -> str:
    where = job.location + (" (remote)" if job.remote and "remote" not in job.location.lower() else "")
    parts = [job.title, job.department, job.team if job.team != job.department else "", where,
             f"posted {job.posted}" if job.posted else ""]
    return " | ".join(p for p in parts if p)


def summarize(company: str, board: Board, jobs: list[Job], matches: list[Job], hints: list[str]) -> str:
    teams = Counter(j.department or j.team for j in jobs if j.department or j.team)
    places = Counter(j.location for j in jobs if j.location)
    remote = sum(1 for j in jobs if j.remote)
    lines = [f"{company} has {len(jobs)} open roles on its {LABEL[board.provider]} job board ({board.public_url})."]
    if board.found_by == "name guess":
        lines.append("The board was found by guessing its name, not from the company's own site.")
    if teams:
        lines.append("Teams hiring most: " + ", ".join(f"{t} ({n})" for t, n in teams.most_common(8)) + ".")
    if places:
        lines.append("Top locations: " + ", ".join(f"{p} ({n})" for p, n in places.most_common(8)) + ".")
    if remote:
        lines.append(f"Remote-friendly roles: {remote}.")
    if hints:                                        # as the planner wrote them, not expanded
        lines.append(f"Roles matching {', '.join(repr(h) for h in hints)}: {len(matches)}.")
    return "\n".join(lines)


def pick_jobs(jobs: list[Job], phrases: list[str]) -> list[Job]:
    """Matching jobs, best first, newest breaking ties. Without hints: the newest jobs."""
    if not phrases:
        return sorted(jobs, key=lambda j: j.posted, reverse=True)
    scored = [(score_job(j, phrases), j) for j in jobs]
    return [j for s, j in sorted(scored, key=lambda sj: (sj[0], sj[1].posted), reverse=True) if s > 0]


# ---------------------------------------------------------------------------
# Network steps
# ---------------------------------------------------------------------------

async def load_jobs(site: Site, board: Board, expected_name: str | None = None) -> tuple[str, list[Job]] | None:
    """(company name, jobs), or None if the board doesn't exist or isn't this company's.

    These are public APIs for programs, so robots.txt doesn't apply (check_robots=False).
    """
    base = API[board.provider].format(token=board.token)
    get = lambda url, params=None: site.get(url, check_robots=False, params=params,  # noqa: E731
                                            max_bytes=MAX_API_BYTES, timeout=API_TIMEOUT)
    if board.provider == "greenhouse":
        info = await get(base)
        info_json = info.json() if info is not None and info.status == 200 else None
        if not isinstance(info_json, dict):
            return None
        company = info_json.get("name") or board.token
        if expected_name and not names_match(company, expected_name):
            return None                                   # a different company owns this token
        deps = await get(base + "/departments")
        data = deps.json() if deps is not None and deps.status == 200 else None
        return (company, parse_greenhouse(data)) if isinstance(data, dict) else None

    params = {"mode": "json"} if board.provider == "lever" else {"includeCompensation": "false"}
    r = await get(base, params)
    if r is None or r.status != 200:
        return None
    data = r.json()                                       # None if cut off at MAX_API_BYTES
    if data is None:
        return None
    jobs = parse_lever(data) if board.provider == "lever" else parse_ashby(data)
    return (expected_name or board.token), jobs


async def _careers_pages(site: Site, domain: str) -> list[str]:
    """HTML of the company's careers pages: /careers, /jobs, and a careers link from the homepage."""
    pages = []
    for path in ("/careers", "/jobs"):
        r = await site.get(f"https://{domain}{path}")
        if r is not None and r.status < 400 and r.is_html:
            pages.append(r.text)
            if find_boards(r.text):
                return pages
    home = await site.get(f"https://{domain}/")
    if home is not None and home.status < 400 and home.is_html:
        pages.append(home.text)
        for link in extract_links(home.text, home.url, domain)[:200]:
            if re.search(r"careers?|jobs|join-us|work-with-us", link, re.I):
                r = await site.get(link)
                if r is not None and r.status < 400 and r.is_html:
                    pages.append(r.text)
                break
    return pages


async def find_board(site: Site, target: str) -> tuple[Board, str, list[Job]] | None:
    domain = as_domain(target)
    name = domain.split(".")[0] if domain else target
    if not domain:
        domain = await resolve_domain(site, target)

    # 1. The company's own careers page names its board: the most reliable signal.
    if domain:
        for html in await _careers_pages(site, domain):
            for provider, token in find_boards(html):
                board = Board(provider, token, "careers page")
                loaded = await load_jobs(site, board)
                if loaded:
                    return board, loaded[0] if provider == "greenhouse" else name, loaded[1]

    # 2. Guess the token from the name. Greenhouse confirms the company name; Lever and
    #    Ashby don't send one, so those guesses are flagged in the summary.
    for slug in name_slugs(name, domain):
        tries = [Board(p, slug, "name guess") for p in ("greenhouse", "lever", "ashby")]
        results = await asyncio.gather(*(
            load_jobs(site, b, expected_name=name if b.provider == "greenhouse" else None) for b in tries
        ))
        for board, loaded in zip(tries, results):
            if loaded and loaded[1]:
                company = loaded[0] if board.provider == "greenhouse" else name
                return board, company, loaded[1]
    return None


async def _run(site: Site, task: Task, result: TaskResult) -> None:
    found = await find_board(site, task.target)
    if found is None:
        if not result.error:
            result.error = "NoBoardFound"
        return
    board, company, jobs = found
    company = company if company[:1].isupper() else company.title()
    phrases = _hint_phrases(task.hints)
    matches = pick_jobs(jobs, phrases)

    result.found.append(Found(
        url=board.public_url, source=board.provider, title=f"{company} open roles",
        text=summarize(company, board, jobs, matches, task.hints),
    ))
    for job in matches[:MAX_JOBS]:
        text = job_line(job)
        hints = reports_to(job.description)
        if hints:
            text += "\nReporting line: " + " ".join(hints)
        result.found.append(Found(url=job.url or board.public_url, source=board.provider,
                                  title=job.title, text=text))


async def run(task: Task, budget_s: float = BUDGET_S) -> TaskResult:
    """Run one job_board task. Never raises: problems are reported in the TaskResult."""
    start = time.monotonic()
    result = TaskResult(task=task)
    try:
        async with new_client() as client:
            site = Site(client, start + budget_s, result)
            await asyncio.wait_for(_run(site, task, result), timeout=budget_s + 5)
    except Exception as e:                            # error type only: no page or user text in logs
        result.error = type(e).__name__
    result.seconds = time.monotonic() - start
    return result


if __name__ == "__main__":
    import sys

    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if len(sys.argv) < 2:
        sys.exit('usage: python -m sources.job_board <company or domain> [hint ...]')
    res = asyncio.run(run(Task(kind="job_board", target=sys.argv[1], hints=sys.argv[2:])))
    print(res.summary())
    for f in res.found:
        print(f"\n[{f.source}] {f.title}\n  {f.url}\n  " + f.text.replace("\n", "\n  "))
    for u in res.skipped[:5]:
        print(f"  robots  {u}")
