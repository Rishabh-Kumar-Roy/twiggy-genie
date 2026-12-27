"""Bare category/dish words with a cart must not accumulate.

Rishabh's retest chain: paneer in cart -> "nonveg khilao" added veg
rice beside it -> bare "nonveg" added another -> "biryani"
(unavailable in Pune) added a third -> "chicken" added on top,
total ₹1267, and internal confirm_over_budget text leaked to user.
"""

import pytest

from conftest import chat

PUNE = {"diet": "nonveg", "allergens": [], "city": "Pune", "budget": 600}
INTERNAL_TOKENS = [
    "confirm_over_budget", "requires_extra_confirmation",
    "confirmation_id", "place_order", "add_to_cart", "preview_order",
    "view_cart", "search_restaurants", "get_menu", "track_order",
    "get_profile", "update_profile", "extra confirmation required",
]


def assert_no_internal_leak(response):
    reply = response["reply"].lower()
    for token in INTERNAL_TOKENS:
        assert token not in reply, (token, response["reply"])


def items(response):
    return response["cart"]["items"]


def test_rishabh_retest_chain(client, make_user):
    headers, _ = make_user(PUNE)
    chat(client, headers, "spicy paneer")
    chat(client, headers, "Dusra kuch dikhao")
    response = chat(client, headers, "per Mujhe Italian khana")
    assert len(items(response)) == 1  # disclosed, nothing added

    response = chat(client, headers, "nonveg khilao")
    assert len(items(response)) == 1, response["reply"]
    assert items(response)[0]["veg_type"] == "nonveg", response["reply"]
    assert_no_internal_leak(response)

    response = chat(client, headers, "nonveg")
    assert len(items(response)) == 1
    assert items(response)[0]["quantity"] == 1, response["reply"]

    before = [(i["name"], i["quantity"]) for i in items(response)]
    response = chat(client, headers, "biryani")
    # Unavailable in Pune: disclose + offer, add nothing.
    assert [(i["name"], i["quantity"]) for i in items(response)] == before
    assert "biryani" in response["reply"].lower()
    assert response["clarifying_question"]

    response = chat(client, headers, "chicken")
    assert len(items(response)) == 1
    assert items(response)[0]["quantity"] == 1, response["reply"]
    assert response["cart"]["total"] < 600
    assert_no_internal_leak(response)


@pytest.mark.parametrize(
    "word", ["veg", "nonveg", "chicken", "paneer", "biryani", "dosa"]
)
def test_bare_word_repeated_never_accumulates(client, make_user, word):
    headers, _ = make_user(PUNE)
    chat(client, headers, "spicy paneer")
    for _ in range(3):
        response = chat(client, headers, word)
        assert_no_internal_leak(response)
        total_qty = sum(i["quantity"] for i in items(response))
        assert total_qty == 1, (word, response["reply"])
        assert len(items(response)) == 1, (word, response["reply"])


def test_bare_nonveg_never_returns_veg(client, make_user):
    headers, _ = make_user(PUNE)
    chat(client, headers, "paneer chahiye")
    response = chat(client, headers, "nonveg khilao")
    assert all(i["veg_type"] == "nonveg" for i in items(response))


def test_explicit_add_still_adds(client, make_user):
    headers, _ = make_user(PUNE)
    chat(client, headers, "paneer chahiye")
    response = chat(client, headers, "chicken bhi add karo")
    assert len(items(response)) == 2, response["reply"]


def test_unavailable_dish_with_cart_adds_nothing(client, make_user):
    headers, _ = make_user(PUNE)
    chat(client, headers, "butter chicken chahiye")
    before = [(i["name"], i["quantity"]) for i in items(
        chat(client, headers, "cart dikhao"))]
    response = chat(client, headers, "biryani khani hai")
    assert [(i["name"], i["quantity"]) for i in items(response)] == before
    assert response["clarifying_question"]
    # Accepting the offered swap replaces, never adds beside.
    response = chat(client, headers, "Yes, swap it in")
    assert len(items(response)) == 1, response["reply"]


def test_internal_tokens_never_leak_across_chains(client, make_user):
    headers, _ = make_user(PUNE)
    chain = [
        "butter chicken chahiye", "make it two", "make it three",
        "place order", "yes", "track my order",
    ]
    for message in chain:
        assert_no_internal_leak(chat(client, headers, message))


def test_bhai_density_is_low(client, make_user):
    """'Bhai' is warmth at greeting/conclusion, not every sentence."""
    headers, _ = make_user(PUNE)
    chain = [
        "namaste", "spicy paneer chahiye", "dusra kuch dikhao",
        "nonveg khilao", "sasta karo", "veg only", "make it two",
        "dessert bhi", "cart dikhao", "place order", "yes",
        "track my order",
    ]
    replies = [chat(client, headers, m)["reply"] for m in chain]
    bhai_replies = [r for r in replies if "bhai" in r.lower()]
    # At most greeting + order-placed style moments.
    assert len(bhai_replies) <= 2, bhai_replies
    for reply in replies:
        assert reply.lower().count("bhai") <= 1, reply
