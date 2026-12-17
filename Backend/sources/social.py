"""LinkedIn and X profile links that people published themselves (pure, no network).

Reacher never fetches LinkedIn or X (they need a login, block bots and forbid scraping).
It only reads links to them that appear on pages it already fetched or in APIs it already
called:
- a team, author or speaker page: the LinkedIn/X icon next to a person's name;
- GitHub: the profile's twitter_username, and its blog field when that is a LinkedIn URL;
- OpenAlex: the author's ORCID (their self-curated profile; Reacher links it but can't read
  it: pub.orcid.org's robots.txt disallows everything).

Each link is stored with its context, the text of the smallest element around it that has
some words (the person card). profiles.py (Backend/) gives a lead the link whose context has
the lead's name, and only when exactly one such link exists for that site.

    social_links(html, page_url) -> [SocialLink(context="Jane Doe Staff Engineer", kind="linkedin",
                                                 url="https://www.linkedin.com/in/janedoe")]
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import unquote, urljoin, urlparse

from bs4 import BeautifulSoup

MAX_CONTEXT_WORDS = 80     # bigger than a person card: the link can't be tied to one person
MAX_LEVELS = 6             # how far up from the link to look for its card
MAX_LINKS = 300            # per page

_LINKEDIN_SLUG = re.compile(r"^[A-Za-z0-9\-_%.]{3,100}$")
_X_HANDLE = re.compile(r"^[A-Za-z0-9_]{1,15}$")
_X_RESERVED = {"home", "intent", "share", "search", "hashtag", "i", "login", "signup", "explore",
               "settings", "messages", "notifications", "privacy", "tos", "about", "compose", "widgets"}
_ORCID = re.compile(r"^(?:https?://)?(?:www\.)?orcid\.org/(\d{4}-\d{4}-\d{4}-\d{3}[\dX])/?$", re.I)


@dataclass(frozen=True)
class SocialLink:
    context: str   # text around the link (or the person's name, for API data)
    kind: str      # "linkedin", "x" or "orcid"
    url: str       # canonical, https


def linkedin_url(value) -> str | None:
    """'linkedin.com/in/jane-doe-12/?trk=x' -> 'https://www.linkedin.com/in/jane-doe-12'.
    Personal profiles only: /company/, /school/, /posts/ and search pages are not a person."""
    if not isinstance(value, str):
        return None
    v = value.strip()
    if not re.match(r"^https?://", v, re.I):
        v = "https://" + v.lstrip("/")
    p = urlparse(v)
    host = (p.hostname or "").lower()
    if not (host == "linkedin.com" or host.endswith(".linkedin.com")) or p.username or p.password:
        return None
    parts = [s for s in p.path.split("/") if s]
    if len(parts) < 2 or parts[0].lower() not in ("in", "pub"):
        return None
    slug = parts[1]
    if not _LINKEDIN_SLUG.match(slug) or "<" in unquote(slug):
        return None
    return f"https://www.linkedin.com/in/{slug}"


def x_url(value) -> str | None:
    """'https://twitter.com/JaneDoe?lang=en', 'x.com/janedoe' or a bare handle '@janedoe'
    -> 'https://x.com/JaneDoe'. Not tweets, hashtags, intents or share links."""
    if not isinstance(value, str):
        return None
    v = value.strip()
    if _X_HANDLE.match(v.lstrip("@")) and "/" not in v and "." not in v:
        handle = v.lstrip("@")
    else:
        if not re.match(r"^https?://", v, re.I):
            v = "https://" + v.lstrip("/")
        p = urlparse(v)
        host = (p.hostname or "").lower().removeprefix("www.").removeprefix("mobile.")
        if host not in ("x.com", "twitter.com") or p.username or p.password:
            return None
        parts = [s for s in p.path.split("/") if s]
        if len(parts) != 1:
            return None                          # /user/status/123 is a post, not a profile
        handle = parts[0].lstrip("@")
    if not _X_HANDLE.match(handle) or handle.lower() in _X_RESERVED:
        return None
    return f"https://x.com/{handle}"


def orcid_url(value) -> str | None:
    """'https://orcid.org/0000-0002-1825-0097' (any case or http) -> canonical https URL."""
    m = _ORCID.match(value.strip()) if isinstance(value, str) else None
    return f"https://orcid.org/{m.group(1).upper()}" if m else None


def classify(href: str) -> tuple[str, str] | None:
    """(kind, canonical url) for a LinkedIn profile or X account link, else None."""
    for kind, fn in (("linkedin", linkedin_url), ("x", x_url)):
        url = fn(href)
        if url:
            return kind, url
    return None


def _words(text: str) -> list[str]:
    return text.split()


def _context(a) -> str:
    """Text of the smallest ancestor of the link with at least two words (its card), plus the
    link's own label ("Jane Doe on LinkedIn"). Empty when that ancestor is too big to be one card."""
    own_text = a.get_text(" ", strip=True)
    label = " ".join(x for x in (a.get("aria-label"), a.get("title"), own_text) if x)
    node, level = a.parent, 0
    while node is not None and getattr(node, "name", None) not in (None, "[document]", "body", "html") \
            and level < MAX_LEVELS:
        text = node.get_text(" ", strip=True)
        n = len(_words(text))
        if n > MAX_CONTEXT_WORDS:
            break
        # Two words besides the link's own visible text (aria-label is not in get_text).
        if n - len(_words(own_text)) >= 2:
            return " ".join(f"{label} {text}".split())
        node, level = node.parent, level + 1
    return " ".join(label.split())


def social_links(html: str, page_url: str) -> list[SocialLink]:
    """LinkedIn profile and X account links on the page, each with its card text. Never raises."""
    try:
        soup = BeautifulSoup(html or "", "html.parser")
        for tag in soup(["script", "style", "noscript", "template"]):
            tag.decompose()
        out: list[SocialLink] = []
        seen: set[tuple[str, str]] = set()
        for a in soup.find_all("a", href=True):
            hit = classify(urljoin(page_url, a["href"]))
            if not hit:
                continue
            ctx = _context(a)
            if not ctx or (ctx, hit[1]) in seen:
                continue
            seen.add((ctx, hit[1]))
            out.append(SocialLink(context=ctx, kind=hit[0], url=hit[1]))
            if len(out) >= MAX_LINKS:
                break
        return out
    except Exception:
        return []


def github_links(profile: dict, name: str, accounts: list | None = None) -> list[SocialLink]:
    """LinkedIn/X a GitHub user published: twitter_username, the website field when it is a
    LinkedIn or X profile (karpathy's is twitter.com/karpathy), and /users/{u}/social_accounts
    ([{"provider": "linkedin", "url": ...}])."""
    found: dict[str, str] = {}
    candidates = [profile.get("twitter_username") or "", profile.get("blog") or ""]
    candidates += [a.get("url") or "" for a in accounts or [] if isinstance(a, dict)]
    for value in candidates:
        hit = classify(value) if "/" in value or "." in value else (("x", x_url(value)) if x_url(value) else None)
        if hit and hit[0] not in found:
            found[hit[0]] = hit[1]
    return [SocialLink(context=name, kind=k, url=u) for k, u in found.items()]
