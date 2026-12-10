from datetime import UTC, datetime, timedelta

import pytest

pytest.importorskip("httpx")
pytest.importorskip("pydantic_settings")

from app.tools import routes  # noqa: E402

ROUTE = {
    "duration": "1500s",
    "legs": [
        {
            "steps": [
                {"travelMode": "WALK", "staticDuration": "180s"},
                {"travelMode": "WALK", "staticDuration": "60s"},
                {
                    "travelMode": "TRANSIT",
                    "staticDuration": "960s",
                    "transitDetails": {
                        "stopDetails": {
                            "departureStop": {"name": "116 St-Columbia University"},
                            "arrivalStop": {"name": "Chambers St"},
                        },
                        "transitLine": {
                            "nameShort": "1",
                            "color": "#ee352e",
                            "textColor": "#ffffff",
                            "vehicle": {"type": "SUBWAY"},
                            "agencies": [{"name": "MTA New York City Transit"}],
                        },
                        "stopCount": 14,
                        "headsign": "South Ferry",
                    },
                },
                {"travelMode": "WALK", "staticDuration": "300s"},
            ]
        }
    ],
}


def test_naive_time_is_treated_as_new_york():
    future = datetime.now() + timedelta(days=30)
    out = routes.to_utc_rfc3339(future.replace(hour=17, minute=30, second=0, microsecond=0))
    assert out.endswith("Z") and out[11:16] in {"21:30", "22:30"}


def test_past_time_moves_to_future():
    out = routes.to_utc_rfc3339(datetime(2020, 1, 1, tzinfo=UTC))
    assert out > datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def test_parse_leg_steps_lines_and_walk_merge():
    leg = routes.parse_leg(ROUTE, "Start", "DUMBO", "leg.x")
    assert leg.duration_min == 25
    assert [s.mode for s in leg.steps] == ["WALK", "SUBWAY", "WALK"]
    assert leg.steps[0].minutes == 4  # two walking steps merged
    sub = leg.steps[1]
    assert sub.line.name == "1" and sub.line.color == "#ee352e" and sub.stops == 14
    assert not leg.out_of_scope


def test_out_of_scope_transit_is_flagged():
    path = {
        "duration": "900s",
        "legs": [
            {
                "steps": [
                    {
                        "staticDuration": "900s",
                        "transitDetails": {
                            "transitLine": {
                                "name": "PATH",
                                "vehicle": {"type": "SUBWAY"},
                                "agencies": [{"name": "Port Authority Trans-Hudson"}],
                            }
                        },
                    }
                ]
            }
        ],
    }
    assert routes.parse_leg(path, "A", "B", "k").out_of_scope


def test_walking_only_leg_is_free():
    walk = {"duration": "600s", "legs": [{"steps": [{"travelMode": "WALK", "staticDuration": "600s"}]}]}
    assert routes.parse_leg(walk, "A", "B", "k").fare_usd == 0.0
