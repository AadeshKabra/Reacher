"""Tests for the role check (role.py), its ranking tiers and its place in the pipeline.
No network, no LLM.
"""
import asyncio
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from ranking import rank_leads
from role import check_roles, families_of, parse_role, role_status
from scraper import ScrapedPage
from verify import normalize

SWE = parse_role("software engineer", ["software engineer", "SWE", "software developer", "backend engineer"])
RESEARCH = parse_role("research scientist", ["research scientist", "researcher", "AI researcher"])


def page(url, text, title="t"):
    return ScrapedPage(url=url, title=title, text=text, links=[], success=True)


def lead(name, url, title="", confirmed=False, **kw):
    return {"name": name, "title": title, "title_confirmed": confirmed, "source_url": url, "sources": [url], **kw}


# --- parsing what the planner wrote ------------------------------------------------

def test_parse_role():
    assert parse_role("", ["x"]) is None and parse_role("   ", []) is None
    ml = parse_role("ML engineer", ["deep learning engineer"])
    assert "machine learning engineer" in ml.terms and "ml engineer" in ml.terms    # both spellings
    assert ml.families == {"engineering"}
    assert SWE.terms[0] == "software engineer" and SWE.families == {"engineering"}
    assert len(parse_role("a", [f"term {i}" for i in range(30)]).terms) <= 10


def test_families():
    assert families_of(normalize("Research Engineer")) == {"engineering", "research"}
    assert families_of(normalize("Technical Recruiter")) == {"recruiting"}
    assert families_of(normalize("Blog author")) == set()


# --- one lead's status -----------------------------------------------------------

def test_confirmed_title_with_role_term_matches():
    l = lead("Jane Doe", "https://meta.com/team", "Senior Software Engineer, Ads", confirmed=True)
    assert role_status(l, {}, SWE) == ("match", "title")


def test_confirmed_title_of_another_job_conflicts():
    l = lead("Jane Doe", "https://meta.com/team", "Technical Recruiter", confirmed=True)
    assert role_status(l, {}, SWE) == ("conflict", "title")


def test_unconfirmed_title_is_ignored():
    # The LLM wrote "Recruiter" but the page doesn't say it: no conflict.
    l = lead("Jane Doe", "https://meta.com/team", "Recruiter", confirmed=False)
    assert role_status(l, {}, SWE) == ("unknown", "")


def test_openalex_researcher_label_is_not_a_title():
    url = "https://openalex.org/A1"
    l = lead("Jane Doe", url, "Researcher", confirmed=True)
    assert role_status(l, {}, SWE) == ("unknown", "")                 # not a conflict
    assert role_status(l, {}, RESEARCH) == ("likely", "source")       # papers suggest research


def test_role_words_next_to_the_name_match():
    url = "https://engineering.fb.com/post"
    text = "Posted by Jane Doe, Software Engineer on the Ads team. Today we describe..."
    l = lead("Jane Doe", url)
    assert role_status(l, {url: text}, SWE) == ("match", "nearby")


def test_nearby_window_is_narrow_on_directory_pages():
    url = "https://x.com/team"
    filler = " ".join(f"word{i}" for i in range(20))
    text = f"Sam Poe, Software Engineer. {filler} Jane Doe, Office Manager."
    assert role_status(lead("Jane Doe", url), {url: text}, SWE)[0] != "match"
    assert role_status(lead("Sam Poe", url), {url: text}, SWE) == ("match", "nearby")


def test_same_kind_of_title_is_likely():
    l = lead("Jane Doe", "https://meta.com/team", "Staff Engineer", confirmed=True)
    assert role_status(l, {}, SWE) == ("likely", "title kind")


def test_github_suggests_engineering():
    assert role_status(lead("Jane Doe", "https://github.com/jdoe"), {}, SWE) == ("likely", "source")
    assert role_status(lead("Jane Doe", "https://github.com/jdoe"), {}, RESEARCH) == ("unknown", "")


def test_no_evidence_is_unknown():
    l = lead("Jane Doe", "https://blog.cloudflare.com/x", "Blog author, cryptography", confirmed=False)
    assert role_status(l, {}, SWE) == ("unknown", "")


# --- whole list --------------------------------------------------------------------

def test_check_roles_marks_and_never_drops():
    leads = [lead("A B", "https://github.com/ab"),
             lead("C D", "https://x.com/t", "Recruiter", confirmed=True),
             lead("E F", "https://x.com/t", "Software Engineer", confirmed=True)]
    out, counts = check_roles(leads, [], SWE)
    assert len(out) == 3
    assert [l["role_check"]["status"] for l in out] == ["likely", "conflict", "match"]
    assert counts == {"match": 1, "likely": 1, "unknown": 0, "conflict": 1}
    assert "role_check" not in leads[0]                                  # inputs not changed


def test_rank_puts_conflicts_last_even_with_a_better_resume_match():
    profile = {"schools": ["University of Maryland"]}
    pg = [page("https://x.com/jane", "Jane Doe, Recruiter, UMD alumna."),
          page("https://x.com/john", "John Roe, Software Engineer.")]
    leads = [
        {**lead("Jane Doe", "https://x.com/jane", "Recruiter", True), "role_check": {"status": "conflict", "via": "title"}},
        {**lead("John Roe", "https://x.com/john", "Software Engineer", True), "role_check": {"status": "match", "via": "title"}},
    ]
    ranked = rank_leads(leads, pg, profile)
    assert [l["name"] for l in ranked] == ["John Roe", "Jane Doe"]
    assert ranked[1]["match_score"] > ranked[0]["match_score"]        # UMD tag, still last
    # Without role checks the résumé score decides, as before.
    plain = rank_leads([{k: v for k, v in l.items() if k != "role_check"} for l in leads], pg, profile)
    assert plain[0]["name"] == "Jane Doe"


def test_unknown_with_better_resume_match_beats_likely():
    # p01 (2026-12-04): a blog author with no title on the page ("unknown") sank below
    # every "likely" lead. Now only conflicts form their own tier.
    profile = {"schools": ["University of Maryland"]}
    pages = [page("https://x.com/jane", "Jane Doe, UMD alumna, writes about inference."),
             page("https://x.com/john", "John Roe works on the compiler.")]
    leads = [
        {**lead("John Roe", "https://x.com/john"), "role_check": {"status": "likely", "via": "source"}},
        {**lead("Jane Doe", "https://x.com/jane"), "role_check": {"status": "unknown", "via": ""}},
    ]
    ranked = rank_leads(leads, pages, profile)
    assert [l["name"] for l in ranked] == ["Jane Doe", "John Roe"]


def test_proven_role_beats_shared_school():
    # a01 (2026-12-04): the one proven Meta SWE must outrank UMD researchers with no title.
    profile = {"schools": ["University of Maryland"]}
    pages = [page("https://x.com/jane", "Jane Doe, UMD alumna, publishes on vision."),
             page("https://x.com/john", "John Roe works on the compiler.")]
    leads = [
        {**lead("Jane Doe", "https://x.com/jane"), "role_check": {"status": "unknown", "via": ""}},
        {**lead("John Roe", "https://x.com/john"), "role_check": {"status": "match", "via": "nearby"}},
    ]
    ranked = rank_leads(leads, pages, profile)
    assert [l["name"] for l in ranked] == ["John Roe", "Jane Doe"]
    assert ranked[1]["match_score"] > ranked[0]["match_score"]          # UMD scores more, still second


# --- pipeline wiring ------------------------------------------------------------------

def test_finalize_runs_role_check_for_people():
    import pipeline
    pages = [page("https://x.com/team", "Jane Doe, Technical Recruiter. John Roe, Software Engineer.")]
    raw = json.dumps({"leads": [
        {"name": "Jane Doe", "title": "Technical Recruiter", "company": "X", "email": None,
         "source_url": "https://x.com/team", "relevance": "", "evidence": "Jane Doe, Technical Recruiter."},
        {"name": "John Roe", "title": "Software Engineer", "company": "X", "email": None,
         "source_url": "https://x.com/team", "relevance": "", "evidence": "John Roe, Software Engineer."},
    ], "suggestions": ""})
    out = json.loads(pipeline._finalize(raw, pages, None, True, role=SWE))
    assert [(l["name"], l["role_check"]["status"]) for l in out["leads"]] == [
        ("John Roe", "match"), ("Jane Doe", "conflict")]
    assert out["verification"]["role_conflicts"] == 1
    out = json.loads(pipeline._finalize(raw, pages, None, True))          # no role: unchanged
    assert all("role_check" not in l for l in out["leads"])


def test_plan_tasks_returns_role():
    import pipeline
    from sources import Task

    async def fake_route(query, profile=None, memory=""):
        return "PERSON", [Task(kind="company_site", target="meta.com")], SWE

    saved = pipeline.route_and_plan
    pipeline.route_and_plan = fake_route
    try:
        tasks, role = asyncio.run(pipeline.plan_tasks("SWEs at Meta"))
    finally:
        pipeline.route_and_plan = saved
    assert tasks[0].target == "meta.com" and role is SWE


if __name__ == "__main__":
    names = [n for n in dir() if n.startswith("test_")]
    for n in names:
        globals()[n]()
    print("passed", len(names), "tests")
