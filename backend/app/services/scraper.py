"""Website crawler behind the frontend's Extended search.

The crawl loop comes from the `mediumsize` branch's MCP server; here it is exposed
through GraphQL instead of stdio.

A server that fetches whatever URL it is handed can be pointed at the machine it
runs on: MongoDB, a cloud metadata endpoint, anything on the local network. So
every address is checked before it is requested (`check_url`), and redirects are
followed by hand so that each hop gets the same check. This is a check, not a
sandbox: the host name is resolved once here and again by the HTTP client, and a
DNS server that answers differently the second time gets past it.
"""
from __future__ import annotations

import asyncio
import ipaddress
import socket
from datetime import datetime, timezone
from typing import Optional
from urllib.parse import urljoin, urlparse

import httpx
from bs4 import BeautifulSoup

MAX_REDIRECTS = 5
MAX_BYTES = 2_000_000   # of one page's HTML
TEXT_MAX = 20_000       # characters of page text returned per page
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) MCP-Website-Scraper/1.0",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
}


class BlockedURL(ValueError):
    """The address is not one this server will fetch."""


def normalize_url(raw_url: str, base_url: Optional[str] = None) -> Optional[str]:
    """Resolve a link against its page and drop the fragment. None if it is not a URL."""
    try:
        parsed = urlparse(urljoin(base_url, raw_url) if base_url else raw_url)
        if not parsed.scheme or not parsed.netloc:
            return None
        clean_url = f"{parsed.scheme}://{parsed.netloc}{parsed.path}"
        if parsed.query:
            clean_url += f"?{parsed.query}"
        if len(parsed.path) > 1 and clean_url.endswith("/"):
            clean_url = clean_url[:-1]
        return clean_url
    except Exception:
        return None


def is_same_domain(candidate_url: str, base_url: str) -> bool:
    """Whether the candidate is on the base URL's host or a subdomain of it."""
    try:
        cand_host = (urlparse(candidate_url).hostname or "").removeprefix("www.")
        base_host = (urlparse(base_url).hostname or "").removeprefix("www.")
        return bool(base_host) and (cand_host == base_host or cand_host.endswith(f".{base_host}"))
    except Exception:
        return False


def is_public_address(ip: str) -> bool:
    """True for an address on the public internet; False for loopback, private,
    link-local, reserved and unspecified ones."""
    try:
        addr = ipaddress.ip_address(ip.split("%")[0])  # drop an IPv6 zone id
    except ValueError:
        return False
    if addr.version == 6 and addr.ipv4_mapped:
        addr = addr.ipv4_mapped
    return addr.is_global


async def _resolve(host: str, port: int) -> set[str]:
    infos = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return {info[4][0] for info in infos}


async def check_url(url: str) -> None:
    """Raise BlockedURL unless `url` is http(s) and every address its host resolves
    to is public."""
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise BlockedURL("only http and https addresses can be crawled")
    try:
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
    except ValueError:
        raise BlockedURL("the port is not valid") from None
    try:
        addresses = await _resolve(parsed.hostname, port)
    except OSError:
        raise BlockedURL(f"{parsed.hostname} does not resolve") from None
    if not addresses or not all(is_public_address(a) for a in addresses):
        raise BlockedURL(f"{parsed.hostname} is not a public address")


async def _fetch(client: httpx.AsyncClient, url: str) -> tuple[str, int, str, str]:
    """GET `url`, checking it and every redirect target first.
    Returns (final url, status, content type, body text)."""
    for _ in range(MAX_REDIRECTS + 1):
        await check_url(url)
        async with client.stream("GET", url) as r:
            location = r.headers.get("location")
            if r.is_redirect and location:
                url = urljoin(url, location)
                continue
            content_type = r.headers.get("content-type", "")
            if "text/html" not in content_type and "application/xhtml+xml" not in content_type:
                return url, r.status_code, content_type, ""
            body = b""
            async for chunk in r.aiter_bytes():
                body += chunk
                if len(body) >= MAX_BYTES:
                    break
            return url, r.status_code, content_type, body[:MAX_BYTES].decode(r.encoding or "utf-8", "replace")
    raise BlockedURL("too many redirects")


def parse_page(markup: str, url: str) -> dict:
    """The parts of one HTML page the Extended search shows."""
    soup = BeautifulSoup(markup, "html.parser")

    title = soup.title.string.strip() if soup.title and soup.title.string else ""
    desc_tag = soup.find("meta", attrs={"name": "description"}) or soup.find(
        "meta", attrs={"property": "og:description"}
    )
    description = (desc_tag.get("content") or "").strip() if desc_tag else ""

    headings: dict[str, list[str]] = {"h1": [], "h2": [], "h3": []}
    for h in soup.find_all(["h1", "h2", "h3"]):
        text = h.get_text(" ", strip=True)
        if text:
            headings[h.name.lower()].append(text)

    links: list[str] = []
    for a_tag in soup.find_all("a", href=True):
        href = a_tag["href"].strip()
        if href.startswith(("mailto:", "tel:", "javascript:", "#")):
            continue
        resolved = normalize_url(href, url)
        if resolved and resolved.startswith(("http://", "https://")) and resolved not in links:
            links.append(resolved)

    # text last: removing the page chrome also removes the links inside it
    for tag in soup(["script", "style", "noscript", "header", "footer", "nav"]):
        tag.extract()
    text = " ".join(soup.get_text(" ").split())

    return {
        "title": title,
        "meta_description": description,
        "headings": headings,
        "text": text[:TEXT_MAX],
        "links": links,
    }


async def scrape_site_async(
    start_url: str, max_pages: int = 50, max_depth: int = 3, include_external: bool = False
) -> dict:
    """Breadth-first crawl from `start_url`, staying on its site unless told otherwise."""
    normalized_start = normalize_url(start_url)
    if not normalized_start:
        raise ValueError(f"Invalid URL: {start_url}")
    await check_url(normalized_start)  # a refused start address is an error, not an empty result

    visited: set[str] = set()
    queue: list[tuple[str, int]] = [(normalized_start, 0)]
    pages: list[dict] = []
    errors: list[dict] = []

    async with httpx.AsyncClient(headers=HEADERS, timeout=10.0, follow_redirects=False) as client:
        while queue and len(pages) < max_pages:
            url, depth = queue.pop(0)
            if url in visited:
                continue
            visited.add(url)

            try:
                final_url, status, _, markup = await _fetch(client, url)
                if not markup:
                    continue
                page = parse_page(markup, final_url)
            except Exception as e:
                errors.append({"url": url, "depth": depth, "error": str(e) or type(e).__name__})
                continue

            pages.append({"url": url, "depth": depth, "status": status, **page})
            if depth >= max_depth:
                continue
            queued = {u for u, _ in queue}
            for link in page["links"]:
                if link in visited or link in queued:
                    continue
                if include_external or is_same_domain(link, normalized_start):
                    queue.append((link, depth + 1))
                    queued.add(link)

    return {
        "base_url": normalized_start,
        "scraped_at": datetime.now(timezone.utc).isoformat(),
        "total_pages_scraped": len(pages),
        "options": {"max_pages": max_pages, "max_depth": max_depth, "include_external": include_external},
        "pages": pages,
        "errors": errors,
    }
