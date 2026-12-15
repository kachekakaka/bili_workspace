from __future__ import annotations

import os
from urllib.parse import urlparse

import pytest

pytest.importorskip("playwright.sync_api")
from playwright.sync_api import Browser, Route, sync_playwright  # noqa: E402

from tests.test_playwright_layout import envelope, mock_api, static_site

RUN_LAYOUT = os.getenv("BILI_RUN_PLAYWRIGHT") == "1"
pytestmark = [
    pytest.mark.playwright,
    pytest.mark.skipif(
        not RUN_LAYOUT,
        reason="set BILI_RUN_PLAYWRIGHT=1 to run version recovery checks",
    ),
]


@pytest.fixture(scope="module")
def version_browser() -> Browser:
    with sync_playwright() as playwright:
        executable_path = os.getenv("BILI_PLAYWRIGHT_CHROMIUM") or None
        instance = playwright.chromium.launch(
            headless=True,
            executable_path=executable_path,
            args=["--no-sandbox"],
        )
        yield instance
        instance.close()


def test_version_mismatch_shows_explicit_recovery_action(version_browser: Browser) -> None:
    service = {
        "ok": True,
        "service": "bili_workspace",
        "version": "0.6.2",
        "frontend_version": "stale-build",
        "build_id": "abcdef123456",
    }

    with static_site() as base_url:
        page = version_browser.new_page(viewport={"width": 1024, "height": 768})
        documents = []
        page.on("request", lambda req: documents.append(req.url) if req.is_navigation_request() else None)
        page.route("**/healthz**", lambda route: route.fulfill(json=service))
        page.route("**/api/**", mock_api)
        page.goto(f"{base_url}/#/dashboard", wait_until="domcontentloaded")
        page.wait_for_selector('#browserVersionBadge[data-cache-match="false"]')
        badge = page.locator("#browserVersionBadge")
        assert "版本不一致" in badge.inner_text()
        assert "stale-build" in badge.inner_text()
        assert "重新加载" in badge.inner_text()
        assert "重启" not in badge.get_attribute("title")
        assert badge.get_attribute("data-recovery-action") == "reload"
        assert badge.get_attribute("data-server-frontend-version") == "stale-build"
        assert len(documents) == 1
        frontend = page.locator("html").get_attribute("data-frontend-version")
        service["frontend_version"] = frontend
        badge.click()
        page.wait_for_selector('#browserVersionBadge[data-cache-match="true"]')
        assert len(documents) == 2
        assert badge.get_attribute("data-loaded-frontend-version") == frontend
        assert badge.get_attribute("data-expected-frontend-version") == frontend
        assert badge.get_attribute("data-server-build-id") == service["build_id"]
        assert "应用 0.6.2" in badge.inner_text()
        page.close()


def test_health_request_does_not_block_refresh_or_discard_edits(version_browser: Browser) -> None:
    port = 3398

    def route_api(route: Route) -> None:
        if urlparse(route.request.url).path == "/api/config":
            route.fulfill(json=envelope({"port": port, "default_min_height": 1080}))
        else:
            mock_api(route)

    with static_site() as base_url:
        page = version_browser.new_page()
        page.add_init_script("""
          const fetchOriginal = window.fetch.bind(window);
          let checks = 0;
          window.fetch = (url, options) => {
            if (new URL(url, location.origin).pathname !== '/healthz') return fetchOriginal(url, options);
            if (++checks === 2) return new Promise(resolve => {
              window.heldHealth = {
                signal: options.signal,
                fail: () => resolve(new Response(null, {status: 503})),
              };
            });
            return Promise.resolve(Response.json({
              ok: true, service: 'bili_workspace', frontend_version: document.documentElement.dataset.frontendVersion,
            }));
          };
        """)
        page.route("**/api/**", route_api)
        page.goto(f"{base_url}/#/settings", wait_until="domcontentloaded")
        page.wait_for_selector('#browserVersionBadge[data-cache-match="true"]')
        assert page.locator("#cfgPort").input_value() == str(port)
        port = 3410
        page.click("#refreshButton")
        page.wait_for_function(
            "port => document.querySelector('#cfgPort')?.value === port && !document.querySelector('#refreshButton').disabled",
            arg=str(port),
        )
        assert page.evaluate("!window.heldHealth.signal.aborted")
        page.fill("#cfgPort", "3456")
        page.evaluate("window.heldHealth.fail()")
        page.wait_for_selector('#browserVersionBadge[data-cache-match="unknown"][data-recovery-action="retry"]')
        page.evaluate("window.dispatchEvent(new Event('online'))")
        page.wait_for_selector('#browserVersionBadge[data-cache-match="true"]')
        assert page.url.endswith("#/settings")
        assert page.locator("#cfgPort").input_value() == "3456"
        page.close()
