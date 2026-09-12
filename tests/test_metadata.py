from pathlib import Path

import httpx
import pytest

from app.metadata import VIEW_URL, fetch_video_metadata, safe_cover_url
from app.urls import Target


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("http://i1.hdslb.com/bfs/archive/cover.jpg", "https://i1.hdslb.com/bfs/archive/cover.jpg"),
        ("HTTP://i1.hdslb.com/cover.jpg", "https://i1.hdslb.com/cover.jpg"),
        ("//i1.hdslb.com/cover.jpg", "https://i1.hdslb.com/cover.jpg"),
        ("https://i1.hdslb.com/cover.jpg", "https://i1.hdslb.com/cover.jpg"),
        ("http://biliimg.com/cover.jpg?size=small", "https://biliimg.com/cover.jpg?size=small"),
        ("http://static.bilibili.com:443/cover.jpg", "https://static.bilibili.com:443/cover.jpg"),
    ],
)
def test_safe_cover_url_normalizes_trusted_images(value: str, expected: str) -> None:
    assert safe_cover_url(value) == expected


@pytest.mark.parametrize("scheme", ["http", "https"])
@pytest.mark.parametrize(
    "authority",
    [
        "example.com",
        "i1.hdslb.com.example.com",
        "fakehdslb.com",
        "user:password@i1.hdslb.com",
        "i1.hdslb.com:80",
        "i1.hdslb.com:8080",
        "i1.hdslb.com:invalid",
    ],
)
def test_safe_cover_url_rejects_unsafe_authorities(scheme: str, authority: str) -> None:
    assert safe_cover_url(f"{scheme}://{authority}/cover.jpg") == ""


@pytest.mark.parametrize("value", ["", "/cover.jpg", "ftp://i1.hdslb.com/cover.jpg", "http://[invalid/cover.jpg"])
def test_safe_cover_url_rejects_invalid_urls(value: str) -> None:
    assert safe_cover_url(value) == ""


def test_fetch_video_metadata_preserves_cover_from_http_api_response(tmp_path: Path) -> None:
    target = Target(key="BV1TEST00001", bvid="BV1TEST00001", url="https://www.bilibili.com/video/BV1TEST00001")

    def respond(request: httpx.Request) -> httpx.Response:
        assert str(request.url.copy_with(query=None)) == VIEW_URL
        assert request.url.params["bvid"] == target.bvid
        return httpx.Response(
            200,
            json={
                "code": 0,
                "data": {
                    "title": "测试作品",
                    "pic": "http://i1.hdslb.com/bfs/archive/cover.jpg",
                    "owner": {"name": "测试 UP 主"},
                },
            },
        )

    with httpx.Client(transport=httpx.MockTransport(respond), trust_env=False) as client:
        metadata = fetch_video_metadata(target, tmp_path, client=client)

    assert metadata["cover"] == "https://i1.hdslb.com/bfs/archive/cover.jpg"
    assert metadata["bvid"] == target.bvid
    assert metadata["title"] == "测试作品"
    assert metadata["author"] == "测试 UP 主"
