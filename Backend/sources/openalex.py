"""openalex source: researchers at a company or university, with their affiliation history.

OpenAlex is a free, open database of research papers, authors and institutions. Its author
records list every institution a person published with, by year, which is what alumni
queries need ("University of Maryland" in the history of someone now at NVIDIA).

Steps:
  1. institutions   the task's target ("NVIDIA") and any school among its hints ("UMD")
  2. people
       - with a school hint: authors whose history has both the company and the school
       - with topic hints:   recent papers on the topic with a company author; their authors,
                             ranked by how many of those papers they wrote
       - otherwise:          authors whose last known institution is the company
  3. report         one record per person: when they published with the company, their
                    other affiliations with years, topics and a few recent paper titles

"Last known institution" in OpenAlex is noisy (Jan Kautz has 8), so a person counts as
being at the company only if they published with it in the last few years.

Without an API key, everyone on this network shares a small free daily budget. Set
OPENALEX_API_KEY in .env for your own (free, from openalex.org/settings/api).

Run one task by hand from Backend/:
    .\\venv\\Scripts\\python.exe -m sources.openalex NVIDIA "University of Maryland"
    .\\venv\\Scripts\\python.exe -m sources.openalex NVIDIA "LLM inference"
"""
from __future__ import annotations

import asyncio
import os
import re
import time
from collections import Counter
from datetime import date

from sources.base import Found, PersonRecord, Task, TaskResult
from sources.client import MAX_API_BYTES, Site, new_client
from sources.social import SocialLink, orcid_url

API = "https://api.openalex.org"
API_KEY = os.getenv("OPENALEX_API_KEY", "").strip()
BUDGET_S = 20.0
MAX_PEOPLE = 10
RECENT_YEARS = 3              # published with the company within this many years = "at the company"
WORKS_PAGE = 50

AUTHOR_FIELDS = "id,display_name,orcid,works_count,affiliations,last_known_institutions,topics"

_SCHOOL_WORDS = re.compile(r"\b(university|college|institute|polytechnic|school of|ecole|universit)\b", re.I)
# Short names the planner may use for schools: alias -> what to search OpenAlex for.
SCHOOL_SEARCH = {
    "umd": "University of Maryland, College Park", "university of maryland": "University of Maryland, College Park",
    "umd college park": "University of Maryland, College Park", "mit": "Massachusetts Institute of Technology",
    "cmu": "Carnegie Mellon University", "georgia tech": "Georgia Institute of Technology",
    "uc berkeley": "University of California, Berkeley", "berkeley": "University of California, Berkeley",
    "stanford": "Stanford University", "uiuc": "University of Illinois Urbana-Champaign",
    "usc": "University of Southern California", "ut austin": "The University of Texas at Austin",
    "virginia tech": "Virginia Tech", "johns hopkins": "Johns Hopkins University",
}


# ---------------------------------------------------------------------------
# Pure helpers
# ---------------------------------------------------------------------------

def _norm(text: str) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", (text or "").lower()))


def school_query(hint: str) -> str | None:
    """The school to search for if this hint names one, else None (it's a topic)."""
    n = _norm(hint)
    if n in SCHOOL_SEARCH:
        return SCHOOL_SEARCH[n]
    return hint if _SCHOOL_WORDS.search(hint) else None


def short_id(openalex_id: str) -> str:
    """'https://openalex.org/I4210127875' -> 'I4210127875'."""
    return (openalex_id or "").rstrip("/").split("/")[-1]


def pick_institutions(results: list[dict], name: str, types: tuple[str, ...] | None = None) -> list[dict]:
    """Matching institutions: "Nvidia (United States)" and "Nvidia (United Kingdom)" for "NVIDIA".

    The display name must start with the searched name (before any comma or parenthesis),
    so "Maryland" doesn't pick up every institution that merely mentions Maryland.
    """
    candidates = [i for i in results or [] if not types or i.get("type") in types]
    # A full name with a campus ("University of Maryland, College Park") must match exactly,
    # or "University of Maryland, Baltimore" sneaks in.
    full = _norm(name.split("(")[0])
    exact = [i for i in candidates if _norm(i.get("display_name", "").split("(")[0]) == full]
    if exact:
        return exact[:3]
    want = _norm(re.split(r"[,(]", name)[0])
    out = []
    for inst in candidates:
        display = _norm(re.split(r"[,(]", inst.get("display_name", ""))[0])
        if want and (display == want or display.startswith(want + " ") or want.startswith(display + " ")):
            out.append(inst)
    return out[:3]


def years_with(author: dict, institution_ids: set[str]) -> list[int]:
    """Years this author published with any of these institutions, newest first."""
    years: set[int] = set()
    for aff in author.get("affiliations") or []:
        if short_id((aff.get("institution") or {}).get("id", "")) in institution_ids:
            years.update(y for y in aff.get("years") or [] if isinstance(y, int))
    return sorted(years, reverse=True)


def _span(years: list[int]) -> str:
    if not years:
        return ""
    lo, hi = min(years), max(years)
    return str(lo) if lo == hi else f"{lo}-{hi}"


def school_link(school_years: list[int], company_years: list[int]) -> str:
    """'before': the school years end before the company years start (likely studied or worked
    there first, a real alumni link). 'alongside': they overlap (a joint appointment or
    co-authors at the school). '' when either is missing."""
    if not school_years or not company_years:
        return ""
    return "before" if max(school_years) < min(company_years) else "alongside"


def recent_years(years: list[int], today: date | None = None) -> list[int]:
    year = (today or date.today()).year
    return [y for y in years if y >= year - RECENT_YEARS]


def is_recent(years: list[int], today: date | None = None) -> bool:
    return bool(recent_years(years, today))


def authors_from_works(works: list[dict], company_ids: set[str]) -> list[tuple[str, str, int, list[str]]]:
    """(author id, name, papers, titles) for company-affiliated authors, most papers first."""
    count: Counter = Counter()
    names: dict[str, str] = {}
    titles: dict[str, list[str]] = {}
    for work in works or []:
        title = (work.get("display_name") or "").strip()
        for authorship in work.get("authorships") or []:
            insts = {short_id(i.get("id", "")) for i in authorship.get("institutions") or []}
            author = authorship.get("author") or {}
            aid = short_id(author.get("id", ""))
            if not aid or not (insts & company_ids):
                continue
            count[aid] += 1
            names[aid] = author.get("display_name") or ""
            if title and len(titles.setdefault(aid, [])) < 3:
                titles[aid].append(f"{title} ({work.get('publication_year', '')})")
    return [(aid, names[aid], n, titles.get(aid, [])) for aid, n in count.most_common() if names[aid]]


def describe(author: dict, company: str, company_ids: set[str], papers: list[str] | None = None,
             first_ids: set[str] = frozenset()) -> str:
    """The text a lead is verified and tagged from: affiliations with years, topics, papers.

    first_ids (the searched school) are listed first, so the reason a person was picked is
    never cut off by the 6-affiliation limit.
    """
    name = author.get("display_name", "")
    lines = [f"{name} is a researcher in OpenAlex with {author.get('works_count', 0)} published works."]
    at_company = years_with(author, company_ids)
    if at_company:
        lines.append(f"Published with a {company} affiliation in {', '.join(map(str, at_company[:6]))}.")
    for sid in first_ids:
        school_years = years_with(author, {sid})
        school = next(((a.get("institution") or {}).get("display_name") for a in author.get("affiliations") or []
                       if short_id((a.get("institution") or {}).get("id", "")) == sid), "")
        link = school_link(school_years, at_company)
        if link == "before":
            lines.append(f"Affiliated with {school} ({_span(school_years)}) before {company}: "
                         "likely studied or worked there first.")
        elif link == "alongside":
            lines.append(f"Affiliated with {school} ({_span(school_years)}) at the same time as {company}: "
                         "likely a joint appointment or co-authors there, not necessarily an alumnus.")
    others = []
    affs = sorted(author.get("affiliations") or [],
                  key=lambda a: short_id((a.get("institution") or {}).get("id", "")) not in first_ids)
    for aff in affs:
        inst = aff.get("institution") or {}
        if short_id(inst.get("id", "")) in company_ids or not inst.get("display_name"):
            continue
        others.append(f"{inst['display_name']} ({_span([y for y in aff.get('years') or [] if isinstance(y, int)])})")
    if others:
        lines.append("Other affiliations: " + "; ".join(others[:6]) + ".")
    topics = [t.get("display_name") for t in author.get("topics") or [] if t.get("display_name")]
    if topics:
        lines.append("Research topics: " + ", ".join(topics[:5]) + ".")
    if papers:
        lines.append("Recent papers: " + "; ".join(papers) + ".")
    return "\n".join(lines)


def person(author: dict, company: str) -> PersonRecord:
    orcid = author.get("orcid") or None
    return PersonRecord(name=author.get("display_name", ""), title="Researcher", company=company,
                        profile_url=orcid or author.get("id"))


# ---------------------------------------------------------------------------
# Network steps
# ---------------------------------------------------------------------------

async def _get(site: Site, path: str, **params) -> dict | None:
    if API_KEY:
        params["api_key"] = API_KEY
    r = await site.get(f"{API}{path}", check_robots=False, params=params, max_bytes=MAX_API_BYTES)
    if r is None:
        return None
    if r.status == 429:
        site.result.error = "RateLimited"            # the shared free budget ran out
        return None
    data = r.json() if r.status == 200 else None
    return data if isinstance(data, dict) else None


async def institutions(site: Site, name: str, types: tuple[str, ...] | None = None) -> list[dict]:
    data = await _get(site, "/institutions", search=name, per_page=10)
    return pick_institutions((data or {}).get("results", []), name, types)


async def _authors_by_ids(site: Site, ids: list[str]) -> dict[str, dict]:
    if not ids:
        return {}
    data = await _get(site, "/authors", filter="openalex_id:" + "|".join(ids), per_page=len(ids),
                      select=AUTHOR_FIELDS)
    return {short_id(a.get("id", "")): a for a in (data or {}).get("results", [])}


async def _run(site: Site, task: Task, result: TaskResult) -> None:
    schools = [q for q in (school_query(h) for h in task.hints) if q]
    topics = [h for h in task.hints if not school_query(h)]

    company_insts, *school_lists = await asyncio.gather(
        institutions(site, task.target),
        *(institutions(site, s, ("education",)) for s in schools[:1]),
    )
    if not company_insts:
        result.error = result.error or "InstitutionNotFound"
        return
    company = re.split(r"\s*\(", company_insts[0]["display_name"])[0]
    company_ids = {short_id(i["id"]) for i in company_insts}
    company_filter = "|".join(sorted(company_ids))
    school_ids = {short_id(i["id"]) for lst in school_lists for i in lst}

    picked: list[tuple[dict, list[str]]] = []
    if school_ids:
        # Alumni: the company and the school both in their publishing history.
        data = await _get(site, "/authors", per_page=50, select=AUTHOR_FIELDS,
                          filter=f"last_known_institutions.id:{company_filter},"
                                 f"affiliations.institution.id:{'|'.join(sorted(school_ids))}")
        for a in (data or {}).get("results", []):
            if is_recent(years_with(a, company_ids)) and years_with(a, school_ids):
                picked.append((a, []))
        # True alumni (school years before the company years) first, then the most recent years
        # at the company: a visiting professor's one paper ranks below a long-time employee.
        picked.sort(key=lambda ap: (
            school_link(years_with(ap[0], school_ids), years_with(ap[0], company_ids)) == "before",
            len(recent_years(years_with(ap[0], company_ids))),
        ), reverse=True)
    elif topics:
        since = date.today().year - RECENT_YEARS
        data = await _get(site, "/works", search=" ".join(topics), per_page=WORKS_PAGE,
                          select="id,display_name,publication_year,authorships",
                          filter=f"authorships.institutions.id:{company_filter},from_publication_date:{since}-01-01")
        ranked = authors_from_works((data or {}).get("results", []), company_ids)[:MAX_PEOPLE]
        records = await _authors_by_ids(site, [aid for aid, *_ in ranked])
        picked = [(records[aid], titles) for aid, _n, _c, titles in ranked if aid in records]
    else:
        data = await _get(site, "/authors", per_page=50, select=AUTHOR_FIELDS,
                          filter=f"last_known_institutions.id:{company_filter}")
        picked = [(a, []) for a in (data or {}).get("results", []) if is_recent(years_with(a, company_ids))]

    for author, papers in picked[:MAX_PEOPLE]:
        if not author.get("display_name"):
            continue
        url = author.get("id") or ""
        text = describe(author, company, company_ids, papers, first_ids=school_ids)
        orcid = orcid_url(author.get("orcid"))
        result.found.append(Found(url=url, source="openalex", title=f"{author['display_name']} (OpenAlex)", text=text,
                                  social=[SocialLink(author["display_name"], "orcid", orcid)] if orcid else []))
        result.found.append(Found(url=url, source="openalex", title=f"{author['display_name']} (OpenAlex)",
                                  person=person(author, company)))
    if not result.found and not result.error:
        result.error = "NoPeopleFound"


async def run(task: Task, budget_s: float = BUDGET_S) -> TaskResult:
    """Run one openalex task. Never raises: problems are reported in the TaskResult."""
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
        sys.exit('usage: python -m sources.openalex <company or university> [school or topic hint ...]')
    res = asyncio.run(run(Task(kind="openalex", target=sys.argv[1], hints=sys.argv[2:])))
    print(res.summary())
    for f in res.found:
        if not f.person:
            print(f"\n  {f.url}\n  " + f.text.replace("\n", "\n  "))
