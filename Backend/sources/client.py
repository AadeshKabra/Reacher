"""Polite HTTP for every source: robots.txt, a per-host limit, a pause, size caps and a deadline.

Each task gets one Site. Pages are checked against robots.txt; public APIs made for
programs (Wikidata, Greenhouse, Lever, Ashby) are called with check_robots=False,
because their own usage policies apply instead.
"""
from __future__ import annotations

import asyncio
import json
import os
import time
from dataclasses import dataclass
from urllib.parse import urlparse
from urllib.robotparser import RobotFileParser

import httpx

from sources.base import TaskResult

# Honest User-Agent. Set REACHER_USER_AGENT in .env to add a project URL or contact,
# e.g. "ReacherBot/0.1 (+https://github.com/you/reacher)". Wikidata's API policy asks for one.
USER_AGENT = os.getenv("REACHER_USER_AGENT", "ReacherBot/0.1")

REQUEST_TIMEOUT = 10.0
PER_HOST = 2                 # at most 2 requests in flight to one host
DELAY_S = 0.5                # pause after each request, inside the per-host slot
MAX_PAGE_BYTES = 2_000_000   # HTML pages
MAX_API_BYTES = 25_000_000   # JSON APIs: Ashby sent 14.7 MB for OpenAI's 876 jobs


@dataclass
class Resp:
    url: str                  # final URL after redirects
    status: int
    content_type: str
    body: bytes
    encoding: str
    truncated: bool = False   # body hit the size cap: JSON from it won't parse

    @property
    def text(self) -> str:
        return self.body.decode(self.encoding or "utf-8", errors="replace")

    @property
    def is_html(self) -> bool:
        return not self.content_type or "html" in self.content_type

    def json(self):
        """Parsed JSON, or None if the body is cut off or isn't JSON."""
        if self.truncated:
            return None
        try:
            return json.loads(self.body)
        except ValueError:
            return None


class Site:
    """One task's HTTP state: client, per-host limits, robots.txt cache, deadline, report lists."""

    def __init__(self, client: httpx.AsyncClient, deadline: float, result: TaskResult):
        self.client = client
        self.deadline = deadline
        self.result = result
        self.slots: dict[str, asyncio.Semaphore] = {}
        self.robots: dict[str, RobotFileParser] = {}
        self.robots_lock = asyncio.Lock()

    def time_left(self) -> float:
        return self.deadline - time.monotonic()

    async def robots_for(self, url: str) -> RobotFileParser:
        p = urlparse(url)
        origin = f"{p.scheme}://{p.netloc}".lower()
        async with self.robots_lock:
            if origin not in self.robots:
                rp = RobotFileParser()
                r = await self.get(origin + "/robots.txt", check_robots=False, max_bytes=500_000)
                if r is None or r.status >= 500 or r.status in (401, 403):
                    rp.disallow_all = True           # unreachable or refused: don't crawl
                elif r.status >= 400:
                    rp.allow_all = True              # no robots.txt: everything allowed
                else:
                    rp.parse(r.text.splitlines())
                rp.modified()                        # can_fetch() says no until this is set
                self.robots[origin] = rp
            return self.robots[origin]

    async def allowed(self, url: str) -> bool:
        rp = await self.robots_for(url)
        if rp.can_fetch(USER_AGENT, url):
            return True
        self.result.skipped.append(url)
        return False

    async def get(self, url: str, *, check_robots: bool = True, params: dict | None = None,
                  max_bytes: int = MAX_PAGE_BYTES, timeout: float = REQUEST_TIMEOUT) -> Resp | None:
        """GET with robots.txt, a per-host limit, a pause, a size cap and the task deadline.

        Returns None when skipped, out of time or on a network error.
        """
        if self.time_left() < 1:
            return None
        if check_robots and not await self.allowed(url):
            return None
        host = (urlparse(url).hostname or "").lower()
        slot = self.slots.setdefault(host, asyncio.Semaphore(PER_HOST))
        async with slot:
            try:
                limit = max(1.0, min(timeout, self.time_left()))
                async with self.client.stream("GET", url, params=params, timeout=limit) as r:
                    chunks, size, truncated = [], 0, False
                    async for chunk in r.aiter_bytes():
                        chunks.append(chunk)
                        size += len(chunk)
                        if size > max_bytes:
                            truncated = True
                            break
                    return Resp(
                        url=str(r.url), status=r.status_code,
                        content_type=r.headers.get("content-type", "").lower(),
                        body=b"".join(chunks), encoding=r.charset_encoding or "utf-8",
                        truncated=truncated,
                    )
            except (httpx.HTTPError, UnicodeError):
                return None
            finally:
                await asyncio.sleep(DELAY_S)


def new_client() -> httpx.AsyncClient:
    return httpx.AsyncClient(
        headers={"User-Agent": USER_AGENT, "Accept-Language": "en"},
        follow_redirects=True,
    )
