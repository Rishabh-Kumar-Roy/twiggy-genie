"""Every suggestion chip the agent emits must round-trip: fed back
verbatim in a plausible state, it is handled sensibly — never an
off-topic decline (the "Yes, place it" comma bug).

The AST test at the bottom fails if a new literal suggestion is added
to agent.py without a round-trip case here.
"""

import ast
from pathlib import Path

import pytest

from app.agent import normalize_input
from conftest import chat

PUNE_NONVEG = {"diet": "nonveg", "allergens": [], "city": "Pune"}
PUNE_VEG = {"diet": "veg", "allergens": [], "city": "Pune"}
OFF_TOPIC = ("only do food ordering", "sirf khana order karta hun",
             "outside my kitchen")


def assert_not_off_topic(response):
    reply = response["reply"].lower()
    assert not any(phrase in reply for phrase in OFF_TOPIC), response["reply"]


def names(response):
    return [i["name"] for i in response["cart"]["items"]]


def test_normalize_input_canonicalizes():
    cases = {
        "Yes, place it": "yes place it",
        "No, show options": "no show options",
        "quantity -3": "quantity 3",
        "under-300": "under 300",
        "non-veg chalega": "nonveg chalega",
        "non veg chalega": "nonveg chalega",
        "I'm hungry": "i am hungry",
        "what's in my cart?": "what is in my cart",
        "nahin, chahie": "nahi chahiye",
        "dikhaao": "dikhao",
        "karado": "kar do",
        "jain khana, 4 logo ke liye": "jain khana 4 log ke liye",
        "₹300 ke andar": "₹300 ke andar",
        "spicy khana!!!": "spicy khana",
    }
    for raw, expected in cases.items():
        assert normalize_input(raw) == expected, raw


# (suggestion, profile, setup messages) — assertion per suggestion below.
ROUNDTRIP = [
    ("Yes, place it", PUNE_NONVEG, ["butter chicken chahiye", "Add a dessert"]),
    ("Make it two", PUNE_NONVEG, ["butter chicken chahiye"]),
    ("Add a dessert", PUNE_NONVEG, ["butter chicken chahiye"]),
    ("Cancel", PUNE_NONVEG, ["butter chicken chahiye"]),
    ("Track my order", PUNE_NONVEG, ["butter chicken chahiye", "yes"]),
    ("Order the usual again", PUNE_NONVEG, ["butter chicken chahiye", "yes"]),
    ("Yes", PUNE_VEG, ["chicken biryani chahiye"]),
    ("No, show options", PUNE_NONVEG, ["order from Spice House 7"]),
    ("Yes, add the alternative", PUNE_VEG, ["chicken biryani chahiye"]),
    ("Show other options", PUNE_NONVEG, ["butter chicken chahiye"]),
    ("Something spicy", PUNE_NONVEG, []),
    ("A light lunch", PUNE_NONVEG, []),
    ("Show restaurants", PUNE_NONVEG, []),
    ("The cheaper one", PUNE_NONVEG, ["butter chicken chahiye"]),
    ("The faster one", PUNE_NONVEG, ["butter chicken chahiye"]),
    ("Jain only", PUNE_NONVEG, ["butter chicken chahiye"]),
    ("Dusra kuch dikhao", PUNE_NONVEG, ["butter chicken chahiye"]),
    ("Yes, swap it in", PUNE_NONVEG, ["butter chicken chahiye", "pizza bhi"]),
    # default_suggestions() contents, both diet variants.
    ("Something spicy under 300", PUNE_NONVEG, []),
    ("Chicken biryani for two", PUNE_NONVEG, []),
    ("A light veg lunch", PUNE_VEG, []),
    ("Paneer biryani", PUNE_VEG, []),
    ("Both", PUNE_NONVEG,
     ["Schezwan fried rice", "add a dessert", "Make it two"]),
    ("Swap it", PUNE_NONVEG,
     ["veg dinner chahiye under 400", "actually non-veg chalega"]),
    ("Keep this", PUNE_NONVEG,
     ["veg dinner chahiye under 400", "actually non-veg chalega"]),
]


@pytest.mark.parametrize(
    "suggestion,profile,setup", ROUNDTRIP,
    ids=[case[0] for case in ROUNDTRIP],
)
def test_suggestion_roundtrip(client, make_user, suggestion, profile, setup):
    headers, _ = make_user(profile)
    before = None
    for message in setup:
        before = chat(client, headers, message)

    response = chat(client, headers, suggestion)
    assert_not_off_topic(response)
    items = response["cart"]["items"]

    if suggestion == "Yes, place it":
        assert response["order"], response["reply"]
    elif suggestion == "Make it two":
        assert items[0]["quantity"] == 2
    elif suggestion == "Add a dessert":
        assert len(items) == 2, response["reply"]
    elif suggestion == "Cancel":
        assert items == []
    elif suggestion == "Track my order":
        assert before["order"]["order_id"] in response["reply"]
    elif suggestion == "Order the usual again":
        assert items and response["needs_confirmation"]
    elif suggestion in {"Yes", "Yes, add the alternative"}:
        assert items, response["reply"]
        assert all(i["veg_type"] == "veg" for i in items)
    elif suggestion in {"No, show options", "Show other options"}:
        # A real list of alternatives, cart untouched, tappable chips.
        assert response["clarifying_question"], response["reply"]
        assert response["suggestions"], response["reply"]
        assert names(response) == (names(before) if before else [])
        picked = chat(client, headers, response["suggestions"][0])
        assert_not_off_topic(picked)
        assert len(picked["cart"]["items"]) == 1, picked["reply"]
    elif suggestion == "Something spicy":
        assert items and items[0]["spice_level"] >= 3
    elif suggestion in {"A light lunch", "A light veg lunch"}:
        assert items, response["reply"]
    elif suggestion == "Show restaurants":
        assert items == []
        assert response["suggestions"], response["reply"]
        picked = chat(client, headers, response["suggestions"][0])
        assert_not_off_topic(picked)
        assert picked["cart"]["items"], picked["reply"]
    elif suggestion == "The cheaper one":
        assert len(items) == 1
        assert response["cart"]["total"] <= before["cart"]["total"]
    elif suggestion == "The faster one":
        assert len(items) == 1
        assert response["cart"]["eta_minutes"] <= before["cart"]["eta_minutes"]
    elif suggestion == "Jain only":
        assert items and all(i["jain_friendly"] for i in items)
    elif suggestion == "Yes, swap it in":
        # Dataset-gap alternative replaces the main, never duplicates it.
        assert len(items) == 1, response["reply"]
        assert "Butter Chicken" not in names(response)[0]
    elif suggestion == "Dusra kuch dikhao":
        assert len(items) == 1
        assert names(response) != names(before)
    elif suggestion == "Something spicy under 300":
        assert items and response["cart"]["total"] <= 300
    elif suggestion == "Chicken biryani for two":
        assert items and items[0]["quantity"] == 2
    elif suggestion == "Both":
        assert len(items) == 2
        assert all(i["quantity"] == 2 for i in items), response["reply"]
    elif suggestion == "Swap it":
        assert items and items[0]["veg_type"] == "nonveg", response["reply"]
    elif suggestion == "Keep this":
        assert items and items[0]["veg_type"] == "veg", response["reply"]
        assert names(response) == names(before)
    elif suggestion == "Paneer biryani":
        assert items and all(i["veg_type"] == "veg" for i in items)


@pytest.mark.parametrize("phrase", [
    "Yes, place it", "haan, place kar do", "yes please place it",
    "OK, confirm karo", "pakka, order kar do",
])
def test_confirmation_phrase_variants(client, make_user, phrase):
    headers, _ = make_user(PUNE_NONVEG)
    chat(client, headers, "butter chicken chahiye")
    response = chat(client, headers, phrase)
    assert_not_off_topic(response)
    assert response["order"], response["reply"]


def test_every_literal_suggestion_is_covered():
    """No chip without a round-trip case: collect literal suggestions=
    strings from agent.py and require each in ROUNDTRIP (default
    suggestions are covered too)."""
    source = Path(__file__).parent.parent / "app" / "agent.py"
    tree = ast.parse(source.read_text())
    literals = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.keyword) and node.arg == "suggestions":
            for element in getattr(node.value, "elts", []):
                if isinstance(element, ast.Constant) and isinstance(
                    element.value, str
                ):
                    literals.add(element.value)
        if isinstance(node, ast.FunctionDef) and node.name == "default_suggestions":
            for child in ast.walk(node):
                if isinstance(child, ast.List):
                    literals.update(
                        e.value for e in child.elts
                        if isinstance(e, ast.Constant)
                        and isinstance(e.value, str)
                    )
    covered = {case[0] for case in ROUNDTRIP}
    assert literals <= covered, (
        f"suggestions without round-trip tests: {sorted(literals - covered)}"
    )
