"""Tests for the planner's job_board rule (planner.drop_job_boards). No network, no LLM."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from planner import drop_job_boards, wants_jobs
from sources import Task


def task(kind, target="Nvidia"):
    return Task(kind=kind, target=target, goal="g", hints=[])


PLAN = [task("company_site"), task("job_board"), task("github_org")]


def test_wants_jobs():
    for q in ["Engineers on teams that are hiring at Stripe", "Who is hiring ML engineers in DC",
              "open roles at Nvidia and who leads them", "people at Meta with job openings",
              "internships at Google", "Managers of the open positions at Ramp"]:
        assert wants_jobs(q), q
    for q in ["ML engineers at Nvidia", "Recruiters at Meta", "SWE engineers from UMD at Meta",
              "Researchers working on LLM inference at Hugging Face", ""]:
        assert not wants_jobs(q), q


def test_person_query_without_job_words_drops_job_board():
    out = drop_job_boards(PLAN, "PERSON", "ML engineers at Nvidia")
    assert [t.kind for t in out] == ["company_site", "github_org"]
    assert len(PLAN) == 3                                     # input not changed


def test_person_query_about_hiring_keeps_job_board():
    out = drop_job_boards(PLAN, "PERSON", "ML engineers on teams that are hiring at Nvidia")
    assert [t.kind for t in out] == ["company_site", "job_board", "github_org"]


def test_company_queries_keep_job_boards():
    out = drop_job_boards(PLAN, "COMPANY", "Cybersecurity startups in DC")
    assert [t.kind for t in out] == ["company_site", "job_board", "github_org"]


def test_recruiters_are_people_not_jobs():
    out = drop_job_boards(PLAN, "PERSON", "Technical recruiters at Stripe")
    assert "job_board" not in [t.kind for t in out]
