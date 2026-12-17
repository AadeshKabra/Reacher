"""web_query source: last-resort general web search through html.duckduckgo.com.

html.duckduckgo.com is the one search results page whose robots.txt allows crawling
(checked 2026-11-28; duckduckgo.com/html, Bing, Brave and Mojeek disallow it). One search
per task, then the top few result pages are fetched and read, so leads come from pages,
not from 2-line snippets.

DuckDuckGo rate-limits this endpoint and answers with HTTP 202 and a challenge page
when it does. That is reported as blocked, and the task returns nothing: we never try
to get around it. (As of 2026-11-28 it blocks the dev machine's IP.)

Run one task by hand from Backend/:
    .\\venv\\Scripts\\python.exe -m sources.web "nvidia machine learning engineer blog"
"""
from __future__ import annotations

import asyncio
import time
from urllib.parse import parse_qs, urlparse

from bs4 import BeautifulSoup

from sources.base import Found, Task, TaskResult
from sources.client import Site, new_client
from sources.company_site import extract_page, is_blocked
from sources.images import page_images
from sources.social import social_links

SEARCH_URL = "https://html.duckduckgo.com/html/"
BUDGET_S = 20.0
MAX_RESULTS = 8               # results kept from the search page
FETCH_TOP = 3                 # of those, pages fetched and read

# Never fetched: they block bots, and leads citing them can't be verified.
SKIP_DOMAINS = (
    "linkedin.com", "facebook.com", "instagram.com", "twitter.com", "x.com", "tiktok.com",
    "rocketreach.co", "zoominfo.com", "apollo.io", "signalhire.com", "contactout.com",
    "lusha.com", "theorg.com", "crunchbase.com", "glassdoor.com", "indeed.com",
)


def result_url(href: str) -> str | None:
    """DuckDuckGo wraps results as //duckduckgo.com/l/?uddg=<real url>. Returns the real URL."""
    if not href:
        return None
    if href.startswith("//"):
        href = "https:" + href
    p = urlparse(href)
    if p.netloc.endswith("duckduckgo.com"):
        if not p.path.startswith("/l/"):
            return None                                   # a DuckDuckGo page, not a result
        target = parse_qs(p.query).get("uddg", [None])[0]
        return target if target and target.startswith(("http://", "https://")) else None
    return href if href.startswith(("http://", "https://")) else None


def skipped_domain(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return any(host == d or host.endswith("." + d) for d in SKIP_DOMAINS)


def parse_results(html: str) -> list[tuple[str, str, str]]:
    """(url, title, snippet) for each organic result, in order, without ads or duplicates."""
    soup = BeautifulSoup(html, "html.parser")
    out, seen = [], set()
    for block in soup.select("div.result"):
        classes = block.get("class") or []
        if any("ad" == c or c.startswith("result--ad") for c in classes):
            continue
        link = block.select_one("a.result__a")
        if link is None:
            continue
        url = result_url(link.get("href", ""))
        if not url or url in seen:
            continue
        seen.add(url)
        snippet = block.select_one(".result__snippet")
        out.append((url, link.get_text(" ", strip=True),
                    snippet.get_text(" ", strip=True) if snippet else ""))
        if len(out) >= MAX_RESULTS:
            break
    return out


async def _run(site: Site, task: Task, result: TaskResult) -> None:
    query = " ".join([task.target, *[h for h in task.hints if h.lower() not in task.target.lower()]])
    r = await site.get(SEARCH_URL, params={"q": query[:300]})
    if r is None:
        result.error = "SearchUnavailable" if not result.skipped else "RobotsDisallowed"
        return
    # 202 with a challenge page is DuckDuckGo's rate limit ("bots use DuckDuckGo too").
    if r.status == 202 or is_blocked(r.status, r.text):
        result.blocked.append(SEARCH_URL)
        result.error = "Blocked"
        return
    if r.status >= 400:
        result.error = f"HTTP{r.status}"
        return

    hits = parse_results(r.text)
    readable = [h for h in hits if not skipped_domain(h[0])][:FETCH_TOP]
    pages = await asyncio.gather(*(site.get(url) for url, _t, _s in readable))
    read: set[str] = set()
    for (url, title, snippet), page in zip(readable, pages):
        if page is None or not page.is_html or page.status >= 400:
            continue
        if is_blocked(page.status, page.text):
            result.blocked.append(page.url)
            continue
        page_title, text, people = extract_page(page.text, page.url)
        imgs = page_images(page.text, page.url)
        result.found.append(Found(url=page.url, source="web", title=page_title or title, text=text,
                                  logo=imgs.logo, photo=imgs.photo, social=social_links(page.text, page.url)))
        for person in people:
            result.found.append(Found(url=page.url, source="web", title=page_title or title, person=person))
        read.add(url)
    # Results that weren't read still help the planner and synthesizer as pointers.
    for url, title, snippet in hits:
        if url not in read and snippet:
            result.found.append(Found(url=url, source="web", title=title, text=snippet, fetched=False))


async def run(task: Task, budget_s: float = BUDGET_S) -> TaskResult:
    """Run one web_query task. Never raises: problems are reported in the TaskResult."""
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
        sys.exit('usage: python -m sources.web "<query>" [hint ...]')
    res = asyncio.run(run(Task(kind="web_query", target=sys.argv[1], hints=sys.argv[2:])))
    print(res.summary())
    for f in res.found:
        print(f"  [{f.source}] {f.url}  ({len(f.text)} chars)  {f.title[:70]}")
