from datetime import date

from app.models import Candidate, Interest, Member, Neighborhood, Swipe, TripRequest
from app.scoring import VETO, member_fit, score_candidate, score_neighborhood, vote_tally


def req():
    return TripRequest(
        start_location="Columbia University, New York, NY",
        start_date=date(2026, 12, 5),
        max_travel_min=45,
        members=[
            Member(name="Riya", budget_cap_usd=120, interests=[Interest.food, Interest.museums], cuisines=["thai"]),
            Member(name="Sam", budget_cap_usd=80, interests=[Interest.nature], veto="no nightlife"),
        ],
    )


def hood(id="dumbo", tags=("nature", "cafes"), travel=20):
    return Neighborhood(id=id, name=id, borough="Brooklyn", tags=list(tags), blurb="", travel_min=travel)


def cand(id="p1", kind="activity", tags=("museums",), **kw):
    return Candidate(id=id, name=id, kind=kind, tags=set(tags), **kw)


def test_budget_is_tightest_member_and_interests_merge():
    r = req()
    assert r.budget_per_person_usd == 80
    assert r.interests == {"food", "museums", "nature"}
    assert r.cuisines == ["thai"]


def test_last_swipe_per_member_wins():
    swipes = [
        Swipe(member="Riya", item_id="x", kind="place", action="dislike"),
        Swipe(member="Riya", item_id="x", kind="place", action="like"),
        Swipe(member="Sam", item_id="x", kind="place", action="save"),
    ]
    t = vote_tally(swipes)["x"]
    assert t["like"] == 1 and t["save"] == 1 and t["dislike"] == 0


def test_likes_raise_and_dislikes_lower_scores():
    r = req()
    base = score_neighborhood(hood(), r, {})
    liked = score_neighborhood(
        hood(), r, vote_tally([Swipe(member="Sam", item_id="dumbo", kind="destination", action="like")])
    )
    disliked = score_neighborhood(
        hood(), r, vote_tally([Swipe(member="Sam", item_id="dumbo", kind="destination", action="dislike")])
    )
    assert disliked < base < liked


def test_closer_neighborhood_scores_higher():
    r = req()
    assert score_neighborhood(hood(travel=10), r, {}) > score_neighborhood(hood(travel=40), r, {})


def test_veto_removes_matches():
    r = req()
    assert score_candidate(cand(tags=("nightlife",), kind="nightlife"), r, {}, set()) == VETO  # no bar in the plan...


def test_category_veto_lowers_a_neighborhood_but_keeps_it():
    """...but 'no nightlife' doesn't remove the West Village: it has bars, it isn't one."""
    r = req()
    with_bars = score_neighborhood(hood(tags=("nature", "nightlife")), r, {})
    without = score_neighborhood(hood(tags=("nature", "cafes")), r, {})
    assert with_bars != VETO and with_bars < without


def test_social_save_and_cuisine_boost():
    r = req()
    base = score_candidate(cand(kind="food", tags=("food",)), r, {}, set())
    saved = score_candidate(cand(kind="food", tags=("food",)), r, {}, {"p1"})
    thai = score_candidate(cand(id="Thai Villa", kind="food", tags=("food",)), r, {}, set())
    assert saved > base and thai > base


def test_member_fit():
    fit = member_fit([cand(tags=("museums",)), cand(id="p2", tags=("nature",))], req())
    assert fit == {"Riya": 0.5, "Sam": 0.5}


# ---- cuisine from Google type, not just the name ------------------------------ #
def test_cuisine_of_google_types():
    from app.tools.places import cuisine_of

    assert cuisine_of(["pizza_restaurant", "restaurant"], "pizza_restaurant") == "pizza"
    assert cuisine_of(["ramen_restaurant", "restaurant"]) == "japanese"
    assert cuisine_of(["restaurant", "food"], "restaurant", "Nan Xiang Soup Dumplings") is None
    assert cuisine_of(["restaurant"], None, "Joe's Pizza") == "pizza"  # name as last resort
    assert cuisine_of(["fast_food_restaurant", "chinese_restaurant"]) == "chinese"  # skips generic types


def test_cuisine_bonus_uses_type_not_just_name():
    from app.models import Candidate, Interest, Member, TripRequest
    from app.scoring import score_candidate

    r = TripRequest(
        start_location="Columbia",
        start_date="2026-12-05",
        members=[Member(name="A", budget_cap_usd=50, interests=[Interest.food], cuisines=["chinese", "pizza"])],
    )
    nan_xiang = Candidate(id="n", name="Nan Xiang", kind="food", tags={"food"}, cuisine="chinese")
    joes = Candidate(id="j", name="Joe's Pizza", kind="food", tags={"food"}, cuisine="pizza")
    assert score_candidate(nan_xiang, r, {}, set()) == score_candidate(joes, r, {}, set())


def _with_veto(veto):
    r = req()
    r.members[1].veto = veto
    return r


def test_veto_matches_whole_words_not_substrings():
    r = _with_veto("no seafood")
    assert score_candidate(cand(kind="food", tags=("food",), cuisine="italian"), r, {}, set()) != VETO
    assert score_candidate(cand(kind="food", tags=("food",), cuisine="seafood"), r, {}, set()) == VETO
    assert score_neighborhood(hood(tags=("food",)), r, {}) != VETO


def test_veto_understands_everyday_words():
    for veto in ("no bars", "no clubs or drinking", "Not into PUBS"):
        assert score_candidate(cand(kind="nightlife", tags=("nightlife",)), _with_veto(veto), {}, set()) == VETO, veto
    assert score_candidate(cand(tags=("museums",)), _with_veto("no museum please"), {}, set()) == VETO


def test_veto_by_name_needs_the_whole_name():
    r = _with_veto("not williamsburg please")
    assert score_neighborhood(hood(id="williamsburg", tags=("food",)), r, {}) == VETO
    assert score_neighborhood(hood(id="burg", tags=("food",)), r, {}) != VETO  # 'burg' is inside 'williamsburg'
