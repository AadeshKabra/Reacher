"""Tests for warm_paths.py. No network, no LLM."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from sources import MAX_TASKS, Task, parse_tasks
from warm_paths import add_warm_paths, first_school, query_company

UMD = "University of Maryland, College Park"
PROFILE = {"schools": ["University of Maryland, College Park", "Savitribai Phule Pune University"],
           "companies": ["Intuit", "Infineon Technologies"]}


def t(kind, target, hints=()):
    return Task(kind=kind, target=target, goal="g", hints=list(hints))


def alumni(tasks):
    return [x for x in tasks if x.kind == "openalex" and UMD in x.hints]


def test_first_school_is_searchable_name():
    assert first_school(PROFILE) == UMD
    assert first_school({"schools": ["UMD"]}) == UMD
    assert first_school({"schools": []}) is None
    assert first_school(None) is None


def test_query_company_from_plan_targets():
    plan = [t("company_site", "developer.nvidia.com"), t("github_org", "NVIDIA")]
    assert query_company("Find ML engineers at Nvidia", plan) == "nvidia"
    # The planner picked companies the query never named: no warm path.
    assert query_company("ML engineers in robotics", plan) is None
    # A school target is not the company.
    assert query_company("people from University of Maryland", [t("openalex", "University of Maryland")]) is None


def test_adds_alumni_search_for_named_company():
    plan = [t("company_site", "developer.nvidia.com"), t("github_org", "NVIDIA", ["machine learning"])]
    out = add_warm_paths(plan, "PERSON", "Find ML engineers at Nvidia", PROFILE)
    assert len(out) == 3 and out[1].kind == "openalex" and out[1].target == "nvidia"
    assert out[1].hints == [UMD]
    assert plan == out[:1] + out[2:]                     # planner's tasks kept, in order


def test_keeps_a_topic_search_next_to_the_alumni_search():
    plan = [t("openalex", "Anthropic", ["LLM safety"]), t("company_site", "anthropic.com")]
    out = parse_tasks(add_warm_paths(plan, "PERSON", "LLM safety people at Anthropic", PROFILE))
    assert len(alumni(out)) == 1
    assert any(x.kind == "openalex" and x.hints == ["LLM safety"] for x in out)


def test_no_change_when_planner_already_added_alumni_search():
    plan = [t("openalex", "Google", ["UMD"]), t("github_org", "google")]
    assert add_warm_paths(plan, "PERSON", "UMD alumni at Google", PROFILE) == plan


def test_no_change_outside_person_queries_or_without_school():
    plan = [t("job_board", "Stripe")]
    assert add_warm_paths(plan, "COMPANY", "Stripe hiring", PROFILE) == plan
    plan = [t("company_site", "stripe.com")]
    assert add_warm_paths(plan, "PERSON", "engineers at Stripe", {"schools": []}) == plan
    assert add_warm_paths(plan, "PERSON", "engineers at Stripe", None) == plan
    assert add_warm_paths([], "PERSON", "engineers at Stripe", PROFILE) == []


def test_full_plan_gives_up_web_query_first():
    plan = [t("company_site", "stripe.com"), t("github_org", "stripe"), t("job_board", "Stripe"),
            t("openalex", "Stripe", ["payments"]), t("web_query", "stripe engineers")]
    assert len(plan) == MAX_TASKS
    out = add_warm_paths(plan, "PERSON", "engineers at Stripe hiring", PROFILE)
    assert len(out) == MAX_TASKS and len(alumni(out)) == 1
    assert not any(x.kind == "web_query" for x in out)
    assert any(x.kind == "job_board" for x in out)


def test_full_plan_without_droppable_tasks_is_unchanged():
    plan = [t("company_site", "stripe.com"), t("company_site", "stripe.dev"), t("github_org", "stripe"),
            t("openalex", "Stripe", ["payments"]), t("company_site", "blog.stripe.com")]
    assert add_warm_paths(plan, "PERSON", "engineers at Stripe", PROFILE) == plan
