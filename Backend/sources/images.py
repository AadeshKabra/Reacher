"""Images for lead cards, read from HTML Reacher already fetched (pure, no network).

    page_images(html, url) -> PageImages(logo=..., photo=...)

- logo: the site's own logo: JSON-LD Organization.logo, else the largest apple-touch-icon,
  else a large or SVG <link rel="icon">. Never og:image: on a company site that is usually a
  share banner, not a logo.
- photo: a picture of one person: JSON-LD Person.image when the page describes exactly one
  person, else og:image / twitter:image. Only meaningful on a page about that person:
  images.attach_images (Backend/) uses it only when ranking.owns_page says the page is theirs.

Only https URLs pass (clean_image_url): the browser loads them directly on the lead card.
"""
from __future__ import annotations

import json
import re
from collections import deque
from dataclasses import dataclass
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup

MAX_URL = 2048
MIN_ICON = 96          # px; a 16/32px favicon is no better than Google's favicon service

# Words in a share image's path that mean it is not a photo of the person: site defaults,
# banners, logos. Whole words, so 'techblog-og.jpg' (NVIDIA's blog default) and
# 'fav-icon.png' (Microsoft careers) are caught, and a name like 'shareen.jpg' is not.
_NOT_A_PHOTO = {"logo", "logos", "default", "defaults", "placeholder", "banner", "banners", "share",
                "sharing", "social", "og", "ogimage", "opengraph", "card", "cover", "hero", "favicon",
                "fav", "icon", "icons", "sprite", "brand", "generic", "fallback"}


def _looks_like_photo(url: str) -> bool:
    words = set(re.split(r"[^a-z0-9]+", urlparse(url).path.lower()))
    return not (words & _NOT_A_PHOTO)


@dataclass
class PageImages:
    logo: str | None = None
    photo: str | None = None


def clean_image_url(value, base: str = "") -> str | None:
    """An absolute https image URL, or None. Relative URLs are resolved against base.

    The browser loads it straight into an <img>, so no data:, javascript:, http: or
    user:password@ URLs, and nothing absurdly long."""
    if not isinstance(value, str):
        return None
    v = value.strip()
    if not v or len(v) > MAX_URL or any(c in v for c in "\n\r\t<>\"' "):
        return None
    url = urljoin(base, v) if base else v
    p = urlparse(url)
    if p.scheme != "https" or not p.hostname or p.username or p.password:
        return None
    return url


def _first_url(value) -> str | None:
    """schema.org image/logo values: a string, an ImageObject, or a list of either."""
    if isinstance(value, list):
        for v in value:
            u = _first_url(v)
            if u:
                return u
        return None
    if isinstance(value, dict):
        return _first_url(value.get("url") or value.get("contentUrl"))
    return value if isinstance(value, str) else None


def _jsonld_nodes(soup: BeautifulSoup):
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
            elif isinstance(node, dict):
                yield node
                queue.extend(v for v in node.values() if isinstance(v, (dict, list)))


def _types(node: dict) -> set[str]:
    t = node.get("@type")
    return {x for x in (t if isinstance(t, list) else [t]) if isinstance(x, str)}


def _icon_size(link) -> int:
    """Largest side from sizes="180x180" (any → big, e.g. SVG); 0 when unknown."""
    sizes = (link.get("sizes") or "").lower()
    if "any" in sizes:
        return 10_000
    best = 0
    for w, h in re.findall(r"(\d+)x(\d+)", sizes):
        best = max(best, min(int(w), int(h)))
    return best


def _rels(link) -> set[str]:
    rel = link.get("rel") or []
    return {r.lower() for r in (rel if isinstance(rel, list) else str(rel).split())}


def _logo(soup: BeautifulSoup, nodes: list[dict], url: str) -> str | None:
    org_types = {"Organization", "Corporation", "OnlineBusiness", "NewsMediaOrganization",
                 "EducationalOrganization", "CollegeOrUniversity", "ResearchOrganization"}
    for node in nodes:
        if _types(node) & org_types:
            logo = clean_image_url(_first_url(node.get("logo")), url)
            if logo:
                return logo

    touch, icons = [], []
    for link in soup.find_all("link", href=True):
        rels = _rels(link)
        if rels & {"apple-touch-icon", "apple-touch-icon-precomposed"}:
            # Apple's icons are 180px when sizes is missing.
            touch.append((_icon_size(link) or 180, link["href"]))
        elif "icon" in rels:
            size = _icon_size(link)
            if (link.get("type") or "").lower() == "image/svg+xml" or link["href"].lower().endswith(".svg"):
                size = max(size, 10_000)
            if size >= MIN_ICON:
                icons.append((size, link["href"]))
    for size, href in sorted(touch, reverse=True) + sorted(icons, reverse=True):
        logo = clean_image_url(href, url)
        if logo:
            return logo
    return None


def _photo(soup: BeautifulSoup, nodes: list[dict], url: str) -> str | None:
    people = [n for n in nodes if "Person" in _types(n)]
    names = {str(n.get("name", "")).strip().lower() for n in people if n.get("name")}
    if len(names) == 1:                          # a team page has many: no single photo
        for n in people:
            photo = clean_image_url(_first_url(n.get("image")), url)
            if photo:
                return photo

    for attrs in ({"property": "og:image"}, {"property": "og:image:url"}, {"name": "twitter:image"},
                  {"property": "twitter:image"}):
        meta = soup.find("meta", attrs=attrs)
        photo = clean_image_url(meta.get("content") if meta else None, url)
        if photo and _looks_like_photo(photo):
            return photo
    return None


def page_images(html: str, url: str) -> PageImages:
    """The page's logo and single-person photo candidates. Never raises."""
    try:
        soup = BeautifulSoup(html or "", "html.parser")
        nodes = list(_jsonld_nodes(soup))
        return PageImages(logo=_logo(soup, nodes, url), photo=_photo(soup, nodes, url))
    except Exception:
        return PageImages()
