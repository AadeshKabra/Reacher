"""Tests for the source-layer wiring: task parsing, results -> pages, the web results parser.
No network, no LLM.
"""
import asyncio
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from sources import Found, PersonRecord, Task, TaskResult, parse_tasks, run_tasks
from sources.web import SEARCH_URL, parse_results, result_url, skipped_domain


# --- parse_tasks -------------------------------------------------------------

def test_parse_tasks_drops_bad_tasks_and_duplicates():
    raw = [
        {"kind": "company_site", "target": "nvidia.com", "goal": "team pages", "hints": ["ML"]},
        {"kind": "linkedin", "target": "nvidia"},                 # unknown kind
        {"kind": "job_board"},                                     # no target
        {"kind": "company_site", "target": "NVIDIA.com"},         # duplicate (case-insensitive)
        "not a dict",
        {"kind": "job_board", "target": "Nvidia"},
    ]
    tasks = parse_tasks(raw)
    assert [(t.kind, t.target) for t in tasks] == [("company_site", "nvidia.com"), ("job_board", "Nvidia")]


def test_parse_tasks_caps_count():
    raw = [{"kind": "web_query", "target": f"q{i}"} for i in range(9)]
    assert len(parse_tasks(raw)) == 5


def test_unbuilt_kind_reports_instead_of_raising():
    # Every planner kind has a module now; build a task with an unknown kind directly.
    results = asyncio.run(run_tasks([Task.model_construct(kind="crunchbase", target="NVIDIA", goal="", hints=[])]))
    assert len(results) == 1 and results[0].error == "SourceNotBuilt" and results[0].found == []


# --- results_to_pages ---------------------------------------------------------

def test_results_to_pages():
    from pipeline import log_line, results_to_pages
    site = TaskResult(
        task=Task(kind="company_site", target="x.com"),
        found=[
            Found(url="https://x.com/team", source="crawl", title="Team", text="Jane Doe\nML Engineer"),
            Found(url="https://x.com/team", source="crawl", title="Team",
                  person=PersonRecord(name="Jane Doe", title="ML Engineer", company="X")),
        ],
        blocked=["https://x.com/private"],
    )
    web = TaskResult(
        task=Task(kind="web_query", target="x ml"),
        found=[Found(url="https://blog.example/x", source="web", title="X ML blog", text="by Jane", fetched=False)],
    )
    pages = {p.url: p for p in results_to_pages([site, web])}

    team = pages["https://x.com/team"]
    assert team.success
    assert team.text.splitlines()[0] == "Person listed on this page (structured data): Jane Doe | ML Engineer | X"
    assert "Jane Doe\nML Engineer" in team.text
    assert not pages["https://x.com/private"].success                  # blocked pages count as failed
    assert "https://blog.example/x" not in pages                       # a snippet is not a fetched page
    assert "X ML blog (https://blog.example/x): by Jane" in pages[SEARCH_URL].text
    assert "not read" in pages[SEARCH_URL].title
    assert log_line(site) == "source company_site: 2 found, 1 blocked, 0 skipped, 0.0s"
    assert "x.com" not in log_line(site)                                # no query text in logs


# --- web results ---------------------------------------------------------------

DDG_HTML = """
<div class="result results_links results_links_deep result--ad">
  <a class="result__a" href="https://duckduckgo.com/y.js?ad_provider=x">Ad</a>
</div>
<div class="result results_links results_links_deep web-result">
  <h2 class="result__title"><a rel="nofollow" class="result__a"
     href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fblogs.nvidia.com%2Fblog%2Fauthor%2Fjdoe%2F&amp;rut=abc">Jane Doe, Author at NVIDIA Blog</a></h2>
  <a class="result__snippet" href="#">Jane Doe is a <b>machine learning</b> engineer at NVIDIA.</a>
</div>
<div class="result results_links web-result">
  <a class="result__a" href="https://www.linkedin.com/in/jdoe">Jane Doe - LinkedIn</a>
</div>
<div class="result results_links web-result">
  <a class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fblogs.nvidia.com%2Fblog%2Fauthor%2Fjdoe%2F">dup</a>
</div>
"""


def test_parse_results():
    hits = parse_results(DDG_HTML)
    assert hits == [
        ("https://blogs.nvidia.com/blog/author/jdoe/", "Jane Doe, Author at NVIDIA Blog",
         "Jane Doe is a machine learning engineer at NVIDIA."),
        ("https://www.linkedin.com/in/jdoe", "Jane Doe - LinkedIn", ""),
    ]


def test_result_url_and_skips():
    assert result_url("//duckduckgo.com/l/?uddg=https%3A%2F%2Fa.com%2Fb") == "https://a.com/b"
    assert result_url("https://duckduckgo.com/settings") is None
    assert result_url("javascript:void(0)") is None
    assert skipped_domain("https://www.linkedin.com/in/x") and skipped_domain("https://rocketreach.co/x")
    assert not skipped_domain("https://blogs.nvidia.com/x")
