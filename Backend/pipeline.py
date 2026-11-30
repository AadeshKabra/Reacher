"""PERSON and COMPANY search: plan → run sources → synthesize.

Two paths, chosen with REACHER_PIPELINE in .env:
- "sources" (default): the planner returns tasks, Reacher's own source modules run them
  (sources/), and the synthesizer reads the pages they found.
- "legacy": the old path. The planner writes DuckDuckGo URLs and scraper.py fetches them.
  Kept so the eval can compare both (`$env:REACHER_PIPELINE = "legacy"`).
"""
import json
import os

from browser_use import Browser
from browser_use.agent.service import Agent
from browser_use.browser.browser import BrowserConfig

from llm_provider import LLMUnavailableError
from planner import (
    COMPANY_PLANNER_PROMPT, COMPANY_SYNTHESIZER_PROMPT, generate_plan, route_and_plan, synthesize_results,
)
from scraper import ScrapedPage, scrape_multiple, scrape_with_follow
from sources import Task, TaskResult, run_tasks
from sources.web import SEARCH_URL
from ranking import rank_leads
from verify import verify_result

PIPELINE = os.getenv("REACHER_PIPELINE", "sources").strip().lower()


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


async def collect_pages(tasks: list[Task]) -> list[ScrapedPage]:
    """Run the tasks and return pages. The eval wraps this function to see what was fetched."""
    results = await run_tasks(tasks)
    for result in results:
        print(f"INFO: {log_line(result)}")
    return results_to_pages(results)


async def plan_tasks(query, resume_profile=None, memory="") -> list[Task]:
    """Tasks for a query whose mode is already known (the eval, or the classifier fallback)."""
    try:
        _mode, tasks = await route_and_plan(query, profile=resume_profile, memory=memory)
    except LLMUnavailableError:
        raise
    except Exception as e:
        print(f"WARNING: planning failed ({type(e).__name__}); using a plain web search")
        tasks = []
    return tasks or [Task(kind="web_query", target=query[:200], goal="results for the query")]


async def find_leads(query, llm, resume_text="", resume_profile=None, memory="", plan=None):
    """plan: tasks from route_and_plan, when /processQuery already planned. Otherwise planned here."""
    if PIPELINE == "legacy":
        return await _legacy_find_leads(query, llm, resume_text, resume_profile, memory)
    tasks = plan or await plan_tasks(query, resume_profile, memory)
    pages = await collect_pages(tasks)
    raw = await synthesize_results(query, pages, resume_text, memory=memory)
    return _finalize(raw, pages, resume_profile, check_titles=True)


def _finalize(raw: str, pages, resume_profile, check_titles: bool) -> str:
    """Phase 2 then Phase 3: keep only leads backed by a fetched page (verify.py), then rank
    them against the résumé with grounded match tags (ranking.py). Logs counts, never names."""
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
    profile = resume_profile.model_dump() if hasattr(resume_profile, "model_dump") else resume_profile
    data["leads"] = rank_leads(data.get("leads") or [], pages, profile, companies=not check_titles)
    tagged = sum(1 for lead in data["leads"] if lead.get("match_tags"))
    print(f"INFO: rank: {len(data['leads'])} leads, {tagged} with match tags")
    return json.dumps(data)


async def find_companies(query, llm, resume_text="", resume_profile=None, memory="", plan=None):
    if PIPELINE == "legacy":
        return await _legacy_find_companies(query, llm, resume_text, resume_profile, memory)
    tasks = plan or await plan_tasks(query, resume_profile, memory)
    pages = await collect_pages(tasks)
    raw = await synthesize_results(query, pages, resume_text, COMPANY_SYNTHESIZER_PROMPT, memory=memory)
    return _finalize(raw, pages, resume_profile, check_titles=False)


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
        agent = Agent(llm=llm, task=f"Go to {page.url} and {instruction}", browser=browser, max_actions_per_step=3, max_input_tokens=16000)
        result = await agent.run()
        page.text = result.final_result() or ""
        page.success = True


browser = Browser(config=BrowserConfig(headless=True))
