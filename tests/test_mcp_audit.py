"""MCP/API evaluator-audit regressions (26 Dec).

Critical: concurrent place_order with one confirmation_id created
duplicate orders. Also: search query bypassed veg/diet/price filters,
unknown allergen spellings were silently dropped, and type confusion
(arguments as a list, Infinity budget) produced 500s.
"""

from conftest import chat  # noqa: F401  (ensures conftest env setup)


def test_search_query_respects_diet_filters(client, make_user):
    headers, _ = make_user(
        {"diet": "veg", "allergens": ["peanut"], "city": "Bengaluru"}
    )
    data = client.get(
        "/api/restaurants?query=chicken&veg_only=true&diet_safe=true",
        headers=headers,
    ).json()
    for rest in data["restaurants"]:
        for name in rest.get("matching_dishes") or []:
            assert "chicken" not in name.lower(), rest


def test_unknown_allergen_rejected_not_dropped(client):
    response = client.post(
        "/api/eval/token", json={"allergens": ["sesame"]}
    )
    assert response.status_code == 400
    assert response.json()["code"] == "invalid_allergens"


def test_allergen_plural_aliases_accepted(client, make_user):
    headers, _ = make_user(
        {"diet": "nonveg", "allergens": ["groundnuts", "tree nuts"],
         "city": "Pune"}
    )
    profile = client.get("/api/profile", headers=headers).json()
    allergens = profile.get("allergens") or profile["profile"]["allergens"]
    assert set(allergens) == {"peanut", "tree_nut"}


def test_negative_quantity_and_budget_rejected(client, make_user):
    headers, _ = make_user({"diet": "nonveg", "allergens": [], "city": "Pune"})
    response = client.post(
        "/api/cart/items", headers=headers,
        json={"dish_id": "D0001", "quantity": -1},
    )
    assert response.status_code == 400
    response = client.put(
        "/api/profile", headers=headers, json={"budget": -50}
    )
    assert response.status_code == 400


def test_mcp_type_confusion_is_structured_error(client, make_user):
    headers, _ = make_user({"diet": "nonveg", "allergens": [], "city": "Pune"})
    response = client.post(
        "/mcp", headers=headers,
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
              "params": {"name": "view_cart", "arguments": [1, 2]}},
    )
    assert response.status_code == 200
    assert response.json()["error"]["code"] == -32602


def test_mcp_notification_does_not_execute(client, make_user):
    headers, _ = make_user(
        {"diet": "nonveg", "allergens": [], "city": "Bengaluru"}
    )
    response = client.post(
        "/mcp", headers=headers,
        json={"jsonrpc": "2.0", "method": "tools/call",
              "params": {"name": "add_to_cart",
                         "arguments": {"dish_id": "D0001"}}},
    )
    assert response.status_code == 202
    cart = client.get("/api/cart", headers=headers).json()
    assert cart["item_count"] == 0
