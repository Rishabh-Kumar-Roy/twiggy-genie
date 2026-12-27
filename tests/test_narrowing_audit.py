"""Evaluator-audit regressions (26 Dec): narrowing/negation edits.

Live bug: Schezwan fried rice in cart, "spicy", then "chicken only"
added butter chicken beside the rice. A narrowing ("X only", "sirf X",
"X hi chahiye") or negation ("chicken nahi", "no chicken", "bina
paneer", "tikka nahi kebab") is an edit: non-matching items come out,
the cart never accumulates. Only explicit adds grow it.
"""

import pytest

from conftest import chat


def names(response):
    return [i["name"] for i in response["cart"]["items"]]


def total_qty(response):
    return sum(i["quantity"] for i in response["cart"]["items"])


@pytest.fixture()
def pune(client, make_user):
    headers, _ = make_user({"diet": "nonveg", "allergens": [], "city": "Pune"})
    return headers


def test_schezwan_spicy_chicken_only_replaces(client, pune):
    chat(client, pune, "schezwan fried rice")
    chat(client, pune, "spicy")
    response = chat(client, pune, "chicken only")
    assert len(names(response)) == 1
    assert "Chicken" in names(response)[0]
    assert not any("Rice" in n for n in names(response))


@pytest.mark.parametrize(
    "first,narrow,expect",
    [
        ("paneer butter masala", "chicken only", "Chicken"),
        ("fried rice chahiye", "sirf chicken", "Chicken"),
        ("dosa chahiye", "idli only", "Idli"),
        ("paneer tikka", "non veg only", "Chicken"),
        ("paneer tikka", "mutton only", None),  # substitute, but single item
        ("noodles", "rice only", "Rice"),
        ("fried rice", "noodles hi chahiye", "Noodles"),
        ("kuch spicy", "chiken only", "Chicken"),  # typo
    ],
)
def test_narrowing_replaces_never_adds(client, pune, first, narrow, expect):
    chat(client, pune, first)
    response = chat(client, pune, narrow)
    assert len(names(response)) == 1, names(response)
    if expect:
        assert expect in names(response)[0]


def test_narrowing_to_existing_item_does_not_duplicate(client, pune):
    chat(client, pune, "dosa")
    response = chat(client, pune, "masala dosa only")
    assert total_qty(response) == 1
    response = chat(client, pune, "only dosa")
    assert total_qty(response) == 1


def test_veg_biryani_substitute_is_never_chicken(client, pune):
    response = chat(client, pune, "veg biryani")
    for item in response["cart"]["items"]:
        assert item["veg_type"] == "veg", item
    # Narrowing inside a veg cart stays veg.
    response = chat(client, pune, "biryani hi chahiye")
    for item in response["cart"]["items"]:
        assert item["veg_type"] == "veg", item


@pytest.mark.parametrize(
    "first,negation",
    [
        ("chicken curry", "chicken nahi chahiye"),
        ("chicken curry", "no chicken"),
        ("paneer masala", "bina paneer ke"),
        ("butter chicken", "bina butter ke"),
    ],
)
def test_negation_removes_never_adds(client, pune, first, negation):
    chat(client, pune, first)
    response = chat(client, pune, negation)
    assert names(response) == [], names(response)


@pytest.mark.parametrize(
    "first,negation,expect",
    [
        ("butter chicken", "nahi ye nahi, dosa lao", "Dosa"),
        ("chinese khana hai", "nahi italian chahiye", None),
        ("mutton biryani", "mutton nahi chicken", "Chicken"),
        ("masala dosa", "dosa nahi uttapam", None),
    ],
)
def test_negation_with_replacement_replaces(client, pune, first, negation, expect):
    chat(client, pune, first)
    response = chat(client, pune, negation)
    assert len(names(response)) == 1, names(response)
    if expect:
        assert expect in names(response)[0]


def test_italian_only_is_honest_and_keeps_cart(client, pune):
    chat(client, pune, "chinese khana hai")
    before = names(chat(client, pune, "show cart"))
    response = chat(client, pune, "italian only")
    assert names(response) == before
    assert "italian" in response["reply"].lower()


@pytest.mark.parametrize("side", ["roti bhi add karo", "coffee bhi chahiye",
                                  "naan chahiye saath mein", "raita bhi"])
def test_unavailable_side_adds_nothing(client, pune, side):
    chat(client, pune, "butter chicken")
    response = chat(client, pune, side)
    assert total_qty(response) == 1
    assert "menu" in response["reply"].lower()


def test_quantity_and_people_refinements(client, pune):
    chat(client, pune, "butter chicken")
    assert total_qty(chat(client, pune, "quantity 3")) == 3
    assert total_qty(chat(client, pune, "sirf ek")) == 1


def test_family_resize_by_people(client, pune):
    chat(client, pune, "family dinner for 4")
    response = chat(client, pune, "sirf 2 log")
    assert len(names(response)) == 2


def test_swap_paneer_for_tofu_is_honest(client, pune):
    chat(client, pune, "paneer tikka")
    response = chat(client, pune, "swap the paneer for tofu")
    assert len(names(response)) == 1
    assert "tofu" in response["reply"].lower()
    assert "menu" in response["reply"].lower()


def test_twisty_chain_veg_nonveg_remove_cheaper(client, pune):
    chat(client, pune, "chatpata khana")
    response = chat(client, pune, "chicken only")
    assert len(names(response)) == 1 and "Chicken" in names(response)[0]
    response = chat(client, pune, "veg only")
    assert len(names(response)) == 1
    assert response["cart"]["items"][0]["veg_type"] == "veg"
    before = response["cart"]["total"]
    response = chat(client, pune, "sasta chahiye")
    assert response["cart"]["total"] < before
    response = chat(client, pune, "chicken nahi chahiye")
    assert all("Chicken" not in n for n in names(response))


def test_allergy_statement_hinglish_variant(client, pune):
    chat(client, pune, "butter chicken")
    response = chat(client, pune, "allergy hai peanut se")
    assert "peanut" in response["reply"].lower()
    assert total_qty(response) == 1
