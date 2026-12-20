"""Tests for verify.py (Phase 2). No network, no LLM."""
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from scraper import ScrapedPage
from verify import (
    email_on_page, name_on_page, normalize, quote_on_page, title_on_page, verify_leads, verify_result,
)


def page(url, text, title="", success=True):
    return ScrapedPage(url=url, title=title, text=text, links=[], success=success)


TEAM = page("https://x.com/team", "Our team\nJosé Álvarez\nStaff ML Engineer\njose@x.com\nDoe, Jane\nResearch Scientist")
BLOG = page("https://blog.x.com/author/kim", "Kim Lee writes about WAF rules and bot management at X.", title="Kim Lee - X Blog")
SNIPPETS = page("https://html.duckduckgo.com/html/", "- Sam Roe (https://a.com): Sam Roe is an engineer",
                title="Web search results (snippets only; these pages were not read)")
BLOCKED = page("https://x.com/private", "Bob Stone", success=False)
PAGES = [TEAM, BLOG, SNIPPETS, BLOCKED]


# --- matching ------------------------------------------------------------------

def test_name_matching():
    norm = normalize(TEAM.text)
    assert name_on_page("Jose Alvarez", norm)                    # accents ignored
    assert name_on_page("Jane Doe", norm)                        # "Doe, Jane"
    assert name_on_page("Jane Q. Doe", norm)                     # middle initial
    assert not name_on_page("Jane Alvarez", norm)                # mixed-up names
    assert not name_on_page("Jose", normalize("Joseph Smith"))   # no partial words


def test_name_window():
    far = normalize("Jane works here. " + "filler " * 10 + "Mr Doe leads another team.")
    assert not name_on_page("Jane Doe", far)


def test_email_quote_title():
    assert email_on_page("JOSE@x.com", TEAM.text)
    assert not email_on_page("jose.alvarez@x.com", TEAM.text)
    norm = normalize(BLOG.text)
    assert quote_on_page("Kim Lee writes about WAF rules", norm)
    assert not quote_on_page("Kim Lee leads the security team", norm)
    assert not quote_on_page("Kim Lee", norm)                    # too short to be evidence
    assert title_on_page("Staff ML Engineer", normalize(TEAM.text))
    assert title_on_page("Staff ML Engineer (computer vision)", normalize(TEAM.text))   # aside ignored
    assert not title_on_page("Blog author, application security", norm)


# --- verify_leads ---------------------------------------------------------------

def lead(name, url, **kw):
    return {"name": name, "title": kw.pop("title", ""), "company": kw.pop("company", "X"),
            "email": kw.pop("email", None), "source_url": url, "relevance": "r", **kw}


def test_keeps_checks_and_repairs():
    leads = [
        lead("José Álvarez", "https://x.com/team", title="Staff ML Engineer", email="jose@x.com",
             evidence="José Álvarez Staff ML Engineer"),
        lead("Jane Doe", "https://x.com/team/", title="Research Scientist", email="jane@x.com"),   # trailing slash; email not on page
        lead("Kim Lee", "https://x.com/team", title="Blog author, WAF"),                        # wrong page: repaired
        lead("Made Up", "https://x.com/team"),                                                  # nowhere: dropped
        lead("Sam Roe", "https://a.com"),                                                       # only in snippets: dropped
        lead("Bob Stone", "https://x.com/private"),                                             # only on a blocked page: dropped
    ]
    kept, report = verify_leads(leads, PAGES)
    by_name = {l["name"]: l for l in kept}
    assert list(by_name) == ["José Álvarez", "Jane Doe", "Kim Lee"]
    assert sorted(report.dropped_names) == ["Bob Stone", "Made Up", "Sam Roe"]
    assert (report.kept, report.dropped, report.repaired, report.emails_removed) == (3, 3, 1, 1)

    jose = by_name["José Álvarez"]
    assert jose["email"] == "jose@x.com" and jose["title_confirmed"] and jose["evidence"] and jose["verified"]
    assert by_name["Jane Doe"]["email"] is None
    kim = by_name["Kim Lee"]
    assert kim["source_url"] == "https://blog.x.com/author/kim"
    assert kim["title_confirmed"] is False and report.titles_unconfirmed == 1


def test_fake_evidence_is_cleared_not_fatal():
    kept, _ = verify_leads([lead("Kim Lee", BLOG.url, evidence="Kim Lee is the CISO of X and loves Rust")], PAGES)
    assert kept[0]["evidence"] == "" and kept[0]["verified"]


def test_duplicates_merge_sources():
    leads = [lead("Kim Lee", BLOG.url, company="X"),
             lead("kim lee", BLOG.url, company="x", email=None),
             lead("Kim Lee", BLOG.url, company="Other Co")]           # same name, other company: kept
    kept, report = verify_leads(leads, PAGES)
    assert len(kept) == 2 and report.merged == 1
    assert kept[0]["sources"] == [BLOG.url]


def test_company_leads_skip_title_check():
    jobs = page("https://job-boards.greenhouse.io/shift5", "Shift5 has 10 open roles on its Greenhouse job board.")
    kept, report = verify_leads([lead("Shift5", jobs.url, title="OT cybersecurity platform")], [jobs], check_titles=False)
    assert len(kept) == 1 and "title_confirmed" not in kept[0] and report.titles_unconfirmed == 0


def test_verify_result_json():
    raw = json.dumps({"leads": [lead("Made Up", TEAM.url), lead("Kim Lee", BLOG.url)], "suggestions": "s"})
    out = json.loads(verify_result(raw, PAGES))
    assert [l["name"] for l in out["leads"]] == ["Kim Lee"]
    assert out["verification"]["dropped"] == 1 and out["suggestions"] == "s"
    assert "dropped_names" not in out["verification"]                   # names never leave verify.py
    assert verify_result("not json", PAGES) == "not json"


def test_evidence_must_name_the_lead():
    post = page("https://blog.x.com/author/dm", "How X WAF protects against ruby2shell\nDaniele Molteni writes about WAF")
    kept, _ = verify_leads([lead("Daniele Molteni", post.url, evidence="How X WAF protects against ruby2shell")], [post])
    assert kept[0]["evidence"] == ""                                     # on the page, but doesn't name him
    kept, _ = verify_leads([lead("Daniele Molteni", post.url, evidence="Daniele Molteni writes about WAF")], [post])
    assert kept[0]["evidence"] == "Daniele Molteni writes about WAF"


def test_summary_counts_only_shown_leads():
    from verify import reconcile_summary
    before = [{"name": "Ann Lee"}, {"name": "Bo Chen"}, {"name": "Cy Diaz"}, {"name": "Di Fox"}]
    after = before[:3]
    s = reconcile_summary("Identified four contacts at Intuit. Di Fox leads payments. All work on backend.", before, after)
    assert s == "Found 3 people backed by the pages Reacher read. All work on backend."
    # Nothing dropped: the LLM's words stand.
    assert reconcile_summary("Found two people.", after[:2], after[:2]) == "Found two people."
    assert reconcile_summary("Two firms.", [{"name": "A"}], [], "companies").startswith("No companies could")
    assert reconcile_summary("Two.", [{"name": "A"}, {"name": "B"}], [{"name": "A"}], "companies").startswith("Found 1 company")
