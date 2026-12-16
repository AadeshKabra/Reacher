"""Tests for the pure parts of sources/company_site.py. No network, no LLM."""
import gzip
import os
import sys
from urllib.robotparser import RobotFileParser

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from bs4 import BeautifulSoup

from sources.client import USER_AGENT
from sources.client import Resp
from sources.company_site import (
    _gunzip_capped, _markdown_copy, as_domain, canonical, extract_links, extract_page,
    is_blocked, jsonld_people, locale_free_key, markdown_alternate, markdown_text, parse_sitemap,
    same_site, score_sitemap, score_url,
)


# --- Markdown copies (2026-12-04: NVIDIA research people pages) -------------

NV_PAGE = "https://www.nvidia.com/en-gb/research/people/people-a-d/"
NV_HTML = """<html><head><title>People A-D</title>
<link rel="alternate" hreflang="de-de" href="https://www.nvidia.com/de-de/research/people/people-a-d/">
<link rel="alternate" type="text/markdown" title="People A-D" href="https://www.nvidia.com/en-gb/research/people/people-a-d.md">
</head><body><nav>GeForce RTX</nav><div id="app"></div></body></html>"""
NV_MD = """#### [Timo Aila](https://research.nvidia.com/person/timo-aila)

#### [Anima Anandkumar](https://research.nvidia.com/person/anima-anandkumar)

![logo](https://www.nvidia.com/logo.png)
- **William Dally**, Chief Scientist
"""


def test_markdown_alternate_found():
    assert markdown_alternate(NV_HTML, NV_PAGE, "nvidia.com") == "https://www.nvidia.com/en-gb/research/people/people-a-d.md"


def test_markdown_alternate_relative_and_rules():
    rel = '<link rel="alternate" type="text/markdown; charset=utf-8" href="/team.md">'
    assert markdown_alternate(rel, "https://x.com/team/", "x.com") == "https://x.com/team.md"
    other_site = '<link rel="alternate" type="text/markdown" href="https://evil.example/team.md">'
    assert markdown_alternate(other_site, "https://x.com/team/", "x.com") is None
    language = '<link rel="alternate" hreflang="de" href="https://x.com/de/team/">'
    assert markdown_alternate(language, "https://x.com/team/", "x.com") is None
    assert markdown_alternate("<html></html>", "https://x.com/", "x.com") is None


def test_markdown_text_keeps_names_and_profile_links():
    text = markdown_text(NV_MD)
    assert "Timo Aila (https://research.nvidia.com/person/timo-aila)" in text.splitlines()
    assert "William Dally, Chief Scientist" in text
    assert "#" not in text and "**" not in text and "logo" not in text


class FakeSite:
    def __init__(self, resp):
        self.resp, self.asked = resp, []

    async def get(self, url, **kw):
        self.asked.append(url)
        return self.resp


def md_resp(body, ctype="text/markdown; charset=utf-8", status=200):
    return Resp(url="u", status=status, content_type=ctype, body=body.encode(), encoding="utf-8")


def test_markdown_copy_fetches_declared_url():
    import asyncio
    site = FakeSite(md_resp(NV_MD))
    text = asyncio.run(_markdown_copy(site, NV_HTML, NV_PAGE, "nvidia.com"))
    assert site.asked == ["https://www.nvidia.com/en-gb/research/people/people-a-d.md"]
    assert "Anima Anandkumar" in text


def test_markdown_copy_rejects_html_errors_and_missing():
    import asyncio
    assert asyncio.run(_markdown_copy(FakeSite(md_resp("<html>x</html>", "text/html")), NV_HTML, NV_PAGE, "nvidia.com")) is None
    assert asyncio.run(_markdown_copy(FakeSite(md_resp(NV_MD, status=404)), NV_HTML, NV_PAGE, "nvidia.com")) is None
    assert asyncio.run(_markdown_copy(FakeSite(None), NV_HTML, NV_PAGE, "nvidia.com")) is None   # robots said no
    site = FakeSite(md_resp(NV_MD))
    assert asyncio.run(_markdown_copy(site, "<html></html>", NV_PAGE, "nvidia.com")) is None
    assert site.asked == []                                                     # nothing declared: no request


# --- domains ----------------------------------------------------------------

def test_as_domain():
    assert as_domain("https://www.NVIDIA.com/en-us/about") == "nvidia.com"
    assert as_domain("research.nvidia.com") == "research.nvidia.com"
    assert as_domain("Nvidia") is None
    assert as_domain("Stripe Inc.") is None
    assert as_domain("") is None


def test_same_site_and_canonical():
    assert same_site("https://blog.nvidia.com/x", "nvidia.com")
    assert not same_site("https://notnvidia.com/x", "nvidia.com")
    assert canonical("https://Nvidia.com/Team/#top") == canonical("https://nvidia.com/Team")


# --- scoring ----------------------------------------------------------------

def test_people_pages_beat_others():
    team = score_url("https://x.com/about/our-team")
    leaders = score_url("https://x.com/company/leadership")
    product = score_url("https://x.com/products/gpu")
    assert team > 0 and leaders > 0
    assert product <= 0
    assert score_url("https://x.com/") == 0
    assert score_url("https://x.com/team/photo.jpg") < 0


def test_hints_and_locales():
    plain = score_url("https://x.com/research/machine-learning")
    hinted = score_url("https://x.com/research/machine-learning", ["machine learning"])
    assert hinted == plain + 4                          # "machine" and "learning" both in the path
    assert score_url("https://x.com/de/team") < score_url("https://x.com/team")
    # two-letter words that aren't locales are not penalized
    assert score_url("https://x.com/ai/team") == score_url("https://x.com/team")


def test_regional_copies():
    us = score_url("https://x.com/en-us/research/people")
    gb = score_url("https://x.com/en-gb/research/people")
    de = score_url("https://x.com/de-de/research/people")
    assert us > gb > de
    assert locale_free_key("https://x.com/en-gb/research/people/") == locale_free_key("https://x.com/en-us/research/people")
    assert locale_free_key("https://x.com/ai/team") == canonical("https://x.com/ai/team")   # "ai" is not a locale


def test_careers_penalized():
    assert score_url("https://x.com/careers/team") < score_url("https://x.com/team")


def test_score_sitemap_prefers_pages():
    assert score_sitemap("https://x.com/sitemap-pages.xml") > score_sitemap("https://x.com/sitemap-products.xml")


# --- sitemaps ---------------------------------------------------------------

URLSET = b"""<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <url><loc>https://x.com/team</loc></url>
  <url><loc> https://x.com/blog?a=1&amp;b=2 </loc></url>
  <url><loc><![CDATA[https://x.com/about]]></loc></url>
  <url><loc>/relative-is-ignored</loc></url>
</urlset>"""

INDEX = b"""<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <sitemap><loc>https://x.com/sitemap-pages.xml</loc></sitemap>
</sitemapindex>"""


def test_parse_urlset():
    kind, urls = parse_sitemap(URLSET)
    assert kind == "urlset"
    assert urls == ["https://x.com/team", "https://x.com/blog?a=1&b=2", "https://x.com/about"]


def test_parse_index_and_gzip():
    assert parse_sitemap(INDEX) == ("index", ["https://x.com/sitemap-pages.xml"])
    assert parse_sitemap(gzip.compress(URLSET))[1][0] == "https://x.com/team"


def test_gunzip_is_capped():
    bomb = gzip.compress(b"a" * 1_000_000)
    assert len(_gunzip_capped(bomb, limit=1000)) == 1000
    assert _gunzip_capped(b"\x1f\x8bnot gzip") == b""


def test_parse_truncated_sitemap_keeps_complete_entries():
    kind, urls = parse_sitemap(URLSET[:150])
    assert kind == "urlset" and urls == ["https://x.com/team"]


# --- robots.txt (checks how we use the standard library) -------------------

def _robots(text):
    rp = RobotFileParser()
    rp.parse(text.splitlines())
    rp.modified()
    return rp


def test_robots_rules_apply_to_our_agent():
    rp = _robots("User-agent: *\nDisallow: /private\nSitemap: https://x.com/sm.xml\n")
    assert rp.can_fetch(USER_AGENT, "https://x.com/team")
    assert not rp.can_fetch(USER_AGENT, "https://x.com/private/team")
    assert rp.site_maps() == ["https://x.com/sm.xml"]
    named = _robots("User-agent: ReacherBot\nDisallow: /\n\nUser-agent: *\nAllow: /\n")
    assert not named.can_fetch(USER_AGENT, "https://x.com/team")


# --- links, blocks, page content ---------------------------------------------

def test_extract_links_same_site_absolute_deduped():
    html = """<a href="/team">Team</a><a href="/team#x">Team again</a>
              <a href="https://blog.x.com/authors">Authors</a><a href="https://other.com/">Other</a>
              <a href="mailto:a@x.com">Mail</a><a href="#top">Top</a>"""
    assert extract_links(html, "https://www.x.com/about", "x.com") == [
        "https://www.x.com/team", "https://blog.x.com/authors",
    ]


def test_is_blocked():
    assert is_blocked(429, "")
    assert is_blocked(200, "<html>Our systems have detected unusual traffic</html>")
    assert is_blocked(200, "<p>Please complete the captcha</p>")
    long_page = "<script src='recaptcha.js'></script>" + "<p>team</p>" * 1000
    assert not is_blocked(200, long_page)


TEAM_PAGE = """<html><head><title>Our Team | X</title>
<script type="application/ld+json">
{"@context": "https://schema.org", "@graph": [
  {"@type": "Organization", "name": "X"},
  {"@type": "Person", "name": "Jane  Doe", "jobTitle": "ML Engineer",
   "worksFor": {"@type": "Organization", "name": "X"}, "email": "mailto:jane@x.com",
   "sameAs": ["https://github.com/jdoe"]},
  {"@type": ["Person"], "name": "Jane Doe"}
]}
</script>
<script type="application/ld+json">{ broken json </script>
</head><body><div class="card">Jane Doe</div><div class="card">ML Engineer</div></body></html>"""


def test_jsonld_people():
    people = jsonld_people(BeautifulSoup(TEAM_PAGE, "html.parser"))
    assert len(people) == 1                             # duplicate name merged, broken JSON skipped
    p = people[0]
    assert (p.name, p.title, p.company, p.email, p.profile_url) == (
        "Jane Doe", "ML Engineer", "X", "jane@x.com", "https://github.com/jdoe")


def test_extract_page_keeps_name_grid():
    title, text, people = extract_page(TEAM_PAGE, "https://x.com/team")
    assert title == "Our Team | X"
    assert "Jane Doe" in text and "ML Engineer" in text  # short card grid survives
    assert "@graph" not in text                          # scripts are not page text
    assert len(people) == 1


def test_extract_page_name_grid_under_long_menu():
    # Like NVIDIA's research "people" pages: a long menu, then a grid of bare names.
    menu = "".join(f"<li><a href='/p{i}'>Product line number {i} with a longer label</a></li>" for i in range(40))
    names = "".join(f"<div class='card'><a href='/person/{i}'>Person Name{i}</a></div>" for i in range(120))
    html = f"<html><head><title>People</title></head><body><nav><ul>{menu}</ul></nav><main><h1>People A-D</h1>{names}</main><footer>Company info</footer></body></html>"
    _title, text, _people = extract_page(html, "https://x.com/research/people")
    # Every name must survive. Some menu text may come along (trafilatura keeps it here);
    # Phase 2 extraction ignores it.
    assert "Person Name0" in text and "Person Name119" in text


def test_choose_text():
    from sources.company_site import choose_text
    article = "\n".join(f"Paragraph {i} of a real article with enough words in it." for i in range(60))
    assert choose_text(article, article + "\nRelated links") == article   # good main text is kept
    assert choose_text("short", article) == article                        # too short
    menu = "\n".join(f"Menu item {i} with a label long enough" for i in range(20))
    assert choose_text(menu, "Jane Doe\nJohn Roe") == "Jane Doe\nJohn Roe"  # main was the menu


def test_article_slugs_are_not_team_pages():
    article = score_url("https://stripe.com/guides/atlas/building-the-executive-team")
    assert article < score_url("https://stripe.com/about/leadership")
    assert article < score_url("https://stripe.com/team")
    assert score_url("https://x.com/our-team") == 6                     # a whole-segment match still counts fully


def test_plausible_name():
    from sources.company_site import plausible_name
    assert plausible_name("Jane Doe") and plausible_name("Ashwath Vaithinathan Aravindan")
    assert not plausible_name("Knowledge, Education & Research Datasets")
    assert not plausible_name("Acme Inc.")
    assert not plausible_name("user123")


def test_ambiguous_words_count_only_as_whole_segments():
    assert score_url("https://stripe.com/money-management/availability") <= 0
    assert score_url("https://stripe.com/resources/more/italian-founders-fund") <= 0
    assert score_url("https://x.com/company/management") > 0
    assert score_url("https://x.com/research-team") > 0


def test_hints_only_boost_people_pages():
    # eval 2026-11-30: "security" made Cloudflare's product pages outrank author pages
    assert score_url("https://www.cloudflare.com/solutions/security/", ["security"]) <= 0
    assert score_url("https://www.cloudflare.com/case-studies/legato-security/", ["security"]) <= 0
    assert score_url("https://huggingface.co/blog/llm-inference-on-edge", ["inference"]) == \
        score_url("https://huggingface.co/blog/llm-inference-on-edge") + 2


def test_blog_subdomains():
    from sources.company_site import subdomain_score
    assert subdomain_score("https://blog.cloudflare.com/") == 2
    assert subdomain_score("https://www.cloudflare.com/") == 0
    assert subdomain_score("https://cloudflare.com/") == 0
    assert score_url("https://blog.cloudflare.com/") > 0                    # crawlable
    assert score_url("https://blog.cloudflare.com/author/jane-doe/") > score_url("https://blog.cloudflare.com/some-post-title-here/")
    assert score_url("https://www.cloudflare.com/") == 0


def test_slug_words_dont_unlock_hints():
    url = ("https://www.cloudflare.com/perspectives/what-service-is-best-for-production-ai-teams-"
           "that-need-reliability-observability-security-and-cost-control-in-one-gateway/")
    assert score_url(url, ["security"]) == score_url(url)
    assert score_url("https://x.com/research-team", ["research"]) == score_url("https://x.com/research-team") + 2


def test_user_content_sites_ignore_usernames():
    assert score_url("https://huggingface.co/rc-hack-team/rc-w-a1", ["llm"]) <= 0
    assert score_url("https://huggingface.co/Ironwood-LLM-Team/Firehouse-Cactus-1.13", ["llm"]) <= 0
    assert score_url("https://huggingface.co/blog/llm-inference-on-edge", ["llm"]) >= 3   # /blog still counts
    assert score_url("https://x.com/research-team") > 0                                    # normal sites unchanged
