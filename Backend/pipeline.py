"""PERSON and COMPANY search: plan → run sources (→ one follow-up round, followup.py) → synthesize.

Two paths, chosen with REACHER_PIPELINE in .env:
- "sources" (default): the planner returns tasks, Reacher's own source modules run them
  (sources/), and the synthesizer reads the pages they found.
- "legacy": the old path. The planner writes DuckDuckGo URLs and scraper.py fetches them.
  Kept so the eval can compare both (`$env:REACHER_PIPELINE = "legacy"`).
"""
import json
import os
import time


import employer
import followup
from images import attach_images
from profiles import attach_profiles
from llm_provider import LLMUnavailableError
from planner import (
    COMPANY_PLANNER_PROMPT, COMPANY_SYNTHESIZER_PROMPT, generate_plan, route_and_plan, synthesize_results,
)
from scraper import ScrapedPage, scrape_multiple, scrape_with_follow
from sources import Task, TaskResult, run_tasks
from sources.web import SEARCH_URL
from ranking import rank_leads
from role import RoleQuery, check_roles
from verify import reconcile_result_summary, verify_result
from warm_paths import add_warm_paths

PIPELINE = os.getenv("REACHER_PIPELINE", "sources").strip().lower()
FOLLOWUP = os.getenv("REACHER_FOLLOWUP", "1").strip().lower() not in ("0", "false", "off", "no")
ROLE_CHECK = os.getenv("REACHER_ROLE_CHECK", "1").strip().lower() not in ("0", "false", "off", "no")
EMPLOYER_CHECK = os.getenv("REACHER_EMPLOYER_CHECK", "1").strip().lower() not in ("0", "false", "off", "no")


# ---------------------------------------------------------------------------
# Sources path
# ---------------------------------------------------------------------------

def results_to_pages(results: list[TaskResult]) -> list[ScrapedPage]:
    """Turn source results into the page objects the synthesizer (and the eval) read.

    - Records with the same URL are merged into one page (e.g. a page and the people on it).
    - Structured people go at the top of their page: the synthesizer keeps 3,000 chars per page.
    - Blocked URLs become failed pages, so the eval counts them.
    - Search snippets (pages never read) are gathered into one page, clearly labeled.
    """
    pages: dict[str, ScrapedPage] = {}
    people: dict[str, list[str]] = {}
    snippets: list[str] = []
    for result in results:
        for url in result.blocked:
            pages.setdefault(url, ScrapedPage(url=url, title="", text="", links=[], success=False))
        for f in result.found:
            if not f.fetched:
                snippets.append(f"- {f.title} ({f.url}): {f.text}")
                continue
            page = pages.get(f.url)
            if page is None or not page.success:
                page = pages[f.url] = ScrapedPage(url=f.url, title=f.title, text="", links=[], success=True)
            page.logo = page.logo or f.logo or ""
            page.photo = page.photo or f.photo or ""
            page.social.extend(s for s in f.social if s not in page.social)
            if f.person:
                p = f.person
                fields = [p.name, p.title, p.company, p.email or "", p.profile_url or ""]
                people.setdefault(f.url, []).append(
                    "Person listed on this page (structured data): " + " | ".join(x for x in fields if x))
            elif f.text:
                page.text = f"{page.text}\n{f.text}".strip()
    for url, lines in people.items():
        pages[url].text = "\n".join(lines + [pages[url].text]).strip()

    out = list(pages.values())
    if snippets:
        out.append(ScrapedPage(
            url=SEARCH_URL, title="Web search results (snippets only; these pages were not read)",
            text="\n".join(snippets), links=[], success=True,
        ))
    return out


def log_line(result: TaskResult) -> str:
    """Like TaskResult.summary() but without the target, which comes from the user's query."""
    line = (f"source {result.task.kind}: {len(result.found)} found, {len(result.blocked)} blocked, "
            f"{len(result.skipped)} skipped, {result.seconds:.1f}s")
    return line if result.ok else f"{line} (error: {result.error})"


async def gather_results(tasks: list[Task], query: str = "", mode: str = "PERSON",
                         memory: str = "", info: dict | None = None,
                         allow_followup: bool = True) -> list[TaskResult]:
    """E2: run round 1, check it in code, and run one follow-up round only when it came up short.

    info, if given, receives {"results": [...], "rounds": 1 or 2} so the caller can tell
    whether the one follow-up round is already used.
    Never fails because of the follow-up: any error there keeps round 1's results.
    Set REACHER_FOLLOWUP=0 to turn round 2 off (e.g. to compare in the eval).
    """
    info = {} if info is None else info
    start = time.monotonic()
    results = await run_tasks(tasks)
    info.update(results=results, rounds=1, round1=len(results))
    for result in results:
        print(f"INFO: {log_line(result)}")
    if not (FOLLOWUP and allow_followup):
        return results

    check = followup.assess(results)
    print(f"INFO: assess: {check.log()}")
    if check.enough:
        return results
    if time.monotonic() - start > followup.ROUND2_DEADLINE_S:
        print("INFO: follow-up skipped: round 1 used the time budget")
        return results

    try:
        new_tasks, how = await followup.plan_followup(query, mode, results, memory)
    except Exception as e:        # incl. LLMUnavailableError: the synthesizer will report that one
        print(f"WARNING: follow-up planning failed ({type(e).__name__}); keeping round 1")
        return results
    print(f"INFO: follow-up: {len(new_tasks)} task(s) from {how}"
          + (f" ({', '.join(t.kind for t in new_tasks)})" if new_tasks else ""))
    if not new_tasks:
        return results

    more = await run_tasks(new_tasks)
    for result in more:
        print(f"INFO: round 2 {log_line(result)}")
    info.update(results=results + more, rounds=2)
    return results + more


async def collect_pages(tasks: list[Task], query: str = "", mode: str = "PERSON",
                        memory: str = "", info: dict | None = None,
                        allow_followup: bool = True) -> list[ScrapedPage]:
    """Run the tasks (one or two rounds) and return pages. The eval wraps this function."""
    return results_to_pages(await gather_results(tasks, query, mode, memory, info, allow_followup))


def _lead_count(raw: str) -> int | None:
    """Leads in a finalized result, or None if it isn't the usual JSON."""
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return None
    leads = data.get("leads") if isinstance(data, dict) else None
    return len(leads) if isinstance(leads, list) else None


def _merge_pages(first: list[ScrapedPage], second: list[ScrapedPage]) -> list[ScrapedPage]:
    """Pages from both rounds, one per URL; a page that was read beats one that failed."""
    merged: dict[str, ScrapedPage] = {}
    for page in [*first, *second]:
        old = merged.get(page.url)
        if old is None or (page.success and not old.success):
            merged[page.url] = page
        elif page.success and old.success and page.url == SEARCH_URL:
            old.text = f"{old.text}\n{page.text}".strip()      # snippets from both rounds
    return list(merged.values())


async def search(query: str, tasks: list[Task], mode: str, resume_text: str, resume_profile,
                 memory: str, prompt: str | None, role: RoleQuery | None = None) -> str:
    """Sources → synthesize → verify → rank, with E2's two follow-up triggers:

    1. assess() says round 1 is thin       → round 2 before synthesis (in gather_results)
    2. verify keeps 0 leads (round 2 unused) → round 2 now, then synthesize once more

    Either way there is at most one follow-up round per query.
    People queries that name a company also get the employer check (employer.py) after verify,
    so its drops can fire trigger 2. People queries that name a job get the role check (role.py),
    which only reorders.
    """
    role = role if (ROLE_CHECK and mode == "PERSON") else None
    check_titles = mode != "COMPANY"
    start = time.monotonic()
    info: dict = {}
    pages = await collect_pages(tasks, query, mode, memory, info=info)
    results = info.get("results", [])
    rule = _employer_rule(query, mode, tasks, results, info.get("round1", len(results)))
    raw = await synthesize_results(query, pages, resume_text, prompt, memory=memory)
    out = _finalize(raw, pages, resume_profile, check_titles=check_titles, employer_rule=rule, role=role,
                     query=query)

    if not FOLLOWUP or _lead_count(out) != 0 or info.get("rounds", 1) >= 2:
        return out
    if time.monotonic() - start > followup.RETRY_DEADLINE_S:
        print("INFO: zero-lead follow-up skipped: search used the time budget")
        return out
    print("INFO: 0 leads after verify -> follow up")
    try:
        new_tasks, how = await followup.plan_followup(
            query, mode, info.get("results", []), memory, reason=followup.REASON_NO_LEADS)
        print(f"INFO: follow-up: {len(new_tasks)} task(s) from {how}"
              + (f" ({', '.join(t.kind for t in new_tasks)})" if new_tasks else ""))
        if not new_tasks:
            return out
        retry_info: dict = {}
        new_pages = await collect_pages(new_tasks, query, mode, memory, info=retry_info, allow_followup=False)
        if not any(p.success for p in new_pages):
            return out                                  # nothing new to read: skip the LLM call
        pages = _merge_pages(pages, new_pages)
        results = results + retry_info.get("results", [])
        rule = _employer_rule(query, mode, tasks, results, info.get("round1", 0))
        raw = await synthesize_results(query, pages, resume_text, prompt, memory=memory)
        return _finalize(raw, pages, resume_profile, check_titles=check_titles, employer_rule=rule, role=role,
                     query=query)
    except Exception as e:      # incl. LLMUnavailableError: the first answer (0 leads) still stands
        print(f"WARNING: zero-lead follow-up failed ({type(e).__name__}); keeping the first answer")
        return out


async def plan_tasks(query, resume_profile=None, memory="") -> tuple[list[Task], RoleQuery | None]:
    """(tasks, role) for a query whose mode is already known (the eval, or the classifier fallback)."""
    role = None
    try:
        mode, tasks, role = await route_and_plan(query, profile=resume_profile, memory=memory)
        tasks = add_warm_paths(tasks, mode, query, resume_profile)
    except LLMUnavailableError:
        raise
    except Exception as e:
        print(f"WARNING: planning failed ({type(e).__name__}); using a plain web search")
        tasks = []
    return tasks or [Task(kind="web_query", target=query[:200], goal="results for the query")], role


async def find_leads(query, llm, resume_text="", resume_profile=None, memory="", plan=None, role=None):
    """plan, role: from route_and_plan, when /processQuery already planned. Otherwise planned here."""
    if PIPELINE == "legacy":
        return await _legacy_find_leads(query, llm, resume_text, resume_profile, memory)
    if not plan:
        plan, role = await plan_tasks(query, resume_profile, memory)
    return await search(query, plan, "PERSON", resume_text, resume_profile, memory, None, role=role)


def _employer_rule(query: str, mode: str, tasks, results, trusted: int):
    """(company keys, own-site hosts) when a people query names a company, else None."""
    if not EMPLOYER_CHECK or mode != "PERSON":
        return None
    keys = employer.named_companies(query, [*tasks, *(r.task for r in results)])
    if not keys:
        return None
    return keys, employer.own_hosts(results, keys, trusted)


def _finalize(raw: str, pages, resume_profile, check_titles: bool, employer_rule=None,
              role: RoleQuery | None = None, query: str = "") -> str:
    """Phase 2, the employer and role checks, then Phase 3: keep only leads backed by a fetched
    page (verify.py), drop people with no evidence they work at the company the query names
    (employer.py), mark whether each does the job the query asks for (role.py, never drops),
    then rank them: proven right role first, different role last, résumé match within each (ranking.py).
    Last, the summary is fixed if it counts or names leads that were dropped (verify.reconcile_summary).
    Logs counts, never names."""
    try:
        before = (json.loads(raw) or {}).get("leads") or []
    except (TypeError, ValueError, AttributeError):
        before = []
    out = verify_result(raw, pages, check_titles=check_titles)
    try:
        data = json.loads(out)
    except (TypeError, ValueError):
        return out
    if not isinstance(data, dict):
        return out
    report = data.get("verification")
    if report:
        print("INFO: verify: " + ", ".join(f"{k} {v}" for k, v in report.items()))
    if employer_rule:
        keys, hosts = employer_rule
        data["leads"], counts = employer.check_leads(data.get("leads") or [], pages, keys, hosts)
        print("INFO: employer: " + ", ".join(f"{k} {v}" for k, v in counts.items()))
        if isinstance(report, dict):
            report["employer_dropped"] = counts["dropped"]
    if role:
        data["leads"], counts = check_roles(data.get("leads") or [], pages, role)
        print("INFO: role: " + ", ".join(f"{k} {v}" for k, v in counts.items()))
        if isinstance(report, dict):
            report["role_conflicts"] = counts["conflict"]
    profile = resume_profile.model_dump() if hasattr(resume_profile, "model_dump") else resume_profile
    data["leads"] = rank_leads(data.get("leads") or [], pages, profile, companies=not check_titles, query=query)
    # Profiles first: a better source page (a GitHub profile) can then also give the photo.
    data["leads"] = attach_profiles(data["leads"], pages, companies=not check_titles)
    linked = {k: sum(1 for lead in data["leads"] if lead.get(k)) for k in ("linkedin", "x", "orcid", "evidence_url")}
    print("INFO: profiles: " + ", ".join(f"{k} {v}" for k, v in linked.items()))   # counts only
    data["leads"] = attach_images(data["leads"], pages, companies=not check_titles)
    pictured = sum(1 for lead in data["leads"] if lead.get("image"))
    print(f"INFO: images: {pictured} of {len(data['leads'])} leads")
    tagged = sum(1 for lead in data["leads"] if lead.get("match_tags"))
    print(f"INFO: rank: {len(data['leads'])} leads, {tagged} with match tags")
    reconcile_result_summary(data, before if isinstance(before, list) else [],
                             "people" if check_titles else "companies")
    return json.dumps(data)


async def find_companies(query, llm, resume_text="", resume_profile=None, memory="", plan=None):
    if PIPELINE == "legacy":
        return await _legacy_find_companies(query, llm, resume_text, resume_profile, memory)
    tasks = plan or (await plan_tasks(query, resume_profile, memory))[0]
    return await search(query, tasks, "COMPANY", resume_text, resume_profile, memory, COMPANY_SYNTHESIZER_PROMPT)


# ---------------------------------------------------------------------------
# Legacy path (DuckDuckGo URLs + scraper.py), for comparison in the eval
# ---------------------------------------------------------------------------

async def _legacy_find_leads(query, llm, resume_text="", resume_profile=None, memory=""):
    plan = await generate_plan(query, profile=resume_profile, memory=memory)
    urls = [step["url"] for step in plan]
    pages = await scrape_with_follow(urls, max_follows=4)
    await _render_js_pages(pages, llm, "extract all people names, titles and contact information")
    return await synthesize_results(query, pages, resume_text, memory=memory)


async def _legacy_find_companies(query, llm, resume_text="", resume_profile=None, memory=""):
    plan = await generate_plan(query, COMPANY_PLANNER_PROMPT, profile=resume_profile, memory=memory)
    urls = [step["url"] for step in plan]
    pages = await scrape_multiple(urls)
    await _render_js_pages(pages, llm, "extract all company names, titles and contact information")
    return await synthesize_results(query, pages, resume_text, COMPANY_SYNTHESIZER_PROMPT, memory=memory)


async def _render_js_pages(pages, llm, instruction):
    for page in pages:
        if not page.need_js:
            continue
        from browser_use.agent.service import Agent   # legacy path only; not installed on the server
        agent = Agent(llm=llm, task=f"Go to {page.url} and {instruction}", browser=get_browser(), max_actions_per_step=3, max_input_tokens=16000)
        result = await agent.run()
        page.text = result.final_result() or ""
        page.success = True


_browser = None


def get_browser():
    """One shared headless browser for the browser agent, made on first use. Only the legacy
    pipeline and /enrich use it; the default sources pipeline never starts a browser."""
    global _browser
    if _browser is None:
        from browser_use import Browser
        from browser_use.browser.browser import BrowserConfig
        _browser = Browser(config=BrowserConfig(headless=True))
    return _browser
