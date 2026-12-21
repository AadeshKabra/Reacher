"""Warm paths from the résumé, added to the plan by code instead of left to the LLM.

The planner prompt asks for an alumni search when "the query or the profile names a school",
but the LLM (Qwen on Groq) adds one only when the query itself says "UMD": the live run on
2026-12-20 got none for "Find ML engineers at Nvidia" with a UMD résumé loaded.

Rule: a PERSON query that names a company gets an openalex task for the user's first school at
that company ("University of Maryland" alumni at NVIDIA), unless the plan already has an openalex
task with a school hint for it. OpenAlex is the only source that knows schools (sources/openalex.py).

Past employers are not added: the openalex source only matches schools today.
"""
from __future__ import annotations

from employer import key
from followup import company_name
from sources import MAX_TASKS, Task
from sources.openalex import school_query
from verify import normalize

# Tasks given up, in this order, to make room for the warm path when the plan is full.
_DROP_FIRST = ("web_query", "job_board")


def _profile_dict(profile) -> dict:
    if profile is None:
        return {}
    if hasattr(profile, "model_dump"):
        return profile.model_dump()
    return profile if isinstance(profile, dict) else {}


def first_school(profile) -> str | None:
    """The first résumé school OpenAlex can search for, as the openalex source will name it."""
    for school in _profile_dict(profile).get("schools") or []:
        name = school_query(str(school))
        if name:
            return name
    return None


def query_company(query: str, tasks: list[Task]) -> str | None:
    """The first planned company the query itself names ("Nvidia" for "ML engineers at Nvidia")."""
    words = normalize(query).split()
    spans = {"".join(words[i:i + k]) for i in range(len(words)) for k in (1, 2, 3) if i + k <= len(words)}
    for t in tasks:
        if t.kind == "web_query":
            continue
        name = company_name(t.target)
        if school_query(name):          # "University of Maryland" is a school, not the company
            continue
        if len(key(name)) >= 2 and key(name) in spans:
            return name
    return None


def _has_alumni_task(tasks: list[Task], company: str) -> bool:
    k = key(company)
    return any(t.kind == "openalex" and key(company_name(t.target)) == k
               and any(school_query(h) for h in t.hints) for t in tasks)


def add_warm_paths(tasks: list[Task], mode: str, query: str, profile) -> list[Task]:
    """tasks plus an alumni search for the user's school at the company the query names.

    Unchanged for COMPANY and GENERAL queries, without a school on the résumé, when the query
    names no company, or when the planner already added an alumni search for that company."""
    if mode != "PERSON" or not tasks:
        return tasks
    school = first_school(profile)
    company = query_company(query, tasks)
    if not school or not company or _has_alumni_task(tasks, company):
        return tasks
    out = list(tasks)
    for kind in _DROP_FIRST:
        if len(out) < MAX_TASKS:
            break
        for i in range(len(out) - 1, -1, -1):
            if out[i].kind == kind:
                del out[i]
                break
    if len(out) >= MAX_TASKS:
        print("INFO: warm path: plan full, no alumni search added")
        return tasks
    warm = Task(kind="openalex", target=company, goal=f"{school} alumni at {company}", hints=[school])
    out.insert(1, warm)     # after the planner's first task, which is usually the query's own company
    print("INFO: warm path: added an alumni search from the résumé")   # no school or company names in logs
    return out
