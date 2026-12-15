from __future__ import annotations

import json
import os
from urllib.parse import parse_qs, urlparse

import pytest

pytest.importorskip("playwright.sync_api")
from playwright.sync_api import Browser, Route, expect, sync_playwright  # noqa: E402

from tests.test_playwright_layout import envelope, mock_api, static_site

RUN_LAYOUT = os.getenv("BILI_RUN_PLAYWRIGHT") == "1"
pytestmark = [
    pytest.mark.playwright,
    pytest.mark.skipif(
        not RUN_LAYOUT,
        reason="set BILI_RUN_PLAYWRIGHT=1 to run Chromium Library checks",
    ),
]


@pytest.fixture(scope="module")
def library_browser() -> Browser:
    with sync_playwright() as playwright:
        executable_path = os.getenv("BILI_PLAYWRIGHT_CHROMIUM") or None
        instance = playwright.chromium.launch(
            headless=True,
            executable_path=executable_path,
            args=["--no-sandbox"],
        )
        yield instance
        instance.close()


def library_item() -> dict:
    return {
        "id": "media-1",
        "source_key": "BV1LIBRARY01",
        "bvid": "BV1LIBRARY01",
        "title": "作品库迁移测试",
        "author": "测试UP",
        "cover": "",
        "group_id": "group-a",
        "group_name": "分组 A",
        "total_size": 1024,
        "selected_quality": "1080P",
        "selected_codec": "AVC",
        "duration_text": "01:23",
        "watch_position": 0,
        "watch_duration": 83,
        "primary_file_id": "file-1",
        "tags": [],
    }


def test_compatible_copy_can_retry_and_play_without_duplicate_submission(library_browser):
    item = library_item()
    requests = []
    complete = False
    original = {"id": "file-1", "filename": "original.mkv", "kind": "media", "size": 10, "is_primary": True}
    compatible = {"id": "compatible-1", "filename": "browser.mp4", "kind": "compatible", "size": 8}

    def route_api(route):
        nonlocal complete
        path = urlparse(route.request.url).path
        if path == "/api/enhancements/library":
            payload = envelope({"items": [item], "page": 1, "pages": 1, "total": 1})
        elif path == "/api/library/media-1":
            payload = envelope({**item, "files": [original, compatible] if complete else [original]})
        elif path == "/api/library/media-1/compatible":
            requests.append(route.request.post_data_json)
            payload = envelope({"id": "job-1", "status": "failed", "error": "synthetic conversion failure"} if len(requests) == 1 else {"id": "job-2", "status": "queued"})
        elif path == "/api/transcodes/job-2":
            complete = True
            payload = envelope({"id": "job-2", "status": "success", "output_file_id": "compatible-1"})
        elif path.startswith("/api/media/"):
            route.fulfill(status=204, body="")
            return
        else:
            mock_api(route)
            return
        route.fulfill(status=200, content_type="application/json", body=json.dumps(payload))

    with static_site() as base_url:
        page = library_browser.new_page()
        try:
            page.route("**/api/**", route_api)
            page.goto(f"{base_url}/#/library", wait_until="domcontentloaded")
            page.locator('[data-library-open="media-1"]').first.click()
            button = page.locator("#enhGenerateCompatible")
            button.click()
            expect(page.locator("#enhCompatibleStatus")).to_contain_text("synthetic conversion failure")
            expect(button).to_be_enabled()
            button.evaluate("node => { node.click(); node.click(); }")
            expect(button).to_be_disabled()
            expect(page.locator('[data-enh-play-file="compatible-1"]')).to_be_visible()
            assert requests == [{"file_id": "file-1"}, {"file_id": "file-1"}]
            page.locator('[data-enh-play-file="compatible-1"]').click()
            expect(page.locator("#enhMediaPlayer")).to_have_attribute("src", "/api/media/compatible-1/stream")
            expect(page.locator('[data-enh-play-file="file-1"]')).to_be_visible()
            expect(button).to_be_disabled()
        finally:
            page.close()


def test_library_cross_page_selection_enforces_limit_before_batch_submission(library_browser):
    submissions = []

    def route_api(route):
        parsed = urlparse(route.request.url)
        if parsed.path == "/api/enhancements/library":
            number = int(parse_qs(parsed.query).get("page", ["1"])[0])
            items = [{**library_item(), "id": f"media-{n}", "source_key": f"source-{n}"} for n in range((number - 1) * 36, number * 36)]
            payload = envelope({"items": items, "page": number, "pages": 3, "total": 108})
        elif parsed.path == "/api/enhancements/library/items":
            submissions.append(route.request.post_data_json["media_ids"])
            payload = envelope([])
        else:
            mock_api(route)
            return
        route.fulfill(status=200, content_type="application/json", body=json.dumps(payload))

    with static_site() as base_url:
        page = library_browser.new_page()
        try:
            page.route("**/api/**", route_api)
            page.goto(f"{base_url}/#/library", wait_until="domcontentloaded")
            for number in (1, 2):
                if number > 1:
                    page.locator(f'[data-library-page="{number}"]').first.click()
                expect(page.locator(f'[data-library-select="media-{(number - 1) * 36}"]')).to_be_visible()
                page.locator("#enhLibrarySelectVisible").click()
            page.locator('[data-library-page="3"]').first.click()
            expect(page.locator('[data-library-select="media-72"]')).to_be_visible()
            page.locator("#enhLibrarySelectVisible").click()
            expect(page.locator("#enhLibrarySummary")).to_contain_text("已选择 72 / 100")
            for number in range(72, 100):
                page.locator(f'[data-library-select="media-{number}"]').check()
            page.locator('[data-library-select="media-100"]').click()
            expect(page.locator('[data-library-select="media-100"]')).not_to_be_checked()
            page.locator("#enhLibraryDownload").click()
            expect(page.locator("#enhLibrarySummary")).to_contain_text("已选择 100 / 100")
            assert len(submissions) == 1 and len(submissions[0]) == 100
        finally:
            page.close()


def test_closing_player_stops_transcode_polling_and_preserves_new_dialog(library_browser):
    poll_count = 0
    items = [library_item(), {**library_item(), "id": "media-2", "title": "第二个作品"}]

    def route_api(route):
        nonlocal poll_count
        path = urlparse(route.request.url).path
        if path == "/api/enhancements/library":
            payload = envelope({"items": items, "page": 1, "pages": 1, "total": 2})
        elif path in {"/api/library/media-1", "/api/library/media-2"}:
            item = items[0] if path.endswith("media-1") else items[1]
            payload = envelope({**item, "files": [{"id": "file-1", "filename": "original.mkv", "kind": "media", "size": 10, "is_primary": True}]})
        elif path == "/api/library/media-1/compatible":
            payload = envelope({"id": "job-1", "status": "queued"})
        elif path == "/api/transcodes/job-1":
            poll_count += 1
            payload = envelope({"id": "job-1", "status": "running", "progress_message": "测试任务运行中"})
        elif path.startswith("/api/media/"):
            route.fulfill(status=204, body="")
            return
        else:
            mock_api(route)
            return
        route.fulfill(status=200, content_type="application/json", body=json.dumps(payload))

    with static_site() as base_url:
        page = library_browser.new_page()
        try:
            page.clock.install()
            page.route("**/api/**", route_api)
            page.goto(f"{base_url}/#/library", wait_until="domcontentloaded")
            page.locator('[data-library-open="media-1"]').first.click()
            page.locator("#enhGenerateCompatible").click()
            expect(page.locator("#enhCompatibleStatus")).to_contain_text("等待生成")
            page.clock.fast_forward(2000)
            expect(page.locator("#enhCompatibleStatus")).to_have_text("测试任务运行中")
            page.locator('.modal .close-button').click()
            page.locator('[data-library-open="media-2"]').first.click()
            expect(page.locator('.modal-head h2')).to_have_text("第二个作品")
            page.clock.fast_forward(10000)
            assert poll_count == 1
            expect(page.locator("#enhGenerateCompatible")).to_be_enabled()
            expect(page.locator("#enhCompatibleStatus")).not_to_contain_text("测试任务运行中")
        finally:
            page.close()


def test_dashboard_card_opens_exact_library_item_outside_current_page(
    library_browser: Browser,
) -> None:
    item = library_item()
    detail_calls = 0

    def route_api(route: Route) -> None:
        nonlocal detail_calls
        path = urlparse(route.request.url).path
        if path == "/api/library/summary":
            payload = envelope({"media_count": 1, "total_size": 1024})
        elif path == "/api/library":
            payload = envelope({"items": [dict(item)], "page": 1, "pages": 1, "total": 1})
        elif path == "/api/enhancements/library":
            # The requested item deliberately is not present on the current library page.
            payload = envelope({"items": [], "page": 1, "pages": 1, "total": 0})
        elif path == "/api/enhancements/tags":
            payload = envelope({"items": []})
        elif path == "/api/library/media-1":
            detail_calls += 1
            payload = envelope(
                {
                    **item,
                    "source_url": "https://www.bilibili.com/video/BV1LIBRARY01",
                    "files": [
                        {
                            "id": "file-1",
                            "filename": "main.mp4",
                            "kind": "media",
                            "size": 1024,
                            "is_primary": True,
                            "watch_position": 0,
                        }
                    ],
                }
            )
        elif path == "/api/media/file-1/stream":
            route.fulfill(status=204, body="")
            return
        else:
            mock_api(route)
            return
        route.fulfill(
            status=200,
            content_type="application/json; charset=utf-8",
            body=json.dumps(payload, ensure_ascii=False),
        )

    with static_site() as base_url:
        page = library_browser.new_page(viewport={"width": 1024, "height": 768})
        page.route("**/api/**", route_api)
        page.goto(f"{base_url}/#/dashboard", wait_until="domcontentloaded")
        card = page.locator('[data-dashboard-media="media-1"]')
        card.wait_for()
        assert card.get_attribute("role") == "button"
        assert card.get_attribute("tabindex") == "0"

        card.click()
        page.wait_for_url("**/#/library")
        page.wait_for_selector("#enhMediaPlayer")
        assert detail_calls == 1
        assert page.locator('[data-library-id="media-1"]').count() == 0
        page.close()


def test_library_module_filters_moves_and_does_not_duplicate_actions(
    library_browser: Browser,
) -> None:
    calls: list[tuple[str, str, dict[str, list[str]]]] = []
    item = library_item()

    def route_api(route: Route) -> None:
        parsed = urlparse(route.request.url)
        path = parsed.path
        method = route.request.method
        query = parse_qs(parsed.query)
        calls.append((method, path, query))

        if path in {"/api/media/file-1/stream", "/api/media/file-2/stream"}:
            route.fulfill(status=204, body="")
            return
        if path == "/api/status":
            payload = envelope(
                {
                    "version": "0.7.0",
                    "server_mode": False,
                    "login_state": "valid",
                    "message": "测试登录有效",
                    "default_group": "分组 A",
                    "default_min_height": 1080,
                    "download_dir": "/downloads",
                    "temp_dir": "/tmp/exports",
                    "cache_dir": "/tmp/cache",
                    "library": {"media_count": 1, "total_size": 1024},
                    "group_records": [
                        {"id": "group-a", "display_name": "分组 A", "folder_key": "a", "media_count": 1, "task_count": 0},
                        {"id": "group-b", "display_name": "分组 B", "folder_key": "b", "media_count": 0, "task_count": 0},
                    ],
                }
            )
        elif path == "/api/groups":
            payload = envelope(
                {
                    "default_group": "分组 A",
                    "default_min_height": 1080,
                    "items": ["分组 A", "分组 B"],
                    "records": [
                        {"id": "group-a", "display_name": "分组 A", "folder_key": "a", "media_count": 1, "task_count": 0},
                        {"id": "group-b", "display_name": "分组 B", "folder_key": "b", "media_count": 0, "task_count": 0},
                    ],
                }
            )
        elif path == "/api/enhancements/tags" and method == "GET":
            payload = envelope(
                {
                    "items": [
                        {"name": "夯", "color": "#dc2626"},
                        {"name": "NPC", "color": "#64748b"},
                    ]
                }
            )
        elif path == "/api/enhancements/library" and method == "GET":
            payload = envelope(
                {
                    "items": [dict(item)],
                    "page": int(query.get("page", ["1"])[0]),
                    "pages": 1,
                    "total": 1,
                }
            )
        elif path == "/api/enhancements/library/items":
            payload = envelope([dict(item)])
        elif path == "/api/enhancements/tags" and method == "PUT":
            body = route.request.post_data_json
            item["tags"] = list(body.get("tags") or [])
            payload = envelope(
                {
                    "source_key": item["source_key"],
                    "tags": item["tags"],
                }
            )
        elif path == "/api/library/media-1/move":
            body = route.request.post_data_json
            item["group_id"] = body["group_id"]
            item["group_name"] = "分组 B" if body["group_id"] == "group-b" else "分组 A"
            payload = envelope(
                {
                    "group_id": item["group_id"],
                    "group_name": item["group_name"],
                }
            )
        elif path == "/api/library/media-1":
            payload = envelope(
                {
                    **item,
                    "source_url": "https://www.bilibili.com/video/BV1LIBRARY01",
                    "files": [
                        {
                            "id": "file-1",
                            "filename": "main.mp4",
                            "kind": "media",
                            "size": 1024,
                            "is_primary": True,
                            "watch_position": 12,
                        },
                        {
                            "id": "file-2",
                            "filename": "part-2.mp4",
                            "kind": "media",
                            "size": 2048,
                            "is_primary": False,
                            "watch_position": 0,
                        },
                    ],
                }
            )
        elif path == "/api/library/media-1/progress":
            payload = envelope({"saved": True})
        elif path == "/api/enhancements/library/delete":
            payload = envelope(
                {
                    "deleted": ["media-1"],
                    "errors": {},
                    "deleted_recorded": True,
                }
            )
        else:
            mock_api(route)
            return
        route.fulfill(
            status=200,
            content_type="application/json; charset=utf-8",
            body=json.dumps(payload, ensure_ascii=False),
        )

    with static_site() as base_url:
        page = library_browser.new_page(viewport={"width": 1024, "height": 768})
        page.add_init_script(
            """
            window.__nativeConfirmCalled = false;
            window.confirm = () => {
              window.__nativeConfirmCalled = true;
              return false;
            };
            """
        )
        page.route("**/api/**", route_api)
        page.goto(f"{base_url}/#/library", wait_until="domcontentloaded")
        page.wait_for_selector('[data-library-id="media-1"]')

        page.click('[data-library-tag-chip="__untagged__"]')
        page.wait_for_function(
            "() => document.querySelector('#enhLibrarySummary')?.textContent.includes('共 1 个作品')"
        )
        assert any(
            path == "/api/enhancements/library"
            and query.get("tag") == ["__untagged__"]
            for _, path, query in calls
        )

        page.click('[data-library-group-chip="group-b"]')
        page.wait_for_function(
            "() => document.querySelector('#enhLibrarySummary')?.textContent.includes('共 1 个作品')"
        )
        assert any(
            path == "/api/enhancements/library"
            and query.get("group_id") == ["group-b"]
            for _, path, query in calls
        )

        page.click('[data-library-move="media-1"]')
        page.wait_for_selector("#enhMoveMediaForm")
        page.select_option("#enhMoveMediaGroup", "group-b")
        page.click('#enhMoveMediaForm button[type="submit"]')
        page.wait_for_selector('[data-library-id="media-1"]')
        move_calls = [entry for entry in calls if entry[1] == "/api/library/media-1/move"]
        assert len(move_calls) == 1

        for _ in range(10):
            page.evaluate("location.hash = '#/dashboard'")
            page.wait_for_selector("#dashboardMetrics")
            page.evaluate("location.hash = '#/library'")
            page.wait_for_selector('[data-library-id="media-1"]')

        page.click('[data-library-id="media-1"] [data-tag-name="夯"]')
        page.wait_for_function(
            "() => document.querySelector('[data-library-id=\"media-1\"] [data-tag-name=\"夯\"]')?.getAttribute('aria-pressed') === 'true'"
        )
        tag_calls = [
            entry
            for entry in calls
            if entry[0] == "PUT" and entry[1] == "/api/enhancements/tags"
        ]
        assert len(tag_calls) == 1

        page.click('[data-library-open="media-1"]')
        page.wait_for_selector("#enhMediaPlayer")
        assert page.locator("#enhMoveCurrentMediaGroup").count() == 1
        assert page.locator('[data-enh-play-file="file-2"]').count() == 1
        assert page.evaluate("window.__nativeConfirmCalled") is False
        page.close()


def test_library_selection_and_tag_updates_preserve_card_nodes(
    library_browser: Browser,
) -> None:
    items = [
        library_item(),
        {
            **library_item(),
            "id": "media-2",
            "source_key": "BV1LIBRARY02",
            "bvid": "BV1LIBRARY02",
            "title": "作品库节点身份测试",
            "primary_file_id": "file-2",
        },
    ]
    tag_updates = 0

    def route_api(route: Route) -> None:
        nonlocal tag_updates
        path = urlparse(route.request.url).path
        method = route.request.method
        if path == "/api/enhancements/library" and method == "GET":
            payload = envelope({"items": [dict(item) for item in items], "page": 1, "pages": 1, "total": 2})
        elif path == "/api/enhancements/tags" and method == "GET":
            payload = envelope({"items": [{"name": "夯", "color": "#dc2626"}]})
        elif path == "/api/enhancements/tags" and method == "PUT":
            tag_updates += 1
            body = route.request.post_data_json
            item = next(value for value in items if value["source_key"] == body["source_key"])
            item["tags"] = list(body.get("tags") or [])
            payload = envelope({"source_key": item["source_key"], "tags": item["tags"]})
        else:
            mock_api(route)
            return
        route.fulfill(
            status=200,
            content_type="application/json; charset=utf-8",
            body=json.dumps(payload, ensure_ascii=False),
        )

    with static_site() as base_url:
        page = library_browser.new_page(viewport={"width": 1024, "height": 768})
        page.route("**/api/**", route_api)
        page.goto(f"{base_url}/#/library", wait_until="domcontentloaded")
        page.wait_for_selector('[data-library-id="media-2"]')
        page.evaluate(
            """() => {
              window.__libraryCardRefs = {
                first: document.querySelector('[data-library-id="media-1"]'),
                second: document.querySelector('[data-library-id="media-2"]'),
              };
            }"""
        )

        def card_identity() -> dict[str, bool]:
            return page.evaluate(
                """() => ({
                  first: document.querySelector('[data-library-id="media-1"]') === window.__libraryCardRefs.first,
                  second: document.querySelector('[data-library-id="media-2"]') === window.__libraryCardRefs.second,
                })"""
            )

        page.check('[data-library-select="media-1"]')
        assert card_identity() == {"first": True, "second": True}
        page.click("#enhLibrarySelectVisible")
        assert card_identity() == {"first": True, "second": True}
        page.click("#enhLibraryClear")
        assert card_identity() == {"first": True, "second": True}

        page.click('[data-library-id="media-1"] [data-tag-name="夯"]')
        page.wait_for_function(
            "() => document.querySelector('[data-library-id=\"media-1\"] [data-tag-name=\"夯\"]')?.getAttribute('aria-pressed') === 'true'"
        )
        assert tag_updates == 1
        assert card_identity() == {"first": True, "second": True}
        page.close()


def test_compatible_recovers_lost_post_poll_and_detail_across_pages(library_browser):
    item = library_item()
    files = [
        {"id": "file-1", "filename": "A.mkv", "kind": "media", "size": 10, "is_primary": True, "watch_position": 45},
        {"id": "file-2", "filename": "B.mp4", "kind": "media", "size": 12},
        {"id": "copy", "filename": "old.mp4", "kind": "compatible", "size": 8, "content_version": "legacy"},
    ]
    job = {"id": "job", "source_file_id": "file-1", "status": "running", "progress_message": "仍在转换 A"}
    posts, polls, saves = [], [], []
    active = []
    fail_refresh = False

    def route_api(route):
        nonlocal fail_refresh
        path = urlparse(route.request.url).path
        if path == "/api/enhancements/library":
            data = {"items": [item], "page": 1, "pages": 1, "total": 1}
        elif path == "/api/library/media-1":
            if fail_refresh:
                fail_refresh = False
                return route.abort("failed")
            data = {**item, "files": files, "active_transcodes": active}
        elif path.endswith("/compatible"):
            posts.append(route.request.post_data_json)
            active.append(job)
            return route.abort("failed")
        elif path == "/api/transcodes/job":
            polls.append(path)
            if len(polls) == 1:
                return route.fulfill(status=503, json={"ok": False, "error": "offline"})
            data = {**job, "status": "success", "output_file_id": "copy"}
            active.clear()
            files[-1].update(filename="fresh.mp4", size=4096, content_version="job")
            fail_refresh = True
        elif path.endswith("/progress"):
            saves.append(route.request.post_data_json)
            data = {}
        elif path.startswith("/api/media/"):
            return route.fulfill(status=204, body="")
        else:
            return mock_api(route)
        route.fulfill(json=envelope(data))

    with static_site() as base_url:
        first, second = library_browser.new_page(), library_browser.new_page()
        try:
            for page in (first, second):
                page.clock.install()
                page.clock.pause_at(page.evaluate("new Date(Date.now()+1000).toISOString()"))
                page.route("**/api/**", route_api)
                page.goto(f"{base_url}/#/library", wait_until="domcontentloaded")
            first.locator("[data-library-open]").first.click()
            first.locator("#enhGenerateCompatible").click()
            expect(first.locator("#enhCompatibleStatus")).to_have_text("仍在转换 A")
            second.locator("[data-library-open]").first.click()
            expect(second.locator("#enhGenerateCompatible")).to_be_disabled()
            expect(second.locator("#enhCompatibleStatus")).to_have_text("仍在转换 A")
            first.locator(".modal .close-button").click()
            second.locator('[data-enh-play-file="file-2"]').click()
            expect(second.locator("#enhGenerateCompatible")).to_be_enabled()
            player = second.locator("#enhMediaPlayer")
            # The 204 media stub has no decoder. Model a successful metadata event for B.
            position = player.evaluate("""p => {
                Object.defineProperties(p, {
                    duration: {value: 100}, currentTime: {value: 0, writable: true},
                    error: {value: null}, paused: {value: true}
                });
                p.dispatchEvent(new Event('loadedmetadata'));
                return p.currentTime;
            }""")
            assert position == 0
            with second.expect_response(lambda response: response.url.endswith("/progress")) as saved:
                player.evaluate("p => { p.currentTime = 12; p.dispatchEvent(new Event('pause')); }")
            assert saved.value.ok and saves[-1]["position_sec"] == 12
            second.clock.fast_forward(3000)
            assert not polls
            assert player.evaluate("p => p.currentTime") == 12
            second.locator(".modal .close-button").click()
            second.locator("[data-library-open]").first.click()
            status = second.locator("#enhCompatibleStatus")
            expect(status).to_have_text("仍在转换 A")
            second.clock.fast_forward(1600)
            expect(status).to_contain_text("自动恢复")
            expect(second.locator("#enhGenerateCompatible")).to_be_disabled()
            second.evaluate("window.dispatchEvent(new Event('online'))")
            expect(status).to_contain_text("恢复文件列表")
            second.clock.fast_forward(1600)
            expect(status).to_contain_text("已生成，请")
            expect(second.locator(".file-list")).to_contain_text("fresh.mp4")
            expect(second.locator('[data-enh-play-file="copy"]')).to_have_count(1)
            expect(second.locator("#enhMediaPlayer")).to_have_attribute("src", "/api/media/file-1/stream")
            second.locator('[data-enh-play-file="copy"]').click()
            expect(second.locator("#enhMediaPlayer")).to_have_attribute("src", "/api/media/copy/stream?v=job")
            assert posts == [{"file_id": "file-1"}] and len(polls) == 2
            assert saves and all(save["file_id"] == "file-2" and save["position_sec"] == 12 for save in saves)
        finally:
            first.close()
            second.close()
