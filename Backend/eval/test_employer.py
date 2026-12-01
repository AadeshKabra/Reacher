"""Tests for the employer check (employer.py) and its place in pipeline._finalize.
No network, no LLM.
"""
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from employer import (
    RECORD_PREFIX, check_leads, employer_evidence, employer_wording, named_companies, own_hosts,
    record_lists_company,
)
from scraper import ScrapedPage
from sources import Found, PersonRecord, Task, TaskResult
from verify import normalize


def T(kind, target):
    return Task(kind=kind, target=target)


def page(url, text, title="t"):
    return ScrapedPage(url=url, title=title, text=text, links=[], success=True)


AGILITY = {"agilityrobotics"}


# --- which companies the query names ---------------------------------------------

def test_named_companies_from_domain_and_name():
    tasks = [T("company_site", "agilityrobotics.com"), T("openalex", "Agility Robotics"), T("web_query", "x")]
    assert named_companies("Robotics researchers at Agility Robotics", tasks) == AGILITY


def test_named_companies_skips_schools_and_unnamed_targets():
    tasks = [T("openalex", "University of Maryland"), T("github_org", "google"), T("company_site", "anthropic.com")]
    keys = named_companies("University of Maryland alumni working in ML at Google", tasks)
    assert "google" in keys and "deepmind" in keys                  # known alias added
    assert "universityofmaryland" not in keys and "anthropic" not in keys


def test_query_without_a_company_turns_the_check_off():
    tasks = [T("company_site", "anthropic.com"), T("github_org", "huggingface")]
    assert named_companies("Founders of AI developer tools startups in San Francisco", tasks) == set()


def test_named_company_needs_whole_words():
    # "Meta" is not named in "metadata engineers".
    assert named_companies("metadata engineers in Seattle", [T("openalex", "Meta")]) == set()


def test_multi_word_and_joined_names():
    tasks = [T("github_org", "huggingface"), T("company_site", "modal.com"), T("github_org", "modal-labs")]
    assert named_companies("LLM researchers at Hugging Face", tasks[:1]) == {"huggingface"}
    assert named_companies("Engineers at Modal Labs", tasks[1:]) == {"modal", "modallabs"}


# --- own sites ------------------------------------------------------------------

def test_own_hosts_trust_round_one_and_named_round_two():
    r1 = TaskResult(task=T("company_site", "engineering.fb.com"),
                    found=[Found(url="https://engineering.fb.com/post", source="crawl")])
    r2_other = TaskResult(task=T("company_site", "oregonstate.edu"),
                          found=[Found(url="https://oregonstate.edu/team", source="crawl")])
    r2_named = TaskResult(task=T("company_site", "Meta"),
                          found=[Found(url="https://about.meta.com/people", source="crawl"),
                                 Found(url="https://x.com/snip", source="web", fetched=False)])
    hosts = own_hosts([r1, r2_other, r2_named], {"meta", "fb"}, trusted=1)
    assert hosts == {"engineering.fb.com", "about.meta.com"}


# --- evidence ------------------------------------------------------------------

def test_own_site_evidence_including_company_subdomains():
    lead = {"name": "Jane Doe", "sources": ["https://jobs.agilityrobotics.com/team"]}
    assert employer_evidence(lead, {}, AGILITY, set()) == "own site"
    lead = {"name": "Jane Doe", "sources": ["https://blog.example.com/x"]}
    assert employer_evidence(lead, {}, AGILITY, {"blog.example.com"}) == "own site"


def test_record_evidence_github_and_openalex():
    github = f"{RECORD_PREFIX} Jane Doe | Agility Robotics | https://github.com/jdoe\nJane Doe (@jdoe) on GitHub."
    assert record_lists_company(github, "Jane Doe", AGILITY)
    other_person = f"{RECORD_PREFIX} John Roe | Agility Robotics Inc\nJane Doe also listed"
    assert not record_lists_company(other_person, "Jane Doe", AGILITY)     # the record is someone else's
    nvidia = f"{RECORD_PREFIX} A Person | Researcher | NVIDIA Corporation"
    assert record_lists_company(nvidia, "A Person", {"nvidia"})            # suffixes are fine


def test_wording_evidence():
    assert employer_wording(normalize("Jane Doe, robotics engineer at Agility Robotics since 2021"), AGILITY)
    assert employer_wording(normalize("Published with a Agility Robotics affiliation in 2023"), AGILITY)
    assert employer_wording(normalize("Company: Agility Robotics."), AGILITY)
    assert not employer_wording(normalize("Jane Doe wrote about Agility Robotics' Digit robot"), AGILITY)
    assert not employer_wording(normalize("at Oregon State University with Boston Dynamics"), AGILITY)


def test_related_institution_is_dropped():
    # h04: OpenAlex resolved a related university; the record and text name it, not Agility.
    text = (f"{RECORD_PREFIX} John Roe | Researcher | Oregon State University\n"
            "John Roe is a researcher in OpenAlex with 40 published works.\n"
            "Published with a Oregon State University affiliation in 2024, 2023.\n"
            "Research topics: Legged robots, Bipedal locomotion.")
    url = "https://openalex.org/A123"
    lead = {"name": "John Roe", "sources": [url]}
    assert employer_evidence(lead, {url: text}, AGILITY, {"www.agilityrobotics.com"}) is None


def test_check_leads_counts():
    pages = [
        page("https://agilityrobotics.com/about", "Jane Doe, CTO"),
        page("https://openalex.org/A1", "Published with a Oregon State University affiliation. John Roe"),
        page("https://blog.ieee.org/x", "Interview with Sam Poe, an engineer at Agility Robotics."),
    ]
    leads = [{"name": "Jane Doe", "sources": ["https://agilityrobotics.com/about"]},
             {"name": "John Roe", "sources": ["https://openalex.org/A1"]},
             {"name": "Sam Poe", "sources": ["https://blog.ieee.org/x"]}]
    kept, counts = check_leads(leads, pages, AGILITY, {"agilityrobotics.com"})
    assert [l["name"] for l in kept] == ["Jane Doe", "Sam Poe"]
    assert counts == {"own site": 1, "record": 0, "wording": 1, "dropped": 1}


# --- in the pipeline -------------------------------------------------------------

def test_finalize_drops_leads_without_employer_evidence():
    import pipeline
    pages = [
        page("https://agilityrobotics.com/team", "Jane Doe leads controls. Jane Doe, Controls Lead."),
        page("https://openalex.org/A9", f"{RECORD_PREFIX} John Roe | Researcher | Oregon State University\n"
                                         "John Roe is a researcher. Published with a Oregon State University affiliation."),
    ]
    raw = json.dumps({"leads": [
        {"name": "Jane Doe", "title": "Controls Lead", "company": "Agility Robotics", "email": None,
         "source_url": "https://agilityrobotics.com/team", "relevance": "", "evidence": "Jane Doe, Controls Lead."},
        {"name": "John Roe", "title": "Researcher", "company": "Agility Robotics", "email": None,
         "source_url": "https://openalex.org/A9", "relevance": "", "evidence": "John Roe is a researcher."},
    ], "suggestions": ""})
    rule = (AGILITY, {"agilityrobotics.com"})
    out = json.loads(pipeline._finalize(raw, pages, None, True, employer_rule=rule))
    assert [l["name"] for l in out["leads"]] == ["Jane Doe"]
    assert out["verification"]["employer_dropped"] == 1
    # Without a rule (company query, or no company named) nothing is dropped.
    out = json.loads(pipeline._finalize(raw, pages, None, True))
    assert len(out["leads"]) == 2


def test_employer_rule_only_for_people_queries_that_name_a_company():
    import pipeline
    results = [TaskResult(task=T("company_site", "agilityrobotics.com"),
                          found=[Found(url="https://agilityrobotics.com/a", source="crawl")])]
    tasks = [r.task for r in results]
    keys, hosts = pipeline._employer_rule("Researchers at Agility Robotics", "PERSON", tasks, results, 1)
    assert keys == AGILITY and hosts == {"agilityrobotics.com"}
    assert pipeline._employer_rule("Researchers at Agility Robotics", "COMPANY", tasks, results, 1) is None
    assert pipeline._employer_rule("Robotics researchers", "PERSON", tasks, results, 1) is None


if __name__ == "__main__":
    names = [n for n in dir() if n.startswith("test_")]
    for n in names:
        globals()[n]()
    print("passed", len(names), "tests")
