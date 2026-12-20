"""Tests for ranking.py (Phase 3). No network, no LLM."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from ranking import (
    _topic_variants, lead_context, location_terms, match_tags, name_windows, owns_page,
    profile_terms, rank_leads, school_terms,
)
from scraper import ScrapedPage
from verify import normalize

PROFILE = {   # eval/profiles/ml_student_umd.json
    "target_roles": ["Machine Learning Engineer", "Software Engineer"],
    "skills": ["Python", "PyTorch", "C++", "Go", "AWS"],
    "industries": ["Artificial Intelligence"],
    "companies": ["Amazon"],
    "schools": ["University of Maryland, College Park"],
    "locations": ["College Park, MD", "Washington, DC", "San Francisco Bay Area"],
    "keywords": ["machine learning", "large language models"],
}


def page(url, text, title=""):
    return ScrapedPage(url=url, title=title, text=text, links=[], success=True)


def lead(name, url, **kw):
    return {"name": name, "title": kw.pop("title", ""), "company": kw.pop("company", "X"),
            "source_url": url, "sources": [url], "relevance": "LLM says UMD alum!", **kw}


# --- profile terms ----------------------------------------------------------------

def test_school_and_location_terms():
    label, phrases = school_terms("University of Maryland, College Park")
    assert label == "UMD" and "umd" in phrases and "university of maryland" in phrases
    assert school_terms("Unknown College of Arts")[0] == "Unknown College of Arts"
    assert location_terms("College Park, MD") == ["college park"]
    assert location_terms("San Francisco Bay Area") == ["san francisco bay area", "san francisco", "bay area", "sf"]


def test_ambiguous_skills_are_skipped():
    terms = {label: phrases for _kind, label, phrases in profile_terms(PROFILE)}
    assert terms["C++"] == [] and terms["Go"] == []         # would match every "c" and "go"
    assert "ml engineer" in terms["Machine Learning Engineer"]   # synonym both ways
    assert profile_terms(None) == []


# --- grounding --------------------------------------------------------------------

DIRECTORY = page("https://x.com/people", (
    "Jane Doe Senior ML Engineer. Jane studied at the University of Maryland and works on PyTorch. "
    + "filler " * 80 +
    "Bob Stone Research Scientist. Bob previously worked at Amazon in Seattle."))


def test_windows_keep_tags_to_the_right_person():
    norm = normalize(DIRECTORY.text)
    jane = name_windows("Jane Doe", norm)
    bob = name_windows("Bob Stone", norm)
    assert "maryland" in jane and "amazon" not in jane
    assert "amazon" in bob and "maryland" not in bob


def test_tags_come_from_the_page_not_the_llm():
    terms = profile_terms(PROFILE)
    norm = normalize(DIRECTORY.text)
    jane_tags = match_tags(lead("Jane Doe", DIRECTORY.url), name_windows("Jane Doe", norm), terms)
    assert [t["label"] for t in jane_tags] == ["UMD", "Machine Learning Engineer", "PyTorch"]
    nobody = match_tags(lead("Kim Lee", DIRECTORY.url), "", terms)
    assert nobody == []                                        # "LLM says UMD alum!" is ignored


def test_current_employer_counts_as_company_match():
    tags = match_tags(lead("Pat Roe", "u", company="Amazon"), "", profile_terms(PROFILE))
    assert tags == [{"label": "Amazon", "kind": "company"}]


def test_topic_tags_are_capped():
    text = normalize("python pytorch aws machine learning large language models artificial intelligence")
    tags = match_tags(lead("A B", "u"), text, profile_terms(PROFILE))
    assert sum(t["kind"] in ("skill", "topic") for t in tags) == 3


# --- ranking ------------------------------------------------------------------------

def test_rank_orders_by_grounded_matches():
    leads = [lead("Bob Stone", DIRECTORY.url),                 # LLM put Bob first
             lead("Jane Doe", DIRECTORY.url, title_confirmed=True, title="Senior ML Engineer")]
    ranked = rank_leads(leads, [DIRECTORY], PROFILE)
    assert [l["name"] for l in ranked] == ["Jane Doe", "Bob Stone"]
    assert ranked[0]["match_score"] > ranked[1]["match_score"]
    assert {"label": "UMD", "kind": "school"} in ranked[0]["match_tags"]
    assert {"label": "Amazon", "kind": "company"} in ranked[1]["match_tags"]


def test_without_profile_llm_order_is_kept():
    leads = [lead("Bob Stone", DIRECTORY.url), lead("Jane Doe", DIRECTORY.url)]
    ranked = rank_leads(leads, [DIRECTORY], None)
    assert [l["name"] for l in ranked] == ["Bob Stone", "Jane Doe"]
    assert all(l["match_tags"] == [] for l in ranked)


def test_rank_does_not_mutate_input():
    leads = [lead("Jane Doe", DIRECTORY.url)]
    rank_leads(leads, [DIRECTORY], PROFILE)
    assert "match_tags" not in leads[0]


def test_company_needs_employer_phrasing():
    terms = profile_terms(PROFILE)
    product = normalize("Philipp Schmid shows how to deploy Llama on AWS Inferentia2, Amazon's ML chip.")
    assert all(t["kind"] != "company" for t in match_tags(lead("Philipp Schmid", "u"), product, terms))
    for text in ("Pat was previously at Amazon", "Pat, ex-Amazon engineer", "Pat worked at Amazon for 5 years"):
        tags = match_tags(lead("Pat Roe", "u"), normalize(text), terms)
        assert {"label": "Amazon", "kind": "company"} in tags, text


def test_industries_only_for_company_leads():
    text = normalize("Artificial Intelligence research")
    people = match_tags(lead("A B", "u"), text, profile_terms(PROFILE))
    companies = match_tags(lead("Acme", "u"), text, profile_terms(PROFILE, include_industries=True))
    assert people == [] and companies == [{"label": "Artificial Intelligence", "kind": "topic"}]


# --- topic spellings and own pages (2026-12-04, p01 Kyle Kranen) --------------------

def test_topic_variants_cover_plural_and_llm():
    v = _topic_variants("large language models")
    assert {"large language models", "large language model", "llm", "llms"} <= set(v)
    assert _topic_variants("AWS") == ["aws"]                       # short words keep their s
    assert "agent" in _topic_variants("agents")
    assert "clas" not in _topic_variants("class")                   # "ss" is not a plural


def test_llm_on_page_tags_large_language_models():
    tags = match_tags(lead("A B", "u"), normalize("Applying mixture of experts in LLM architectures"),
                      profile_terms(PROFILE))
    assert {"label": "large language models", "kind": "topic"} in tags


def test_owns_page():
    assert owns_page("Kyle Kranen", normalize("Author: Kyle Kranen | NVIDIA Technical Blog"))
    assert owns_page("Jon Janzen", normalize("bigfootjon (Jon Janzen) · GitHub"))
    assert not owns_page("Kyle Kranen", normalize("NVIDIA Technical Blog"))
    assert not owns_page("Kyle Kranen", normalize("Kyle's posts"))       # first name only
    assert not owns_page("Cher", normalize("Cher | Team"))               # one-word names never


AUTHOR = page("https://blog.x.com/author/kk",
              "Posts by Kyle Kranen. " + "filler " * 100 + "Applying mixture of experts in LLM architectures.",
              title="Author: Kyle Kranen | X Blog")


def test_own_page_is_read_beyond_the_window():
    norm = normalize(f"{AUTHOR.title}\n{AUTHOR.text}")
    l = lead("Kyle Kranen", AUTHOR.url)
    assert "llm" not in name_windows("Kyle Kranen", norm)                 # past the 60-word window
    assert "llm" in lead_context(l, {AUTHOR.url: norm}, {AUTHOR.url: normalize(AUTHOR.title)})
    ranked = rank_leads([l], [AUTHOR], PROFILE)
    assert {"label": "large language models", "kind": "topic"} in ranked[0]["match_tags"]


def test_shared_page_still_uses_the_window():
    # Same text, but the title names nobody: a directory or post, so only the window counts.
    shared = page(AUTHOR.url, AUTHOR.text, title="X Blog")
    ranked = rank_leads([lead("Kyle Kranen", shared.url)], [shared], PROFILE)
    assert ranked[0]["match_tags"] == []


def test_locations_inside_school_names_are_not_places():
    terms = profile_terms(PROFILE)
    school = normalize("Affiliated with University of Maryland, College Park (2001-2006). University of Washington (2010).")
    assert [t["kind"] for t in match_tags(lead("A B", "u"), school, terms)] == ["school"]
    for text in ("Location: Washington, DC", "Based in College Park, MD", "Engineer in San Francisco"):
        tags = match_tags(lead("A B", "u"), normalize(text), terms)
        assert any(t["kind"] == "location" for t in tags), text


def test_city_spellings_match_each_other():
    assert "bangalore" in location_terms("Bengaluru, India")
    assert "bengaluru" in location_terms("Bangalore")
    assert "nyc" in location_terms("New York, NY")
    terms = profile_terms({"locations": ["Bengaluru, India"]})
    tags = match_tags(lead("A B", "u"), normalize("Software engineer based in Bangalore"), terms)
    assert [t["label"] for t in tags] == ["Bengaluru"]


def test_query_echoes_are_not_tags():
    profile = {"companies": ["Intuit"], "skills": ["LLMs", "PyTorch"],
               "schools": ["University of Maryland, College Park"]}
    text = "Jane Doe engineer at Intuit, University of Maryland alum, works on LLMs and PyTorch"
    p = page("https://x.com/team", text)
    l = lead("Jane Doe", p.url, company="Intuit")
    # Intuit and LLMs are in the query: every lead has them, so they say nothing about the user.
    ranked = rank_leads([l], [p], profile, query="LLM backend engineers at Intuit")
    assert sorted(t["label"] for t in ranked[0]["match_tags"]) == ["PyTorch", "UMD"]
    # The school stays even when the query names it: it is the proof she is an alum.
    ranked = rank_leads([l], [p], profile, query="UMD alumni at Intuit")
    assert "UMD" in [t["label"] for t in ranked[0]["match_tags"]]
    # No query: unchanged.
    ranked = rank_leads([l], [p], profile)
    assert {"Intuit", "LLMs"} <= {t["label"] for t in ranked[0]["match_tags"]}
