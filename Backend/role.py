"""Role check: does each lead do the job the query asks for?

verify.py proves a person is real, employer.py that they work at the named company. Neither
checks the job: in the eval, "SWE engineers from UMD at Meta" returned 8 real Meta
*researchers*, and every one scored request match 1/3.

    route_and_plan ─► RoleQuery("software engineer", terms ["software engineer", "SWE", ...])
    each lead      ─► role_status() ─► match | likely | unknown | conflict
    rank_leads     ─► sorts by that status first, then by the résumé score

Nothing is dropped (the user's choice): a different role is ranked at the bottom and the card
says so. Evidence comes only from pages Reacher read, checked in this order:

  1. match     a confirmed title (verify found it on the page) contains a role term
  2. conflict  a confirmed title that is clearly another kind of job (Recruiter for an
               engineer query). Labels a source writes for everyone (OpenAlex's "Researcher")
               are not titles and never conflict.
  3. match     a role term right next to the name on a source page ("Jane Doe, SWE")
  4. likely    the confirmed title is the same kind of job ("Staff Engineer" for SWE)
  5. likely    the source implies the work: GitHub commits for engineering roles,
               OpenAlex papers for research roles
  6. unknown   nothing either way (e.g. a blog author with no stated title)
"""
from __future__ import annotations

from dataclasses import dataclass, field
from urllib.parse import urlparse

from ranking import _variants, name_windows
from verify import normalize

MAX_TERMS = 10
MAX_TERM_LEN = 40
NEAR_BEFORE, NEAR_AFTER = 4, 8      # a title sits right next to the name: "Jane Doe, Software Engineer"

# Kinds of jobs. A title can belong to several ("Research Engineer": engineering and research).
# A real title conflicts only when none of its kinds is a kind the query asks for.
FAMILIES: dict[str, tuple[str, ...]] = {
    "engineering": ("engineer", "engineering", "developer", "swe", "sde", "programmer", "devops", "sre",
                    "software architect", "tech lead", "technical lead", "member of technical staff", "mts"),
    "research": ("researcher", "research scientist", "scientist", "postdoc", "postdoctoral", "phd student",
                 "professor", "research engineer", "research fellow"),
    "data": ("data scientist", "data analyst", "analyst", "data engineer", "statistician"),
    "recruiting": ("recruiter", "recruiting", "talent acquisition", "sourcer", "talent partner"),
    "product": ("product manager", "product lead", "product owner", "pm", "head of product"),
    "design": ("designer", "ux", "user experience", "design lead"),
    "sales": ("sales", "account executive", "account manager", "business development", "bdr", "sdr"),
    "marketing": ("marketing", "growth", "communications", "content strategist", "developer advocate"),
    "leadership": ("ceo", "cto", "cfo", "coo", "ciso", "founder", "co founder", "cofounder", "vp",
                   "vice president", "head of", "director", "chief"),
    "management": ("manager", "engineering manager", "management"),
    "people": ("hr", "human resources", "people partner", "people operations"),
    "legal": ("counsel", "lawyer", "attorney", "legal"),
    "finance": ("finance", "accountant", "controller"),
    "security": ("security", "secops", "appsec", "penetration tester", "pentester"),
}

# Labels a source writes for every person it returns; they say where we found them, not their job.
SOURCE_LABELS = {"openalex.org": {"researcher"}}

# Sources that imply a kind of work (weak, "likely" at best).
SOURCE_HINTS = {"github.com": "engineering", "openalex.org": "research"}


@dataclass
class RoleQuery:
    role: str
    terms: list[str] = field(default_factory=list)     # normalized phrases, role itself included
    families: set[str] = field(default_factory=set)    # kinds of job the query asks for


def families_of(text_norm: str) -> set[str]:
    padded = f" {text_norm} "
    return {fam for fam, words in FAMILIES.items() if any(f" {w} " in padded for w in words)}


def parse_role(role: str, terms: list | None) -> RoleQuery | None:
    """Clean what the planner wrote. None when the query asks for no particular job."""
    role = " ".join(str(role or "").split())[:MAX_TERM_LEN]
    if not normalize(role):
        return None
    out: list[str] = []
    for t in [role, *(terms or [])]:
        for v in _variants(" ".join(str(t).split())[:MAX_TERM_LEN]):   # "ml engineer" <-> "machine learning engineer"
            if len(v) >= 2 and v not in out:
                out.append(v)
    out = out[:MAX_TERMS]
    fams: set[str] = set()
    for t in out:
        fams |= families_of(t)
    return RoleQuery(role=role, terms=out, families=fams)


def _host(url: str) -> str:
    host = (urlparse(url or "").hostname or "").lower()
    return host[4:] if host.startswith("www.") else host


def _has_term(text_norm: str, terms: list[str]) -> bool:
    padded = f" {text_norm} "
    return any(f" {t} " in padded for t in terms)


def _real_title(lead: dict, hosts: list[str]) -> str:
    """The lead's title if verify confirmed it on the page and it isn't a source's label."""
    if not lead.get("title_confirmed"):
        return ""
    title = normalize(lead.get("title", ""))
    if any(title in SOURCE_LABELS.get(h, ()) for h in hosts):
        return ""
    return title


def role_status(lead: dict, pages_by_url: dict[str, str], role: RoleQuery) -> tuple[str, str]:
    """(status, via) for one lead. See the module docstring for the order."""
    urls = [u for u in (lead.get("sources") or [lead.get("source_url", "")]) if u]
    hosts = [_host(u) for u in urls]
    title = _real_title(lead, hosts)

    if title and _has_term(title, role.terms):
        return "match", "title"
    title_fams = families_of(title) if title else set()
    if title_fams and role.families and not (title_fams & role.families):
        return "conflict", "title"
    name = lead.get("name", "")
    for url in urls:
        text = pages_by_url.get(url)
        if text and _has_term(name_windows(name, normalize(text), NEAR_BEFORE, NEAR_AFTER), role.terms):
            return "match", "nearby"
    if title_fams & role.families:
        return "likely", "title kind"
    if any(SOURCE_HINTS.get(h) in role.families for h in hosts):
        return "likely", "source"
    return "unknown", ""


def check_roles(leads: list[dict], pages, role: RoleQuery) -> tuple[list[dict], dict]:
    """Adds lead["role_check"] = {"status", "via"} to every lead. Drops nothing.

    Returns (leads, counts by status) for the log; counts only, never names or the role.
    """
    pages_by_url = {p.url: f"{p.title}\n{p.text}" for p in pages if getattr(p, "success", False)}
    counts = {"match": 0, "likely": 0, "unknown": 0, "conflict": 0}
    out = []
    for lead in leads:
        status, via = role_status(lead, pages_by_url, role)
        counts[status] += 1
        out.append({**lead, "role_check": {"status": status, "via": via}})
    return out, counts
