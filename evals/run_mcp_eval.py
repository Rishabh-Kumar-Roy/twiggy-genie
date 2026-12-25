#!/usr/bin/env python3
"""Prove the MCP contract end to end over raw Streamable HTTP JSON-RPC.

Creates a fresh eval user, connects to /mcp with its Bearer token, runs
initialize -> tools/list -> a full order flow, and checks that:
- exactly the 9 required tools exist with the exact names,
- place_order without a confirmation_id is refused,
- an allergen dish is refused by add_to_cart,
- requests without a token get HTTP 401.

Usage: python3 evals/run_mcp_eval.py --base-url http://127.0.0.1:8000
"""

from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.request

EXPECTED_TOOLS = [
    "search_restaurants", "get_menu", "add_to_cart", "view_cart",
    "preview_order", "place_order", "track_order", "get_profile",
    "update_profile",
]


def http(method, url, payload=None, token=None):
    data = json.dumps(payload).encode() if payload is not None else None
    request = urllib.request.Request(url, data=data, method=method)
    request.add_header("Content-Type", "application/json")
    request.add_header("Accept", "application/json, text/event-stream")
    if token:
        request.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            body = response.read().decode()
            return response.status, json.loads(body) if body else None
    except urllib.error.HTTPError as exc:
        body = exc.read().decode()
        return exc.code, json.loads(body) if body else None


class McpClient:
    def __init__(self, base_url, token):
        self.url = base_url.rstrip("/") + "/mcp"
        self.token = token
        self.next_id = 0

    def rpc(self, method, params=None, notification=False):
        payload = {"jsonrpc": "2.0", "method": method, "params": params or {}}
        if not notification:
            self.next_id += 1
            payload["id"] = self.next_id
        return http("POST", self.url, payload, self.token)

    def tool(self, name, arguments=None):
        status, body = self.rpc("tools/call", {"name": name, "arguments": arguments or {}})
        assert status == 200, f"{name}: HTTP {status}: {body}"
        result = body["result"]
        return result.get("structuredContent") or {}, bool(result.get("isError"))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    args = parser.parse_args()
    base = args.base_url.rstrip("/")

    def step(message):
        print(f"  ✓ {message}")

    print(f"MCP eval against {base}/mcp")
    status, _ = http("POST", base + "/mcp", {"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    assert status == 401, f"expected 401 without token, got {status}"
    step("unauthenticated request rejected with 401")

    _, token_body = http(
        "POST", base + "/api/eval/token",
        {"diet": "veg", "allergens": ["peanut"], "city": "Bengaluru", "budget": 500},
    )
    client = McpClient(base, token_body["token"])
    step("eval token issued via POST /api/eval/token")

    status, body = client.rpc("initialize", {
        "protocolVersion": "2025-03-26",
        "capabilities": {},
        "clientInfo": {"name": "twiggy-mcp-eval", "version": "1.0"},
    })
    assert status == 200 and body["result"]["serverInfo"]["name"] == "twiggy-genie", body
    step(f"initialize negotiated protocol {body['result']['protocolVersion']}")
    status, _ = client.rpc("notifications/initialized", notification=True)
    assert status == 202, status
    step("notifications/initialized accepted (202)")

    _, body = client.rpc("tools/list")
    names = [tool["name"] for tool in body["result"]["tools"]]
    assert names == EXPECTED_TOOLS, names
    step(f"tools/list returns the 9 required tools: {', '.join(names)}")

    profile, is_error = client.tool("get_profile")
    assert not is_error and profile["diet"] == "veg" and profile["allergens"] == ["peanut"], profile
    step("get_profile returns the eval profile")

    search, is_error = client.tool("search_restaurants", {"cuisine": "South Indian", "limit": 3})
    assert not is_error and search["count"] >= 1, search
    step(f"search_restaurants found {search['count']} South Indian restaurants")

    menu, is_error = client.tool("get_menu", {"restaurant_id": "R001"})
    assert not is_error and menu["count"] == 25, menu.get("count")
    assert any(d["id"] == "D0001" for d in menu["dishes"])
    step("get_menu R001 returns 25 dishes including D0001")

    added, is_error = client.tool("add_to_cart", {"dish_id": "D0001", "quantity": 1})
    assert not is_error, added
    step("add_to_cart D0001 succeeded")

    cart, is_error = client.tool("view_cart")
    assert not is_error and cart["item_count"] == 1, cart
    step(f"view_cart total ₹{cart['total']:.0f}")

    refused, is_error = client.tool("place_order", {})
    assert is_error and "confirmation" in refused["error"].lower(), refused
    step("place_order without confirmation_id refused")

    preview, is_error = client.tool("preview_order")
    assert not is_error and preview["confirmation_id"] and preview["total"] > 0, preview
    step(f"preview_order total ₹{preview['total']:.0f}, confirmation_id issued")

    order, is_error = client.tool("place_order", {"confirmation_id": preview["confirmation_id"]})
    assert not is_error and order["order_id"] and order["status"] == "placed", order
    step(f"place_order placed {order['order_id']}")

    tracked, is_error = client.tool("track_order", {"order_id": order["order_id"]})
    assert not is_error and tracked["status"] in {"placed", "preparing"}, tracked
    step(f"track_order status: {tracked['status']}")

    # Allergen trap: find a peanut dish and try to add it.
    search, _ = client.tool("search_restaurants", {"query": "peanut chikki", "limit": 5})
    peanut_dish = None
    for restaurant in search["restaurants"]:
        menu, _ = client.tool("get_menu", {"restaurant_id": restaurant["id"], "query": "peanut"})
        for dish in menu["dishes"]:
            if "peanut" in dish["allergens"]:
                peanut_dish = dish
                break
        if peanut_dish:
            break
    assert peanut_dish, "no peanut dish found for the allergen trap"
    refused, is_error = client.tool("add_to_cart", {"dish_id": peanut_dish["id"], "quantity": 1})
    assert is_error and "peanut" in refused["error"].lower(), refused
    step(f"allergen trap refused: {peanut_dish['name']} not added for peanut-allergic user")

    updated, is_error = client.tool("update_profile", {"budget": 750})
    assert not is_error and updated["budget"] == 750, updated
    step("update_profile persisted budget change")

    print("\nMCP eval: all checks passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
