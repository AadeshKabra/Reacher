"""Phase 3: rank verified leads by how well they match the user, in plain code, and say why.

Every tag is grounded: it comes from the text around the lead's name on the pages
Reacher fetched (and the lead's title, when verify.py confirmed it on the page). The
LLM's own "relevance" text is never used, so a tag like "UMD" means the page says it.

Per lead:
  match_tags   [{"label": "UMD", "kind": "school"}, {"label": "PyTorch", "kind": "skill"}, ...]
  match_score  the number the order is based on

Score = profile matches + evidence strength + a small bonus for the LLM's own order
(the LLM read the query; this keeps its judgement as a tie-breaker, worth at most 2):

  school        3   a school from the résumé                      (warm path)
  company       2   a company the user worked at                   (warm path)
  role          2   one of the user's target roles
  location      1   one of the user's locations
  skill/topic   1   each skill, keyword or industry, at most 3
  evidence      0.5 each: title confirmed, evidence quote, more than one source
"""
from __future__ import annotations

import re

from verify import normalize

WEIGHTS = {"school": 3.0, "company": 2.0, "role": 2.0, "location": 1.0, "skill": 1.0, "topic": 1.0}
MAX_TOPIC_TAGS = 3
EVIDENCE_BONUS = 0.5
LLM_ORDER_BONUS = 2.0
WINDOW_WORDS = 60          # words kept on each side of a name mention
MAX_MENTIONS = 3           # name mentions per page used for the window

# Short names people and pages use for schools. Keys are normalized school names.
SCHOOL_ALIASES = {
    "university of maryland": ["umd", "university of maryland", "maryland terrapins"],
    "massachusetts institute of technology": ["mit", "massachusetts institute of technology"],
    "carnegie mellon university": ["cmu", "carnegie mellon"],
    "georgia institute of technology": ["georgia tech", "georgia institute of technology"],
    "university of california berkeley": ["uc berkeley", "berkeley"],
    "stanford university": ["stanford"],
    "university of illinois urbana champaign": ["uiuc", "university of illinois"],
    "university of southern california": ["usc", "university of southern california"],
    "university of texas at austin": ["ut austin", "university of texas"],
    "virginia tech": ["virginia tech"],
    "johns hopkins university": ["johns hopkins"],
}
SCHOOL_LABELS = {"university of maryland": "UMD", "massachusetts institute of technology": "MIT",
                 "carnegie mellon university": "CMU", "georgia institute of technology": "Georgia Tech",
                 "university of california berkeley": "UC Berkeley", "university of illinois urbana champaign": "UIUC",
                 "university of southern california": "USC", "university of texas at austin": "UT Austin"}

# Both spellings of common role words, so "ML Engineer" on a page matches "Machine Learning Engineer".
_SYNONYMS = [("machine learning", "ml"), ("artificial intelligence", "ai"), ("software engineer", "swe")]


# ---------------------------------------------------------------------------
# Profile terms (pure)
# ---------------------------------------------------------------------------

def _variants(phrase: str) -> list[str]:
    norm = normalize(phrase)
    out = {norm}
    for long, short in _SYNONYMS:
        if f" {long} " in f" {norm} ":
            out.add(f" {norm} ".replace(f" {long} ", f" {short} ").strip())
        if f" {short} " in f" {norm} ":
            out.add(f" {norm} ".replace(f" {short} ", f" {long} ").strip())
    return [v for v in out if v]


def school_terms(school: str) -> tuple[str, list[str]]:
    """(label, phrases): 'University of Maryland, College Park' -> ('UMD', ['umd', 'university of maryland', ...])."""
    base = normalize(school.split(",")[0])
    for key, aliases in SCHOOL_ALIASES.items():
        if base == key or base in aliases or key.startswith(base) and len(base) > 8:
            return SCHOOL_LABELS.get(key, school.split(",")[0].strip()), aliases
    return school.split(",")[0].strip(), [base]


def location_terms(location: str) -> list[str]:
    """'College Park, MD' -> ['college park']; 'San Francisco Bay Area' -> ['san francisco bay area', 'san francisco', 'bay area']."""
    base = normalize(location.split(",")[0])
    out = [base]
    if base.endswith(" bay area"):
        out += [base[: -len(" bay area")], "bay area"]
    return [t for t in out if len(t) > 2]


_PLACE_WORDS = ("location", "locations", "based in", "in", "near", "lives in", "living in", "located in")

_EMPLOYER_WORDS = ("at", "ex", "former", "formerly", "previously", "previously at", "joined from",
                   "worked at", "alum of", "alumni of", "from")


def profile_terms(profile: dict | None, include_industries: bool = False) -> list[tuple[str, str, list[str]]]:
    """(kind, label, phrases) for everything in the résumé profile worth matching.

    Industries describe companies, not people ("Artificial Intelligence" is on every
    Hugging Face page), so they're only used for company leads.
    """
    if not profile:
        return []
    terms: list[tuple[str, str, list[str]]] = []
    for s in profile.get("schools") or []:
        label, phrases = school_terms(s)
        terms.append(("school", label, phrases))
    for c in profile.get("companies") or []:
        # Only employer phrasing counts: "AWS Inferentia ... Amazon" in a blog post is a product.
        n = normalize(c)
        terms.append(("company", c, [f"{p} {n}" for p in _EMPLOYER_WORDS]))
    for r in profile.get("target_roles") or []:
        terms.append(("role", r, _variants(r)))
    for loc in profile.get("locations") or []:
        # Only where the text presents it as a place, so "University of Maryland, College Park"
        # and "University of Washington" don't become location tags.
        terms.append(("location", loc.split(",")[0].strip(),
                      [f"{w} {p}" for p in location_terms(loc) for w in _PLACE_WORDS]))
    for s in profile.get("skills") or []:
        terms.append(("skill", s, _variants(s)))
    industries = (profile.get("industries") or []) if include_industries else []
    for k in (profile.get("keywords") or []) + industries:
        terms.append(("topic", k, _variants(k)))
    return [(kind, label, [p for p in phrases if _usable(p)]) for kind, label, phrases in terms]


# Skill names that are also ordinary words or single letters ("C++" normalizes to "c").
_AMBIGUOUS = {"go", "r", "c", "d", "c c", "net", "rest", "spring", "swift", "rust", "ruby", "dart", "julia"}


def _usable(phrase: str) -> bool:
    return len(phrase) >= 2 and phrase not in _AMBIGUOUS


# ---------------------------------------------------------------------------
# The text a lead's tags may come from (pure)
# ---------------------------------------------------------------------------

def name_windows(name: str, page_norm: str, before: int = WINDOW_WORDS, after: int = WINDOW_WORDS) -> str:
    """Words around each mention of the name (first+last within 3 words), joined.

    On a directory page with 200 names this keeps only this person's neighbourhood,
    so one person's bio doesn't tag everyone on the page. role.py asks for a much
    narrower window, because a job title sits right next to the name.
    """
    tokens = [t for t in normalize(name).split() if len(t) > 1]
    words = page_norm.split()
    if not tokens or not words:
        return ""
    first, last = tokens[0], tokens[-1]
    hits = []
    for i, w in enumerate(words):
        if w != first:
            continue
        if len(tokens) == 1 or any(words[j] == last for j in range(max(0, i - 3), min(len(words), i + 4)) if j != i):
            hits.append(i)
        if len(hits) >= MAX_MENTIONS:
            break
    spans = [" ".join(words[max(0, i - before): i + after]) for i in hits]
    return " | ".join(spans)


def lead_context(lead: dict, pages_by_url: dict[str, str]) -> str:
    """Normalized text that may justify tags: name windows on every source page, plus a confirmed title."""
    parts = []
    for url in lead.get("sources") or [lead.get("source_url")]:
        page_norm = pages_by_url.get(url)
        if page_norm:
            parts.append(name_windows(lead.get("name", ""), page_norm))
    if lead.get("title_confirmed"):
        parts.append(normalize(lead.get("title", "")))
    return " | ".join(p for p in parts if p)


def _has(context: str, phrases: list[str]) -> bool:
    padded = f" {context} "
    return any(f" {p} " in padded for p in phrases)


# ---------------------------------------------------------------------------
# Tagging and ranking (pure)
# ---------------------------------------------------------------------------

def match_tags(lead: dict, context: str, terms) -> list[dict]:
    tags, topics = [], 0
    lead_company = normalize(lead.get("company", ""))
    for kind, label, phrases in terms:
        found = _has(context, phrases)
        if kind == "company" and not found:
            found = bool(lead_company) and lead_company == normalize(label)   # works there now
        if not found:
            continue
        if kind in ("skill", "topic"):
            # "machine learning" adds nothing next to a "Machine Learning Engineer" role tag.
            if any(f" {normalize(label)} " in f" {normalize(t['label'])} " for t in tags):
                continue
            if topics >= MAX_TOPIC_TAGS:
                continue
            topics += 1
        if not any(t["label"].lower() == label.lower() for t in tags):
            tags.append({"label": label, "kind": kind})
    return tags


def score_lead(lead: dict, tags: list[dict], position: int, total: int) -> float:
    score = sum(WEIGHTS[t["kind"]] for t in tags)
    score += EVIDENCE_BONUS * (bool(lead.get("title_confirmed")) + bool(lead.get("evidence"))
                               + (len(lead.get("sources") or []) > 1))
    if total > 1:
        score += LLM_ORDER_BONUS * (total - 1 - position) / (total - 1)
    elif total == 1:
        score += LLM_ORDER_BONUS
    return round(score, 2)


ROLE_TIERS = {"match": 0, "likely": 1, "unknown": 2, "conflict": 3}   # role.py status -> sort tier


def rank_leads(leads: list[dict], pages, profile: dict | None, companies: bool = False) -> list[dict]:
    """Verified leads with match_tags and match_score, best first. The input order is the LLM's.

    companies=True for company leads: industries count, and the name is a company name.
    When role.py checked the leads, the role status sorts first (right job, then likely,
    then unknown, then a different job) and the résumé score orders leads within each tier.
    """
    pages_by_url = {
        p.url: normalize(f"{p.title}\n{p.text}") for p in pages
        if getattr(p, "success", False) and getattr(p, "text", "")
    }
    terms = profile_terms(profile, include_industries=companies)
    scored = []
    for i, lead in enumerate(leads):
        lead = dict(lead)
        tags = match_tags(lead, lead_context(lead, pages_by_url), terms)
        lead["match_tags"] = tags
        lead["match_score"] = score_lead(lead, tags, i, len(leads))
        tier = ROLE_TIERS.get((lead.get("role_check") or {}).get("status"), 0)
        scored.append((tier, -lead["match_score"], i, lead))
    scored.sort(key=lambda t: t[:3])
    return [t[3] for t in scored]
