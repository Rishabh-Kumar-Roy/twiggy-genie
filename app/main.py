"""Twiggy Genie web service: REST API + Genie chat + MCP endpoint + UI.

One FastAPI process serves everything, which keeps deployment to a single
free-tier service: the commerce API, the remote MCP server at /mcp, the
streaming Genie chat, and the static frontend.
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path

from fastapi import Body, FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from . import agent, db, mcp_server, services
from .services import ServiceError

PROJECT_ROOT = Path(__file__).resolve().parent.parent
STATIC_DIR = PROJECT_ROOT / "static"

db.init_db()

app = FastAPI(
    title="Twiggy Genie",
    description=(
        "Fictional food-delivery platform (Twiggy) with an AI ordering "
        "assistant (Genie), a commerce REST API and a remote MCP server."
    ),
    version="1.0.0",
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def no_cache_frontend(request: Request, call_next):
    """Never let browsers pair new HTML with stale cached CSS/JS."""
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    if request.url.path.startswith(("/api/", "/mcp")):
        # Authenticated/profile/order data must not be cached by proxies.
        response.headers["Cache-Control"] = "no-store"
    if request.url.path == "/" or request.url.path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-cache"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; img-src 'self' data:; "
            "style-src 'self' 'unsafe-inline'; script-src 'self'"
        )
        response.headers["X-Content-Type-Options"] = "nosniff"
    return response


@app.exception_handler(ServiceError)
async def service_error_handler(_request: Request, exc: ServiceError):
    return JSONResponse(status_code=exc.status, content=exc.to_dict())


def bearer_token(request: Request) -> str | None:
    header = request.headers.get("authorization") or ""
    if header.lower().startswith("bearer "):
        return header[7:].strip()
    return request.headers.get("x-api-key") or request.query_params.get("token")


def current_user(request: Request) -> dict:
    return services.require_user(bearer_token(request))


# --------------------------------------------------------------------------
# Health / meta / frontend
# --------------------------------------------------------------------------


@app.get("/health")
async def health():
    conn = db.connect()
    try:
        restaurants = conn.execute("SELECT COUNT(*) FROM restaurants").fetchone()[0]
        dishes = conn.execute("SELECT COUNT(*) FROM dishes").fetchone()[0]
    finally:
        conn.close()
    return {
        "status": "ok",
        "service": "twiggy-genie",
        "version": "1.0.0",
        "restaurants": restaurants,
        "dishes": dishes,
        "mcp_endpoint": "/mcp",
        "mcp_tools": mcp_server.TOOL_NAMES,
    }


@app.get("/")
async def index():
    return FileResponse(STATIC_DIR / "index.html")


# --------------------------------------------------------------------------
# Auth and profile (M1)
# --------------------------------------------------------------------------


@app.post("/api/auth/signup")
async def signup(payload: dict = Body(...)):
    user = services.create_user(
        name=payload.get("name") or "",
        email=payload.get("email") or "",
        password=payload.get("password") or "",
        profile=payload,
    )
    token = services.create_token(user["id"])
    profile = services.public_profile(user)
    return {"token": token, "token_expires_at": services.token_expires_at(token),
            "user": profile, "profile": profile}


@app.post("/api/auth/login")
async def login(payload: dict = Body(...)):
    user = services.authenticate(payload.get("email") or "", payload.get("password") or "")
    token = services.create_token(user["id"])
    profile = services.public_profile(user)
    return {"token": token, "token_expires_at": services.token_expires_at(token),
            "user": profile, "profile": profile}


@app.post("/api/auth/demo")
async def demo_login():
    """One-click login for the seeded demo account (documented in README)."""
    user = services.authenticate(
        os.environ.get("DEMO_EMAIL", "demo@twiggygenie.app"),
        os.environ.get("DEMO_PASSWORD", "demo1234"),
    )
    token = services.create_token(user["id"])
    profile = services.public_profile(user)
    return {"token": token, "token_expires_at": services.token_expires_at(token),
            "user": profile, "profile": profile}


@app.post("/api/auth/logout")
async def logout(request: Request):
    """Revoke the presented token (this session only). Idempotent."""
    current_user(request)
    services.revoke_token(bearer_token(request))
    return {"message": "Logged out. This token has been revoked."}


@app.post("/api/auth/refresh")
async def refresh(request: Request):
    """Rotate a still-valid token before its 7-day expiry: the old token
    is revoked and a fresh one issued. Expired tokens must log in again."""
    current_user(request)
    token = services.refresh_token(bearer_token(request))
    return {"token": token, "token_expires_at": services.token_expires_at(token)}


@app.post("/api/auth/change-password")
async def change_password(request: Request, payload: dict = Body(...)):
    """Requires the current password; revokes every other session."""
    user = current_user(request)
    return services.change_password(
        user,
        payload.get("current_password") or payload.get("old_password"),
        payload.get("new_password") or payload.get("password"),
        keep_token=bearer_token(request),
    )


@app.get("/api/profile")
async def get_profile(request: Request):
    user = current_user(request)
    profile = services.public_profile(user)
    return {**profile, "profile": profile}


@app.put("/api/profile")
async def put_profile(request: Request, payload: dict = Body(...)):
    user = current_user(request)
    profile = services.update_profile(user, payload)
    return {**profile, "profile": profile, "message": "Profile updated."}


@app.post("/api/eval/token")
async def eval_token(payload: dict = Body(default={})):
    """Evaluation contract: fresh user with the given profile -> {"token": ...}."""
    token = services.create_eval_user(payload or {})
    return {"token": token}


# --------------------------------------------------------------------------
# Commerce API (M2)
# --------------------------------------------------------------------------


@app.get("/api/restaurants")
async def restaurants(request: Request):
    user = current_user(request)
    return services.search_restaurants(user, dict(request.query_params))


@app.get("/api/restaurants/{restaurant_id}/menu")
async def menu(request: Request, restaurant_id: str):
    user = current_user(request)
    return services.get_menu(user, restaurant_id, dict(request.query_params))


@app.get("/api/cart")
async def view_cart(request: Request):
    user = current_user(request)
    cart = services.get_cart(user)
    return {**cart, "cart": cart}


@app.delete("/api/cart")
async def clear_cart(request: Request):
    return services.clear_cart(current_user(request))


@app.post("/api/cart/items")
async def add_cart_item(request: Request, payload: dict = Body(...)):
    user = current_user(request)
    dish_id = payload.get("dish_id") or payload.get("id")
    return services.add_to_cart(user, dish_id, payload.get("quantity", 1))


@app.put("/api/cart/items")
async def set_cart_item(request: Request, payload: dict = Body(...)):
    user = current_user(request)
    dish_id = payload.get("dish_id") or payload.get("id")
    return services.set_cart_item(user, dish_id, payload.get("quantity", 1))


@app.put("/api/cart/items/{dish_id}")
async def set_cart_item_by_id(request: Request, dish_id: str, payload: dict = Body(...)):
    return services.set_cart_item(current_user(request), dish_id, payload.get("quantity", 1))


@app.delete("/api/cart/items/{dish_id}")
async def remove_cart_item(request: Request, dish_id: str):
    return services.remove_cart_item(current_user(request), dish_id)


@app.post("/api/orders/preview")
async def preview_order(request: Request):
    return services.preview_order(current_user(request))


@app.post("/api/orders")
async def place_order(request: Request, payload: dict = Body(...)):
    user = current_user(request)
    # confirm_over_budget may only be sent after the user has explicitly
    # agreed to an over-budget / over-₹2000 total (see preview_order's
    # requires_extra_confirmation). Without it the service refuses.
    return services.place_order(
        user,
        payload.get("confirmation_id"),
        confirm_over_budget=payload.get("confirm_over_budget", False),
        acknowledge_budget=payload.get("acknowledge_budget"),
        extra_confirmation=payload.get(
            "extra_confirmation", payload.get("confirmed_over_budget")
        ),
    )


@app.get("/api/orders")
async def list_orders(request: Request):
    return services.list_orders(current_user(request))


@app.get("/api/orders/{order_id}")
async def get_order(request: Request, order_id: str):
    return services.get_order(current_user(request), order_id)


@app.post("/api/orders/{order_id}/advance")
async def advance_order(request: Request, order_id: str):
    """Demo/testing hook: advance the order-status simulator one stage."""
    return services.advance_order(current_user(request), order_id)


def _sse(event: str, data) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


@app.get("/api/orders/{order_id}/events")
async def order_events(request: Request, order_id: str):
    """Server-sent events: live order-tracking updates for the UI/chat."""
    user = current_user(request)
    services.get_order(user, order_id)  # 404 early if not the owner's order

    async def stream():
        last_status = None
        for _ in range(600):  # ~10 minutes max, then the client can reconnect
            if await request.is_disconnected():
                break
            order = services.get_order(services.get_user(user["id"]), order_id)
            if order["status"] != last_status:
                last_status = order["status"]
                yield _sse("order_update", order)
                if last_status == "delivered":
                    break
            yield ": heartbeat\n\n"
            await asyncio.sleep(1)
        yield _sse("done", {"order_id": order_id, "status": last_status})

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


# --------------------------------------------------------------------------
# Genie chat (M4)
# --------------------------------------------------------------------------


@app.post("/api/genie/chat")
async def genie_chat(request: Request, payload: dict = Body(...)):
    user = current_user(request)
    message = payload.get("message") or payload.get("text") or ""
    return agent.chat(user, message)


@app.post("/api/genie/chat/stream")
async def genie_chat_stream(request: Request, payload: dict = Body(...)):
    """SSE stream: tool_call / tool_result / cart_update / text / done."""
    user = current_user(request)
    message = payload.get("message") or payload.get("text") or ""
    result = agent.chat(user, message)

    async def stream():
        for entry in result["trace"]:
            yield _sse(
                "tool_call",
                {"tool": entry["tool"], "arguments": entry.get("arguments", {})},
            )
            await asyncio.sleep(0.03)
            if "error" in entry:
                yield _sse("tool_result", {"tool": entry["tool"], "error": entry["error"]})
            else:
                yield _sse(
                    "tool_result", {"tool": entry["tool"], "result": entry.get("result", {})}
                )
            await asyncio.sleep(0.03)
        yield _sse("cart_update", result["cart"])
        if result.get("order"):
            yield _sse("order_update", result["order"])
        words = result["reply"].split(" ")
        for index in range(0, len(words), 4):
            yield _sse("text", {"chunk": " ".join(words[index:index + 4]) + " "})
            await asyncio.sleep(0.02)
        yield _sse(
            "done",
            {
                "reply": result["reply"],
                "needs_confirmation": result["needs_confirmation"],
                "clarifying_question": result["clarifying_question"],
                "refused": result["refused"],
                "confirmation_id": result["confirmation_id"],
                "total": result["total"],
                "preview": result["preview"],
                "order": result["order"],
                "cart": result["cart"],
                "suggestions": result["suggestions"],
                "warnings": result["warnings"],
            },
        )

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


# --------------------------------------------------------------------------
# MCP server (M3) — Streamable HTTP at /mcp
# --------------------------------------------------------------------------


@app.post("/mcp")
async def mcp_post(request: Request):
    user = services.user_from_token(bearer_token(request))
    if not user:
        return JSONResponse(
            status_code=401,
            content={
                "jsonrpc": "2.0",
                "id": None,
                "error": {
                    "code": -32001,
                    "message": "Unauthorized: send Authorization: Bearer <token>. "
                    "Get a token via signup/login or POST /api/eval/token. "
                    "Tokens expire after 7 days and can be revoked on "
                    "logout/password change; refresh via POST /api/auth/refresh.",
                },
            },
            headers={"WWW-Authenticate": "Bearer"},
        )
    try:
        payload = await request.json()
    except Exception:
        return JSONResponse(
            status_code=400,
            content={"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}},
        )
    status, body = mcp_server.handle_jsonrpc(user, payload)
    if body is None:
        return JSONResponse(status_code=status, content=None)
    return JSONResponse(status_code=status, content=body)


@app.get("/mcp")
async def mcp_get():
    # Stateless server: no server-initiated SSE stream is offered.
    return JSONResponse(
        status_code=405,
        content={"error": "Method not allowed. POST JSON-RPC messages to /mcp."},
        headers={"Allow": "POST"},
    )


@app.delete("/mcp")
async def mcp_delete():
    return JSONResponse(
        status_code=405,
        content={"error": "Method not allowed. This MCP server is stateless."},
        headers={"Allow": "POST"},
    )


app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
