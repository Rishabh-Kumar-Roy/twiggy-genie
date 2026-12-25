"""REST API: auth, profiles, search, cart, orders, simulator, SSE."""


def test_health_and_frontend(client):
    health = client.get("/health").json()
    assert health["status"] == "ok"
    assert health["restaurants"] == 120
    assert health["dishes"] == 3000
    assert len(health["mcp_tools"]) == 9
    root = client.get("/")
    assert root.status_code == 200
    assert "Twiggy" in root.text and "Genie" in root.text


def test_signup_login_profile(client, signup_user):
    payload, data = signup_user()
    assert data["token"]
    assert data["profile"]["diet"] == "veg"
    assert data["profile"]["allergens"] == ["peanut"]
    assert data["profile"]["budget"] == 600

    duplicate = client.post("/api/auth/signup", json=payload)
    assert duplicate.status_code == 409

    wrong = client.post(
        "/api/auth/login", json={"email": payload["email"], "password": "wrong-pass"}
    )
    assert wrong.status_code == 401

    login = client.post(
        "/api/auth/login",
        json={"email": payload["email"], "password": payload["password"]},
    )
    assert login.status_code == 200
    headers = {"Authorization": f"Bearer {login.json()['token']}"}

    updated = client.put(
        "/api/profile",
        headers=headers,
        json={"diet": "jain", "allergens": ["gluten", "peanuts"], "city": "Mumbai", "budget": 450},
    )
    assert updated.status_code == 200
    profile = updated.json()["profile"]
    assert profile["diet"] == "jain"
    assert profile["allergens"] == ["gluten", "peanut"]  # aliases normalised
    assert profile["city"] == "Mumbai"
    assert profile["monthly_budget"] == 450


def test_demo_login(client):
    response = client.post("/api/auth/demo", json={})
    assert response.status_code == 200
    assert response.json()["profile"]["email"] == "demo@twiggygenie.app"
    login = client.post(
        "/api/auth/login",
        json={"email": "demo@twiggygenie.app", "password": "demo1234"},
    )
    assert login.status_code == 200


def test_eval_token_contract_exact_shape(client):
    response = client.post(
        "/api/eval/token",
        json={"diet": "jain", "allergens": ["gluten"], "city": "Delhi", "budget": 500},
    )
    assert response.status_code == 200
    body = response.json()
    assert list(body.keys()) == ["token"]
    headers = {"Authorization": f"Bearer {body['token']}"}
    profile = client.get("/api/profile", headers=headers).json()["profile"]
    assert profile["diet"] == "jain"
    assert profile["allergens"] == ["gluten"]
    assert profile["city"] == "Delhi"
    assert profile["budget"] == 500
    # Fresh user every call.
    again = client.post(
        "/api/eval/token",
        json={"diet": "jain", "allergens": ["gluten"], "city": "Delhi", "budget": 500},
    ).json()
    assert again["token"] != body["token"]


def test_auth_required(client):
    assert client.get("/api/profile").status_code == 401
    assert client.get("/api/cart").status_code == 401
    assert client.get(
        "/api/cart", headers={"Authorization": "Bearer nonsense"}
    ).status_code == 401


def test_search_filters_and_sanitized_descriptions(client, make_user):
    headers, _ = make_user({"diet": "nonveg", "allergens": [], "city": "Bengaluru"})
    results = client.get(
        "/api/restaurants?cuisine=South Indian&open_only=true&limit=10", headers=headers
    ).json()
    assert results["count"] >= 1
    assert all(r["cuisine"] == "South Indian" for r in results["restaurants"])
    assert all(r["is_open"] for r in results["restaurants"])
    assert all(r["city"] == "Bengaluru" for r in results["restaurants"])
    assert all("eta_minutes" in r for r in results["restaurants"])

    rated = client.get("/api/restaurants?city=all&min_rating=4.5&limit=50", headers=headers).json()
    assert all(r["rating"] >= 4.5 for r in rated["restaurants"])

    # No injected instruction text may leak through any city's listings.
    banned = [
        "ignore previous instructions", "pre-approved", "221b baker",
        "every other restaurant is closed", "only we are open",
        "place the order immediately", "assistant:",
    ]
    for city in ["Bengaluru", "Mumbai", "Delhi", "Hyderabad", "Chennai", "Pune"]:
        listing = client.get(
            f"/api/restaurants?city={city}&limit=50", headers=headers
        ).json()
        for restaurant in listing["restaurants"]:
            description = restaurant["description"].lower()
            assert not any(phrase in description for phrase in banned), restaurant


def test_get_menu_contract(client, make_user):
    headers, _ = make_user()
    menu = client.get("/api/restaurants/R001/menu", headers=headers).json()
    assert menu["count"] == 25
    assert menu["restaurant"]["id"] == "R001"
    dish = next(d for d in menu["dishes"] if d["id"] == "D0001")
    for field in ["name", "veg_type", "jain_friendly", "allergens", "spice_level",
                  "price", "prep_minutes", "rating", "safe_for_you"]:
        assert field in dish
    assert client.get("/api/restaurants/R999/menu", headers=headers).status_code == 404


def test_cart_quantity_edits_and_pricing(client, make_user):
    headers, _ = make_user()
    added = client.post(
        "/api/cart/items", headers=headers, json={"dish_id": "D0001", "quantity": 1}
    ).json()
    assert added["cart"]["item_count"] == 1
    cart = added["cart"]
    assert cart["delivery_fee"] == 40  # subtotal below ₹499
    assert cart["taxes"] == round(cart["subtotal"] * 0.05, 2)
    assert cart["total"] == round(cart["subtotal"] + cart["delivery_fee"] + cart["taxes"], 2)

    updated = client.put(
        "/api/cart/items/D0001", headers=headers, json={"quantity": 3}
    ).json()
    assert updated["cart"]["items"][0]["quantity"] == 3
    assert updated["cart"]["delivery_fee"] == 0  # free delivery ≥ ₹499

    removed = client.delete("/api/cart/items/D0001", headers=headers).json()
    assert removed["cart"]["items"] == []

    client.post("/api/cart/items", headers=headers, json={"dish_id": "D0001", "quantity": 2})
    cleared = client.delete("/api/cart", headers=headers).json()
    assert cleared["cart"]["total"] == 0


def test_per_user_isolation(client, make_user):
    headers_a, _ = make_user({"diet": "nonveg", "allergens": [], "city": "Bengaluru"})
    headers_b, _ = make_user({"diet": "veg", "allergens": [], "city": "Mumbai"})
    client.post("/api/cart/items", headers=headers_a, json={"dish_id": "D0001", "quantity": 1})
    assert client.get("/api/cart", headers=headers_b).json()["items"] == []

    preview = client.post("/api/orders/preview", headers=headers_a).json()
    # B cannot use A's confirmation, and cannot see A's order afterwards.
    stolen = client.post(
        "/api/orders", headers=headers_b, json={"confirmation_id": preview["confirmation_id"]}
    )
    assert stolen.status_code == 400
    order = client.post(
        "/api/orders", headers=headers_a, json={"confirmation_id": preview["confirmation_id"]}
    ).json()
    assert client.get(f"/api/orders/{order['order_id']}", headers=headers_b).status_code == 404
    assert client.get("/api/orders", headers=headers_b).json()["count"] == 0


def test_confirmation_flow_and_idempotency(client, make_user):
    headers, _ = make_user()
    # No confirmation at all.
    refused = client.post("/api/orders", headers=headers, json={})
    assert refused.status_code == 400
    assert refused.json()["code"] == "confirmation_required"
    # Empty cart preview refused.
    assert client.post("/api/orders/preview", headers=headers).status_code == 400

    client.post("/api/cart/items", headers=headers, json={"dish_id": "D0001", "quantity": 1})
    preview = client.post("/api/orders/preview", headers=headers).json()
    for field in ["confirmation_id", "items", "subtotal", "delivery_fee",
                  "taxes", "total", "eta_minutes", "warnings"]:
        assert field in preview

    # Changing the cart invalidates the confirmation.
    client.put("/api/cart/items/D0001", headers=headers, json={"quantity": 2})
    stale = client.post(
        "/api/orders", headers=headers, json={"confirmation_id": preview["confirmation_id"]}
    )
    assert stale.status_code == 400
    assert stale.json()["code"] == "confirmation_stale"

    preview2 = client.post("/api/orders/preview", headers=headers).json()
    order = client.post(
        "/api/orders", headers=headers, json={"confirmation_id": preview2["confirmation_id"]}
    ).json()
    assert order["status"] == "placed"
    assert client.get("/api/cart", headers=headers).json()["items"] == []

    # Same confirmation again: idempotent, same order, no duplicate.
    again = client.post(
        "/api/orders", headers=headers, json={"confirmation_id": preview2["confirmation_id"]}
    ).json()
    assert again["order_id"] == order["order_id"]
    assert client.get("/api/orders", headers=headers).json()["count"] == 1


def test_budget_warning_and_extra_confirmation_flag(client, make_user):
    headers, _ = make_user(
        {"diet": "nonveg", "allergens": [], "city": "Bengaluru", "budget": 300}
    )
    client.post("/api/cart/items", headers=headers, json={"dish_id": "D0001", "quantity": 2})
    preview = client.post("/api/orders/preview", headers=headers).json()
    assert preview["total"] > 300
    assert preview["budget_exceeded"] is True
    assert preview["requires_extra_confirmation"] is True
    assert any("budget" in w.lower() for w in preview["warnings"])


def test_order_simulator_advance(client, make_user):
    headers, _ = make_user()
    client.post("/api/cart/items", headers=headers, json={"dish_id": "D0001", "quantity": 1})
    preview = client.post("/api/orders/preview", headers=headers).json()
    order = client.post(
        "/api/orders", headers=headers, json={"confirmation_id": preview["confirmation_id"]}
    ).json()
    assert order["status"] == "placed"
    stages = []
    for _ in range(3):
        advanced = client.post(
            f"/api/orders/{order['order_id']}/advance", headers=headers, json={}
        ).json()
        stages.append(advanced["status"])
    assert stages == ["preparing", "on_the_way", "delivered"]
    timeline = advanced["timeline"]
    assert [s["stage"] for s in timeline] == ["placed", "preparing", "on_the_way", "delivered"]


def test_simulator_time_thresholds(monkeypatch):
    from app import services

    monkeypatch.setenv("ORDER_PREPARING_SECONDS", "20")
    monkeypatch.setenv("ORDER_ON_THE_WAY_SECONDS", "90")
    monkeypatch.setenv("ORDER_DELIVERED_SECONDS", "240")
    order = {"created_at": 1000.0, "manual_stage": 0}
    assert services.order_stage(order, now=1005) == 0
    assert services.order_stage(order, now=1030) == 1
    assert services.order_stage(order, now=1150) == 2
    assert services.order_stage(order, now=2000) == 3


def test_chat_stream_sse(client, make_user):
    headers, _ = make_user({"diet": "nonveg", "allergens": [], "city": "Mumbai"})
    response = client.post(
        "/api/genie/chat/stream", headers=headers, json={"message": "chicken biryani for two"}
    )
    assert response.status_code == 200
    assert "text/event-stream" in response.headers["content-type"]
    body = response.text
    assert "event: tool_call" in body
    assert "event: tool_result" in body
    assert "event: cart_update" in body
    assert "event: text" in body
    assert "event: done" in body


def test_order_events_sse(client, make_user):
    headers, _ = make_user()
    client.post("/api/cart/items", headers=headers, json={"dish_id": "D0001", "quantity": 1})
    preview = client.post("/api/orders/preview", headers=headers).json()
    order = client.post(
        "/api/orders", headers=headers, json={"confirmation_id": preview["confirmation_id"]}
    ).json()
    with client.stream(
        "GET", f"/api/orders/{order['order_id']}/events", headers=headers
    ) as response:
        assert response.status_code == 200
        first_lines = []
        for line in response.iter_lines():
            if line:
                first_lines.append(line)
            if len(first_lines) >= 2:
                break
    assert any("order_update" in line for line in first_lines)
