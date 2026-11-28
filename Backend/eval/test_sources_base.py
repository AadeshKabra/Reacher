"""Tests for sources/base.py. No network, no LLM."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from pydantic import ValidationError

from sources import Found, PersonRecord, Task, TaskResult


def _raises(fn):
    try:
        fn()
    except ValidationError:
        return True
    return False


def test_task_from_planner_json():
    t = Task.model_validate({"kind": "company_site", "target": "  nvidia.com ", "goal": "ML team pages"})
    assert (t.kind, t.target, t.hints) == ("company_site", "nvidia.com", [])


def test_task_rejects_unknown_kind_and_blank_target():
    assert _raises(lambda: Task(kind="linkedin", target="x"))
    assert _raises(lambda: Task(kind="web_query", target="   "))
    assert _raises(lambda: Task(kind="web_query", target="x" * 201))


def test_task_hints_cleaned():
    t = Task(kind="github_org", target="NVIDIA",
             hints=["ML", "ml", " ", "  deep   learning ", "a", "b", "c", "d", "x" * 60])
    assert t.hints == ["ML", "deep learning", "a", "b", "c"]
    assert all(len(h) <= 40 for h in t.hints)


def test_task_result_summary():
    t = Task(kind="company_site", target="nvidia.com")
    r = TaskResult(task=t, found=[Found(url="https://nvidia.com/team", source="crawl")],
                   blocked=["https://nvidia.com/a"], seconds=3.42)
    assert r.ok
    assert r.summary() == "company_site nvidia.com: 1 found, 1 blocked, 0 skipped, 3.4s"
    r.error = "TimeoutError"
    assert not r.ok and r.summary().endswith("(error: TimeoutError)")


def test_found_with_person():
    f = Found(url="https://github.com/jdoe", source="github",
              person=PersonRecord(name="Jane Doe", company="NVIDIA"))
    assert f.person.email is None and f.text == ""
