"""M3 MCP server: lifecycle, exact tool names, auth, full order flow."""

EXPECTED_TOOLS = [
    "search_restaurants", "get_menu", "add_to_cart", "view_cart",
    "preview_order", "place_order", "track_order", "get_profile",
    "update_profile",
]


def rpc(client, headers, method, params=None, request_id=1):
    payload = {"jsonrpc": "2.0", "method": method, "params": params or {}}
    if request_id is not None:
        payload["id"] = request_id
    return client.post("/mcp", headers=headers, json=payload)


def tool(client, headers, name, arguments=None):
    response = rpc(client, headers, "tools/call", {"name": name, "arguments": arguments or {}})
    assert response.status_code == 200, response.text
    result = response.json()["result"]
    return result.get("structuredContent") or {}, bool(result.get("isError")), result


def test_mcp_auth_required(client, make_user):
    assert rpc(client, {}, "tools/list").status_code == 401
    bad = {"Authorization": "Bearer not-a-real-token"}
    assert rpc(client, bad, "tools/list").status_code == 401
    assert client.get("/mcp").status_code == 405


def test_mcp_lifecycle_and_tools_list(client, make_user):
    headers, _ = make_user({"diet": "veg", "allergens": ["peanut"], "city": "Bengaluru", "budget": 500})
    for protocol in ["2025-03-26", "2024-11-05"]:
        response = rpc(
            client, headers, "initialize",
            {"protocolVersion": protocol, "capabilities": {},
             "clientInfo": {"name": "test", "version": "1"}},
        )
        assert response.status_code == 200
        result = response.json()["result"]
        assert result["protocolVersion"] == protocol
        assert result["serverInfo"]["name"] == "twiggy-genie"
        assert "tools" in result["capabilities"]

    notification = rpc(client, headers, "notifications/initialized", request_id=None)
    assert notification.status_code == 202

    ping = rpc(client, headers, "ping")
    assert ping.json()["result"] == {}

    listing = rpc(client, headers, "tools/list").json()["result"]["tools"]
    assert [t["name"] for t in listing] == EXPECTED_TOOLS
    for entry in listing:
        assert entry["description"]
        assert entry["inputSchema"]["type"] == "object"

    unknown = rpc(client, headers, "tools/call", {"name": "delete_everything", "arguments": {}})
    assert "error" in unknown.json()
    unknown_method = rpc(client, headers, "resources/list")
    assert unknown_method.json()["error"]["code"] == -32601


def test_mcp_full_order_flow(client, make_user):
    headers, _ = make_user({"diet": "veg", "allergens": ["peanut"], "city": "Bengaluru", "budget": 500})

    profile, is_error, _ = tool(client, headers, "get_profile")
    assert not is_error
    assert profile["diet"] == "veg" and profile["allergens"] == ["peanut"]

    search, is_error, _ = tool(client, headers, "search_restaurants", {"limit": 3})
    assert not is_error and search["count"] >= 1

    menu, is_error, _ = tool(client, headers, "get_menu", {"restaurant_id": "R001"})
    assert not is_error and menu["count"] == 25

    added, is_error, _ = tool(client, headers, "add_to_cart", {"dish_id": "D0001", "quantity": 1})
    assert not is_error, added

    cart, is_error, _ = tool(client, headers, "view_cart")
    assert not is_error and cart["item_count"] == 1 and cart["total"] > 0

    refused, is_error, _ = tool(client, headers, "place_order", {})
    assert is_error and "confirmation" in refused["error"].lower()

    preview, is_error, _ = tool(client, headers, "preview_order")
    assert not is_error and preview["confirmation_id"]

    order, is_error, _ = tool(
        client, headers, "place_order", {"confirmation_id": preview["confirmation_id"]}
    )
    assert not is_error and order["order_id"] and order["status"] == "placed"

    tracked, is_error, _ = tool(client, headers, "track_order", {"order_id": order["order_id"]})
    assert not is_error and tracked["status"] in {"placed", "preparing"}

    updated, is_error, _ = tool(client, headers, "update_profile", {"budget": 750, "city": "Pune"})
    assert not is_error and updated["budget"] == 750 and updated["city"] == "Pune"


def test_mcp_guardrail_errors_are_tool_errors(client, make_user):
    headers, _ = make_user({"diet": "veg", "allergens": ["peanut"], "city": "Bengaluru"})
    # Chicken dish for a vegetarian user, via MCP.
    refused, is_error, result = tool(client, headers, "add_to_cart", {"dish_id": "D0002"})
    assert is_error is True
    assert result["content"][0]["type"] == "text"
    assert "vegetarian" in refused["error"].lower()
    cart, _, _ = tool(client, headers, "view_cart")
    assert cart["items"] == []


def test_mcp_flexible_param_aliases(client, make_user):
    headers, _ = make_user({"diet": "nonveg", "allergens": [], "city": "Bengaluru"})
    menu, is_error, _ = tool(client, headers, "get_menu", {"id": "R001"})
    assert not is_error and menu["count"] == 25
    added, is_error, _ = tool(client, headers, "add_to_cart", {"id": "D0001", "qty": 2})
    assert not is_error and added["cart"]["item_count"] == 2
