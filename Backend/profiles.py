"""Profile links and the most useful source page for each lead, in code (no LLM, no network).

    leads = attach_profiles(leads, pages, companies=False)

Runs after verify.py, ranking and images. For each lead:

- lead["kind"]: "person" or "company" (the card shows "Find on LinkedIn" for people only).
- People: lead["linkedin"], lead["x"], lead["orcid"]: links the person published themselves
  (sources/social.py): the icon next to their name on a fetched page, their GitHub profile's
  twitter_username / website, their ORCID from OpenAlex. A link is used only when its card text
  has the lead's name and exactly one distinct link of that kind does. Reacher never fetches
  LinkedIn or X; these are only links to them.
- People: lead["source_url"] becomes the most useful fetched page that shows the name:
  a page about them (title has their name: author page, GitHub profile) over a page that lists
  them (team page) over OpenAlex, whose author pages say little. An OpenAlex-only lead with an
  ORCID links there instead. When the source changes, lead["evidence_url"] keeps the page the
  evidence quote came from, and the new page is added to lead["sources"].
"""
from __future__ import annotations

from urllib.parse import urlparse

from ranking import owns_page
from sources.social import linkedin_url, orcid_url, x_url
from verify import name_on_page, normalize

KINDS = {"linkedin": linkedin_url, "x": x_url, "orcid": orcid_url}


def _host(url: str) -> str:
    return (urlparse(url or "").hostname or "").lower().removeprefix("www.")


def _is_openalex(url: str) -> bool:
    h = _host(url)
    return h == "openalex.org" or h.endswith(".openalex.org")


def source_score(url: str, name: str, title_norm: str) -> int:
    """3 = a page about this person, 2 = a page that lists them, 0 = OpenAlex."""
    if _is_openalex(url):
        return 0
    return 3 if owns_page(name, title_norm) else 2


def _links_for(name: str, pages_norm: list) -> dict[str, str]:
    found: dict[str, set[str]] = {}
    for page, _norm, _title in pages_norm:
        for link in getattr(page, "social", None) or []:
            kind = getattr(link, "kind", None)
            fn = KINDS.get(kind)
            url = fn(getattr(link, "url", "")) if fn else None
            if url and name_on_page(name, normalize(getattr(link, "context", "") or "")):
                found.setdefault(kind, set()).add(url)
    return {kind: next(iter(urls)) for kind, urls in found.items() if len(urls) == 1}


def _best_source(lead: dict, name: str, pages_norm: list) -> None:
    current = lead.get("source_url") or ""
    best_url, best = current, -1
    for page, norm, title_norm in pages_norm:
        if not name_on_page(name, norm):
            continue
        score = source_score(page.url, name, title_norm)
        # Ties keep the cited page: it holds the evidence quote.
        if score > best or (score == best and page.url == current):
            best_url, best = page.url, score
    if best <= 0 and lead.get("orcid"):
        best_url = lead["orcid"]                 # OpenAlex only: ORCID is the person's own profile
    if best_url and best_url != current:
        if current:
            lead["evidence_url"] = current
        lead["source_url"] = best_url
        sources = [u for u in (lead.get("sources") or []) if isinstance(u, str)]
        lead["sources"] = [best_url] + [u for u in sources if u != best_url]


def attach_profiles(leads: list[dict], pages, companies: bool = False) -> list[dict]:
    """Leads with kind, profile links and their best source (see module doc)."""
    pages_norm = []
    for p in pages:
        if not getattr(p, "success", False) or "snippets only" in (getattr(p, "title", "") or "").lower():
            continue
        pages_norm.append((p, normalize(f"{p.title}\n{p.text}"), normalize(p.title or "")))

    out = []
    for lead in leads:
        if not isinstance(lead, dict):
            out.append(lead)
            continue
        lead = dict(lead)
        for kind in KINDS:
            lead.pop(kind, None)                 # only code sets these, never the LLM
        lead["kind"] = "company" if companies else "person"
        name = str(lead.get("name") or "").strip()
        if not companies and name:
            lead.update(_links_for(name, pages_norm))
            _best_source(lead, name, pages_norm)
        out.append(lead)
    return out
