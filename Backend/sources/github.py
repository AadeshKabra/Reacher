"""github source: engineers who build a company's public code, with their GitHub profiles.

Steps:
  1. the org        the task's target as a GitHub org login ("NVIDIA", "huggingface"),
                    else the first org a GitHub user search finds for that name
  2. repos          the org's most-starred repos matching the hints ("llm inference"),
                    falling back to fewer hints, then to its most-starred repos overall
  3. contributors   top contributors of the best 2 repos, without bots and automation
                    accounts (TensorRT-LLM's top 2 "users" are "trtllm-agent" and "tensorrt-cicd")
  4. profiles       name, company, location, bio, public email and blog for each; people
                    whose profile names the company come first (likely employees)

GitHub allows 60 API requests an hour without a token; one task needs about 12. Set
GITHUB_TOKEN in .env (a free personal token with no scopes) for 5,000 an hour.

Run one task by hand from Backend/:
    .\\venv\\Scripts\\python.exe -m sources.github NVIDIA "llm inference"
"""
from __future__ import annotations

import asyncio
import os
import re
import time

from sources.base import Found, PersonRecord, Task, TaskResult
from sources.client import Site, new_client
from sources.images import clean_image_url
from sources.social import github_links

API = "https://api.github.com"
TOKEN = os.getenv("GITHUB_TOKEN", "").strip()
BUDGET_S = 20.0
MAX_REPOS = 2
CONTRIBUTORS_PER_REPO = 12
MAX_PEOPLE = 8

_BOT_WORDS = re.compile(r"(\[bot\]|-bot\b|\bbot\b|bot$|\bci\b|cicd|-ci\b|automation|\bagent\b|-agent\b|"
                        r"release|deploy|jenkins|actions|dependabot|renovate|copybara|svc|service account)", re.I)


# ---------------------------------------------------------------------------
# Pure helpers
# ---------------------------------------------------------------------------

def is_bot(contributor: dict, profile: dict | None = None) -> bool:
    """Bots and automation accounts, including ones registered as ordinary users."""
    if (contributor.get("type") or "").lower() == "bot":
        return True
    texts = [contributor.get("login", "")]
    if profile:
        texts.append(profile.get("name") or "")      # not the bio: "I deploy ML systems" is a person
    return any(_BOT_WORDS.search(t) for t in texts if t)


def real_name(profile: dict) -> str | None:
    """A profile name that looks like a person's: two or more words, letters only."""
    name = " ".join((profile.get("name") or "").split())
    words = name.split()
    if len(words) < 2 or len(words) > 5 or re.search(r"[\d@/_|]", name):
        return None
    return name


def works_at(profile: dict, org_login: str, org_name: str) -> bool:
    """The profile's company field names the org ("@NVIDIA", "NVIDIA Corporation", "nvidia")."""
    company = re.sub(r"[^a-z0-9]+", " ", (profile.get("company") or "").lower())
    keys = {re.sub(r"[^a-z0-9]+", " ", k.lower()).strip() for k in (org_login, org_name) if k}
    keys |= {k.split()[0] for k in keys if k}
    if any(f" {k} " in f" {company} " for k in keys if k):
        return True
    # Many put it in the bio instead: "Engineer @ NVIDIA", "ML engineer at NVIDIA".
    bio = (profile.get("bio") or "").lower()
    return any(re.search(rf"(?:@|\bat)\s*{re.escape(k)}\b", bio) for k in keys if k)


def repo_query(org: str, hints: list[str]) -> list[str]:
    """Search queries from most to least specific: all hints, the first hint, none."""
    words = [h for h in hints if h]
    queries = []
    if words:
        queries.append(f"org:{org} " + " ".join(words))
        if len(words) > 1:
            queries.append(f"org:{org} {words[0]}")
    queries.append(f"org:{org}")
    return queries


def describe(profile: dict, name: str, repos: dict[str, int], employee: bool) -> str:
    """The text a lead is verified and tagged from."""
    login = profile.get("login", "")
    lines = [f"{name} (@{login}) on GitHub."]
    if profile.get("company"):
        lines.append(f"Company: {profile['company'].strip()}." + ("" if employee else " (not the searched org)"))
    if profile.get("location"):
        lines.append(f"Location: {profile['location'].strip()}.")
    if profile.get("bio"):
        lines.append(f"Bio: {' '.join(profile['bio'].split())}")
    if profile.get("blog"):
        lines.append(f"Website: {profile['blog'].strip()}")
    if profile.get("email"):
        lines.append(f"Public email: {profile['email'].strip()}")
    if repos:
        lines.append("Contributes to " + "; ".join(f"{r} ({n} commits)" for r, n in repos.items()) + ".")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Network steps
# ---------------------------------------------------------------------------

def _headers() -> dict:
    h = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
    if TOKEN:
        h["Authorization"] = f"Bearer {TOKEN}"
    return h


async def _get(site: Site, path: str, **params):
    """GitHub's REST API is for programs, so robots.txt doesn't apply (check_robots=False)."""
    r = await site.get(f"{API}{path}", check_robots=False, params=params or None)
    if r is None:
        return None
    if r.status in (403, 429) and b"rate limit" in r.body.lower():
        site.result.error = "RateLimited"            # set GITHUB_TOKEN to raise the limit
        return None
    return r.json() if r.status == 200 else None


async def find_org(site: Site, target: str) -> dict | None:
    login = re.sub(r"[^A-Za-z0-9-]", "", target.split(".")[0] if "." in target else target.replace(" ", ""))
    org = await _get(site, f"/orgs/{login}") if login else None
    if isinstance(org, dict) and org.get("login"):
        return org
    found = await _get(site, "/search/users", q=f"{target} type:org", per_page=1)
    items = (found or {}).get("items") or []
    if items:
        org = await _get(site, f"/orgs/{items[0]['login']}")
        return org if isinstance(org, dict) else None
    return None


async def _run(site: Site, task: Task, result: TaskResult) -> None:
    org = await find_org(site, task.target)
    if not org:
        result.error = result.error or "OrgNotFound"
        return
    login, org_name = org["login"], org.get("name") or org["login"]

    repos: list[str] = []
    for q in repo_query(login, task.hints):
        data = await _get(site, "/search/repositories", q=q, sort="stars", per_page=MAX_REPOS)
        repos = [r["full_name"] for r in (data or {}).get("items", []) if not r.get("fork")]
        if repos or result.error:
            break
    if not repos:
        result.error = result.error or "NoReposFound"
        return

    commits: dict[str, dict[str, int]] = {}
    contributors: dict[str, dict] = {}
    for full in repos[:MAX_REPOS]:
        for c in await _get(site, f"/repos/{full}/contributors", per_page=CONTRIBUTORS_PER_REPO) or []:
            if not isinstance(c, dict) or is_bot(c):
                continue
            contributors.setdefault(c["login"], c)
            commits.setdefault(c["login"], {})[full] = c.get("contributions", 0)

    logins = sorted(contributors, key=lambda u: sum(commits[u].values()), reverse=True)[:MAX_PEOPLE + 4]
    profiles = await asyncio.gather(*(_get(site, f"/users/{u}") for u in logins))

    people = []
    for u, profile in zip(logins, profiles):
        if not isinstance(profile, dict) or is_bot(contributors[u], profile):
            continue
        name = real_name(profile)
        if not name:
            continue                                  # no real name: can't be verified or contacted
        employee = works_at(profile, login, org_name)
        people.append((employee, sum(commits[u].values()), u, profile, name))
    people.sort(key=lambda p: (p[0], p[1]), reverse=True)

    chosen = people[:MAX_PEOPLE]
    # LinkedIn/X the person listed on their profile (sources/social.py). One call each, at most 8.
    accounts = await asyncio.gather(*(_get(site, f"/users/{u}/social_accounts") for _e, _n, u, _p, _nm in chosen))
    for (employee, _n, u, profile, name), accts in zip(chosen, accounts):
        url = profile.get("html_url") or f"https://github.com/{u}"
        text = describe(profile, name, commits[u], employee)
        title = f"{name} (@{u}) - GitHub"
        result.found.append(Found(url=url, source="github", title=title, text=text,
                                  photo=clean_image_url(profile.get("avatar_url")),
                                  social=github_links(profile, name, accts if isinstance(accts, list) else None)))
        result.found.append(Found(url=url, source="github", title=title, person=PersonRecord(
            name=name, title="", company=(profile.get("company") or "").strip().lstrip("@") if employee else "",
            email=(profile.get("email") or None), profile_url=url)))
    if not result.found and not result.error:
        result.error = "NoPeopleFound"


async def run(task: Task, budget_s: float = BUDGET_S) -> TaskResult:
    """Run one github_org task. Never raises: problems are reported in the TaskResult."""
    start = time.monotonic()
    result = TaskResult(task=task)
    try:
        async with new_client() as client:
            client.headers.update(_headers())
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
        sys.exit('usage: python -m sources.github <org> [topic hint ...]')
    res = asyncio.run(run(Task(kind="github_org", target=sys.argv[1], hints=sys.argv[2:])))
    print(res.summary())
    for f in res.found:
        if not f.person:
            print(f"\n  {f.url}\n  " + f.text.replace("\n", "\n  "))
