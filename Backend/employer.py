"""Employer check: when a PEOPLE query names a company, every lead needs evidence they work there.

verify.py proves a lead's name is on a page Reacher read. It doesn't prove the person works at
the company the user asked about: in the hard eval (h04, "Robotics researchers at Agility
Robotics") round 2 found researchers at a related university, and all 9 passed verify.

    query + planner tasks ─► named_companies()  e.g. {"agilityrobotics"}   (none: check is off)
    company_site results  ─► own_hosts()        e.g. {"www.agilityrobotics.com"}
    each verified lead    ─► employer_evidence() ─► "own site" | "record" | "wording" | None (dropped)

Evidence, any one of (all from pages Reacher fetched, never from the LLM's own "company" text):
  own site  a source page is on the company's own site (a crawled company_site host, or a host
            whose name is the company, like jobs.nvidia.com)
  record    a structured record for this person on a source page lists the company
            (GitHub profile company, OpenAlex affiliation, a site's JSON-LD worksFor)
  wording   near the name on a source page: "at X", "joined X", "with X", "for X",
            "Company: X", "X affiliation"

Only for PEOPLE queries that name a company the planner also targeted. Queries like
"Founders of AI startups in SF" name no company, so nothing is checked.
"""
from __future__ import annotations

import re
from urllib.parse import urlparse

from followup import company_name
from ranking import name_windows
from verify import name_on_page, normalize

MAX_SPAN = 4                         # words in a company name ("Hugging Face", "Agility Robotics")
SCHOOL_WORDS = {"university", "college", "institute", "school", "academy"}
BEFORE = {"at", "joined", "with", "for", "company"}    # "Engineer at Nvidia", "Company: NVIDIA."
AFTER = {"affiliation"}                                # OpenAlex: "Published with a NVIDIA affiliation"
RECORD_PREFIX = "Person listed on this page (structured data):"

# Names a company also goes by, so a "Meta" query accepts "Facebook AI Research".
KNOWN_ALIASES = {
    "meta": {"facebook", "fb", "facebookresearch", "facebookai", "metaai", "metaplatforms"},
    "google": {"deepmind", "googledeepmind", "googleresearch", "alphabet", "googlecloud"},
    "amazon": {"aws", "amazonwebservices", "amazonscience"},
    "microsoft": {"microsoftresearch", "msft"},
}


def key(text: str) -> str:
    """Letters and digits only: 'Agility Robotics', 'agility-robotics' -> 'agilityrobotics'."""
    return re.sub(r"[^a-z0-9]", "", normalize(text))


def _host(url: str) -> str:
    return (urlparse(url or "").hostname or "").lower()


def _spans(words: list[str]) -> set[str]:
    return {"".join(words[i:i + k]) for i in range(len(words)) for k in range(1, MAX_SPAN + 1)
            if i + k <= len(words)}


def named_companies(query: str, tasks) -> set[str]:
    """Companies the query names: planner targets (not schools) whose name appears in the query.

    Returns keys plus known aliases. Empty when the query names no company the planner targeted.
    """
    spans = _spans(normalize(query).split())
    keys: set[str] = set()
    for t in tasks:
        if t.kind == "web_query":
            continue
        name = company_name(t.target)
        if SCHOOL_WORDS & set(normalize(name).split()):
            continue
        k = key(name)
        if len(k) >= 2 and k in spans:
            keys.add(k)
    for k in list(keys):
        keys |= KNOWN_ALIASES.get(k, set())
    return keys


def own_hosts(results, keys: set[str], trusted: int = 0) -> set[str]:
    """Hosts of pages crawled from the company's own sites.

    The first `trusted` results are round 1: the router planned those company_site tasks for
    the companies in the query (main site or engineering blog, e.g. engineering.fb.com for Meta).
    Later company_site tasks count only when their target is a named company.
    """
    hosts: set[str] = set()
    for i, r in enumerate(results):
        if r.task.kind != "company_site":
            continue
        if i >= trusted and key(company_name(r.task.target)) not in keys:
            continue
        hosts |= {_host(f.url) for f in r.found if f.fetched}
    hosts.discard("")
    return hosts


def _is_company(text: str, keys: set[str]) -> bool:
    """'NVIDIA Corporation' is NVIDIA; 'Agility Robotics Inc' is Agility Robotics."""
    k = key(text)
    return bool(k) and any(k == c or (len(c) >= 4 and k.startswith(c)) for c in keys)


def record_lists_company(page_text: str, name: str, keys: set[str]) -> bool:
    for line in (page_text or "").splitlines():
        if not line.startswith(RECORD_PREFIX):
            continue
        parts = [p.strip() for p in line[len(RECORD_PREFIX):].split("|")]
        if parts and name_on_page(name, normalize(parts[0])) and any(_is_company(p, keys) for p in parts[1:]):
            return True
    return False


def employer_wording(window_norm: str, keys: set[str]) -> bool:
    words = window_norm.split()
    for i, w in enumerate(words):
        if w in BEFORE:
            if any(key("".join(words[i + 1:i + 1 + k])) in keys for k in range(1, MAX_SPAN + 1)):
                return True
        if w in AFTER:
            if any(key("".join(words[max(0, i - k):i])) in keys for k in range(1, MAX_SPAN + 1)):
                return True
    return False


def employer_evidence(lead: dict, pages_by_url: dict[str, str], keys: set[str], hosts: set[str]) -> str | None:
    """Why this lead counts as working at a named company, or None."""
    name = lead.get("name", "")
    for url in lead.get("sources") or [lead.get("source_url", "")]:
        h = _host(url)
        if h and (h in hosts or key(company_name(h)) in keys):
            return "own site"
        text = pages_by_url.get(url)
        if not text:
            continue
        if record_lists_company(text, name, keys):
            return "record"
        if employer_wording(name_windows(name, normalize(text)), keys):
            return "wording"
    return None


def check_leads(leads: list[dict], pages, keys: set[str], hosts: set[str]) -> tuple[list[dict], dict]:
    """Keep leads with employer evidence. Returns (kept, counts by reason) for the log."""
    pages_by_url = {p.url: f"{p.title}\n{p.text}" for p in pages if getattr(p, "success", False)}
    kept, counts = [], {"own site": 0, "record": 0, "wording": 0, "dropped": 0}
    for lead in leads:
        why = employer_evidence(lead, pages_by_url, keys, hosts)
        counts[why or "dropped"] += 1
        if why:
            kept.append(lead)
    return kept, counts
