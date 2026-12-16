"""Lead card images, picked in code from the pages a lead was verified against (no LLM, no network).

    leads = attach_images(leads, pages, companies=True)

Runs after verify.py, so every lead's sources are pages Reacher fetched.

- Company lead: if the LLM gave no domain, use the source page's domain when it is plainly the
  company's own site (careers.microsoft.com for "Microsoft"). lead["image"] = the logo of a
  source page on that domain (sources/images.py), if any.
- Person lead: lead["image"] = the photo on a source page that is about this one person
  (ranking.owns_page: the page title has their first and last name), e.g. their GitHub
  profile (API avatar) or their own author page (og:image). Never a photo from a team or
  search page, which would be someone else or a banner.

lead["image_kind"] is "logo" or "photo" (the card crops photos, not logos).
No image → no "image" key; the card falls back to the company favicon, then to initials.
"""
from __future__ import annotations

from ranking import owns_page
from sources.company_site import as_domain, same_site
from sources.images import clean_image_url
from verify import normalize

# Words in company names that say nothing about the domain.
_GENERIC = {"the", "inc", "corp", "corporation", "company", "co", "llc", "ltd", "group", "labs",
            "technologies", "technology", "systems", "holdings", "international"}


def _lead_urls(lead: dict) -> list[str]:
    urls = [u for u in (lead.get("sources") or []) if isinstance(u, str)]
    src = lead.get("source_url")
    if isinstance(src, str) and src not in urls:
        urls.insert(0, src)
    return urls


def company_domain(company: str, url: str) -> str | None:
    """The page's domain when it is plainly the company's own site, else None.

    'Microsoft' + careers.microsoft.com -> microsoft.com; 'Scale AI' + scale.com -> scale.com;
    'Microsoft' + linkedin.com -> None."""
    domain = as_domain(url or "")
    if not domain:
        return None
    all_words = normalize(company or "").split()
    words = [w for w in all_words if w not in _GENERIC]
    if not words:
        return None
    compacts = {"".join(words), "".join(all_words)}  # 'thetradedesk' keeps its 'the'
    labels = domain.split(".")
    for i, label in enumerate(labels[:-1]):          # never the TLD itself
        label = label.replace("-", "")
        if len(label) >= 3 and (label in compacts or label in words):
            return ".".join(labels[i:])              # careers.microsoft.com -> microsoft.com
    return None


def _company_image(lead: dict, pages_by_url: dict) -> None:
    urls = _lead_urls(lead)
    if not lead.get("domain"):
        for u in urls:
            d = company_domain(lead.get("name") or lead.get("company") or "", u)
            if d:
                lead["domain"] = d
                break
    domain = as_domain(lead.get("domain") or "")
    if not domain:
        return
    for u in urls:
        page = pages_by_url.get(u)
        logo = clean_image_url(getattr(page, "logo", "")) if page else None
        if logo and same_site(u, domain):
            lead["image"], lead["image_kind"] = logo, "logo"
            return


def _person_image(lead: dict, pages_by_url: dict) -> None:
    name = lead.get("name") or ""
    for u in _lead_urls(lead):
        page = pages_by_url.get(u)
        if page is None:
            continue
        photo = clean_image_url(getattr(page, "photo", ""))
        if photo and owns_page(name, normalize(getattr(page, "title", "") or "")):
            lead["image"], lead["image_kind"] = photo, "photo"
            return


def attach_images(leads: list[dict], pages, companies: bool = False) -> list[dict]:
    """Leads with an "image" URL where a source page gives a fitting one (see module doc)."""
    pages_by_url = {p.url: p for p in pages if getattr(p, "success", False)}
    out = []
    for lead in leads:
        if not isinstance(lead, dict):
            out.append(lead)
            continue
        lead = dict(lead)
        lead.pop("image", None)                      # only code sets these, never the LLM
        lead.pop("image_kind", None)
        if companies:
            _company_image(lead, pages_by_url)
        else:
            _person_image(lead, pages_by_url)
        out.append(lead)
    return out
