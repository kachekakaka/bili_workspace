from __future__ import annotations

import re
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import parse_qs, urljoin, urlsplit

import pytest

ROOT = Path(__file__).resolve().parent.parent


def _text(path: str) -> str:
    return (ROOT / path).read_text(encoding="utf-8")


class _Index(HTMLParser):
    def __init__(self, html: str) -> None:
        super().__init__()
        self.html = html
        self.version = ""
        self.badge = ""
        self.in_badge = False
        self.scripts: list[str] = []
        self.styles: list[str] = []
        self.feed(html)
        self.close()

    def handle_starttag(self, tag, attrs):
        fields = {key: value or "" for key, value in attrs}
        if tag == "html":
            self.version = fields.get("data-frontend-version", "").strip()
        elif tag == "button":
            self.in_badge = fields.get("id") == "browserVersionBadge"
        elif tag == "script" and "src" in fields:
            self.scripts.append(fields["src"])
        elif tag == "link" and "stylesheet" in fields.get("rel", "").lower().split():
            self.styles.append(fields.get("href", ""))

    def handle_data(self, data):
        if self.in_badge:
            self.badge += data

    def handle_endtag(self, tag):
        if tag == "button":
            self.in_badge = False


@pytest.fixture(scope="module")
def index() -> _Index:
    page = _Index(_text("web/index.html"))
    assert page.version and page.version != "unknown", f"data-frontend-version={page.version!r}"
    return page


def test_page_and_script_declare_the_same_frontend_version(index: _Index) -> None:
    assert index.badge.partition("·")[0].strip() == f"前端 {index.version}"
    main = _text("web/assets/app/main.mjs")
    declared = re.findall(r"""(?m)^\s*const\s+LOADED_FRONTEND_VERSION\s*=\s*['"]([^'"]*)['"]""", main)
    assert declared == [index.version]
    assert "import { createVersionChecker } from './core/version-check.mjs';" in main
    assert "versionChecker.start()" in main
    checker = _text("web/assets/app/core/version-check.mjs")
    assert "MutationObserver" not in checker
    assert "BiliEnhancements" not in checker


def _local_paths(urls: list[str], expected: str) -> list[str]:
    paths = []
    for url in urls:
        asset = urlsplit(urljoin("/", url))
        if asset.scheme or asset.netloc:
            continue
        versions = parse_qs(asset.query, keep_blank_values=True).get("v", [])
        assert versions == [expected], f"{url!r}: v={versions!r}, expected {[expected]!r}"
        paths.append(asset.path)
    return paths


def test_frontend_assets_use_one_visible_cache_batch(index: _Index) -> None:
    scripts = _local_paths(index.scripts, index.version)
    styles = _local_paths(index.styles, index.version)
    assert "/assets/qrcode.min.js" in scripts
    assert "/assets/app/main.mjs" in scripts
    assert scripts.index("/assets/qrcode.min.js") < scripts.index("/assets/app/main.mjs")
    for stylesheet in ("tokens.css", "base.css", "components.css", "pages.css"):
        assert f"/assets/styles/{stylesheet}" in styles
    assert "browser-version.js" not in index.html
    assert "enhancements-" not in index.html


def test_healthz_exposes_the_running_source_build(client, index: _Index) -> None:
    response = client.get("/healthz")
    payload = response.json()

    assert payload["ok"] is True
    assert payload["service"] == "bili_workspace"
    assert payload["frontend_version"] == index.version
    assert re.fullmatch(r"[0-9a-f]{12}", payload["build_id"])
    assert "pid" not in payload
    assert response.headers["x-bili-build"] == payload["build_id"]
    assert response.headers["x-bili-frontend"] == index.version
