import pytest

pytest.importorskip("httpx")
pytest.importorskip("pydantic_settings")

from app.intake import links  # noqa: E402
from app.tools.places import in_nyc  # noqa: E402


@pytest.mark.parametrize(
    "url,expected",
    [
        ("https://www.youtube.com/watch?v=dQw4w9WgXcQ", "dQw4w9WgXcQ"),
        ("https://youtu.be/dQw4w9WgXcQ?si=abc", "dQw4w9WgXcQ"),
        ("https://www.youtube.com/shorts/abc123XYZ", "abc123XYZ"),
        ("https://www.youtube.com/channel/xyz", None),
    ],
)
def test_youtube_id(url, expected):
    assert links.youtube_id(url) == expected


def test_platform_detection():
    assert links.platform("https://www.tiktok.com/@nyc/video/123") == "tiktok"
    assert links.platform("https://vm.tiktok.com/ZM123/") == "tiktok"
    assert links.platform("https://www.instagram.com/p/abc/") == "instagram"
    assert links.platform("https://example.com") == "other"


def test_split_links_keeps_caption_text():
    urls, rest = links.split_links("best dumplings ever https://www.tiktok.com/@a/video/1 at Joe's Shanghai")
    assert urls == ["https://www.tiktok.com/@a/video/1"]
    assert "Joe's Shanghai" in rest


def test_nyc_bounds():
    assert in_nyc(40.7033, -73.9881)  # DUMBO
    assert in_nyc(40.6437, -74.0736)  # St. George, Staten Island
    assert not in_nyc(40.7178, -74.0431)  # Jersey City
    assert not in_nyc(41.5048, -73.9696)  # Beacon
    assert not in_nyc(40.7440, -74.0324)  # Hoboken
    assert in_nyc(40.7127, -74.0134, "200 Liberty St, New York, NY 10281, USA")
    assert not in_nyc(40.6000, -74.2000, "Carteret, NJ 07008, USA")
