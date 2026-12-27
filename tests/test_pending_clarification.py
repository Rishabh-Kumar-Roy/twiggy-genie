"""Pending clarifying questions must own the next short answer.

Live bug (27 Dec): cart Gulab Jamun + Schezwan Fried Rice, "Make it
two" -> Genie asked "Make which one 2?" -> user answered "both" ->
off-topic decline. The question now stores its context; both/dono,
first/second, dish names, yes/no and numbers resolve it.
"""

import pytest

from conftest import chat

PUNE = {"diet": "nonveg", "allergens": [], "city": "Pune", "budget": 600}
OFF_TOPIC = ("only do food ordering", "sirf khana order karta hun")


def assert_not_off_topic(response):
    reply = response["reply"].lower()
    assert not any(phrase in reply for phrase in OFF_TOPIC), response["reply"]


def quantities(response):
    return {i["name"]: i["quantity"] for i in response["cart"]["items"]}


def two_item_cart(client, headers):
    chat(client, headers, "Schezwan fried rice")
    chat(client, headers, "add a dessert")
    question = chat(client, headers, "Make it two")
    assert question["clarifying_question"], question["reply"]
    assert "Both" in question["suggestions"], question["suggestions"]
    return question


def test_screenshot_chain_both(client, make_user):
    headers, _ = make_user(PUNE)
    two_item_cart(client, headers)
    response = chat(client, headers, "both")
    assert_not_off_topic(response)
    assert quantities(response) == {
        "Gulab Jamun (Combo)": 2,
        "Schezwan Fried Rice (Combo)": 2,
    }, response["reply"]
    assert response["needs_confirmation"]


@pytest.mark.parametrize(
    "answer,expected",
    [
        ("dono", {"Gulab Jamun (Combo)": 2, "Schezwan Fried Rice (Combo)": 2}),
        ("sab", {"Gulab Jamun (Combo)": 2, "Schezwan Fried Rice (Combo)": 2}),
        ("all", {"Gulab Jamun (Combo)": 2, "Schezwan Fried Rice (Combo)": 2}),
        ("first", {"Gulab Jamun (Combo)": 2, "Schezwan Fried Rice (Combo)": 1}),
        ("pehla", {"Gulab Jamun (Combo)": 2, "Schezwan Fried Rice (Combo)": 1}),
        ("second", {"Gulab Jamun (Combo)": 1, "Schezwan Fried Rice (Combo)": 2}),
        ("dusra wala", {"Gulab Jamun (Combo)": 1, "Schezwan Fried Rice (Combo)": 2}),
        ("1", {"Gulab Jamun (Combo)": 2, "Schezwan Fried Rice (Combo)": 1}),
        ("2", {"Gulab Jamun (Combo)": 1, "Schezwan Fried Rice (Combo)": 2}),
        ("gulab jamun", {"Gulab Jamun (Combo)": 2, "Schezwan Fried Rice (Combo)": 1}),
        ("fried rice", {"Gulab Jamun (Combo)": 1, "Schezwan Fried Rice (Combo)": 2}),
        ("Gulab Jamun", {"Gulab Jamun (Combo)": 2, "Schezwan Fried Rice (Combo)": 1}),
        ("Schezwan Fried Rice", {"Gulab Jamun (Combo)": 1, "Schezwan Fried Rice (Combo)": 2}),
    ],
)
def test_which_item_quantity_answers(client, make_user, answer, expected):
    headers, _ = make_user(PUNE)
    two_item_cart(client, headers)
    response = chat(client, headers, answer)
    assert_not_off_topic(response)
    assert quantities(response) == expected, response["reply"]


def test_unmatched_short_answer_reasks_not_declines(client, make_user):
    headers, _ = make_user(PUNE)
    two_item_cart(client, headers)
    response = chat(client, headers, "hmm")
    assert_not_off_topic(response)
    assert response["clarifying_question"]
    assert "Both" in response["suggestions"]
    # Pending survives the re-ask.
    response = chat(client, headers, "both")
    assert all(q == 2 for q in quantities(response).values())


def test_remove_which_one_both(client, make_user):
    headers, _ = make_user(PUNE)
    chat(client, headers, "Schezwan fried rice")
    chat(client, headers, "add a dessert")
    question = chat(client, headers, "remove karo")
    assert question["clarifying_question"], question["reply"]
    response = chat(client, headers, "dono")
    assert_not_off_topic(response)
    assert response["cart"]["items"] == [], response["reply"]


def test_remove_which_one_first(client, make_user):
    headers, _ = make_user(PUNE)
    chat(client, headers, "Schezwan fried rice")
    chat(client, headers, "add a dessert")
    chat(client, headers, "remove karo")
    response = chat(client, headers, "first")
    assert [i["name"] for i in response["cart"]["items"]] == [
        "Schezwan Fried Rice (Combo)"
    ]


def test_swap_offer_no_keeps_cart(client, make_user):
    headers, _ = make_user(PUNE)
    chat(client, headers, "butter chicken chahiye")
    chat(client, headers, "pizza bhi")  # swap offer
    response = chat(client, headers, "no")
    assert_not_off_topic(response)
    assert [i["name"] for i in response["cart"]["items"]] == [
        "Butter Chicken (Special)"
    ], response["reply"]


def test_swap_offer_swap_word(client, make_user):
    headers, _ = make_user(PUNE)
    chat(client, headers, "butter chicken chahiye")
    chat(client, headers, "pizza bhi")
    response = chat(client, headers, "swap")
    assert [i["name"] for i in response["cart"]["items"]] == [
        "Kadai Paneer (Special)"
    ], response["reply"]


def test_relaxation_swap_or_keep_answers(client, make_user):
    headers, _ = make_user(PUNE)
    chat(client, headers, "veg dinner chahiye under 400")
    question = chat(client, headers, "actually non-veg chalega")
    assert "Keep this" in question["suggestions"]
    response = chat(client, headers, "Keep this")
    assert [i["name"] for i in response["cart"]["items"]] == [
        "Kadai Paneer (Special)"
    ]

    headers, _ = make_user(PUNE)
    chat(client, headers, "veg dinner chahiye under 400")
    chat(client, headers, "actually non-veg chalega")
    response = chat(client, headers, "Swap it")
    assert response["cart"]["items"][0]["veg_type"] == "nonveg", response["reply"]


def test_option_pick_by_ordinal(client, make_user):
    headers, _ = make_user(PUNE)
    chat(client, headers, "butter chicken chahiye")
    options = chat(client, headers, "Show other options")
    first_chip = options["suggestions"][0]
    response = chat(client, headers, "first")
    assert_not_off_topic(response)
    assert first_chip in response["cart"]["items"][0]["name"]


def test_tradeoff_both_reasks_then_cheaper(client, make_user):
    headers, _ = make_user({"diet": "veg", "allergens": ["peanut"], "city": "Bengaluru"})
    question = chat(
        client, headers,
        "spicy veg main course under 300 in 30 minutes, no peanuts",
    )
    if "The cheaper one" not in question["suggestions"]:
        pytest.skip(f"no tradeoff offered: {question['reply']}")
    response = chat(client, headers, "both")
    assert_not_off_topic(response)
    assert response["clarifying_question"]
    response = chat(client, headers, "second")
    assert_not_off_topic(response)
    assert response["cart"]["items"], response["reply"]


def test_stale_pending_cleared_on_cancel(client, make_user):
    headers, _ = make_user(PUNE)
    two_item_cart(client, headers)
    chat(client, headers, "cancel")
    response = chat(client, headers, "spicy paneer")
    # Fresh order works; the stale quantity question does not apply.
    assert len(response["cart"]["items"]) == 1
    assert response["cart"]["items"][0]["quantity"] == 1


def test_pending_cleared_on_new_order(client, make_user):
    headers, _ = make_user(PUNE)
    two_item_cart(client, headers)
    response = chat(client, headers, "butter chicken chahiye please")
    assert_not_off_topic(response)
    assert any(
        "Butter Chicken" in i["name"] for i in response["cart"]["items"]
    ), response["reply"]
    # And a following "both" is not treated as the old answer.
    response = chat(client, headers, "Make it two")
    assert response["clarifying_question"] or response["needs_confirmation"]
