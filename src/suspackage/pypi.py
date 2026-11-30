"""PyPI JSON API client and safe sdist downloader (never extracts or executes)."""
from __future__ import annotations

import threading
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlparse

import requests

PYPI_JSON_URL = "https://pypi.org/pypi/{name}/json"
PYPI_VERSION_JSON_URL = "https://pypi.org/pypi/{name}/{version}/json"

_thread_local = threading.local()


def get_session() -> requests.Session:
    """Return a per-thread reusable requests.Session for connection pooling."""
    sess = getattr(_thread_local, "session", None)
    if sess is None:
        sess = requests.Session()
        _thread_local.session = sess
    return sess


@dataclass
class PyPIRelease:
    name: str
    version: str
    sdist_url: str | None
    sdist_filename: str | None
    requires_dist: list[str] = field(default_factory=list)


def fetch_package_info(name: str, version: str | None = None,
                       session: requests.Session | None = None,
                       timeout: float = 15.0) -> PyPIRelease | None:
    """Fetch package metadata from PyPI. Returns None on 404 (slopsquatting candidate)."""
    url = (PYPI_VERSION_JSON_URL.format(name=name, version=version)
           if version else PYPI_JSON_URL.format(name=name))
    client = session or get_session()
    resp = client.get(url, timeout=timeout)
    if resp.status_code == 404:
        return None
    resp.raise_for_status()
    data = resp.json()
    info = data.get("info", {})
    urls = data.get("urls", [])

    sdist = next((u for u in urls if u.get("packagetype") == "sdist" and u.get("url")), None)
    return PyPIRelease(
        name=info.get("name", name),
        version=info.get("version", ""),
        sdist_url=sdist["url"] if sdist else None,
        sdist_filename=sdist.get("filename") if sdist else None,
        requires_dist=list(info.get("requires_dist") or []),
    )


def download_sdist(url: str, dest_dir: Path, filename: str | None = None,
                   session: requests.Session | None = None,
                   max_bytes: int = 50 * 1024 * 1024, timeout: float = 30.0) -> Path:
    """Stream-download an sdist archive to dest_dir with a size cap."""
    fname = filename or Path(urlparse(url).path).name or "package.tar.gz"
    out = dest_dir / fname
    client = session or get_session()
    with client.get(url, stream=True, timeout=timeout) as resp:
        resp.raise_for_status()
        total = 0
        with open(out, "wb") as f:
            for chunk in resp.iter_content(chunk_size=65536):
                if not chunk:
                    continue
                total += len(chunk)
                if total > max_bytes:
                    raise ValueError(f"sdist exceeds {max_bytes // (1024 * 1024)} MB limit")
                f.write(chunk)
    return out
