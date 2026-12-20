"""Phase 2: check every lead against the pages Reacher actually fetched. Plain code, no LLM.

The synthesizer (an LLM) writes the leads. This module decides which of them are
backed by evidence, using only the page text the sources returned:

  1. source   the lead's source_url must be a page we fetched. If it isn't, or the name
              isn't on it, look for the name on the other fetched pages and point the
              lead there instead ("repaired").
  2. name     the name must appear on that page: as a phrase, or first and last name
              within a few words of each other ("Doe, Jane", "Jane Q. Doe").
              A lead with no page showing its name is dropped.
  3. email    kept only if it appears literally on that page. Otherwise removed.
  4. evidence the LLM's quote is kept only if it really is on the page.
  5. title    marked title_confirmed=False when the page (or the checked quote) doesn't
              contain it, so the UI can say the title is a guess.
  6. dupes    leads with the same name and company are merged, keeping every source.

Search snippets (pages never read) don't count as evidence.
"""
from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import dataclass, field

NAME_WINDOW = 3          # first and last name at most this many words apart
MIN_QUOTE_WORDS = 3      # shorter "evidence" isn't worth keeping


# ---------------------------------------------------------------------------
# Text matching (pure)
# ---------------------------------------------------------------------------

def normalize(text: str) -> str:
    """Lowercase, no accents, punctuation to spaces, single spaces."""
    if not text:
        return ""
    decomposed = unicodedata.normalize("NFKD", str(text))
    plain = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return " ".join(re.sub(r"[^a-z0-9]+", " ", plain.lower()).split())


def _contains(haystack_norm: str, needle: str) -> bool:
    needle_norm = normalize(needle)
    return bool(needle_norm) and f" {needle_norm} " in f" {haystack_norm} "


def name_on_page(name: str, page_norm: str) -> bool:
    """The name as a phrase, or its first and last words close together (either order)."""
    if not name or not page_norm:
        return False
    if _contains(page_norm, name):
        return True
    tokens = [t for t in normalize(name).split() if len(t) > 1]     # drop initials
    if len(tokens) < 2:
        return False
    first, last = tokens[0], tokens[-1]
    words = page_norm.split()
    first_at = [i for i, w in enumerate(words) if w == first]
    last_at = [i for i, w in enumerate(words) if w == last]
    return any(abs(i - j) <= NAME_WINDOW for i in first_at for j in last_at if i != j)


_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")


def email_on_page(email: str, page_text: str) -> bool:
    if not email:
        return False
    return email.strip().lower() in {m.lower() for m in _EMAIL_RE.findall(page_text or "")}


def quote_on_page(quote: str, page_norm: str) -> bool:
    return len(normalize(quote).split()) >= MIN_QUOTE_WORDS and _contains(page_norm, quote)


def title_on_page(title: str, page_norm: str, evidence: str = "") -> bool:
    """The title, without any "(...)" aside the LLM added, appears on the page or in the quote."""
    core = re.sub(r"\([^)]*\)", " ", title or "")
    core = re.split(r"[;|]", core)[0]
    if not normalize(core):
        return False
    return _contains(page_norm, core) or _contains(normalize(evidence), core)


def lead_key(lead: dict) -> str:
    return f"{normalize(lead.get('name', ''))}|{normalize(lead.get('company', ''))}"


# ---------------------------------------------------------------------------
# Verifying a whole answer
# ---------------------------------------------------------------------------

@dataclass
class Report:
    kept: int = 0
    dropped: int = 0              # no fetched page shows the name
    repaired: int = 0             # source_url pointed elsewhere; fixed to a page that shows the name
    emails_removed: int = 0
    titles_unconfirmed: int = 0
    merged: int = 0               # duplicates folded into an earlier lead
    dropped_names: list[str] = field(default_factory=list)   # for tests; never logged

    def as_dict(self) -> dict:
        return {k: v for k, v in self.__dict__.items() if k != "dropped_names"}


def _evidence_pages(pages) -> dict[str, tuple[str, str]]:
    """url -> (raw text, normalized text) for pages that were really fetched and read."""
    out = {}
    for page in pages:
        if not getattr(page, "success", False) or not getattr(page, "text", ""):
            continue
        if "snippets only" in (getattr(page, "title", "") or "").lower():
            continue                                    # search snippets: pages never read
        text = f"{page.title}\n{page.text}"
        out[page.url] = (text, normalize(text))
    return out


def _url_key(url: str) -> str:
    return (url or "").strip().rstrip("/").lower()


def verify_leads(leads: list[dict], pages, check_titles: bool = True) -> tuple[list[dict], Report]:
    """Leads backed by a fetched page, with fields checked. Order is kept.

    check_titles=False for company leads, whose "title" is a description we asked the LLM
    to write, not a job title that should appear on the page.
    """
    report = Report()
    fetched = _evidence_pages(pages)
    by_key = {_url_key(u): u for u in fetched}
    kept: list[dict] = []
    seen: dict[str, dict] = {}

    for raw in leads or []:
        if not isinstance(raw, dict) or not str(raw.get("name") or "").strip():
            continue
        lead = dict(raw)
        name = lead["name"].strip()

        # 1-2. A fetched page that shows the name: the cited one first, then any other.
        url = by_key.get(_url_key(lead.get("source_url", "")))
        if url is None or not name_on_page(name, fetched[url][1]):
            url = next((u for u, (_t, norm) in fetched.items() if name_on_page(name, norm)), None)
            if url is None:
                report.dropped += 1
                report.dropped_names.append(name)
                continue
            report.repaired += 1
            lead["source_url"] = url
        text, norm = fetched[url]

        # 3. Email only if it's literally on the page.
        if lead.get("email") and not email_on_page(lead["email"], text):
            lead["email"] = None
            report.emails_removed += 1

        # 4. Evidence quote only if it's really there and names the lead (a post title alone proves nothing).
        evidence = str(lead.get("evidence") or "")
        names_lead = name_on_page(name, normalize(evidence))
        lead["evidence"] = evidence if names_lead and quote_on_page(evidence, norm) else ""

        # 5. Title: confirmed or a guess.
        if check_titles:
            lead["title_confirmed"] = bool(lead.get("title")) and title_on_page(lead["title"], norm, lead["evidence"])
            if lead.get("title") and not lead["title_confirmed"]:
                report.titles_unconfirmed += 1

        lead["verified"] = True

        # 6. Merge duplicates into the first (best-ranked) copy.
        key = lead_key(lead)
        if key in seen:
            first = seen[key]
            if lead["source_url"] not in first["sources"]:
                first["sources"].append(lead["source_url"])
            if not first.get("email") and lead.get("email"):
                first["email"] = lead["email"]
            report.merged += 1
            continue
        lead["sources"] = [lead["source_url"]]
        seen[key] = lead
        kept.append(lead)

    report.kept = len(kept)
    return kept, report


def verify_result(raw: str, pages, check_titles: bool = True) -> str:
    """The synthesizer's JSON with only verified leads, plus a `verification` summary."""
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return raw
    if not isinstance(data, dict):
        return raw
    leads, report = verify_leads(data.get("leads") or [], pages, check_titles=check_titles)
    data["leads"] = leads
    data["verification"] = report.as_dict()
    return json.dumps(data)


# ---------------------------------------------------------------------------
# Summary that matches the leads shown
# ---------------------------------------------------------------------------
# The synthesizer writes its summary before any lead is dropped, so it can count leads the
# user never sees: "two UMD alumni" with one shown, "four contacts" with three (2026-12-20).

_COUNT_RE = re.compile(
    r"\b(\d{1,3}|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|"
    r"single|both|a couple|a few|a pair)\b", re.IGNORECASE)
_SENTENCE_RE = re.compile(r"(?<=[.!?])\s+")


def reconcile_summary(summary: str, before: list, after: list, noun: str = "people") -> str:
    """The summary, fixed when leads were dropped after the LLM wrote it.

    Nothing dropped: unchanged. Otherwise sentences that name a dropped lead or state a
    count are removed, and a count of what is shown leads the rest. Plain code, no LLM."""
    if not isinstance(summary, str) or len(after) >= len(before):
        return summary
    kept_names = {normalize(l.get("name", "")) for l in after if isinstance(l, dict)}
    dropped = [normalize(l.get("name", "")) for l in before
               if isinstance(l, dict) and normalize(l.get("name", "")) not in kept_names]
    dropped = [n for n in dropped if n]
    sentences = [s for s in _SENTENCE_RE.split(summary.strip()) if s]
    kept = [s for s in sentences
            if not _COUNT_RE.search(s)
            and not any(f" {n} " in f" {normalize(s)} " for n in dropped)]
    n = len(after)
    if n == 0:
        head = f"No {noun} could be verified on the pages Reacher read."
    else:
        word = noun if n != 1 else {"people": "person", "companies": "company"}.get(noun, noun)
        head = f"Found {n} {word} backed by the pages Reacher read."
    return " ".join([head, *kept]).strip()


def reconcile_result_summary(data: dict, before: list, noun: str = "people") -> dict:
    """reconcile_summary on whichever of summary / suggestions the result uses."""
    for key in ("summary", "suggestions"):
        if data.get(key):
            data[key] = reconcile_summary(data[key], before, data.get("leads") or [], noun)
    return data
