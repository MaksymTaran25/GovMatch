"""The Extended search crawler: what it refuses to fetch, and what it returns."""
import asyncio

import httpx
import pytest

from app.services import scraper as S


def check(url):
    return asyncio.run(S.check_url(url))


@pytest.mark.parametrize(
    "url",
    [
        "http://localhost:27017/",                   # the database next door
        "http://127.0.0.1:8000/graphql",
        "http://[::1]/",
        "http://[::ffff:127.0.0.1]/",                # IPv4 loopback written as IPv6
        "http://2130706433/",                        # 127.0.0.1 written as one number
        "http://0.0.0.0/",
        "http://10.0.0.5/",
        "http://192.168.1.1/admin",
        "http://169.254.169.254/latest/meta-data/",  # cloud metadata endpoint
        "file:///etc/passwd",
        "ftp://example.com/",
        "http://192.168.1.1:99999/",
        "http:///nohost",
    ],
)
def test_local_and_private_addresses_are_refused(url):
    with pytest.raises(S.BlockedURL):
        check(url)


def test_a_public_address_is_allowed():
    check("https://93.184.216.34/")  # an IP literal: no DNS lookup


def test_a_name_that_resolves_to_a_private_address_is_refused(monkeypatch):
    async def resolve(host, port):
        return {"93.184.216.34", "10.1.2.3"}

    monkeypatch.setattr(S, "_resolve", resolve)
    with pytest.raises(S.BlockedURL):
        check("https://looks-public.example/")


def test_a_redirect_to_a_private_address_is_not_followed(monkeypatch):
    async def resolve(host, port):
        return {"127.0.0.1"} if host == "127.0.0.1" else {"93.184.216.34"}

    requested = []

    def handler(request):
        requested.append(str(request.url))
        return httpx.Response(302, headers={"location": "http://127.0.0.1:27017/"})

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await S._fetch(client, "https://agency.example/programs")

    monkeypatch.setattr(S, "_resolve", resolve)
    with pytest.raises(S.BlockedURL):
        asyncio.run(run())
    assert requested == ["https://agency.example/programs"]


PAGE = """<html><head><title> Seed Fund </title>
<meta name="description" content="About the fund"></head><body>
<nav><a href="/topics">Topics</a></nav>
<h1>America's <em>Seed</em> Fund</h1><h2>Apply</h2><h2>Topics</h2><h3>AI</h3>
<p>Phase I awards.</p>
<a href="/apply#top">Apply</a> <a href="/apply">again</a> <a href="mailto:x@y.z">mail</a>
<a href="https://other.gov/x/">elsewhere</a><script>var hidden = 1</script>
</body></html>"""


def test_a_page_comes_back_in_the_shape_the_frontend_reads():
    page = S.parse_page(PAGE, "https://seedfund.nsf.gov/about")
    assert page["title"] == "Seed Fund"
    assert page["meta_description"] == "About the fund"
    assert page["headings"] == {"h1": ["America's Seed Fund"], "h2": ["Apply", "Topics"], "h3": ["AI"]}
    assert page["links"] == ["https://seedfund.nsf.gov/topics", "https://seedfund.nsf.gov/apply", "https://other.gov/x"]
    assert "Phase I awards." in page["text"] and "hidden" not in page["text"]


def test_a_crawl_stays_on_the_site_and_reports_pages(monkeypatch):
    async def resolve(host, port):
        return {"93.184.216.34"}

    site = {
        "https://seedfund.nsf.gov/about": PAGE,
        "https://seedfund.nsf.gov/topics": "<html><title>Topics</title><a href='/about'>back</a></html>",
        "https://seedfund.nsf.gov/apply": "<html><title>Apply</title></html>",
    }
    requested = []

    def handler(request):
        requested.append(str(request.url))
        body = site.get(str(request.url))
        if body is None:
            return httpx.Response(404, headers={"content-type": "text/plain"}, text="no")
        return httpx.Response(200, headers={"content-type": "text/html; charset=utf-8"}, text=body)

    real_client = httpx.AsyncClient
    monkeypatch.setattr(S, "_resolve", resolve)
    monkeypatch.setattr(S.httpx, "AsyncClient", lambda **kw: real_client(transport=httpx.MockTransport(handler), **kw))

    result = asyncio.run(S.scrape_site_async("https://seedfund.nsf.gov/about", max_pages=10, max_depth=2))
    assert [p["url"] for p in result["pages"]] == list(site)
    assert [p["depth"] for p in result["pages"]] == [0, 1, 1]
    assert result["total_pages_scraped"] == 3 and result["errors"] == []
    assert "https://other.gov/x" not in requested


def test_a_refused_start_address_is_an_error():
    with pytest.raises(S.BlockedURL):
        asyncio.run(S.scrape_site_async("http://localhost:8000/"))


def test_url_helpers():
    assert S.normalize_url("/a/b/?q=1#frag", "https://x.gov/c") == "https://x.gov/a/b/?q=1"
    assert S.normalize_url("/a/b/", "https://x.gov/c") == "https://x.gov/a/b"
    assert S.normalize_url("not a url") is None
    assert S.is_same_domain("https://www.sbir.gov/topics", "https://sbir.gov")
    assert S.is_same_domain("https://data.sbir.gov/x", "https://www.sbir.gov")
    assert not S.is_same_domain("https://notsbir.gov/", "https://sbir.gov")
    assert not S.is_same_domain("https://sbir.gov.evil.example/", "https://sbir.gov")
