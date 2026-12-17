"""Tests for profile links (sources/social.py) and which link and source a lead gets (profiles.py).
No network, no LLM."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from profiles import attach_profiles
from scraper import ScrapedPage
from sources.social import SocialLink, github_links, linkedin_url, orcid_url, social_links, x_url


def page(url, title, text, social=()):
    return ScrapedPage(url=url, title=title, text=text, links=[], success=True, social=list(social))


# --- URL rules -------------------------------------------------------------

def test_linkedin_url_people_only():
    assert linkedin_url("https://uk.linkedin.com/in/jane-doe-12/?trk=x") == "https://www.linkedin.com/in/jane-doe-12"
    assert linkedin_url("linkedin.com/in/janedoe") == "https://www.linkedin.com/in/janedoe"
    for bad in ["https://www.linkedin.com/company/intuit", "https://www.linkedin.com/school/umd/",
                "https://www.linkedin.com/posts/janedoe_123", "https://www.linkedin.com/in/",
                "https://evil.com/in/janedoe", "https://linkedin.com.evil.com/in/janedoe",
                "javascript:alert(1)", None]:
        assert linkedin_url(bad) is None, bad


def test_x_url_accounts_only():
    assert x_url("https://twitter.com/JaneDoe?lang=en") == "https://x.com/JaneDoe"
    assert x_url("https://mobile.x.com/janedoe") == "https://x.com/janedoe"
    assert x_url("@janedoe") == "https://x.com/janedoe"
    for bad in ["https://x.com/janedoe/status/123", "https://twitter.com/intent/tweet?text=hi",
                "https://twitter.com/share", "https://x.com/hashtag/ml", "https://x.com/i/flow/login",
                "https://x.com/this_handle_is_too_long_for_x", "https://notx.com/janedoe", "", None]:
        assert x_url(bad) is None, bad


def test_orcid_url():
    assert orcid_url("http://orcid.org/0000-0002-1825-009x") == "https://orcid.org/0000-0002-1825-009X"
    assert orcid_url("https://orcid.org/not-an-id") is None


# --- social_links from HTML -------------------------------------------------

TEAM = """<html><body>
<header><a href="https://www.linkedin.com/company/acme">Acme on LinkedIn</a>
        <a href="https://twitter.com/acme">Follow us</a></header>
<div class="grid">
  <div class="card"><h3>Jane Doe</h3><p>Staff Engineer</p>
    <div class="icons"><a href="https://www.linkedin.com/in/janedoe"><svg></svg></a>
                       <a href="https://x.com/janedoe"><svg></svg></a></div></div>
  <div class="card"><h3>Bo Chen</h3><p>Researcher</p>
    <div class="icons"><a href="https://linkedin.com/in/bo-chen-9" aria-label="Bo Chen on LinkedIn"></a></div></div>
</div>
<footer><p>Acme Corp 2026</p><a href="https://x.com/acme"><svg></svg></a></footer>
</body></html>"""


def test_social_links_tie_each_icon_to_its_card():
    links = social_links(TEAM, "https://acme.com/team")
    by_url = {l.url: l for l in links}
    assert "Jane Doe" in by_url["https://www.linkedin.com/in/janedoe"].context
    assert "Bo Chen" not in by_url["https://www.linkedin.com/in/janedoe"].context
    assert "Jane Doe" in by_url["https://x.com/janedoe"].context
    assert "Bo Chen" in by_url["https://www.linkedin.com/in/bo-chen-9"].context
    assert "https://www.linkedin.com/company/acme" not in by_url        # company page, not a person
    assert all("Jane Doe" not in l.context for l in links if l.url == "https://x.com/acme")


def test_social_links_never_raises():
    assert social_links(None, "") == []
    assert social_links("<a href='https://x.com/'>", "https://a.com/") == []


def test_github_links():
    links = github_links({"twitter_username": "kkranen", "blog": "https://www.linkedin.com/in/kylekranen"}, "Kyle Kranen")
    assert {(l.kind, l.url) for l in links} == {("x", "https://x.com/kkranen"),
                                                ("linkedin", "https://www.linkedin.com/in/kylekranen")}
    assert github_links({"twitter_username": None, "blog": "https://kyle.dev"}, "Kyle Kranen") == []
    # karpathy's website field is his X account (checked 2026-12-15)
    assert [(l.kind, l.url) for l in github_links({"blog": "https://twitter.com/karpathy"}, "Andrej Karpathy")] == \
        [("x", "https://x.com/karpathy")]
    accounts = [{"provider": "linkedin", "url": "https://www.linkedin.com/in/sindre"},
                {"provider": "twitter", "url": "https://twitter.com/sindresorhus"},
                {"provider": "mastodon", "url": "https://mastodon.social/@sindresorhus"}]
    assert {(l.kind, l.url) for l in github_links({"twitter_username": "sindresorhus"}, "Sindre Sorhus", accounts)} == \
        {("x", "https://x.com/sindresorhus"), ("linkedin", "https://www.linkedin.com/in/sindre")}


# --- attach_profiles: links --------------------------------------------------

def test_person_gets_only_their_own_links():
    team = page("https://acme.com/team", "Team", "Jane Doe Staff Engineer Bo Chen Researcher",
                social_links(TEAM, "https://acme.com/team"))
    out = attach_profiles([{"name": "Jane Doe", "source_url": "https://acme.com/team"},
                           {"name": "Bo Chen", "source_url": "https://acme.com/team"}], [team])
    assert out[0]["linkedin"] == "https://www.linkedin.com/in/janedoe" and out[0]["x"] == "https://x.com/janedoe"
    assert out[1]["linkedin"] == "https://www.linkedin.com/in/bo-chen-9" and "x" not in out[1]
    assert out[0]["kind"] == "person"


def test_two_different_profiles_for_one_name_gives_none():
    p = page("https://a.com/x", "People", "Jane Doe", [
        SocialLink("Jane Doe Engineer", "linkedin", "https://www.linkedin.com/in/janedoe1"),
        SocialLink("Jane Doe Designer", "linkedin", "https://www.linkedin.com/in/janedoe2")])
    assert "linkedin" not in attach_profiles([{"name": "Jane Doe", "source_url": "https://a.com/x"}], [p])[0]


def test_llm_cannot_set_links_and_companies_get_none():
    p = page("https://a.com/", "Acme", "Acme builds things")
    lead = {"name": "Acme", "source_url": "https://a.com/", "linkedin": "https://www.linkedin.com/in/evil"}
    out = attach_profiles([lead], [p], companies=True)[0]
    assert "linkedin" not in out and out["kind"] == "company" and out["source_url"] == "https://a.com/"
    person = {"name": "Jane Doe", "source_url": "https://a.com/", "x": "https://x.com/evil"}
    assert "x" not in attach_profiles([person], [p])[0]


# --- attach_profiles: best source -------------------------------------------

def test_openalex_source_replaced_by_their_github_profile():
    oa = page("https://openalex.org/A123", "Kevin McGoldrick (OpenAlex)", "Kevin McGoldrick Intuit",
              [SocialLink("Kevin McGoldrick", "orcid", "https://orcid.org/0000-0001-2345-6789")])
    gh = page("https://github.com/kmcg", "Kevin McGoldrick (@kmcg) - GitHub", "Kevin McGoldrick works at Intuit")
    lead = {"name": "Kevin McGoldrick", "source_url": "https://openalex.org/A123",
            "sources": ["https://openalex.org/A123"], "evidence": "Kevin McGoldrick Intuit"}
    out = attach_profiles([lead], [oa, gh])[0]
    assert out["source_url"] == "https://github.com/kmcg"
    assert out["evidence_url"] == "https://openalex.org/A123"
    assert out["sources"] == ["https://github.com/kmcg", "https://openalex.org/A123"]
    assert out["orcid"] == "https://orcid.org/0000-0001-2345-6789"


def test_openalex_only_lead_links_orcid():
    oa = page("https://openalex.org/A9", "Hilaf Hasson (OpenAlex)", "Hilaf Hasson Intuit",
              [SocialLink("Hilaf Hasson", "orcid", "https://orcid.org/0000-0001-2345-6789")])
    out = attach_profiles([{"name": "Hilaf Hasson", "source_url": "https://openalex.org/A9"}], [oa])[0]
    assert out["source_url"] == "https://orcid.org/0000-0001-2345-6789"
    assert out["evidence_url"] == "https://openalex.org/A9"


def test_own_page_beats_team_page_and_ties_keep_cited_page():
    team = page("https://a.com/team", "Our team", "Jane Doe Engineer")
    author = page("https://a.com/blog/author/jane", "Jane Doe | Acme Blog", "Posts by Jane Doe")
    other = page("https://b.com/talks", "Speakers", "Jane Doe spoke about LLMs")
    out = attach_profiles([{"name": "Jane Doe", "source_url": "https://a.com/team"}], [team, other, author])[0]
    assert out["source_url"] == "https://a.com/blog/author/jane"
    kept = attach_profiles([{"name": "Jane Doe", "source_url": "https://b.com/talks"}], [team, other])[0]
    assert kept["source_url"] == "https://b.com/talks" and "evidence_url" not in kept


def test_search_snippets_page_is_never_the_source():
    snip = page("https://html.duckduckgo.com/html/", "Web search results (snippets only; these pages were not read)",
                "Jane Doe - Jane Doe | Acme")
    oa = page("https://openalex.org/A1", "Jane Doe (OpenAlex)", "Jane Doe")
    out = attach_profiles([{"name": "Jane Doe", "source_url": "https://openalex.org/A1"}], [snip, oa])[0]
    assert out["source_url"] == "https://openalex.org/A1"
