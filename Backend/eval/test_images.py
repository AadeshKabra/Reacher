"""Tests for lead card images: sources/images.py (from HTML) and images.py (which lead gets which).
No network, no LLM."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from images import attach_images, company_domain
from scraper import ScrapedPage
from sources.images import clean_image_url, page_images


def page(url, title="", logo="", photo=""):
    return ScrapedPage(url=url, title=title, text="x", links=[], success=True, logo=logo, photo=photo)


# --- clean_image_url -------------------------------------------------------

def test_clean_image_url_resolves_and_rejects():
    assert clean_image_url("/img/logo.png", "https://www.microsoft.com/careers") == "https://www.microsoft.com/img/logo.png"
    assert clean_image_url("//cdn.x.com/a.png", "https://x.com/") == "https://cdn.x.com/a.png"
    for bad in ["http://x.com/a.png", "data:image/png;base64,AAAA", "javascript:alert(1)",
                "https://user:pw@x.com/a.png", "https://x.com/a b.png", "https://x.com/\"onerror=", "",
                None, 5, "https://x.com/" + "a" * 3000]:
        assert clean_image_url(bad, "https://x.com/") is None, bad


# --- page_images: logos ----------------------------------------------------

def test_logo_from_jsonld_organization_first():
    html = """<html><head>
      <link rel="apple-touch-icon" href="/touch.png">
      <script type="application/ld+json">{"@context":"https://schema.org","@type":"Organization",
        "name":"Microsoft","logo":{"@type":"ImageObject","url":"https://cdn.ms.com/logo.png"}}</script>
    </head></html>"""
    assert page_images(html, "https://www.microsoft.com/").logo == "https://cdn.ms.com/logo.png"


def test_logo_from_largest_apple_touch_icon():
    html = """<head><link rel="apple-touch-icon" sizes="120x120" href="/t120.png">
      <link rel="apple-touch-icon" sizes="180x180" href="/t180.png">
      <link rel="icon" sizes="16x16" href="/f16.png"></head>"""
    assert page_images(html, "https://stripe.com/jobs").logo == "https://stripe.com/t180.png"


def test_small_favicon_is_not_a_logo_but_svg_is():
    assert page_images('<link rel="icon" sizes="32x32" href="/f.png">', "https://a.com/").logo is None
    assert page_images('<link rel="icon" href="/f.svg">', "https://a.com/").logo == "https://a.com/f.svg"


def test_og_image_is_never_the_logo():
    html = '<meta property="og:image" content="https://a.com/careers-banner.jpg">'
    assert page_images(html, "https://a.com/").logo is None


# --- page_images: photos ---------------------------------------------------

def test_photo_from_single_person_jsonld():
    html = """<script type="application/ld+json">{"@type":"Person","name":"Kyle Kranen",
      "image":"https://cdn.nvidia.com/authors/kyle.jpg"}</script>"""
    assert page_images(html, "https://developer.nvidia.com/blog/author/kkranen/").photo == \
        "https://cdn.nvidia.com/authors/kyle.jpg"


def test_team_page_with_many_people_falls_back_to_og_only():
    html = """<script type="application/ld+json">[{"@type":"Person","name":"Ann Lee","image":"https://a.com/ann.jpg"},
      {"@type":"Person","name":"Bo Chen","image":"https://a.com/bo.jpg"}]</script>"""
    assert page_images(html, "https://a.com/team").photo is None


def test_og_image_photo_but_not_site_default_banners():
    ok = '<meta property="og:image" content="https://a.com/people/jane-doe.jpg">'
    assert page_images(ok, "https://a.com/people/jane").photo == "https://a.com/people/jane-doe.jpg"
    for path in ["/static/default-share.png", "/img/logo.png", "/og-image.png", "/assets/social-card.jpg",
                 "/wp-content/uploads/2024/09/techblog-og.jpg",              # NVIDIA blog default (2026-12-15)
                 "/images/system-icons-do-not-delete-/fav-icon.png"]:         # Microsoft careers
        html = f'<meta property="og:image" content="https://a.com{path}">'
        assert page_images(html, "https://a.com/x").photo is None, path


def test_page_images_never_raises():
    assert page_images("<<<not html", "https://a.com/").logo is None
    assert page_images(None, "").photo is None


# --- company_domain --------------------------------------------------------

def test_company_domain_only_for_own_site():
    assert company_domain("Microsoft", "https://careers.microsoft.com/us/en") == "microsoft.com"
    assert company_domain("Scale AI", "https://scale.com/careers") == "scale.com"
    assert company_domain("The Trade Desk", "https://www.thetradedesk.com/") == "thetradedesk.com"
    assert company_domain("Microsoft", "https://www.linkedin.com/company/microsoft") is None
    assert company_domain("Meta", "https://www.metacareers.com/") is None
    assert company_domain("", "https://microsoft.com/") is None


# --- attach_images ---------------------------------------------------------

def test_company_gets_domain_and_logo_from_own_site():
    pages = [page("https://careers.microsoft.com/", "Careers at Microsoft", logo="https://careers.microsoft.com/t.png")]
    lead = {"name": "Microsoft", "source_url": "https://careers.microsoft.com/", "domain": None}
    out = attach_images([lead], pages, companies=True)[0]
    assert out["domain"] == "microsoft.com"
    assert out["image"] == "https://careers.microsoft.com/t.png" and out["image_kind"] == "logo"


def test_company_logo_not_taken_from_another_site():
    pages = [page("https://www.builtin.com/companies/stripe", "Stripe | Built In", logo="https://builtin.com/l.png")]
    lead = {"name": "Stripe", "source_url": "https://www.builtin.com/companies/stripe", "domain": "stripe.com"}
    assert "image" not in attach_images([lead], pages, companies=True)[0]


def test_person_photo_only_from_their_own_page():
    gh = page("https://github.com/kkranen", "Kyle Kranen (@kkranen) - GitHub",
              photo="https://avatars.githubusercontent.com/u/1?v=4")
    team = page("https://research.nvidia.com/people", "NVIDIA Research People", photo="https://a.com/p.jpg")
    kyle = {"name": "Kyle Kranen", "source_url": "https://github.com/kkranen"}
    ann = {"name": "Ann Lee", "source_url": "https://research.nvidia.com/people"}
    out = attach_images([kyle, ann], [gh, team])
    assert out[0]["image"] == "https://avatars.githubusercontent.com/u/1?v=4" and out[0]["image_kind"] == "photo"
    assert "image" not in out[1]


def test_photo_from_second_source_and_llm_image_is_ignored():
    pages = [page("https://a.com/team", "Team"),
             page("https://a.com/authors/jane-doe", "Jane Doe - Author", photo="https://a.com/jane.jpg")]
    lead = {"name": "Jane Doe", "source_url": "https://a.com/team", "image": "https://evil.com/x.png",
            "sources": ["https://a.com/team", "https://a.com/authors/jane-doe"]}
    assert attach_images([lead], pages)[0]["image"] == "https://a.com/jane.jpg"
    lead2 = {"name": "Bo Chen", "source_url": "https://a.com/team", "image": "https://evil.com/x.png"}
    assert "image" not in attach_images([lead2], pages)[0]
