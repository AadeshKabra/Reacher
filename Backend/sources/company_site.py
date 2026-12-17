"""company_site source: find team, people, author and speaker pages on a company's own website.

Steps (most are small pure functions, so they can be tested offline):
  1. resolve_domain  "Nvidia" or "https://www.nvidia.com/en-us" -> "nvidia.com"
                     (a domain as given, else Wikidata's "official website", else a <name>.com guess)
  2. robots.txt      fetched once per host; every page fetch is checked against it
  3. candidates      URLs from the sitemap (follows sitemap indexes, reads .gz) plus homepage links;
                     a small best-first crawl adds more when the sitemap gives too few
  4. score_url       ranks URLs by path words ("team", "leadership", "author"...) and the task's hints
  5. fetch + extract the best few pages, politely: main text (trafilatura), title, and any
                     schema.org Person records in JSON-LD

Run one task by hand from Backend/:
    .\\venv\\Scripts\\python.exe -m sources.company_site nvidia.com "machine learning" research
"""
from __future__ import annotations

import asyncio
import heapq
import html as html_lib
import json
import re
import time
import zlib
from collections import deque
from urllib.parse import urldefrag, urljoin, urlparse

from bs4 import BeautifulSoup

try:
    import trafilatura
except ImportError:          # optional: falls back to BeautifulSoup text
    trafilatura = None

from sources.base import Found, PersonRecord, Task, TaskResult
from sources.client import PER_HOST, Resp, Site, new_client
from sources.images import page_images
from sources.social import social_links


BUDGET_S = 25.0              # whole task, including domain lookup
MAX_PAGES = 8                # pages finally fetched and returned
MIN_SCORE = 2                # a page must score this to be fetched: one weak signal
                             # ("/blog/some-post" or "teams" inside an article slug) isn't enough
MAX_CRAWL_PAGES = 12         # extra pages fetched only to discover links (when the sitemap is thin)
CRAWL_DEPTH = 2
MAX_SITEMAPS = 6             # sitemap files read per site
MAX_SITEMAP_URLS = 20_000
MAX_SITEMAP_BYTES = 5_000_000
MAX_TEXT = 15_000            # characters of page text kept per page
MIN_TEXT = 300               # below this, trafilatura probably dropped a name grid: use plain text
MAIN_TEXT_ENOUGH = 2_000     # main text this long is trusted even if the plain text is longer
THIN_WORDS = 200             # fewer words than this from a page: try its Markdown copy
MAX_MARKDOWN_BYTES = 1_000_000

WIKIDATA_API = "https://www.wikidata.org/w/api.php"


# ---------------------------------------------------------------------------
# 1. Domains (pure)
# ---------------------------------------------------------------------------

_DOMAIN_RE = re.compile(r"^(?=.{4,253}$)([a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,24}$")


def as_domain(value: str) -> str | None:
    """'https://www.NVIDIA.com/en-us' -> 'nvidia.com'. Not a plain domain -> None."""
    d = (value or "").strip().lower()
    d = re.sub(r"^[a-z]+://", "", d).split("/")[0].split("?")[0].split(":")[0]
    if d.startswith("www."):
        d = d[4:]
    return d if _DOMAIN_RE.match(d) else None


def same_site(url: str, domain: str) -> bool:
    """True for the domain itself and its subdomains (www., blog., research.)."""
    host = (urlparse(url).hostname or "").lower()
    return host == domain or host.endswith("." + domain)


def canonical(url: str) -> str:
    """Key for deduplication: no fragment, lowercase host, no trailing slash."""
    url, _frag = urldefrag(url)
    p = urlparse(url)
    path = p.path.rstrip("/") or "/"
    query = f"?{p.query}" if p.query else ""
    return f"{p.scheme.lower()}://{(p.netloc or '').lower()}{path}{query}"


# ---------------------------------------------------------------------------
# 4. URL scoring (pure)
# ---------------------------------------------------------------------------

# Path words that point to pages listing people. A whole segment ("our-team") or one token ("team").
PATH_WORDS = {
    "our-team": 6, "meet-the-team": 6, "the-team": 6,
    "team": 5, "people": 5, "leadership": 5, "founders": 5,
    "teams": 4, "leaders": 4, "executives": 4, "staff": 4, "faculty": 4,
    "author": 4, "authors": 4, "contributors": 4, "speaker": 4, "speakers": 4, "researchers": 4,
    "about-us": 3, "who-we-are": 3, "management": 3, "directory": 3, "scientists": 3,
    "about": 2, "research": 2, "board": 2,
    "engineering": 1, "blog": 1, "company": 1, "labs": 1,
}

# Subdomains whose pages are written by, or list, a company's people.
SUBDOMAIN_WORDS = {
    "blog": 2, "blogs": 2, "engineering": 2, "research": 2, "labs": 1, "ai": 1,
    "people": 5, "team": 5, "about": 2, "newsroom": 1,
}

# Sites where path segments are user or org names ("huggingface.co/rc-hack-team/model"), so a
# "team" inside a segment means nothing. On these, only whole-segment words ("/blog") count.
USER_CONTENT_SITES = {
    "huggingface.co", "github.com", "gitlab.com", "medium.com", "substack.com", "dev.to", "kaggle.com",
}

# Words that point to people even inside a longer segment ("research-team", "meet-our-speakers").
# The rest of PATH_WORDS only count as a whole segment: "management", "founders" or "about"
# inside a slug is usually a product or article ("money-management", "founders-fund").
TOKEN_WORDS = {
    "team", "teams", "people", "leadership", "leaders", "executives", "staff", "faculty",
    "author", "authors", "contributors", "speaker", "speakers", "researchers", "scientists",
}

# Tokens that mark pages that rarely name people (or that we should not crawl).
BAD_WORDS = {
    "careers", "jobs", "job", "product", "products", "pricing", "docs", "documentation",
    "legal", "privacy", "terms", "cookies", "cookie", "login", "signin", "signup", "register",
    "cart", "shop", "store", "download", "downloads", "support", "help", "search",
    "tag", "tags", "category", "categories", "feed", "rss", "wp", "cdn", "cgi", "api",
}

# First path segments that are language versions of the site. Two-letter codes are a short
# list on purpose: words like "ai" or "ml" must not count as locales. "xx-yy" codes are
# matched by pattern. English variants (en-gb) get a small penalty, other languages a big one,
# so the en-us copy wins when a site has both.
LOCALES = {
    "de", "fr", "es", "it", "ja", "jp", "ko", "kr", "zh", "cn", "tw", "pt", "br", "ru", "nl",
    "sv", "pl", "tr", "ar", "he", "id", "th", "vi", "cs", "da", "fi", "no", "nb", "uk", "el",
    "hu", "ro",
}
_LOCALE_PAIR = re.compile(r"^[a-z]{2}[-_][a-z]{2}$")


def _locale_penalty(seg: str) -> float | None:
    """Penalty for a first path segment that is a locale, or None if it isn't one."""
    if seg in ("en", "en-us", "en_us"):
        return 0.0
    if _LOCALE_PAIR.match(seg):
        return 1.0 if seg.startswith("en") else 3.0
    return 3.0 if seg in LOCALES else None


def locale_free_key(url: str) -> str:
    """canonical() without a leading locale, so /en-gb/team and /en-us/team count as one page."""
    key = canonical(url)
    p = urlparse(key)
    segs = p.path.split("/")
    if len(segs) > 1 and _locale_penalty(segs[1]) is not None:
        segs = [""] + segs[2:]
    return key.replace(p.path, "/".join(segs) or "/", 1)

_SKIP_EXT = re.compile(r"\.(pdf|jpe?g|png|gif|svg|webp|ico|zip|gz|mp4|mp3|mov|xml|css|js|json|txt|csv)$")
_HINT_STOP = {"the", "and", "for", "with", "at", "of", "in", "who", "engineer", "engineers"}


def _tokens(text: str) -> list[str]:
    return [t for t in re.split(r"[^a-z0-9]+", text.lower()) if t]


def subdomain_score(url: str) -> float:
    """blog.cloudflare.com, research.google: the subdomain itself says the site is about people's work."""
    labels = (urlparse(url).hostname or "").lower().split(".")
    if len(labels) < 3 or labels[0] == "www":
        return 0.0
    return SUBDOMAIN_WORDS.get(labels[0], 0.0)


def score_url(url: str, hints: list[str] | tuple = ()) -> float:
    """How likely a URL is to list people. Above 0 means worth fetching.

    Hints only add points to pages that already show a people signal (a people word in
    the path, or a blog/research subdomain). Otherwise a hint like "security" would make
    /solutions/security outrank real team and author pages (eval 2026-11-30, Cloudflare).
    """
    p = urlparse(url)
    path = p.path.lower().rstrip("/")
    if _SKIP_EXT.search(path):
        return -10.0
    host_score = subdomain_score(url)
    segs = [s for s in path.split("/") if s]
    if not segs:
        return host_score                            # a homepage: only a blog/research subdomain counts

    people = host_score                              # positive signals only
    strong = host_score > 0                          # a signal that lets hints add points
    host = (p.hostname or "").lower()
    user_content = any(host == d or host.endswith("." + d) for d in USER_CONTENT_SITES)
    penalties = 0.0
    path_tokens: set[str] = set()
    for i, seg in enumerate(segs):
        toks = _tokens(seg)
        path_tokens.update(toks)
        penalty = _locale_penalty(seg) if i == 0 else None
        if penalty is not None:
            penalties += penalty                     # a regional or translated copy
            continue
        if seg in PATH_WORDS:
            people += PATH_WORDS[seg]
            strong = True
        elif user_content:
            pass                                     # a username like "rc-hack-team": not a team page
        else:
            word = max((PATH_WORDS.get(t, 0) for t in toks if t in TOKEN_WORDS), default=0)
            # A word inside a long slug is an article title ("building-the-executive-team"),
            # not a team page, so it barely counts and doesn't let hints add points.
            if len(toks) >= 4:
                people += min(word, 1)
            else:
                people += word
                strong = strong or word > 0
        if any(t in BAD_WORDS for t in toks):
            penalties += 4

    score = people - penalties
    if strong:
        for hint in hints:
            for t in _tokens(hint):
                if len(t) >= 2 and t not in _HINT_STOP and t in path_tokens:
                    score += 2

    if p.query:
        score -= 2
    score -= 0.5 * max(0, len(segs) - 3)            # deep pages are usually single articles
    return score


def score_sitemap(url: str) -> int:
    """Which child sitemaps of a sitemap index to read first."""
    toks = set(_tokens(urlparse(url).path))
    good = {"page", "pages", "team", "about", "people", "company", "author", "authors",
            "blog", "post", "posts", "general", "main", "en"}
    bad = {"product", "products", "image", "images", "video", "videos", "jobs", "job", "store"}
    return 3 * len(toks & good) - 3 * len(toks & bad)


# ---------------------------------------------------------------------------
# 3. Sitemaps and links (pure)
# ---------------------------------------------------------------------------

_LOC_RE = re.compile(r"<(?:\w+:)?loc>\s*(?:<!\[CDATA\[)?\s*([^<\s\]]+)\s*(?:\]\]>)?\s*</(?:\w+:)?loc>", re.I)


def _gunzip_capped(data: bytes, limit: int = MAX_SITEMAP_BYTES) -> bytes:
    """Decompress at most `limit` bytes, so a gzip bomb can't fill memory."""
    try:
        return zlib.decompressobj(16 + zlib.MAX_WBITS).decompress(data, limit)
    except zlib.error:
        return b""


def parse_sitemap(data: bytes) -> tuple[str, list[str]]:
    """('index', child sitemap URLs) or ('urlset', page URLs).

    Regex instead of an XML parser: it survives truncated files, any namespace prefix,
    and can't be attacked with entity expansion.
    """
    if data[:2] == b"\x1f\x8b":
        data = _gunzip_capped(data)
    text = data[:MAX_SITEMAP_BYTES].decode("utf-8", errors="replace")
    kind = "index" if re.search(r"<(?:\w+:)?sitemapindex[\s>]", text, re.I) else "urlset"
    locs = [html_lib.unescape(m) for m in _LOC_RE.findall(text)]
    return kind, [u for u in locs if u.startswith(("http://", "https://"))]


def extract_links(html: str, page_url: str, domain: str) -> list[str]:
    """Same-site http(s) links on a page, absolute, without fragments, in page order."""
    soup = BeautifulSoup(html, "html.parser")
    out, seen = [], set()
    for a in soup.find_all("a", href=True):
        href = a["href"].strip()
        if href.startswith(("mailto:", "tel:", "javascript:", "#")):
            continue
        url = urldefrag(urljoin(page_url, href))[0]
        if url.startswith(("http://", "https://")) and same_site(url, domain):
            key = canonical(url)
            if key not in seen:
                seen.add(key)
                out.append(url)
    return out


# ---------------------------------------------------------------------------
# 5. Page content (pure)
# ---------------------------------------------------------------------------

_BLOCK_PHRASES = (
    "unusual traffic", "are you a robot", "verify you are human", "attention required",
    "checking your browser", "access denied", "cf-chl-", "request unsuccessful",
)


def is_blocked(status: int, html: str) -> bool:
    """A refusal page rather than content. Blocked pages are reported, never sent to the LLM."""
    if status in (401, 403, 429):
        return True
    head = html[:5000].lower()
    if any(p in head for p in _BLOCK_PHRASES):
        return True
    # "captcha" alone is common in contact-form scripts; only count it on near-empty pages.
    return "captcha" in head and len(html) < 3000


def plausible_name(name: str) -> bool:
    """Cheap filter for JSON-LD "Person" names that are really orgs or labels.

    Phase 2 verification is the real check; this only drops the obvious ones.
    """
    words = name.split()
    return (
        1 <= len(words) <= 5
        and not re.search(r"[\d&@|/:]", name)
        and not any(w.lower() in {"team", "inc", "inc.", "llc", "ltd", "datasets", "staff"} for w in words)
    )


def _person_from_jsonld(node: dict) -> PersonRecord | None:
    name = node.get("name")
    if not isinstance(name, str) or not plausible_name(" ".join(name.split())):
        return None

    def first_str(v):
        if isinstance(v, list):
            v = next((x for x in v if isinstance(x, str)), None)
        return v.strip() if isinstance(v, str) else None

    works = node.get("worksFor") or node.get("affiliation")
    if isinstance(works, list):
        works = works[0] if works else None
    company = works.get("name") if isinstance(works, dict) else works
    email = first_str(node.get("email"))
    if email and email.lower().startswith("mailto:"):
        email = email[7:]
    return PersonRecord(
        name=" ".join(name.split()),
        title=first_str(node.get("jobTitle")) or "",
        company=company.strip() if isinstance(company, str) else "",
        email=email or None,
        profile_url=first_str(node.get("url")) or first_str(node.get("sameAs")),
    )


def jsonld_people(soup: BeautifulSoup) -> list[PersonRecord]:
    """schema.org Person records anywhere in the page's JSON-LD (team members, article authors)."""
    people: dict[str, PersonRecord] = {}
    for script in soup.find_all("script", attrs={"type": re.compile(r"ld\+json", re.I)}):
        try:
            data = json.loads(script.string or script.get_text() or "")
        except ValueError:
            continue
        queue, steps = deque([data]), 0
        while queue and steps < 1000:
            steps += 1
            node = queue.popleft()
            if isinstance(node, list):
                queue.extend(node)
                continue
            if not isinstance(node, dict):
                continue
            types = node.get("@type")
            types = types if isinstance(types, list) else [types]
            if "Person" in types:
                person = _person_from_jsonld(node)
                if person and person.name.lower() not in people:
                    people[person.name.lower()] = person
            queue.extend(v for v in node.values() if isinstance(v, (dict, list)))
    return list(people.values())


def extract_page(html: str, url: str) -> tuple[str, str, list[PersonRecord]]:
    """(title, main text, JSON-LD people) for one HTML page."""
    soup = BeautifulSoup(html, "html.parser")
    title = soup.title.get_text(" ", strip=True) if soup.title else ""
    people = jsonld_people(soup)                     # before scripts are removed below

    main = ""
    if trafilatura is not None:
        main = trafilatura.extract(
            html, url=url, favor_recall=True, include_comments=False, include_tables=True,
        ) or ""

    # Team pages are often grids of short name cards, which main-text extractors drop as
    # boilerplate. On NVIDIA's research "people" pages trafilatura returned 515 chars of
    # menu-icon text and none of the names. So also take the plain text without menus,
    # header and footer, and pick between the two.
    for tag in soup(["script", "style", "noscript", "svg", "template", "nav", "header", "footer"]):
        tag.decompose()
    plain = soup.get_text("\n", strip=True)
    return title, choose_text(main, plain)[:MAX_TEXT], people


def choose_text(main: str, plain: str) -> str:
    """Pick trafilatura's main text or the menu-free plain text.

    Plain wins when main is short, when main came from the menus (most of its lines are
    not in the menu-free text), or when main is modest and plain is much longer.
    """
    if len(main) < MIN_TEXT:
        return plain
    plain_lines = {line.strip() for line in plain.splitlines() if line.strip()}
    main_lines = [line.strip() for line in main.splitlines() if line.strip()]
    in_plain = sum(1 for line in main_lines if line in plain_lines)
    if main_lines and in_plain / len(main_lines) < 0.5:
        return plain
    if len(main) < MAIN_TEXT_ENOUGH and len(plain) > 3 * len(main):
        return plain
    return main


# ---------------------------------------------------------------------------
# Markdown copies (pure)
# ---------------------------------------------------------------------------
# Some sites publish a Markdown copy of each page for AI tools and announce it in the HTML:
#   <link rel="alternate" type="text/markdown" href=".../people-a-d.md">
# NVIDIA's research "people" directories load their names with JavaScript, so the HTML gave
# Reacher ~140 words of menus; the .md copy lists every researcher with a profile link
# (checked 2026-12-04). Reading it needs no browser and no LLM.

def markdown_alternate(html: str, page_url: str, domain: str) -> str | None:
    """URL of the page's own Markdown copy, if the HTML declares one on the same site."""
    soup = BeautifulSoup(html, "html.parser")
    for link in soup.find_all("link", href=True):
        rel = link.get("rel") or []
        rels = {r.lower() for r in (rel if isinstance(rel, list) else rel.split())}
        if "alternate" not in rels or (link.get("type") or "").lower().split(";")[0].strip() != "text/markdown":
            continue
        url = urldefrag(urljoin(page_url, link["href"].strip()))[0]
        if urlparse(url).scheme in ("http", "https") and same_site(url, domain):
            return url
    return None


_MD_LINK = re.compile(r"!?\[([^\]]*)\]\(\s*([^)\s]+)(?:\s+\"[^\"]*\")?\s*\)")


def markdown_text(md: str) -> str:
    """Plain text from Markdown, keeping link targets next to their text:
    '#### [Timo Aila](https://research.nvidia.com/person/timo-aila)' ->
    'Timo Aila (https://research.nvidia.com/person/timo-aila)'. Images are dropped."""
    lines = []
    for line in md.splitlines():
        line = _MD_LINK.sub(lambda m: "" if m.group(0).startswith("!")
                            else f"{m.group(1)} ({m.group(2)})" if m.group(1) else m.group(2), line)
        line = re.sub(r"^\s{0,3}(#{1,6}|>|[-*+]|\d+\.)\s+", "", line)   # headings, quotes, list marks
        line = re.sub(r"(\*\*|__|`)", "", line).strip()                  # bold, code marks
        if line:
            lines.append(line)
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Steps that need the network
# ---------------------------------------------------------------------------

async def _wikidata_domain(site: Site, name: str) -> str | None:
    """Official website (property P856) of the best Wikidata match for a company name.

    This is an API made for programs, so its usage policy applies rather than robots.txt.
    """
    found = await site.get(WIKIDATA_API, check_robots=False, params={
        "action": "wbsearchentities", "search": name, "language": "en",
        "type": "item", "limit": "5", "format": "json",
    })
    if found is None or found.status != 200:
        return None
    try:
        ids = [hit["id"] for hit in json.loads(found.body).get("search", [])]
    except (ValueError, KeyError, TypeError):
        return None
    if not ids:
        return None

    entities = await site.get(WIKIDATA_API, check_robots=False, params={
        "action": "wbgetentities", "ids": "|".join(ids), "props": "claims", "format": "json",
    })
    if entities is None or entities.status != 200:
        return None
    try:
        data = json.loads(entities.body).get("entities", {})
    except ValueError:
        return None
    for qid in ids:                                   # keep Wikidata's ranking: first match with a website wins
        for claim in data.get(qid, {}).get("claims", {}).get("P856", []):
            value = claim.get("mainsnak", {}).get("datavalue", {}).get("value")
            domain = as_domain(value) if isinstance(value, str) else None
            if domain:
                return domain
    return None


async def resolve_domain(site: Site, target: str) -> str | None:
    domain = as_domain(target)
    if domain:
        return domain
    domain = await _wikidata_domain(site, target)
    if domain:
        return domain
    # Last try: "<name>.com", accepted only if the homepage title mentions the name.
    slug = re.sub(r"[^a-z0-9]", "", target.lower())
    first_word = (_tokens(target) or [""])[0]
    if not slug or not first_word:
        return None
    guess = f"{slug}.com"
    r = await site.get(f"https://{guess}/")
    if r and r.status < 400 and r.is_html:
        title, _text, _people = extract_page(r.text[:200_000], r.url)
        if first_word in title.lower():
            return guess
    return None


async def sitemap_urls(site: Site, base: str) -> list[str]:
    rp = await site.robots_for(base + "/")
    queue = deque(rp.site_maps() or [base + "/sitemap.xml", base + "/sitemap_index.xml"])
    seen: set[str] = set()
    urls: list[str] = []
    reads = 0
    while queue and reads < MAX_SITEMAPS and len(urls) < MAX_SITEMAP_URLS:
        sm = queue.popleft()
        if sm in seen:
            continue
        seen.add(sm)
        r = await site.get(sm, max_bytes=MAX_SITEMAP_BYTES)
        reads += 1
        if r is None or r.status != 200:
            continue
        kind, locs = parse_sitemap(r.body)
        if kind == "index":
            queue.extend(sorted(locs, key=score_sitemap, reverse=True)[:MAX_SITEMAPS])
        else:
            urls.extend(locs)
    return urls[:MAX_SITEMAP_URLS]


async def crawl(site: Site, start: list[str], domain: str, hints: list[str],
                pages: dict[str, Resp]) -> list[str]:
    """Best-first crawl: always open the most promising link next. Returns every link seen.

    Fetched pages are stored in `pages`, so they aren't fetched again later.
    """
    heap = [(-score_url(u, hints), 1, u) for u in start if score_url(u, hints) >= 1]
    heapq.heapify(heap)
    seen = {canonical(u) for u in start}
    links = list(start)
    fetched = 0
    while heap and fetched < MAX_CRAWL_PAGES and site.time_left() > 5:
        batch = [heapq.heappop(heap) for _ in range(min(PER_HOST, len(heap)))]
        resps = await asyncio.gather(*(site.get(u) for _s, _d, u in batch))
        for (_s, depth, url), r in zip(batch, resps):
            fetched += 1
            if r is None or r.status >= 400 or not r.is_html:
                continue
            pages[canonical(url)] = r
            if depth >= CRAWL_DEPTH:
                continue
            for link in extract_links(r.text, r.url, domain):
                key = canonical(link)
                if key in seen:
                    continue
                seen.add(key)
                links.append(link)
                s = score_url(link, hints)
                if s >= 1:
                    heapq.heappush(heap, (-s, depth + 1, link))
    return links


async def _markdown_copy(site: Site, html: str, page_url: str, domain: str) -> str | None:
    """Text of the page's declared Markdown copy (the caller appends it to the page text).

    Fetched through site.get, so robots.txt, the per-host limit and the deadline apply.
    The lead still cites the HTML page: it's the same content, and the page people open."""
    url = markdown_alternate(html, page_url, domain)
    if not url:
        return None
    r = await site.get(url, max_bytes=MAX_MARKDOWN_BYTES)
    if r is None or r.status != 200 or r.truncated or "html" in r.content_type:
        return None                       # an HTML reply means the .md URL isn't really Markdown
    return markdown_text(r.text)[:MAX_TEXT] or None


async def _run(site: Site, task: Task, result: TaskResult) -> None:
    domain = await resolve_domain(site, task.target)
    if not domain:
        result.error = "DomainNotFound"
        return

    home = await site.get(f"https://{domain}/")
    if home is None and result.skipped:
        result.error = "RobotsDisallowed"
        return
    if home is None or home.status >= 400 or not home.is_html:
        if home is not None and is_blocked(home.status, home.text):
            result.blocked.append(home.url)
        result.error = "HomepageUnreachable"
        return
    if is_blocked(home.status, home.text):
        result.blocked.append(home.url)
        result.error = "Blocked"
        return

    # Follow redirects: nvidia.com -> www.nvidia.com, or a renamed company's new domain.
    p = urlparse(home.url)
    base = f"{p.scheme}://{p.netloc}"
    domain = as_domain(p.hostname or "") or domain
    hints = task.hints

    candidates = extract_links(home.text, home.url, domain)
    candidates += [u for u in await sitemap_urls(site, base) if same_site(u, domain)]

    pages: dict[str, Resp] = {}
    good = {canonical(u) for u in candidates if score_url(u, hints) >= MIN_SCORE}
    if len(good) < MAX_PAGES:
        candidates = await crawl(site, candidates, domain, hints, pages)

    # Best MAX_PAGES distinct pages; language copies of one page count once (best-scoring copy wins).
    best: dict[str, tuple[float, str]] = {}
    for u in candidates:
        s = score_url(u, hints)
        key = locale_free_key(u)
        if s >= MIN_SCORE and (key not in best or s > best[key][0]):
            best[key] = (s, u)
    chosen = sorted(best.items(), key=lambda kv: kv[1][0], reverse=True)[:MAX_PAGES]

    async def load(url: str) -> Resp | None:
        return pages.get(canonical(url)) or await site.get(url)

    resps = await asyncio.gather(*(load(u) for _k, (_s, u) in chosen))
    seen_final: set[str] = set()
    for r in resps:
        if r is None or not r.is_html:
            continue
        final = locale_free_key(r.url)               # two candidates can redirect to one page
        if final in seen_final:
            continue
        seen_final.add(final)
        html = r.text
        if is_blocked(r.status, html):
            result.blocked.append(r.url)
            continue
        if r.status >= 400:
            continue
        title, text, people = extract_page(html, r.url)
        if len(text.split()) < THIN_WORDS:
            # Keep both, don't compare lengths: a name list is short (31 NVIDIA researchers =
            # 100 words with links) yet worth more than 142 words of menus. Markdown first,
            # because the synthesizer reads only the first 3,000 characters of a page.
            md = await _markdown_copy(site, html, r.url, domain)
            if md:
                text = f"{md}\n\n{text}"[:MAX_TEXT]
        imgs = page_images(html, r.url)
        result.found.append(Found(url=r.url, source="crawl", title=title, text=text,
                                  logo=imgs.logo, photo=imgs.photo, social=social_links(html, r.url)))
        for person in people:
            result.found.append(Found(url=r.url, source="crawl", title=title, person=person))


async def run(task: Task, budget_s: float = BUDGET_S) -> TaskResult:
    """Run one company_site task. Never raises: problems are reported in the TaskResult."""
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

    sys.stdout.reconfigure(encoding="utf-8", errors="replace")   # Windows console + non-ASCII names
    if len(sys.argv) < 2:
        sys.exit('usage: python -m sources.company_site <domain or company> [hint ...]')
    res = asyncio.run(run(Task(kind="company_site", target=sys.argv[1], hints=sys.argv[2:])))
    print(res.summary())
    for f in res.found:
        if f.person:
            p = f.person
            print(f"  person  {p.name} | {p.title} | {p.company} | {f.url}")
        else:
            print(f"  page    {f.url}  ({len(f.text)} chars)  {f.title[:70]}")
    for u in res.skipped[:10]:
        print(f"  robots  {u}")
    for u in res.blocked[:10]:
        print(f"  blocked {u}")
