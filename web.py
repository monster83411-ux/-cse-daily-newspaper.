"""web.py - ONE safe way to download pages and pictures from addresses we do not control.

Why it exists: article links and picture links come from other people's feeds. A bad feed could
point to an address INSIDE the computer that runs us (for example GitHub's own cloud
'metadata' address). So before every download (and after every redirect) we check that the
address is a normal public internet address, and we never read more bytes than we need.
Uses only requests + the standard library.
"""

import ipaddress
import socket
import time
from urllib.parse import urljoin, urlparse

import requests

UA = "CSE-Daily-Newspaper/2.0 (student project; reads public pages)"
ALLOW_PRIVATE = (
    False  # only the automatic tests switch this on (they use a local test server)
)
MAX_REDIRECTS = 3
REDIRECT_CODES = (301, 302, 303, 307, 308)


class Page:
    """What we got back: the final address, the raw bytes and the headers."""

    def __init__(self, url, content, headers):
        self.url = url
        self.content = content
        self.headers = headers

    @property
    def text(self):
        return self.content.decode("utf-8", "replace")

    @property
    def content_type(self):
        return self.headers.get("Content-Type", "").split(";")[0].strip().lower()


def is_public_url(url):
    """True only for http/https addresses whose every IP is a normal public internet address."""
    try:
        parts = urlparse(url)
        host, port = parts.hostname, parts.port
    except ValueError:
        return False
    if parts.scheme not in ("http", "https") or not host:
        return False
    if ALLOW_PRIVATE:
        return True
    try:
        infos = socket.getaddrinfo(
            host,
            port or (443 if parts.scheme == "https" else 80),
            proto=socket.IPPROTO_TCP,
        )
    except OSError:
        return False
    if not infos:
        return False
    for info in infos:
        try:
            if not ipaddress.ip_address(info[4][0].split("%")[0]).is_global:
                return False
        except ValueError:
            return False
    return True


def safe_get(
    url, timeout=10, max_bytes=1_000_000, headers=None, must_fit=False, total_seconds=20
):
    """Download one address safely and return a Page.

    max_bytes  : stop reading after this many bytes.
    must_fit   : False = just cut the body there (the top of a web page is enough);
                 True  = raise ValueError if the body is bigger (pictures: no half pictures).
    Raises ValueError (blocked address, too big, too slow, too many redirects) or
    requests.RequestException (network problem, HTTP error). Callers catch both.
    """
    h = {"User-Agent": UA, "Accept": "*/*"}
    if headers:
        h.update(headers)
    started = time.monotonic()
    for _hop in range(MAX_REDIRECTS + 1):
        if not is_public_url(url):
            raise ValueError("blocked address: " + url[:80])
        r = requests.get(
            url, headers=h, timeout=timeout, stream=True, allow_redirects=False
        )
        try:
            if r.status_code in REDIRECT_CODES and r.headers.get("Location"):
                url = urljoin(url, r.headers["Location"])
                continue
            r.raise_for_status()
            try:
                declared = int(r.headers.get("Content-Length") or 0)
            except ValueError:
                declared = 0
            if must_fit and declared > max_bytes:
                raise ValueError("file is too big")
            chunks, size = [], 0
            for chunk in r.iter_content(16384):
                chunks.append(chunk)
                size += len(chunk)
                if size > max_bytes:
                    if must_fit:
                        raise ValueError("file is too big")
                    break
                if time.monotonic() - started > total_seconds:
                    raise ValueError("download is too slow")
            return Page(url, b"".join(chunks)[:max_bytes], dict(r.headers))
        finally:
            r.close()
    raise ValueError("too many redirects")
