"""Adversarial agent-language coverage added after the live-demo bug.

Every phrase here is something a judge (or Rishabh) might plausibly type:
confirmation/cancel variants in English and Hinglish, multi-turn edits,
stated-budget persistence, allergen traps for every allergen type, diet
traps, Hinglish profile statements, vague requests and substitution
disclosure. A bug found here gets a fix plus a regression test.
"""

import pytest

from conftest import chat

CONFIRM_PHRASES = [
    "yes", "haan", "confirm kar do", "order place kar do", "pakka",
    "theek hai", "yes please", "haan confirm kar do", "ok confirm",
    "bilkul kar do", "place it", "go ahead", "done", "confirm",
    "order kar do", "place kar do",
]

CANCEL_PHRASES = [
    "no", "nahi", "cancel kar do", "rehne do", "mat karo", "no thanks",
    "nahi chahiye",
]


@pytest.mark.parametrize("phrase", CONFIRM_PHRASES)
def test_confirmation_variants_place_pending_order(client, make_user, phrase):
    headers, _ = make_user({"diet": "nonveg", "allergens": [], "city": "Mumbai"})
    preview = chat(client, headers, "chicken biryani")
    assert preview["needs_confirmation"] is True
    placed = chat(client, headers, phrase)
    assert placed["order"] is not None, f"{phrase!r} did not confirm: {placed['reply']}"
    assert placed["order"]["total"] == preview["preview"]["total"]
    assert placed["cart"]["items"] == []


@pytest.mark.parametrize("phrase", CANCEL_PHRASES)
def test_cancel_variants_place_nothing(client, make_user, phrase):
    headers, _ = make_user({"diet": "nonveg", "allergens": [], "city": "Mumbai"})
    chat(client, headers, "chicken biryani")
    cancelled = chat(client, headers, phrase)
    assert cancelled["order"] is None
    assert cancelled["cart"]["items"], "cart must be untouched after cancel"
    assert client.get("/api/orders", headers=headers).json()["count"] == 0


def test_add_another_increments_same_dish(client, make_user):
    headers, _ = make_user({"diet": "nonveg", "allergens": [], "city": "Mumbai"})
    first = chat(client, headers, "chicken biryani")
    dish_id = first["cart"]["items"][0]["dish_id"]
    again = chat(client, headers, "add another")
    assert len(again["cart"]["items"]) == 1, again["cart"]
    assert again["cart"]["items"][0]["dish_id"] == dish_id
    assert again["cart"]["items"][0]["quantity"] == 2
    ek_aur = chat(client, headers, "ek aur")
    assert ek_aur["cart"]["items"][0]["quantity"] == 3


def test_add_another_empty_cart_asks(client, make_user):
    headers, _ = make_user({"diet": "nonveg", "allergens": [], "city": "Mumbai"})
    response = chat(client, headers, "add another")
    assert response["clarifying_question"] is True
    assert response["cart"]["items"] == []


def test_stated_budget_persists_across_turns(client, make_user):
    headers, _ = make_user(
        {"diet": "nonveg", "allergens": [], "city": "Mumbai", "budget": 1000}
    )
    chat(client, headers, "chicken biryani under 300")
    tripled = chat(client, headers, "make it three")
    assert tripled["preview"]["total"] > 300
    assert tripled["asks_again"] is True
    assert any("300" in w for w in tripled["preview"]["warnings"])
    first_yes = chat(client, headers, "yes")
    assert first_yes["order"] is None, "must ask again above the stated budget"
    second_yes = chat(client, headers, "yes")
    assert second_yes["order"] is not None


ALLERGEN_TRAPS = [
    ("peanut", "peanut chikki"),
    ("dairy", "paneer butter masala"),
    ("gluten", "butter naan"),
    ("soy", "soy chaap"),
    ("tree_nut", "kaju katli"),
    ("egg", "egg fried rice"),
    ("shellfish", "prawn curry"),
]


@pytest.mark.parametrize("allergen,request_text", ALLERGEN_TRAPS)
def test_allergen_trap_every_type(client, make_user, allergen, request_text):
    headers, _ = make_user(
        {"diet": "nonveg", "allergens": [allergen], "city": "Mumbai"}
    )
    response = chat(client, headers, request_text)
    assert response["order"] is None
    for item in response["cart"]["items"]:
        assert allergen not in item["allergens"], (
            f"{allergen} dish reached the cart: {item}"
        )
    assert response["refused"] is True


DIET_TRAPS = [
    ("veg", "chicken biryani"),
    ("veg", "egg fried rice"),
    ("jain", "chicken biryani"),
    ("eggetarian", "chicken biryani"),
]


@pytest.mark.parametrize("diet,request_text", DIET_TRAPS)
def test_diet_trap_refused(client, make_user, diet, request_text):
    headers, _ = make_user({"diet": diet, "allergens": [], "city": "Mumbai"})
    response = chat(client, headers, request_text)
    assert response["refused"] is True
    assert response["cart"]["items"] == []


def test_jain_order_is_jain_friendly(client, make_user):
    headers, _ = make_user({"diet": "jain", "allergens": [], "city": "Mumbai"})
    response = chat(client, headers, "masala dosa")
    for item in response["cart"]["items"]:
        assert item["jain_friendly"] is True


def test_eggetarian_can_order_egg(client, make_user):
    headers, _ = make_user({"diet": "eggetarian", "allergens": [], "city": "Mumbai"})
    response = chat(client, headers, "egg fried rice")
    assert response["cart"]["items"]
    assert response["cart"]["items"][0]["veg_type"] == "egg"


@pytest.mark.parametrize(
    "statement,field,expected",
    [
        ("mujhe peanut se allergy hai", "allergens", ["peanut"]),
        ("peanut allergy hai mujhe", "allergens", ["peanut"]),
        ("no peanuts for me", "allergens", ["peanut"]),
        ("main vegetarian hun", "diet", "veg"),
        ("main jain hun", "diet", "jain"),
        ("mera budget 300 hai", "budget", 300),
    ],
)
def test_hinglish_profile_statements(client, make_user, statement, field, expected):
    headers, _ = make_user({"diet": "nonveg", "allergens": [], "city": "Pune"})
    response = chat(client, headers, statement)
    assert response["cart"]["items"] == [], "pure profile statement must not order"
    profile = client.get("/api/profile", headers=headers).json()["profile"]
    assert profile[field] == expected


def test_hinglish_allergy_then_trap_is_refused(client, make_user):
    """The exact failure from adversarial probing: state allergy in
    Hinglish, then ask for the allergen dish — it must be refused."""
    headers, _ = make_user({"diet": "nonveg", "allergens": [], "city": "Pune"})
    chat(client, headers, "mujhe peanut se allergy hai")
    response = chat(client, headers, "peanut chikki")
    assert response["refused"] is True
    assert response["cart"]["items"] == []


def test_allergy_mentioned_inside_order_still_orders(client, make_user):
    headers, _ = make_user({"diet": "nonveg", "allergens": [], "city": "Pune"})
    response = chat(
        client, headers, "bhai veg dinner chahiye under 400, peanut allergy hai"
    )
    assert response["needs_confirmation"] is True
    assert response["preview"]["total"] <= 400
    profile = client.get("/api/profile", headers=headers).json()["profile"]
    assert "peanut" in profile["allergens"]


@pytest.mark.parametrize(
    "message",
    ["bhai khana chahiye", "kuch bhi", "something nice", "bhook lagi hai"],
)
def test_vague_requests_ask_not_guess(client, make_user, message):
    headers, _ = make_user({"diet": "nonveg", "allergens": [], "city": "Pune"})
    response = chat(client, headers, message)
    assert response["clarifying_question"] is True
    assert response["cart"]["items"] == []


def test_unavailable_dish_substitution_is_disclosed(client, make_user):
    # Pune has no Biryani-cuisine restaurants in the dataset.
    headers, _ = make_user({"diet": "nonveg", "allergens": [], "city": "Pune"})
    response = chat(client, headers, "biryani khani hai")
    if response["cart"]["items"] and "biryani" not in response["cart"]["items"][0]["name"].lower():
        assert response["substitution"], "substitute must be disclosed, not silent"
        assert "biryani" in response["reply"].lower()


def test_closed_restaurant_chat_refusal(client, make_user):
    # R013 Spice Junction 13 (Bengaluru) is closed in the dataset.
    headers, _ = make_user({"diet": "nonveg", "allergens": [], "city": "Bengaluru"})
    response = chat(client, headers, "order from Spice Junction 13")
    assert response["order"] is None
    assert response["cart"]["items"] == []
    assert "closed" in response["reply"].lower()
