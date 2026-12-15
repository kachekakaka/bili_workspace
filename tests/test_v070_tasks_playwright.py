from __future__ import annotations

import json
import os
from urllib.parse import parse_qs, urlparse

import pytest

pytest.importorskip("playwright.sync_api")
from playwright.sync_api import Browser, Route, sync_playwright  # noqa: E402

from tests.test_playwright_layout import envelope, mock_api, static_site, task_items

RUN_LAYOUT = os.getenv("BILI_RUN_PLAYWRIGHT") == "1"
pytestmark = [
    pytest.mark.playwright,
    pytest.mark.skipif(
        not RUN_LAYOUT,
        reason="set BILI_RUN_PLAYWRIGHT=1 to run Chromium lifecycle checks",
    ),
]


@pytest.fixture(scope="module")
def task_browser() -> Browser:
    with sync_playwright() as playwright:
        executable_path = os.getenv("BILI_PLAYWRIGHT_CHROMIUM") or None
        instance = playwright.chromium.launch(
            headless=True,
            executable_path=executable_path,
            args=["--no-sandbox"],
        )
        yield instance
        instance.close()


@pytest.fixture
def event_source_script():
    return """
    (() => {
      const instances = [];
      class FakeEventSource {
        constructor(url) {
          this.url = url;
          this.closed = false;
          this.listeners = new Map();
          instances.push(this);
          queueMicrotask(() => this.emit('open', ''));
        }
        addEventListener(type, listener) {
          if (!this.listeners.has(type)) this.listeners.set(type, []);
          this.listeners.get(type).push(listener);
        }
        emit(type, data) {
          for (const listener of this.listeners.get(type) || []) listener({data});
        }
        close() { this.closed = true; }
      }
      window.EventSource = FakeEventSource;
      window.__v070EventSources = instances;
    })();
    """


def test_version_recovery_keeps_the_original_task_stream(task_browser: Browser, event_source_script) -> None:
    unavailable = False

    def health(route: Route) -> None:
        if unavailable:
            route.fulfill(status=503, body="")
        else:
            frontend = route.request.frame.evaluate("document.documentElement.dataset.frontendVersion")
            route.fulfill(json={"ok": True, "service": "bili_workspace", "frontend_version": frontend})

    with static_site() as base_url:
        page = task_browser.new_page()
        page.add_init_script(event_source_script)
        page.route("**/api/**", mock_api)
        page.route("**/healthz**", health)
        page.goto(f"{base_url}/#/tasks", wait_until="domcontentloaded")
        page.wait_for_selector('[data-task-id="task-admin-1"]')
        page.wait_for_selector('#browserVersionBadge[data-cache-match="true"]')
        original = page.evaluate_handle("""() => {
            const sources = window.__v070EventSources;
            return { source: sources[0], count: sources.length };
        }""")

        def assert_original_stream():
            assert original.evaluate("""({ source, count }) =>
                count === 1 && window.__v070EventSources.length === count &&
                window.__v070EventSources[0] === source && !source.closed
            """)

        assert_original_stream()
        unavailable = True
        page.evaluate("window.dispatchEvent(new Event('online'))")
        page.wait_for_selector('#browserVersionBadge[data-cache-match="unknown"]')
        assert_original_stream()
        unavailable = False
        page.wait_for_selector('#browserVersionBadge[data-cache-match="true"]')
        assert_original_stream()
        updated = {**task_items()[0], "display_title": "恢复后原连接推送"}
        original.evaluate(
            "({ source }, task) => source.emit('tasks', JSON.stringify({tasks: [task]}))",
            updated,
        )
        page.locator('[data-task-id="task-admin-1"]').get_by_text(updated["display_title"], exact=True).wait_for()
        page.close()


def test_task_stream_switches_modes_and_zero_lease_closes_it(task_browser: Browser, event_source_script) -> None:
    with static_site() as base_url:
        context = task_browser.new_context(viewport={"width": 1024, "height": 768})
        page = context.new_page()
        logged_in = True

        page.add_init_script(event_source_script)

        def route_api(route: Route) -> None:
            nonlocal logged_in
            path = urlparse(route.request.url).path
            if path == "/api/auth/logout":
                logged_in = False
                route.fulfill(
                    status=200,
                    content_type="application/json; charset=utf-8",
                    body=json.dumps(envelope({}), ensure_ascii=False),
                )
                return
            if path == "/api/auth/status" and not logged_in:
                route.fulfill(
                    status=200,
                    content_type="application/json; charset=utf-8",
                    body=json.dumps(
                        envelope(
                            {
                                "authenticated": False,
                                "required": True,
                                "setup_required": False,
                            }
                        ),
                        ensure_ascii=False,
                    ),
                )
                return
            mock_api(route)

        page.route("**/api/**", route_api)
        page.goto(f"{base_url}/index.html#/tasks", wait_until="domcontentloaded")
        page.wait_for_selector('#enhTaskStatus')

        for _ in range(10):
            page.evaluate("location.hash = '#/download'")
            page.wait_for_selector("#downloadForm")
            page.evaluate("location.hash = '#/tasks'")
            page.wait_for_selector('#enhTaskStatus')

        page.evaluate("location.hash = '#/dashboard'")
        page.wait_for_selector("#dashboardMetrics")
        counts = page.evaluate(
            """() => ({
              total: window.__v070EventSources.length,
              active: window.__v070EventSources.filter(source => !source.closed).length,
              urls: window.__v070EventSources.map(source => source.url),
              closed: window.__v070EventSources.map(source => source.closed),
            })"""
        )
        assert counts["total"] == 12
        assert counts["active"] == 1
        assert counts["urls"][:11] == ["/api/events"] * 11
        assert counts["urls"][-1] == "/api/events?view=summary"
        assert counts["closed"] == [True] * 11 + [False]

        page.evaluate("location.hash = '#/download'")
        page.wait_for_selector("#downloadForm")
        zero_lease = page.evaluate(
            """() => ({
              total: window.__v070EventSources.length,
              active: window.__v070EventSources.filter(source => !source.closed).length,
            })"""
        )
        assert zero_lease == {"total": 12, "active": 0}

        page.evaluate("location.hash = '#/dashboard'")
        page.wait_for_selector("#dashboardMetrics")
        assert page.evaluate(
            "window.__v070EventSources.filter(source => !source.closed).length"
        ) == 1

        page.click("#userMenuButton")
        page.click("[data-menu-logout]")
        page.wait_for_selector("#authForm")
        after_logout = page.evaluate(
            """() => ({
              total: window.__v070EventSources.length,
              active: window.__v070EventSources.filter(source => !source.closed).length,
              closed: window.__v070EventSources.map(source => source.closed),
            })"""
        )
        assert after_logout == {"total": 13, "active": 0, "closed": [True] * 13}
        context.close()


def test_task_event_replaces_only_the_changed_card(task_browser: Browser, event_source_script) -> None:
    first = {
        **task_items()[0],
        "id": "task-1",
        "status": "running",
        "phase": "downloading",
        "phase_label": "正在下载",
        "finished_at": None,
    }
    second = {
        **task_items()[0],
        "id": "task-2",
        "key": "BV1TASK00002",
        "bvid": "BV1TASK00002",
        "title": "未变化任务",
        "display_title": "未变化任务",
    }
    import_job = {
        "id": "import-partial",
        "uid": "123456",
        "creator_name": "测试 UP",
        "group_name": "未分组",
        "min_height": 1080,
        "status": "partial",
        "phase": "partial",
        "created_at": 1_700_000_000,
        "finished_at": 1_700_000_100,
        "discovered": 5,
        "processed": 5,
        "queued": 4,
        "failed_count": 1,
        "failures": [{"bvid": "BV1FAILED001", "title": "失败投稿", "message": "合成失败"}],
        "can_retry_failed": True,
    }
    import_actions: list[str] = []

    def route_api(route: Route) -> None:
        path = urlparse(route.request.url).path
        if path == "/api/bilibili/creator-imports" and route.request.method == "GET":
            route.fulfill(
                status=200,
                content_type="application/json; charset=utf-8",
                body=json.dumps(envelope({"items": [dict(import_job)]}), ensure_ascii=False),
            )
            return
        if path == "/api/bilibili/creator-imports/import-partial/retry-failed":
            import_actions.append("retry-failed")
            import_job.update(
                status="waiting",
                phase="waiting",
                can_retry_failed=False,
                failed_count=0,
                failures=[],
                finished_at=None,
            )
            route.fulfill(
                status=200,
                content_type="application/json; charset=utf-8",
                body=json.dumps(envelope(dict(import_job)), ensure_ascii=False),
            )
            return
        if path == "/api/tasks":
            route.fulfill(
                status=200,
                content_type="application/json; charset=utf-8",
                body=json.dumps(
                    envelope(
                        [first, second],
                        summary={"all": 2, "active": 1, "queued": 0, "running": 1, "failed": 0},
                        grouped=[],
                    ),
                    ensure_ascii=False,
                ),
            )
            return
        mock_api(route)

    with static_site() as base_url:
        page = task_browser.new_page(viewport={"width": 1024, "height": 768})
        page.add_init_script(event_source_script)
        page.route("**/api/**", route_api)
        page.goto(f"{base_url}/index.html#/tasks", wait_until="domcontentloaded")
        page.wait_for_selector('[data-task-id="task-2"]')
        page.wait_for_selector('[data-creator-import-job="import-partial"]')
        assert "全量入库作业" in page.locator(".creator-import-panel").inner_text()
        page.click('[data-creator-import-action="retry-failed"]')
        page.wait_for_function(
            "() => document.querySelector('[data-creator-import-job=\"import-partial\"]')?.textContent.includes('等待中')"
        )
        assert import_actions == ["retry-failed"]
        page.evaluate(
            """() => {
              window.__taskCardRefs = {
                first: document.querySelector('[data-task-id="task-1"]'),
                second: document.querySelector('[data-task-id="task-2"]'),
              };
            }"""
        )

        cancelling = {
            **first,
            "phase": "cancelling",
            "phase_label": "正在取消",
            "progress_message": "正在取消",
        }
        page.evaluate(
            "payload => window.__v070EventSources.at(-1).emit('tasks', JSON.stringify(payload))",
            {"tasks": [cancelling, second], "summary": {"all": 2, "active": 1, "running": 1}},
        )
        page.wait_for_function(
            "() => document.querySelector('[data-task-id=\"task-1\"]')?.textContent.includes('正在取消')"
        )
        cancelling_identity = page.evaluate(
            """() => ({
              firstChanged: document.querySelector('[data-task-id="task-1"]') !== window.__taskCardRefs.first,
              secondPreserved: document.querySelector('[data-task-id="task-2"]') === window.__taskCardRefs.second,
            })"""
        )
        assert cancelling_identity == {"firstChanged": True, "secondPreserved": True}
        page.evaluate(
            "window.__taskCardRefs.cancelling = document.querySelector('[data-task-id=\"task-1\"]')"
        )

        cancelled = {
            **cancelling,
            "status": "cancelled",
            "phase": "cancelled",
            "phase_label": "已取消",
            "finished_at": 1_700_000_200,
        }
        page.evaluate(
            "payload => window.__v070EventSources.at(-1).emit('tasks', JSON.stringify(payload))",
            {"tasks": [cancelled, second], "summary": {"all": 2, "active": 0, "running": 0}},
        )
        page.wait_for_function(
            "() => document.querySelector('[data-task-id=\"task-1\"]')?.textContent.includes('已取消')"
        )
        final_identity = page.evaluate(
            """() => ({
              firstChanged: document.querySelector('[data-task-id="task-1"]') !== window.__taskCardRefs.cancelling,
              secondPreserved: document.querySelector('[data-task-id="task-2"]') === window.__taskCardRefs.second,
            })"""
        )
        assert final_identity == {"firstChanged": True, "secondPreserved": True}
        page.close()


def test_creator_import_to_filtered_realtime_tasks(task_browser: Browser, event_source_script):
    jobs, queries, batches, polls = [], [], [], []
    library = {
        "owner_user_id": "admin-user", "owner_label": "管理员", "destination": "library",
        "status": "queued", "phase": "queued", "title": "投稿", "finished_at": None,
    }
    first = {**library, "id": "a", "bvid": "BV0000000001", "created_at": 1}
    second = {**library, "id": "b", "bvid": "BV0000000002", "created_at": 2}
    device = {**task_items()[0], "title": "投稿", "id": "d", "export_created_at": 3}
    items = [first, second, device]

    def route_api(route):
        parsed = urlparse(route.request.url)
        path = parsed.path
        if path == "/api/bilibili/creators/resolve":
            result = envelope({
                "state": "ready", "creator": {"uid": "123456", "name": "UP"},
                "submissions": {"uid": "123456", "page": 1, "pages": 1, "total": 2,
                                "items": [first, second], "order": "pubdate"},
            })
        elif path == "/api/bilibili/creator-imports":
            if route.request.method == "POST":
                jobs.append({"uid": route.request.post_data_json["uid"], "id": "job",
                             "status": "enqueuing", "phase": "enqueuing", "discovered": 2})
                result = envelope({"job": jobs[0], "created": True})
            else:
                polls.append(True)
                result = envelope({"items": jobs})
        elif path == "/api/tasks":
            queries.append(parsed.query)
            query = parse_qs(parsed.query)
            rows = items if query.get("direction") == ["asc"] else items[::-1]
            result = envelope(rows, summary={"all": len(rows)})
        elif path == "/api/enhancements/tasks/batch":
            batches.append(route.request.post_data_json)
            result = envelope({"items": [{"id": "a"}], "errors": {}})
        else:
            return mock_api(route)
        route.fulfill(json=result)

    with static_site() as base_url:
        page = task_browser.new_page(viewport={"width": 1200, "height": 800})
        page.add_init_script(event_source_script)
        page.clock.install()
        page.route("**/api/**", route_api)
        page.goto(f"{base_url}/#/search", wait_until="domcontentloaded")
        page.wait_for_selector("#enhSearchQuery")
        assert not polls
        page.click('[data-search-discovery-mode="creator"]')
        page.fill("[data-creator-input]", "123456")
        page.click("[data-creator-start]")
        page.click("[data-creator-import-start]:enabled")
        page.click("[data-confirm-accept]")
        page.wait_for_selector('[data-creator-import-job="job"]')
        assert jobs[0]["uid"] == "123456"
        page.evaluate("location.hash = '#/tasks'")
        page.wait_for_selector('[data-task-id="a"]')
        page.wait_for_selector('[data-creator-import-job="job"]')
        page.fill("#enhTaskQuery", "投稿")
        page.press("#enhTaskQuery", "Enter")
        page.wait_for_selector('[data-task-id="a"]')
        page.check('[data-task-select="a"]')
        page.check('[data-task-select="b"]')
        page.evaluate("window.cardA = document.querySelector('[data-task-id=a]')")
        page.select_option("#enhTaskDirection", "asc")
        page.wait_for_function("document.querySelector('[data-task-id]')?.dataset.taskId === 'a'")
        assert page.evaluate("window.cardA === document.querySelector('[data-task-id=a]')")
        assert page.is_checked('[data-task-select="a"]')
        assert len(queries) == 3
        assert parse_qs(queries[-1]) == {"q": ["投稿"], "direction": ["asc"]}
        assert page.evaluate("window.__v070EventSources.at(-1).url") == "/api/events?" + queries[-1]
        first.update(status="success", phase="completed", finished_at=10)
        second.update(status="skipped", phase="skipped", finished_at=11)
        device.update(export_available=False, export_state="downloaded")
        emit = """rows => window.__v070EventSources.at(-1).emit('tasks',
                    JSON.stringify({tasks: rows, summary: {all: rows.length, queued: 0}}))"""
        page.evaluate(emit, items)
        assert "已完成" in page.inner_text('[data-task-id="a"]')
        assert "已跳过" in page.inner_text('[data-task-id="b"]')
        assert not page.locator('[href="/api/exports/d/download"]').count()
        assert "已选择 2" in page.inner_text("#enhTaskSummary")
        page.check("#enhTaskGroupByUser")
        assert page.locator(".enh-task-user-group").count() == 2
        page.uncheck("#enhTaskGroupByUser")
        assert not page.locator(".enh-task-user-group").count()
        assert page.is_checked('[data-task-select="b"]')
        page.evaluate("window.__v070EventSources.at(-1).onerror()")
        assert "重连" in page.inner_text("#enhTaskSummary")
        page.evaluate("window.__v070EventSources.at(-1).emit('open')")
        assert page.evaluate("window.__v070EventSources.length") == len(queries) == 3
        page.click('[data-enh-task-batch="delete"]')
        page.wait_for_selector("[data-confirm-accept]")
        items[1] = {**second, "id": "new"}
        page.evaluate(emit, items)
        page.click("[data-confirm-accept]")
        page.wait_for_function("document.querySelector('#enhTaskSummary')?.textContent.includes('已选择 0')")
        assert batches[0]["task_ids"] == ["a"]
        assert batches[0]["expected"] == {"a": {"status": "success", "finished_at": 10}}
        page.evaluate("location.hash = '#/dashboard'")
        page.wait_for_selector("#dashboardMetrics")
        active = "window.__v070EventSources.filter(s => !s.closed).map(s => s.url)"
        assert page.evaluate(active) == ["/api/events?view=summary"]
        page.evaluate("location.hash = '#/download'")
        page.wait_for_selector("#downloadForm")
        before = len(polls)
        page.clock.fast_forward(16000)
        assert page.evaluate(active) == [] and len(polls) == before
        page.close()
