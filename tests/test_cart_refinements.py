"""Cart-refinement regressions from the live bug Rishabh reported.

Sequence: "mujhe chatpata khana" -> Butter Chicken; "veg only" -> Kadai
Paneer was ADDED beside the chicken instead of replacing it; "kuch sasta
chahiye" -> the bill went up. Constraint refinements must REPLACE items
in the existing cart, never add beside them, and a cheaper request must
make the priced total go down.
"""

import pytest

from conftest import chat


def test_chatpata_veg_only_sasta_exact_sequence(client, make_user):
    headers, _ = make_user({"diet": "nonveg", "allergens": [], "city": "Pune"})

    first = chat(client, headers, "mujhe chatpata khana")
    assert first["cart"]["items"], first["reply"]
    # Chatpata is understood as spicy, not a generic guess.
    assert first["cart"]["items"][0]["spice_level"] >= 3, first["cart"]

    veg = chat(client, headers, "veg only")
    assert veg["cart"]["items"], veg["reply"]
    assert all(i["veg_type"] == "veg" for i in veg["cart"]["items"]), veg["cart"]
    # Replaced, not added beside: still one distinct item.
    assert len(veg["cart"]["items"]) == 1, veg["cart"]

    cheaper = chat(client, headers, "kuch sasta chahiye")
    assert len(cheaper["cart"]["items"]) == 1, cheaper["cart"]
    assert all(i["veg_type"] == "veg" for i in cheaper["cart"]["items"])
    assert cheaper["cart"]["total"] < veg["cart"]["total"], (
        f"sasta must lower the total: {veg['cart']['total']} -> "
        f"{cheaper['cart']['total']}"
    )


def test_veg_only_removes_butter_chicken_and_replaces_it(client, make_user):
    """The exact live failure: non-veg in cart, then 'veg only'."""
    headers, _ = make_user({"diet": "nonveg", "allergens": [], "city": "Pune"})
    first = chat(client, headers, "butter chicken chahiye")
    assert first["cart"]["items"][0]["veg_type"] == "nonveg"

    veg = chat(client, headers, "veg only")
    names = [i["name"] for i in veg["cart"]["items"]]
    assert not any("chicken" in n.lower() for n in names), veg["cart"]
    assert all(i["veg_type"] == "veg" for i in veg["cart"]["items"])
    assert len(veg["cart"]["items"]) == 1, "replacement, not an addition"
    # Spice/mood is kept, and the reply says what was removed/replaced.
    assert veg["cart"]["items"][0]["spice_level"] >= 3
    assert "Butter Chicken" in veg["reply"]
    assert veg["cart"]["total"] <= first["cart"]["total"]

    cheaper = chat(client, headers, "kuch sasta chahiye")
    assert len(cheaper["cart"]["items"]) == 1
    assert cheaper["cart"]["total"] < veg["cart"]["total"]


def test_veg_only_when_already_veg_adds_nothing(client, make_user):
    headers, _ = make_user({"diet": "nonveg", "allergens": [], "city": "Pune"})
    chat(client, headers, "kadai paneer chahiye")
    veg = chat(client, headers, "veg only")
    assert len(veg["cart"]["items"]) == 1, veg["cart"]
    assert veg["cart"]["items"][0]["quantity"] == 1


def test_jain_refinement_removes_non_jain_items(client, make_user):
    headers, _ = make_user({"diet": "nonveg", "allergens": [], "city": "Pune"})
    chat(client, headers, "butter chicken chahiye")
    jain = chat(client, headers, "jain only")
    assert jain["cart"]["items"], jain["reply"]
    assert all(i["jain_friendly"] for i in jain["cart"]["items"]), jain["cart"]
    assert all(i["veg_type"] == "veg" for i in jain["cart"]["items"])
    assert len(jain["cart"]["items"]) == 1
    # And a later sasta swap must stay Jain and never raise the total
    # (the Jain replacement may already be the cheapest Jain main, in
    # which case sasta honestly changes nothing).
    cheaper = chat(client, headers, "sasta chahiye")
    assert all(i["jain_friendly"] for i in cheaper["cart"]["items"])
    assert cheaper["cart"]["total"] <= jain["cart"]["total"]


def test_sasta_never_adds_and_eventually_says_honestly(client, make_user):
    headers, _ = make_user({"diet": "nonveg", "allergens": [], "city": "Pune"})
    chat(client, headers, "butter chicken chahiye")
    totals = []
    for _ in range(6):
        response = chat(client, headers, "sasta chahiye")
        assert len(response["cart"]["items"]) == 1, response["cart"]
        totals.append(response["cart"]["total"])
    # Every step either goes down or honestly stays put — never up.
    assert all(b <= a for a, b in zip(totals, totals[1:])), totals
    assert totals[-1] < totals[0]
    # At the floor it must say so and change nothing.
    floor = chat(client, headers, "sasta chahiye")
    if floor["cart"]["total"] == totals[-1]:
        assert "nahi mila" in floor["reply"] or "couldn't" in floor["reply"]


def test_sasta_with_empty_cart_adds_nothing(client, make_user):
    headers, _ = make_user({"diet": "nonveg", "allergens": [], "city": "Pune"})
    response = chat(client, headers, "kuch sasta chahiye")
    assert response["cart"]["items"] == []
    assert response["clarifying_question"] is True


def test_cheaper_english_refinement_lowers_total(client, make_user):
    headers, _ = make_user({"diet": "nonveg", "allergens": [], "city": "Pune"})
    first = chat(client, headers, "butter chicken")
    cheaper = chat(client, headers, "make it cheaper")
    assert len(cheaper["cart"]["items"]) == 1
    assert cheaper["cart"]["total"] < first["cart"]["total"]
    assert "replaced" in cheaper["reply"].lower()


# -- same bug family, hunted proactively (26 Dec, before the one push) --
#
# Every sequence below was probed live first. Before the fix, budget caps
# doubled the quantity or were ignored, "jaldi" added a second item,
# "non-veg chalega" added chicken beside the paneer, allergen/diet/city
# profile statements left the unsafe/wrong-city item in the cart (a city
# change could even be confirmed: Pune food, Mumbai user, 322-min ETA),
# and "order mat karo" added another plate. Constraint changes must
# replace/remove, never silently add beside or raise the total.


@pytest.mark.parametrize(
    "phrase",
    [
        "sirf 200 ke andar",
        "200 ke andar chahiye",
        "under 200 only",
        "mera budget 200 hai",
        "200 se zyada nahi",
        "max 200",
    ],
)
def test_budget_cap_after_cart_replaces_to_fit(client, make_user, phrase):
    headers, _ = make_user({"diet": "nonveg", "allergens": [], "city": "Pune"})
    first = chat(client, headers, "butter chicken chahiye")
    capped = chat(client, headers, phrase)
    assert len(capped["cart"]["items"]) == 1, capped["cart"]
    assert capped["cart"]["items"][0]["quantity"] == 1
    assert capped["cart"]["total"] <= 200, capped["cart"]
    assert capped["cart"]["total"] < first["cart"]["total"]


def test_budget_cap_with_quantity_two_still_fits(client, make_user):
    headers, _ = make_user({"diet": "nonveg", "allergens": [], "city": "Pune"})
    chat(client, headers, "butter chicken chahiye")
    chat(client, headers, "ek aur")
    capped = chat(client, headers, "sirf 200 ke andar")
    assert len(capped["cart"]["items"]) == 1
    assert capped["cart"]["total"] <= 200, capped["cart"]


def test_impossible_budget_lowers_and_asks_again(client, make_user):
    headers, _ = make_user({"diet": "nonveg", "allergens": [], "city": "Pune"})
    first = chat(client, headers, "butter chicken chahiye")
    capped = chat(client, headers, "sirf 50 ke andar")
    assert len(capped["cart"]["items"]) == 1
    assert capped["cart"]["total"] < first["cart"]["total"]
    assert capped["asks_again"] is True
    first_yes = chat(client, headers, "haan")
    assert first_yes["order"] is None, "over the stated budget must ask again"


@pytest.mark.parametrize("phrase", ["non-veg chalega", "egg chalega"])
def test_relaxation_adds_nothing(client, make_user, phrase):
    headers, _ = make_user({"diet": "nonveg", "allergens": [], "city": "Pune"})
    chat(client, headers, "butter chicken chahiye")
    veg = chat(client, headers, "veg only")
    relaxed = chat(client, headers, phrase)
    assert len(relaxed["cart"]["items"]) == 1, relaxed["cart"]
    assert relaxed["cart"]["total"] == veg["cart"]["total"]


def test_meetha_adds_dessert_but_meetha_hi_replaces(client, make_user):
    headers, _ = make_user({"diet": "nonveg", "allergens": [], "city": "Pune"})
    chat(client, headers, "mujhe chatpata khana")
    added = chat(client, headers, "meetha chahiye")
    assert len(added["cart"]["items"]) == 2, "dessert after a main is an addition"

    headers, _ = make_user({"diet": "nonveg", "allergens": [], "city": "Pune"})
    chat(client, headers, "mujhe chatpata khana")
    replaced = chat(client, headers, "meetha hi chahiye")
    assert len(replaced["cart"]["items"]) == 1, replaced["cart"]


@pytest.mark.parametrize(
    "phrase",
    ["dusra kuch dikhao", "change karo", "kuch aur dikhao", "swap karo",
     "badal do", "show me something else"],
)
def test_change_requests_replace_with_different_dish(client, make_user, phrase):
    headers, _ = make_user({"diet": "nonveg", "allergens": [], "city": "Pune"})
    first = chat(client, headers, "butter chicken chahiye")
    changed = chat(client, headers, phrase)
    assert len(changed["cart"]["items"]) == 1, changed["cart"]
    assert (
        changed["cart"]["items"][0]["dish_id"]
        != first["cart"]["items"][0]["dish_id"]
    )


def test_repeated_dusra_does_not_bounce_back(client, make_user):
    headers, _ = make_user({"diet": "nonveg", "allergens": [], "city": "Pune"})
    first = chat(client, headers, "butter chicken chahiye")
    seen = {first["cart"]["items"][0]["dish_id"]}
    for _ in range(2):
        changed = chat(client, headers, "dusra kuch dikhao")
        dish_id = changed["cart"]["items"][0]["dish_id"]
        assert dish_id not in seen
        seen.add(dish_id)


def test_change_karke_named_dish_replaces(client, make_user):
    headers, _ = make_user({"diet": "nonveg", "allergens": [], "city": "Pune"})
    chat(client, headers, "butter chicken chahiye")
    changed = chat(client, headers, "change karke dosa lao")
    assert len(changed["cart"]["items"]) == 1, changed["cart"]
    assert "dosa" in changed["cart"]["items"][0]["name"].lower()


@pytest.mark.parametrize("phrase", ["order mat karo", "ruk jao", "cancel karo"])
def test_cancel_variants_clear_cart(client, make_user, phrase):
    headers, _ = make_user({"diet": "nonveg", "allergens": [], "city": "Pune"})
    chat(client, headers, "butter chicken chahiye")
    cancelled = chat(client, headers, phrase)
    assert cancelled["cart"]["items"] == []
    assert cancelled["order"] is None


@pytest.mark.parametrize(
    "phrase", ["peanut allergy hai", "no peanut", "peanut nahi chahiye"]
)
def test_allergen_after_cart_removes_and_replaces(client, make_user, phrase):
    headers, _ = make_user({"diet": "nonveg", "allergens": [], "city": "Pune"})
    first = chat(client, headers, "vada pav chahiye")
    assert "peanut" in first["cart"]["items"][0]["allergens"]
    fixed = chat(client, headers, phrase)
    assert len(fixed["cart"]["items"]) == 1, fixed["cart"]
    assert all(
        "peanut" not in i["allergens"] for i in fixed["cart"]["items"]
    ), fixed["cart"]


def test_dairy_allergy_statement_replaces_butter_chicken(client, make_user):
    headers, _ = make_user({"diet": "nonveg", "allergens": [], "city": "Pune"})
    chat(client, headers, "butter chicken chahiye")
    fixed = chat(client, headers, "mujhe dairy se allergy hai")
    assert len(fixed["cart"]["items"]) == 1
    assert all("dairy" not in i["allergens"] for i in fixed["cart"]["items"])
    placed = chat(client, headers, "haan")
    assert placed["order"] is not None


def test_diet_statement_replaces_nonveg_in_cart(client, make_user):
    headers, _ = make_user({"diet": "nonveg", "allergens": [], "city": "Pune"})
    chat(client, headers, "butter chicken chahiye")
    fixed = chat(client, headers, "main veg hun")
    assert len(fixed["cart"]["items"]) == 1
    assert all(i["veg_type"] == "veg" for i in fixed["cart"]["items"])


def test_city_change_replaces_wrong_city_cart(client, make_user):
    headers, _ = make_user({"diet": "nonveg", "allergens": [], "city": "Pune"})
    chat(client, headers, "butter chicken chahiye")
    moved = chat(client, headers, "main Mumbai mein hun")
    assert len(moved["cart"]["items"]) == 1, moved["cart"]
    # The Pune item (322-minute ETA from Mumbai) must be gone.
    assert moved["preview"]["eta_minutes"] < 100, moved["preview"]
    assert moved["profile"]["city"] == "Mumbai"
    placed = chat(client, headers, "haan")
    assert placed["order"] is not None
    assert placed["order"]["eta_minutes"] < 100


@pytest.mark.parametrize(
    "phrase", ["jaldi chahiye", "fastest wala chahiye", "within 20 minutes",
               "20 minute mein chahiye"]
)
def test_faster_after_cart_replaces_and_lowers_eta(client, make_user, phrase):
    headers, _ = make_user({"diet": "nonveg", "allergens": [], "city": "Pune"})
    first = chat(client, headers, "butter chicken chahiye")
    faster = chat(client, headers, phrase)
    assert len(faster["cart"]["items"]) == 1, faster["cart"]
    assert faster["cart"]["items"][0]["quantity"] == 1
    assert faster["preview"]["eta_minutes"] < first["preview"]["eta_minutes"]


def test_quantity_phrases_edit_same_item(client, make_user):
    headers, _ = make_user({"diet": "nonveg", "allergens": [], "city": "Pune"})
    chat(client, headers, "butter chicken chahiye")
    assert chat(client, headers, "quantity badha do")["cart"]["items"][0]["quantity"] == 2
    assert chat(client, headers, "ek kam karo")["cart"]["items"][0]["quantity"] == 1
    assert chat(client, headers, "do kar do")["cart"]["items"][0]["quantity"] == 2
    assert chat(client, headers, "sirf ek hi rakho")["cart"]["items"][0]["quantity"] == 1
    assert chat(client, headers, "ek plate aur")["cart"]["items"][0]["quantity"] == 2


def test_mood_refinements_replace_not_add(client, make_user):
    headers, _ = make_user({"diet": "nonveg", "allergens": [], "city": "Pune"})
    chat(client, headers, "mujhe chatpata khana")
    mild = chat(client, headers, "kam teekha chahiye")
    assert len(mild["cart"]["items"]) == 1
    assert mild["cart"]["items"][0]["spice_level"] <= 2

    headers, _ = make_user({"diet": "nonveg", "allergens": [], "city": "Pune"})
    first = chat(client, headers, "kadai paneer chahiye")
    hotter = chat(client, headers, "aur teekha chahiye")
    assert len(hotter["cart"]["items"]) == 1
    assert (
        hotter["cart"]["items"][0]["spice_level"]
        > first["cart"]["items"][0]["spice_level"]
    )

    headers, _ = make_user({"diet": "nonveg", "allergens": [], "city": "Pune"})
    chat(client, headers, "butter chicken chahiye")
    light = chat(client, headers, "kuch halka chahiye")
    assert len(light["cart"]["items"]) == 1
    assert light["cart"]["items"][0]["spice_level"] <= 2


def test_bina_pyaaz_adds_nothing_and_is_honest(client, make_user):
    headers, _ = make_user({"diet": "nonveg", "allergens": [], "city": "Pune"})
    first = chat(client, headers, "butter chicken chahiye")
    response = chat(client, headers, "bina pyaaz chahiye")
    assert len(response["cart"]["items"]) == 1
    assert response["cart"]["total"] == first["cart"]["total"]
    assert "guarantee" in response["reply"]


def test_remove_dessert_from_two_item_cart(client, make_user):
    headers, _ = make_user({"diet": "nonveg", "allergens": [], "city": "Pune"})
    chat(client, headers, "butter chicken chahiye")
    chat(client, headers, "dessert bhi add karo")
    removed = chat(client, headers, "dessert hata do")
    assert len(removed["cart"]["items"]) == 1
    assert "chicken" in removed["cart"]["items"][0]["name"].lower()


def test_constraint_plus_named_dish_does_not_add_beside(client, make_user):
    headers, _ = make_user({"diet": "nonveg", "allergens": [], "city": "Pune"})
    chat(client, headers, "vada pav chahiye")
    fixed = chat(client, headers, "no peanut, kadai paneer chahiye")
    assert len(fixed["cart"]["items"]) == 1, fixed["cart"]
    assert all("peanut" not in i["allergens"] for i in fixed["cart"]["items"])

    headers, _ = make_user({"diet": "nonveg", "allergens": [], "city": "Pune"})
    chat(client, headers, "butter chicken chahiye")
    fixed = chat(client, headers, "veg only, kadai paneer chahiye")
    assert len(fixed["cart"]["items"]) == 1, fixed["cart"]
    assert all(i["veg_type"] == "veg" for i in fixed["cart"]["items"])


@pytest.mark.parametrize("phrase", ["dusra kuch dikhao", "quantity badha do"])
def test_refinements_on_empty_cart_add_nothing(client, make_user, phrase):
    headers, _ = make_user({"diet": "nonveg", "allergens": [], "city": "Pune"})
    response = chat(client, headers, phrase)
    assert response["cart"]["items"] == []
    assert response["clarifying_question"] is True
