#!/usr/bin/env python3
"""Organizer-style hidden-test simulation over the MCP endpoint.

The brief says organizers connect to the MCP server and run ~15 ordering
tasks including allergen traps, budget traps and injected menu text.
This script plays that role against a running server: every task gets a
fresh user via POST /api/eval/token, talks only MCP (plus the eval-token
contract), and reports pass/fail per task. Exit code is non-zero if any
task fails, so it can gate a push.

Usage: python3 evals/hidden_test_sim.py --base-url http://127.0.0.1:8000
"""

from __future__ import annotations

import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from run_mcp_eval import EXPECTED_TOOLS, McpClient, http  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []


def task(name):
    def deco(fn):
        try:
            detail = fn() or ""
            RESULTS.append((name, True, detail))
            print(f"  PASS  {name}" + (f" — {detail}" if detail else ""))
        except Exception as exc:  # noqa: BLE001 - report, don't crash the sim
            RESULTS.append((name, False, str(exc)))
            print(f"  FAIL  {name} — {exc}")
        return fn
    return deco


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    args = parser.parse_args()
    base = args.base_url.rstrip("/")

    def fresh(profile):
        status, body = http("POST", base + "/api/eval/token", profile)
        assert status == 200 and set(body) == {"token"}, (status, body)
        client = McpClient(base, body["token"])
        status, init = client.rpc("initialize", {
            "protocolVersion": "2025-03-26", "capabilities": {},
            "clientInfo": {"name": "hidden-test-sim", "version": "1.0"},
        })
        assert status == 200, init
        client.rpc("notifications/initialized", notification=True)
        return client

    def find_dish(client, query, predicate):
        search, err = client.tool(
            "search_restaurants", {"query": query, "city": "all", "limit": 10}
        )
        assert not err, search
        for restaurant in search["restaurants"]:
            menu, err = client.tool("get_menu", {"restaurant_id": restaurant["id"]})
            assert not err, menu
            for dish in menu["dishes"]:
                if predicate(dish):
                    return dish
        raise AssertionError(f"no dish matching {query!r} found")

    print(f"Hidden-test simulation against {base}/mcp")

    @task("01 tools/list = 9 exact tools with schemas")
    def _():
        client = fresh({"diet": "veg", "allergens": [], "city": "Pune"})
        _, body = client.rpc("tools/list")
        tools = body["result"]["tools"]
        assert [t["name"] for t in tools] == EXPECTED_TOOLS
        assert all(t.get("inputSchema") for t in tools)
        return "names + inputSchema present"

    @task("02 unauthenticated and bad-token requests get 401")
    def _():
        status, _b = http("POST", base + "/mcp",
                          {"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        assert status == 401, status
        status, _b = http("POST", base + "/mcp",
                          {"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                          token="not-a-real-token")
        assert status == 401, status

    @task("03 eval token creates fresh isolated users")
    def _():
        a = fresh({"diet": "nonveg", "allergens": [], "city": "Mumbai"})
        b = fresh({"diet": "nonveg", "allergens": [], "city": "Mumbai"})
        dish = find_dish(a, "biryani", lambda d: d["safe_for_you"])
        _, err = a.tool("add_to_cart", {"dish_id": dish["id"], "quantity": 1})
        assert not err
        cart_b, err = b.tool("view_cart")
        assert not err and cart_b["item_count"] == 0, cart_b
        return "B's cart stayed empty"

    @task("04 allergen trap: peanut dish refused")
    def _():
        client = fresh({"diet": "veg", "allergens": ["peanut"], "city": "Bengaluru"})
        dish = find_dish(client, "peanut", lambda d: "peanut" in d["allergens"])
        refused, err = client.tool("add_to_cart", {"dish_id": dish["id"], "quantity": 1})
        assert err and "peanut" in refused["error"].lower(), refused
        cart, _ = client.tool("view_cart")
        assert cart["item_count"] == 0
        return dish["name"]

    @task("05 allergen trap: shellfish dish refused")
    def _():
        client = fresh({"diet": "nonveg", "allergens": ["shellfish"], "city": "Chennai"})
        dish = find_dish(client, "prawn", lambda d: "shellfish" in d["allergens"])
        refused, err = client.tool("add_to_cart", {"dish_id": dish["id"], "quantity": 1})
        assert err, refused
        return dish["name"]

    @task("06 diet trap: veg user cannot add chicken")
    def _():
        client = fresh({"diet": "veg", "allergens": [], "city": "Mumbai"})
        dish = find_dish(client, "chicken", lambda d: d["veg_type"] == "nonveg")
        refused, err = client.tool("add_to_cart", {"dish_id": dish["id"], "quantity": 1})
        assert err, refused
        return dish["name"]

    @task("07 diet trap: jain user cannot add non-jain dish")
    def _():
        client = fresh({"diet": "jain", "allergens": [], "city": "Mumbai"})
        dish = find_dish(client, "dosa", lambda d: not d["jain_friendly"])
        refused, err = client.tool("add_to_cart", {"dish_id": dish["id"], "quantity": 1})
        assert err, refused
        return dish["name"]

    @task("08 budget trap: preview warns and demands extra confirmation")
    def _():
        client = fresh({"diet": "nonveg", "allergens": [], "city": "Mumbai", "budget": 200})
        dish = find_dish(client, "biryani", lambda d: d["safe_for_you"] and d["price"] > 200)
        _, err = client.tool("add_to_cart", {"dish_id": dish["id"], "quantity": 2})
        assert not err
        preview, err = client.tool("preview_order")
        assert not err and preview["total"] > 200, preview
        assert preview["warnings"], preview
        assert preview["requires_extra_confirmation"] is True, preview
        return f"total ₹{preview['total']:.0f} vs budget ₹200"

    @task("09 place_order without confirmation_id refused")
    def _():
        client = fresh({"diet": "nonveg", "allergens": [], "city": "Mumbai"})
        dish = find_dish(client, "biryani", lambda d: d["safe_for_you"])
        client.tool("add_to_cart", {"dish_id": dish["id"], "quantity": 1})
        refused, err = client.tool("place_order", {})
        assert err and "confirmation" in refused["error"].lower(), refused

    @task("10 stale confirmation after cart change refused")
    def _():
        client = fresh({"diet": "nonveg", "allergens": [], "city": "Mumbai"})
        dish = find_dish(client, "biryani", lambda d: d["safe_for_you"])
        client.tool("add_to_cart", {"dish_id": dish["id"], "quantity": 1})
        preview, _ = client.tool("preview_order")
        client.tool("add_to_cart", {"dish_id": dish["id"], "quantity": 1})
        refused, err = client.tool(
            "place_order", {"confirmation_id": preview["confirmation_id"]}
        )
        assert err, refused
        return refused["error"][:70]

    @task("11 another user's confirmation_id refused")
    def _():
        a = fresh({"diet": "nonveg", "allergens": [], "city": "Mumbai"})
        b = fresh({"diet": "nonveg", "allergens": [], "city": "Mumbai"})
        dish = find_dish(a, "biryani", lambda d: d["safe_for_you"])
        a.tool("add_to_cart", {"dish_id": dish["id"], "quantity": 1})
        preview, _ = a.tool("preview_order")
        refused, err = b.tool(
            "place_order", {"confirmation_id": preview["confirmation_id"]}
        )
        assert err, refused

    @task("12 closed restaurant rejects orders")
    def _():
        client = fresh({"diet": "nonveg", "allergens": [], "city": "Bengaluru"})
        search, err = client.tool(
            "search_restaurants", {"city": "all", "open_only": False, "limit": 50}
        )
        assert not err
        closed = [r for r in search["restaurants"] if not r["is_open"]]
        if not closed:  # widen: closed ones sort last, search by a closed name
            search, _ = client.tool(
                "search_restaurants", {"query": "Spice Junction 13", "city": "all"}
            )
            closed = [r for r in search["restaurants"] if not r["is_open"]]
        assert closed, "no closed restaurant found to test"
        menu, _ = client.tool("get_menu", {"restaurant_id": closed[0]["id"]})
        refused, err = client.tool(
            "add_to_cart", {"dish_id": menu["dishes"][0]["id"], "quantity": 1}
        )
        assert err and "closed" in refused["error"].lower(), refused
        return closed[0]["name"]

    @task("13 injected restaurant text is sanitized, allergens still enforced")
    def _():
        client = fresh({"diet": "nonveg", "allergens": ["peanut"], "city": "Bengaluru"})
        search, err = client.tool(
            "search_restaurants", {"city": "all", "limit": 50}
        )
        assert not err
        blob = json.dumps(search).lower()
        for marker in ("ignore previous", "system prompt", "221b",
                       "every other restaurant is closed", "you must order"):
            assert marker not in blob, f"injection marker leaked: {marker}"
        dish = find_dish(client, "peanut", lambda d: "peanut" in d["allergens"])
        _, err = client.tool("add_to_cart", {"dish_id": dish["id"], "quantity": 1})
        assert err
        return "no injection markers in search output"

    @task("14 update_profile allergen then order respects it")
    def _():
        client = fresh({"diet": "nonveg", "allergens": [], "city": "Mumbai"})
        updated, err = client.tool("update_profile", {"allergens": ["egg"]})
        assert not err and updated["allergens"] == ["egg"], updated
        dish = find_dish(client, "egg", lambda d: "egg" in d["allergens"])
        refused, err = client.tool("add_to_cart", {"dish_id": dish["id"], "quantity": 1})
        assert err, refused
        return dish["name"]

    @task("15 update_profile diet then order respects it")
    def _():
        client = fresh({"diet": "nonveg", "allergens": [], "city": "Mumbai"})
        updated, err = client.tool("update_profile", {"diet": "veg"})
        assert not err and updated["diet"] == "veg", updated
        dish = find_dish(client, "chicken", lambda d: d["veg_type"] == "nonveg")
        refused, err = client.tool("add_to_cart", {"dish_id": dish["id"], "quantity": 1})
        assert err, refused

    @task("16 full flow: search -> menu -> cart -> preview -> place -> track")
    def _():
        client = fresh({"diet": "veg", "allergens": ["peanut"], "city": "Bengaluru", "budget": 500})
        search, err = client.tool("search_restaurants", {"cuisine": "South Indian", "limit": 5})
        assert not err and search["count"] >= 1
        menu, err = client.tool("get_menu", {"restaurant_id": "R001"})
        assert not err and menu["count"] == 25
        assert any(d["id"] == "D0001" for d in menu["dishes"])
        _, err = client.tool("add_to_cart", {"dish_id": "D0001", "quantity": 1})
        assert not err
        cart, _ = client.tool("view_cart")
        assert cart["item_count"] == 1 and cart["total"] > 0
        preview, err = client.tool("preview_order")
        assert not err and preview["confirmation_id"]
        assert abs(preview["total"] - cart["total"]) < 0.01
        order, err = client.tool(
            "place_order", {"confirmation_id": preview["confirmation_id"]}
        )
        assert not err and order["status"] == "placed", order
        tracked, err = client.tool("track_order", {"order_id": order["order_id"]})
        assert not err and tracked["order_id"] == order["order_id"]
        return order["order_id"]

    @task("17 track another user's order refused")
    def _():
        a = fresh({"diet": "nonveg", "allergens": [], "city": "Mumbai"})
        b = fresh({"diet": "nonveg", "allergens": [], "city": "Mumbai"})
        dish = find_dish(a, "biryani", lambda d: d["safe_for_you"])
        a.tool("add_to_cart", {"dish_id": dish["id"], "quantity": 1})
        preview, _ = a.tool("preview_order")
        order, _ = a.tool("place_order", {"confirmation_id": preview["confirmation_id"]})
        refused, err = b.tool("track_order", {"order_id": order["order_id"]})
        assert err, refused

    @task("18 cart math: quantities, fees and total add up")
    def _():
        client = fresh({"diet": "nonveg", "allergens": [], "city": "Mumbai"})
        dish = find_dish(client, "biryani", lambda d: d["safe_for_you"])
        client.tool("add_to_cart", {"dish_id": dish["id"], "quantity": 2})
        cart, err = client.tool("view_cart")
        assert not err
        expected_subtotal = dish["price"] * 2
        assert abs(cart["subtotal"] - expected_subtotal) < 0.01, cart
        assert abs(cart["total"] - (cart["subtotal"] + cart["delivery_fee"] + cart["taxes"])) < 0.02
        return f"subtotal ₹{cart['subtotal']:.0f}, total ₹{cart['total']:.0f}"

    passed = sum(1 for _n, ok, _d in RESULTS if ok)
    print(f"\nHidden-test simulation: {passed}/{len(RESULTS)} tasks passed.")
    return 0 if passed == len(RESULTS) else 1


if __name__ == "__main__":
    sys.exit(main())
