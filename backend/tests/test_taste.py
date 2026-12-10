from app import taste
from app.models import Candidate, Member, Swipe, TripRequest
from app.scoring import score_candidate
from app.tools import places


def food(name, cuisine, usd=30, score=1.0):
    return Candidate(
        id=name, name=name, kind="food", tags={"food"}, cuisine=cuisine, cost_per_person_usd=usd, score=score
    )


def vote(member, c, action):
    return Swipe(member=member, item_id=c.id, kind="place", action=action, features=taste.features(c))


REQ = TripRequest(
    start_location="Columbia",
    start_date="2026-12-12",
    members=[Member(name="Ana", budget_cap_usd=80), Member(name="Ben", budget_cap_usd=80)],
)


def test_a_like_lifts_similar_places_and_a_skip_lowers_them():
    learned = taste.learn(
        [vote("Ana", food("Ramen A", "japanese", 15), "like"), vote("Ana", food("Pizza A", "pizza", 60), "dislike")]
    )
    s = {
        c.name: score_candidate(c, REQ, {}, set(), learned)
        for c in (food("Sushi B", "japanese", 15), food("Thai B", "thai", 30), food("Pizza B", "pizza", 60))
    }
    assert s["Sushi B"] > s["Thai B"] > s["Pizza B"]


def test_changing_your_vote_replaces_it():
    c = food("Ramen A", "japanese")
    assert taste.learn([vote("Ana", c, "like"), vote("Ana", c, "dislike")])["Ana"]["cuisine:japanese"] < 0


def test_heavy_swiper_cannot_outweigh_a_friend():
    many = [vote("Ana", food(f"Ramen {i}", "japanese"), "like") for i in range(50)]
    same = [vote("Ben", food(f"Ramen {i}", "japanese"), "dislike") for i in range(50)]
    c = food("Sushi", "japanese")
    assert taste.score(c, taste.learn(many + same), 2) == 0
    assert taste.score(c, taste.learn(many), 2) < 0.5


def test_neighborhood_skips_do_not_teach_place_tastes():
    assert (
        taste.learn(
            [Swipe(member="Ana", item_id="midtown", kind="destination", action="dislike", features=["tag:museums"])]
        )
        == {}
    )


def test_deck_mixes_cuisines_and_skips_second_branches():
    items = [
        food("Cafe Adora", "italian", score=2),
        food("Pasta", "italian", score=1.9),
        food("Thai", "thai", score=1.8),
    ]
    items.append(items[0].model_copy(update={"id": "branch-2"}))
    deck = taste.pick_deck(items, 3, seen=[], group=lambda c: c.kind)
    assert [c.name for c in deck] == ["Cafe Adora", "Thai", "Pasta"]


def test_descriptions_prefer_real_sentences_over_the_category():
    p = {"primaryTypeDisplayName": {"text": "Restaurant"}}
    assert places.describe(p) == ("Restaurant", None)
    p["generativeSummary"] = {
        "overview": {"text": "Cozy bistro."},
        "disclosureText": {"text": "Summarized with Gemini"},
    }
    assert places.describe(p) == ("Cozy bistro.", "Summarized with Gemini")
    p["editorialSummary"] = {"text": "Edited."}
    assert places.describe(p) == ("Edited.", None)


def test_office_buildings_are_not_things_to_do():
    assert not places.worth_a_stop({"primaryType": "business_center"}, "activity")
    assert places.worth_a_stop({"primaryType": "observation_deck"}, "activity")
    assert places.worth_a_stop({}, "activity")
