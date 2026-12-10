"""The eval harness itself: scenarios run cleanly, and every hard check really catches
the problem it's named after (a check that always passes is worse than none)."""

import asyncio
import copy
from datetime import timedelta

import pytest

pytest.importorskip("openai")

from app.models import Leg  # noqa: E402
from evals import checks  # noqa: E402
from evals.checks import REGISTRY  # noqa: E402
from evals.run import build_ctx, compare, load_scenarios, run_scenario  # noqa: E402

SCENARIOS = load_scenarios()


def _ctx(name: str = "couple_one_day"):
    sc = next(s for s in SCENARIOS if s["name"] == name)
    return asyncio.run(build_ctx(copy.deepcopy(sc), "offline"))


def _hard(name):
    return next(c.fn for c in REGISTRY if c.name == name)


@pytest.fixture(scope="module")
def good():
    return _ctx()


def fresh(good):
    return copy.deepcopy(good)


@pytest.mark.parametrize("sc", SCENARIOS, ids=lambda s: s["name"])
def test_scenario_passes_hard_rules(sc):
    """Fails CI if a plan breaks a hard rule, except scenarios marked known_issue."""
    r = asyncio.run(run_scenario(copy.deepcopy(sc), "offline"))
    fails = {k: v for k, v in r["hard"].items() if v}
    if sc.get("known_issue") and fails:
        pytest.xfail(sc["known_issue"])
    assert not fails, fails


def test_good_plan_passes_every_hard_check(good):
    for c in REGISTRY:
        if c.kind == "hard":
            assert c.fn(good) == [], c.name


def test_catches_vetoed_stop(good):
    ctx = fresh(good)
    ctx.req.members[1].veto = "no cafes"
    ctx.itin.days[0].stops[0].candidate.tags = {"cafes"}
    assert _hard("vetoes_respected")(ctx)


def test_veto_matches_whole_words_and_synonyms(good):
    ctx = fresh(good)
    food = next(s for s in ctx.stops if s.candidate.kind == "food").candidate
    ctx.req.members[1].veto = "no seafood"
    food.tags = {"food"}
    assert not _hard("vetoes_respected")(ctx)  # 'food' inside 'seafood' is not a veto on food
    food.kind, food.tags = "nightlife", {"nightlife"}
    ctx.req.members[1].veto = "no bars"
    assert _hard("vetoes_respected")(ctx)


def test_catches_over_budget(good):
    ctx = fresh(good)
    ctx.itin.total_cost_per_person_usd = ctx.itin.budget_per_person_usd + 5
    assert _hard("within_budget")(ctx)


def test_catches_costs_that_dont_add_up(good):
    ctx = fresh(good)
    ctx.stops[0].candidate.cost_per_person_usd += 10
    ctx.stops[0].candidate.price_known = True
    assert _hard("within_budget")(ctx)


def test_catches_closed_stop(good):
    ctx = fresh(good)
    s = next(s for s in ctx.stops if s.candidate.open_periods)
    s.start = s.start.replace(hour=4)
    s.end = s.start + timedelta(hours=1)
    assert _hard("open_during_visit")(ctx)


def test_catches_long_ride(good):
    ctx = fresh(good)
    ctx.stops[0].leg_in = Leg(from_name="Start", to_name="X", duration_min=ctx.req.max_travel_min + 30)
    assert _hard("travel_limit")(ctx)


def test_catches_overlap(good):
    ctx = fresh(good)
    a, b = ctx.itin.days[0].stops[:2]
    b.start = a.start + timedelta(minutes=10)
    assert _hard("schedule_consistent")(ctx)


def test_catches_repeat(good):
    ctx = fresh(good)
    ctx.itin.days[0].stops.append(copy.deepcopy(ctx.itin.days[0].stops[0]))
    assert _hard("no_repeats")(ctx)


def test_catches_silently_dropped_save(good):
    ctx = fresh(good)
    lost = copy.deepcopy(ctx.stops[0].candidate)
    lost.id, lost.name = "fake-lost", "Lost Place"
    ctx.saved = [lost]
    assert _hard("saves_planned_or_explained")(ctx)
    ctx.itin.warnings.append("Couldn't fit these saved places: Lost Place.")
    assert not _hard("saves_planned_or_explained")(ctx)


def test_catches_invented_number(good):
    ctx = fresh(good)
    ctx.itin.narrative += " Entry is $87."
    assert _hard("narrative_grounded")(ctx)


def test_soft_regression_respects_direction_and_tolerance():
    base = {"scenarios": {"s": {"interest_coverage_min": 0.8, "travel_share": 0.2, "budget_used": 0.5}}}
    r = {"name": "s", "notes": [], "soft": {"interest_coverage_min": 0.78, "travel_share": 0.2, "budget_used": 0.9}}
    assert compare([r], base) == []  # within tolerance; budget_used is info-only
    r["soft"]["interest_coverage_min"] = 0.6
    r["soft"]["travel_share"] = 0.3
    assert len(compare([r], base)) == 2


def test_every_check_has_a_unique_name():
    names = [c.name for c in checks.REGISTRY]
    assert len(names) == len(set(names))


# --------------------------------------------------------------------------- #
# Social import eval scoring (the eval itself runs live; its scoring is tested here)
# --------------------------------------------------------------------------- #
from evals.imports import score_case  # noqa: E402


def test_import_score_right_branch_and_alias():
    exp = [
        {"name": "Joe's Pizza", "address_contains": "Carmine"},
        {"name": "The Metropolitan Museum of Art", "aliases": ["The Met"]},
    ]
    s = score_case(
        exp,
        ["Joe's Pizza", "The Met"],
        [("Joe's Pizza", "7 Carmine St, New York, NY"), ("The Metropolitan Museum of Art", "1000 5th Ave")],
    )
    assert s["ok"] and s["saved_right"] == 2 and not s["wrong_saves"]


def test_import_score_wrong_branch_and_wrong_save():
    exp = [{"name": "Joe's Pizza", "address_contains": "Carmine"}]
    s = score_case(
        exp,
        ["Joe's Pizza", "Aritzia"],
        [("Joe's Pizza", "1435 Broadway, New York, NY"), ("Aritzia", "524 Broadway, New York, NY")],
    )
    assert not s["ok"] and s["missed"] == ["Joe's Pizza"] and s["wrong_saves"] == ["Aritzia"]


def test_import_score_no_place_post():
    assert score_case([], [], [])["ok"]
    assert not score_case([], ["Red's Eats"], [("Red's Eats", "Wiscasset, ME")])["ok"]


def test_import_places_combines_links_caption_and_images(monkeypatch):
    from app.intake import links, screenshot, social
    from app.intake.text import ExtractedPlace, ImportText

    async def fetch(url):
        return ImportText(text="Nom Wah", source="TikTok caption", url=url)

    async def extract(item):
        return [ExtractedPlace(name=item.text, source=item.source)]

    async def images(blobs, extra_text=""):
        return [ExtractedPlace(name="From image", source="Screenshot")]

    async def verify(extracted):
        return [screenshot.VerifiedPlace(extracted=e, verified=False) for e in extracted]

    monkeypatch.setattr(links, "fetch_link_text", fetch)
    monkeypatch.setattr(social, "extract_from_text", extract)
    monkeypatch.setattr(screenshot, "extract_from_images", images)
    monkeypatch.setattr(screenshot, "verify_all", verify)
    extracted, verified, notices = asyncio.run(
        social.import_places("https://www.tiktok.com/@a/video/1 Katz's", [b"img"])
    )
    assert [e.name for e in extracted] == ["Nom Wah", "Katz's", "From image"]
    assert len(verified) == 3 and notices == []


def test_same_trip_gives_same_plan_on_every_server():
    """Plans must not depend on Python's per-process hash seed (sets of strings iterate differently)."""
    import json
    import os
    import subprocess
    import sys

    code = (
        "import asyncio,json,logging; logging.disable(50)\n"
        "from evals.run import load_scenarios, run_scenario\n"
        "sc = load_scenarios(['long_trip_variety', 'big_group_fairness'])\n"
        "print(json.dumps([asyncio.run(run_scenario(s, 'offline')).get('plan') for s in sc]))"
    )
    outs = set()
    for seed in ("1", "2", "3"):
        env = {**os.environ, "PYTHONHASHSEED": seed}
        out = subprocess.run(
            [sys.executable, "-c", code],
            env=env,
            capture_output=True,
            text=True,
            check=True,
            cwd=os.path.dirname(os.path.dirname(__file__)),
        ).stdout
        outs.add(json.dumps(json.loads(out)))
    assert len(outs) == 1


def test_alias_belongs_to_the_expect_before_it():
    from evals.imports import parse_expected

    got = parse_expected(
        [
            ("expect", "Deluxe Green Bo @ Bayard"),
            ("expect", "Shanghai 21 @ Mott"),
            ("alias", "Shangai 21"),
            ("expect", "Mimi Cheng's"),
        ]
    )
    assert got == [
        {"name": "Deluxe Green Bo", "address_contains": "Bayard"},
        {"name": "Shanghai 21", "address_contains": "Mott", "aliases": ["Shangai 21"]},
        {"name": "Mimi Cheng's"},
    ]
    assert parse_expected([("expect", "none")]) == []
    assert isinstance(parse_expected([("alias", "x")]), str)
    assert isinstance(parse_expected([("expect", "none"), ("expect", "Katz's")]), str)
    assert isinstance(parse_expected([]), str)


def test_also_ok_places_are_not_wrong_saves():
    from evals.imports import score_case

    s = score_case(
        [{"name": "Zaab Zaab"}],
        ["Zaab Zaab", "Tangram"],
        [("Zaab Zaab", ""), ("Tangram", "")],
        also_ok=[{"name": "Tangram"}],
    )
    assert s["ok"] and s["wrong_saves"] == []
