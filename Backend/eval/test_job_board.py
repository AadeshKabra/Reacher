"""Tests for the pure parts of sources/job_board.py. No network, no LLM.

The sample payloads copy the shape of real responses recorded on 2026-11-28
(Greenhouse /departments for stripe, Lever postings for palantir, Ashby job-board for openai).
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from sources.job_board import (
    Board, Job, _hint_phrases, find_boards, job_line, name_slugs, names_match, parse_ashby,
    parse_greenhouse, parse_lever, pick_jobs, reports_to, score_job, summarize,
)

GREENHOUSE = {"departments": [
    {"id": 1, "name": "Engineering", "parent_id": None, "child_ids": [2], "jobs": [
        {"id": 100, "title": "ML Engineer, Risk", "location": {"name": "Seattle"},
         "absolute_url": "https://stripe.com/jobs/search?gh_jid=100", "first_published": "2026-11-01T10:00:00-05:00"},
    ]},
    {"id": 2, "name": "1130 Machine Learning", "parent_id": 1, "child_ids": [], "jobs": [
        {"id": 100, "title": "ML Engineer, Risk", "location": {"name": "Seattle"},
         "absolute_url": "https://stripe.com/jobs/search?gh_jid=100", "first_published": "2026-11-01T10:00:00-05:00"},
        {"id": 101, "title": "Staff Machine Learning Engineer", "location": {"name": "Remote in US"},
         "absolute_url": "https://stripe.com/jobs/search?gh_jid=101", "updated_at": "2026-10-02T00:00:00Z"},
    ]},
    {"id": 3, "name": "No Department", "child_ids": [], "jobs": [
        {"id": 102, "title": "Account Executive", "location": {"name": "Chicago, Illinois"}, "absolute_url": "u"},
    ]},
]}

LEVER = [
    {"text": "Forward Deployed Engineer", "categories": {"team": "Engineering", "location": "New York, NY"},
     "hostedUrl": "https://jobs.lever.co/palantir/abc", "createdAt": 1786469891368, "workplaceType": "onsite",
     "descriptionPlain": "Build things with customers. You will report to the Head of Deployment Strategy.",
     "lists": [{"text": "What we value", "content": "<li>Curiosity</li><li>Ownership</li>"}]},
    {"text": "Administrative Business Partner", "categories": {"team": "Administrative", "location": "Singapore"},
     "hostedUrl": "https://jobs.lever.co/palantir/def", "createdAt": 1786469891368, "workplaceType": "remote"},
    {"categories": {}},                                    # no title: skipped
]

ASHBY = {"apiVersion": "1", "jobs": [
    {"title": "Research Engineer, Post-Training", "department": "Research", "team": "Post-Training",
     "location": "San Francisco", "jobUrl": "https://jobs.ashbyhq.com/openai/1", "isListed": True,
     "isRemote": False, "publishedAt": "2026-11-05T02:20:02.702+00:00",
     "descriptionPlain": "You'll work closely with our Head of Post-Training on evals."},
    {"title": "Hidden role", "isListed": False},
]}


# --- finding boards -----------------------------------------------------------

def test_find_boards_in_careers_html():
    html = """
      <a href="https://job-boards.greenhouse.io/figma/jobs/123">Apply</a>
      <script src="https://boards.greenhouse.io/embed/job_board/js?for=figma"></script>
      <a href="https://jobs.lever.co/palantir">Lever</a>
      <iframe src="https://jobs.ashbyhq.com/openai?embed=true"></iframe>
      <a href="https://boards.greenhouse.io/embed/job_app?for=figma&token=1">x</a>"""
    assert find_boards(html) == [("greenhouse", "figma"), ("lever", "palantir"), ("ashby", "openai")]


def test_name_slugs_and_match():
    assert name_slugs("Hugging Face", "huggingface.co") == ["huggingface", "hugging-face"]
    assert name_slugs("Stripe, Inc.") == ["stripe"]
    assert name_slugs("Scale AI", "scale.com") == ["scaleai", "scale-ai", "scale"]
    assert names_match("Stripe", "stripe") and names_match("Stripe, Inc.", "Stripe")
    assert not names_match("Applebee's", "Apple")


# --- parsing ----------------------------------------------------------------

def test_parse_greenhouse_prefers_leaf_department_and_cleans_names():
    jobs = {j.title: j for j in parse_greenhouse(GREENHOUSE)}
    assert len(jobs) == 3
    assert jobs["ML Engineer, Risk"].department == "Machine Learning"   # leaf wins, "1130 " stripped
    assert jobs["ML Engineer, Risk"].posted == "2026-11-01"
    assert jobs["Staff Machine Learning Engineer"].posted == "2026-10-02"
    assert jobs["Account Executive"].department == ""


def test_parse_lever():
    jobs = parse_lever(LEVER)
    assert [j.title for j in jobs] == ["Forward Deployed Engineer", "Administrative Business Partner"]
    fde = jobs[0]
    assert (fde.team, fde.location, fde.posted, fde.remote) == ("Engineering", "New York, NY", "2026-08-11", False)
    assert "Curiosity" in fde.description and "<li>" not in fde.description
    assert jobs[1].remote


def test_parse_ashby_skips_unlisted():
    jobs = parse_ashby(ASHBY)
    assert len(jobs) == 1
    assert (jobs[0].department, jobs[0].team, jobs[0].posted) == ("Research", "Post-Training", "2026-11-05")


def test_parsers_survive_bad_input():
    assert parse_greenhouse({}) == [] and parse_greenhouse(None) == []
    assert parse_lever(None) == [] and parse_lever([1, "x"]) == []
    assert parse_ashby({"jobs": [{}]}) == []


# --- choosing and reporting -----------------------------------------------------

def test_hint_phrases_expand_short_forms():
    assert _hint_phrases(["ML", "Seattle", "team", ""]) == ["machine learning", "ml", "seattle"]
    assert _hint_phrases(["machine learning"]) == ["machine learning", "ml"]


def test_score_and_pick_jobs():
    jobs = parse_greenhouse(GREENHOUSE)
    phrases = _hint_phrases(["machine learning", "Seattle"])
    picked = pick_jobs(jobs, phrases)
    assert [j.title for j in picked] == ["ML Engineer, Risk", "Staff Machine Learning Engineer"]
    assert score_job(picked[0], phrases) > score_job(picked[1], phrases)   # also matches Seattle
    assert score_job(Job(title="Account Executive"), phrases) == 0
    # without hints: newest first
    assert pick_jobs(jobs, [])[0].title == "ML Engineer, Risk"


def test_word_boundaries():
    # "ml" must not match inside other words
    assert score_job(Job(title="HTML Developer"), ["ml"]) == 0
    assert score_job(Job(title="Senior ML Engineer"), ["ml"]) == 3


def test_reports_to():
    lever = parse_lever(LEVER)[0]
    assert reports_to(lever.description) == ["You will report to the Head of Deployment Strategy."]
    assert reports_to(parse_ashby(ASHBY)[0].description) == ["You'll work closely with our Head of Post-Training on evals."]
    assert reports_to("Work with great people. Free lunch.") == []


def test_summary_and_job_line():
    jobs = parse_greenhouse(GREENHOUSE)
    phrases = _hint_phrases(["ML"])
    board = Board("greenhouse", "stripe", "name guess")
    text = summarize("Stripe", board, jobs, pick_jobs(jobs, phrases), ["ML"])
    assert "Stripe has 3 open roles on its Greenhouse job board (https://job-boards.greenhouse.io/stripe)." in text
    assert "found by guessing" in text
    assert "Machine Learning (2)" in text
    assert "Roles matching 'ML': 2." in text
    line = job_line(Job(title="SWE", department="Eng", team="Eng", location="NYC", remote=True, posted="2026-11-01"))
    assert line == "SWE | Eng | NYC (remote) | posted 2026-11-01"


def test_title_and_team_matches_add_up():
    phrases = _hint_phrases(["research"])
    engineer = Job(title="Research Engineer, Post-Training", department="Research")
    sourcing = Job(title="Strategic Sourcing Lead, Engineering & Research Technology", department="Finance")
    assert score_job(engineer, phrases) == 5 and score_job(sourcing, phrases) == 3


def test_location_hints_match_job_board_spelling():
    dc = Job(title="Security Engineer", location="Washington, D.C.")
    for hint in (["Washington DC"], ["DC"], ["DMV"]):
        assert score_job(dc, _hint_phrases(hint)) >= 2, hint
    assert score_job(Job(title="SWE", location="New York, NY"), _hint_phrases(["NYC"])) >= 2
    assert score_job(Job(title="SWE", location="Palo Alto, CA"), _hint_phrases(["Bay Area"])) >= 2
    assert score_job(Job(title="SWE", location="Dallas, TX"), _hint_phrases(["DC"])) == 0


def test_dc_area_towns():
    assert score_job(Job(title="SWE", location="Rosslyn, VA or Remote"), _hint_phrases(["Washington DC"])) >= 2
    assert score_job(Job(title="SWE", location="Bethesda, MD"), _hint_phrases(["DC"])) >= 2
