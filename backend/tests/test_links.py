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


# ---- imported place -> kind (which itinerary slot it can fill) ---------------- #
from app.intake.screenshot import _kind_and_tags  # noqa: E402


def test_primary_type_wins_bar_that_serves_food():
    types = ["bar", "cocktail_bar", "irish_pub", "restaurant", "food", "point_of_interest"]
    kind, tags = _kind_and_tags(types, "irish_pub")
    assert kind == "nightlife" and "nightlife" in tags


def test_coffee_shop_is_cafe_not_food():
    assert _kind_and_tags(["coffee_shop", "cafe", "food", "store"])[0] == "cafe"
    assert _kind_and_tags(["coffee_shop", "cafe", "food"], "coffee_shop")[0] == "cafe"


def test_restaurant_kinds():
    assert _kind_and_tags(["ramen_restaurant", "restaurant", "food"], "ramen_restaurant")[0] == "food"
    assert _kind_and_tags(["museum", "point_of_interest"], "museum") == ("activity", {"museums"})


# ---- TikTok page parsing ------------------------------------------------------ #
import json as _json  # noqa: E402

from app.intake.links import parse_tiktok_page  # noqa: E402


def _page(item):
    data = {"__DEFAULT_SCOPE__": {"webapp.video-detail": {"itemInfo": {"itemStruct": item}}}}
    return f'<html><script id="__UNIVERSAL_DATA_FOR_REHYDRATION__" type="application/json">{_json.dumps(data)}</script></html>'


def test_tiktok_caption_and_tagged_location():
    html = _page(
        {
            "desc": "Joe's Pizza in Ridgewood 🍕 #joespizza",
            "poi": {"name": "Joe's Pizza Ridgewood", "address": "66-53 Forest Ave, Ridgewood, NY 11385"},
        }
    )
    assert parse_tiktok_page(html) == (
        "Joe's Pizza in Ridgewood 🍕 #joespizza\nTagged location: Joe's Pizza Ridgewood, 66-53 Forest Ave, Ridgewood, NY 11385"
    )


def test_tiktok_caption_without_location():
    assert parse_tiktok_page(_page({"desc": "best bagels in nyc"})) == "best bagels in nyc"


def test_tiktok_blocked_or_changed_page_gives_empty():
    assert parse_tiktok_page("<html>captcha</html>") == ""
    assert parse_tiktok_page('<script id="__UNIVERSAL_DATA_FOR_REHYDRATION__">{not json</script>') == ""
    assert parse_tiktok_page(_page({})) == ""
