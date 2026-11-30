"""Tests for the pure parts of sources/openalex.py and sources/github.py. No network, no LLM.

Sample records copy the shape of real API responses recorded on 2026-11-30.
"""
import os
import sys
from datetime import date

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from sources import github as gh
from sources import openalex as oa

NV, UMD, UMB = "I4210127875", "I66946132", "I1"


def aff(inst_id, name, years):
    return {"institution": {"id": f"https://openalex.org/{inst_id}", "display_name": name}, "years": years}


ALUMNUS = {"id": "https://openalex.org/A1", "display_name": "Aamer Jaleel", "works_count": 117,
           "affiliations": [aff("I9", "Intel (United States)", [2010, 2012]),
                            aff(NV, "Nvidia (United States)", [2026, 2025, 2024]),
                            aff(UMD, "University of Maryland, College Park", [2001, 2006])],
           "topics": [{"display_name": "Parallel Computing"}]}
COAUTHOR = {"id": "https://openalex.org/A2", "display_name": "Jan Kautz", "works_count": 570,
            "affiliations": [aff(NV, "Nvidia (United States)", [2026, 2021]),
                             aff(UMD, "University of Maryland, College Park", [2022, 2026])]}


# --- openalex ---------------------------------------------------------------------

def test_school_hints_vs_topics():
    assert oa.school_query("UMD") == "University of Maryland, College Park"
    assert oa.school_query("University of Maryland") == "University of Maryland, College Park"
    assert oa.school_query("Stanford University") == "Stanford University"
    assert oa.school_query("LLM inference") is None


def test_pick_institutions():
    results = [{"id": "I66946132", "display_name": "University of Maryland, College Park", "type": "education"},
               {"id": "I1", "display_name": "University of Maryland, Baltimore", "type": "education"},
               {"id": "I4210127875", "display_name": "Nvidia (United States)", "type": "company"},
               {"id": "I2", "display_name": "Nvidia (United Kingdom)", "type": "company"},
               {"id": "I3", "display_name": "Nvidiaish Labs", "type": "company"}]
    picked = oa.pick_institutions(results, "University of Maryland, College Park", ("education",))
    assert [i["id"] for i in picked] == ["I66946132"]                       # campus must match exactly
    assert [i["id"] for i in oa.pick_institutions(results, "NVIDIA")] == ["I4210127875", "I2"]


def test_years_and_school_link():
    assert oa.years_with(ALUMNUS, {NV}) == [2026, 2025, 2024]
    assert oa.school_link(oa.years_with(ALUMNUS, {UMD}), oa.years_with(ALUMNUS, {NV})) == "before"
    assert oa.school_link(oa.years_with(COAUTHOR, {UMD}), oa.years_with(COAUTHOR, {NV})) == "alongside"
    assert oa.school_link([], [2025]) == ""
    assert oa.is_recent([2024], today=date(2026, 11, 30)) and not oa.is_recent([2019], today=date(2026, 11, 30))


def test_describe_puts_the_searched_school_first():
    text = oa.describe(ALUMNUS, "Nvidia", {NV}, first_ids={UMD})
    assert "Published with a Nvidia affiliation in 2026, 2025, 2024." in text
    assert "Affiliated with University of Maryland, College Park (2001-2006) before Nvidia" in text
    others = text.split("Other affiliations: ")[1]
    assert others.startswith("University of Maryland, College Park")
    coauthor = oa.describe(COAUTHOR, "Nvidia", {NV}, first_ids={UMD})
    assert "not necessarily an alumnus" in coauthor


def test_authors_from_works():
    works = [
        {"display_name": "FlashInfer", "publication_year": 2025, "authorships": [
            {"author": {"id": "https://openalex.org/A5", "display_name": "Zihao Ye"},
             "institutions": [{"id": f"https://openalex.org/{NV}"}]},
            {"author": {"id": "https://openalex.org/A6", "display_name": "Lequn Chen"},
             "institutions": [{"id": "https://openalex.org/I77"}]}]},
        {"display_name": "Paper 2", "publication_year": 2026, "authorships": [
            {"author": {"id": "https://openalex.org/A5", "display_name": "Zihao Ye"},
             "institutions": [{"id": f"https://openalex.org/{NV}"}]}]},
    ]
    ranked = oa.authors_from_works(works, {NV})
    assert ranked == [("A5", "Zihao Ye", 2, ["FlashInfer (2025)", "Paper 2 (2026)"])]   # non-NVIDIA co-author left out


# --- github -------------------------------------------------------------------------

def test_bots_are_filtered():
    assert gh.is_bot({"login": "dependabot[bot]", "type": "Bot"})
    assert gh.is_bot({"login": "trtllm-agent", "type": "User"})
    assert gh.is_bot({"login": "tensorrt-cicd", "type": "User"})
    assert gh.is_bot({"login": "abc", "type": "User"}, {"name": "TensorRT LLM AI Agent"})
    assert not gh.is_bot({"login": "kaiyux", "type": "User"}, {"name": "Kaiyu Xie", "bio": "I deploy ML systems"})


def test_real_names():
    assert gh.real_name({"name": "Kaiyu Xie"}) == "Kaiyu Xie"
    assert gh.real_name({"name": "kaiyux"}) is None                     # a handle, not a name
    assert gh.real_name({"name": "Team 42"}) is None
    assert gh.real_name({}) is None


def test_works_at():
    assert gh.works_at({"company": "@nvidia"}, "NVIDIA", "NVIDIA Corporation")
    assert gh.works_at({"company": "NVIDIA Corporation"}, "NVIDIA", "NVIDIA Corporation")
    assert gh.works_at({"bio": "Engineer @ NVIDIA"}, "NVIDIA", "NVIDIA Corporation")
    assert gh.works_at({"bio": "ML engineer at nvidia, ex-Google"}, "NVIDIA", "NVIDIA Corporation")
    assert not gh.works_at({"company": "Google", "bio": "I use NVIDIA GPUs"}, "NVIDIA", "NVIDIA Corporation")


def test_repo_queries_get_broader():
    assert gh.repo_query("NVIDIA", ["llm", "inference"]) == ["org:NVIDIA llm inference", "org:NVIDIA llm", "org:NVIDIA"]
    assert gh.repo_query("NVIDIA", []) == ["org:NVIDIA"]


def test_github_describe():
    text = gh.describe({"login": "kevalmorabia97", "company": "@nvidia", "location": "Ahmedabad, India",
                        "bio": "OmniML | UIUC CS", "email": "k@x.com"}, "Keval Morabia",
                       {"NVIDIA/Model-Optimizer": 357}, employee=True)
    assert text.splitlines()[0] == "Keval Morabia (@kevalmorabia97) on GitHub."
    assert "Public email: k@x.com" in text and "NVIDIA/Model-Optimizer (357 commits)" in text
    assert "(not the searched org)" in gh.describe({"login": "a", "company": "Google"}, "A B", {}, employee=False)
