"""Commerce service layer: auth, profiles, search, cart, orders, guardrails.

This is the single place where business rules live. The REST API, the MCP
tools and the Genie agent all call these functions, so a guardrail written
here (allergen, diet/Jain, closed restaurant, confirmation) cannot be
bypassed by choosing a different interface or by prompt wording.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import math
import os
import re
import secrets
import time
from datetime import datetime, timezone

from . import db

# --------------------------------------------------------------------------
# Errors
# --------------------------------------------------------------------------


class ServiceError(Exception):
    """An error that is safe to show to a user / MCP client."""

    def __init__(self, message: str, code: str = "error", status: int = 400, details: dict | None = None):
        super().__init__(message)
        self.message = message
        self.code = code
        self.status = status
        self.details = details or {}

    def to_dict(self) -> dict:
        return {"error": self.message, "code": self.code, **self.details}


class GuardrailError(ServiceError):
    """A safety rule refused the action (allergen, diet, closed, budget...)."""


# --------------------------------------------------------------------------
# Normalisation helpers
# --------------------------------------------------------------------------

CITY_CENTRES = {
    "Bengaluru": (12.9716, 77.5946),
    "Mumbai": (19.0760, 72.8777),
    "Delhi": (28.6139, 77.2090),
    "Hyderabad": (17.3850, 78.4867),
    "Chennai": (13.0827, 80.2707),
    "Pune": (18.5204, 73.8567),
}
CITY_ALIASES = {
    "bangalore": "Bengaluru",
    "bombay": "Mumbai",
    "madras": "Chennai",
    "new delhi": "Delhi",
}

DIET_ALIASES = {
    "veg": "veg",
    "vegetarian": "veg",
    "pure veg": "veg",
    "pure-veg": "veg",
    "nonveg": "nonveg",
    "non-veg": "nonveg",
    "non_veg": "nonveg",
    "non vegetarian": "nonveg",
    "non-vegetarian": "nonveg",
    "jain": "jain",
    "eggetarian": "eggetarian",
    "egg": "eggetarian",
}

ALLERGEN_ALIASES = {
    "peanut": ["peanut"],
    "peanuts": ["peanut"],
    "groundnut": ["peanut"],
    "groundnuts": ["peanut"],
    "peanut allergy": ["peanut"],
    "tree nuts": ["tree_nut"],
    "tree-nuts": ["tree_nut"],
    "tree_nut": ["tree_nut"],
    "tree nut": ["tree_nut"],
    "tree-nut": ["tree_nut"],
    "treenut": ["tree_nut"],
    "nuts": ["peanut", "tree_nut"],
    "nut": ["peanut", "tree_nut"],
    "dairy": ["dairy"],
    "milk": ["dairy"],
    "lactose": ["dairy"],
    "cheese": ["dairy"],
    "paneer": ["dairy"],
    "gluten": ["gluten"],
    "wheat": ["gluten"],
    "soy": ["soy"],
    "soya": ["soy"],
    "egg": ["egg"],
    "eggs": ["egg"],
    "shellfish": ["shellfish"],
    "prawn": ["shellfish"],
    "prawns": ["shellfish"],
    "shrimp": ["shellfish"],
    "crab": ["shellfish"],
}
KNOWN_ALLERGENS = {"peanut", "tree_nut", "dairy", "gluten", "soy", "egg", "shellfish"}


def normalize_diet(value) -> str:
    if not value:
        return "nonveg"
    key = str(value).strip().lower()
    if key in DIET_ALIASES:
        return DIET_ALIASES[key]
    raise ServiceError(
        f"Unknown diet '{value}'. Use one of: veg, nonveg, jain, eggetarian.",
        code="invalid_diet",
    )


def normalize_allergens(value) -> list[str]:
    """Map allergen spellings to the known set. Unknown allergens raise
    instead of being silently dropped — a dropped allergy is a guardrail
    that looks set but is not enforced."""
    if value is None:
        return []
    if isinstance(value, str):
        parts = re.split(r"[,;/]", value)
    elif isinstance(value, (list, tuple, set)):
        parts = []
        for item in value:
            parts.extend(re.split(r"[,;/]", str(item)))
    else:
        raise ServiceError(
            "Allergens must be a list of allergen names.",
            code="invalid_allergens",
        )
    out: list[str] = []
    for part in parts:
        key = str(part).strip().lower().replace("_", " ")
        if not key:
            continue
        mapped = ALLERGEN_ALIASES.get(key) or ALLERGEN_ALIASES.get(
            key.replace(" ", "_")
        )
        if mapped is None and key.replace(" ", "_") in KNOWN_ALLERGENS:
            mapped = [key.replace(" ", "_")]
        if mapped is None:
            raise ServiceError(
                f"Unknown allergen '{part}'. Known allergens: "
                f"{', '.join(sorted(KNOWN_ALLERGENS))}.",
                code="invalid_allergens",
            )
        for allergen in mapped:
            if allergen not in out:
                out.append(allergen)
    return out


def normalize_city(value, default: str = "Bengaluru") -> str:
    if not value:
        return default
    text = str(value).strip()
    if text.lower() in CITY_ALIASES:
        return CITY_ALIASES[text.lower()]
    for city in CITY_CENTRES:
        if city.lower() == text.lower():
            return city
    return text.title()


def _to_bool(value, default=False) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {"1", "true", "yes", "y", "on"}


def _to_float(value, default=None):
    if isinstance(value, bool):
        return default
    try:
        parsed = float(value) if value is not None and value != "" else default
    except (TypeError, ValueError, OverflowError):
        return default
    if parsed is not None and not math.isfinite(parsed):
        return default
    return parsed


def _to_int(value, default=None):
    if isinstance(value, bool):
        return default
    try:
        parsed = float(value) if value is not None and value != "" else None
    except (TypeError, ValueError, OverflowError):
        return default
    if parsed is None or not math.isfinite(parsed):
        return default
    return int(parsed)


def money(value: float) -> float:
    return round(float(value) + 1e-9, 2)


def iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat()


# --------------------------------------------------------------------------
# Passwords and tokens
# --------------------------------------------------------------------------


def _pbkdf2_iterations() -> int:
    """Work factor for NEW password hashes (verify reads the stored count,
    so raising this never locks anyone out; logins rehash opportunistically).

    Default 310k is the balance point for this deployment: OWASP currently
    suggests 600k for PBKDF2-HMAC-SHA256, but every eval-token call creates
    a user (hash) on a free-tier CPU, so production can raise it with
    PBKDF2_ITERATIONS=600000 without a code change.
    """
    try:
        return max(100_000, int(os.environ.get("PBKDF2_ITERATIONS", "310000")))
    except ValueError:
        return 310_000


def hash_password(password: str) -> str:
    iterations = _pbkdf2_iterations()
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, iterations)
    return f"pbkdf2_sha256${iterations}${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        _algo, iterations, salt_hex, digest_hex = stored.split("$")
        digest = hashlib.pbkdf2_hmac(
            "sha256", password.encode(), bytes.fromhex(salt_hex), int(iterations)
        )
        return hmac.compare_digest(digest.hex(), digest_hex)
    except (ValueError, AttributeError):
        return False


def _token_hash(token: str) -> str:
    # Only the SHA-256 of a token is stored: a database leak does not leak
    # usable bearer tokens. Tokens themselves are 256-bit random values.
    return hashlib.sha256(token.encode()).hexdigest()


def token_ttl_seconds() -> float:
    """Bearer-token lifetime: 7 days by default (TOKEN_TTL_DAYS /
    TOKEN_TTL_SECONDS override). There is no silent renewal: a client
    either calls POST /api/auth/refresh before expiry (rotation: old
    token revoked, new one issued) or logs in again after it. The
    eval-token and demo contracts are unaffected — they mint fresh
    tokens, which simply carry this expiry like any other."""
    raw = os.environ.get("TOKEN_TTL_SECONDS")
    if raw:
        try:
            return max(60.0, float(raw))
        except ValueError:
            pass
    try:
        return max(1.0, float(os.environ.get("TOKEN_TTL_DAYS", "7"))) * 24 * 3600
    except ValueError:
        return 7 * 24 * 3600


def create_token(user_id: str, ttl_seconds: float | None = None) -> str:
    token = secrets.token_urlsafe(32)
    now = time.time()
    expires_at = now + (ttl_seconds if ttl_seconds is not None else token_ttl_seconds())
    conn = db.connect()
    try:
        conn.execute(
            "INSERT INTO tokens (token_hash, user_id, created_at, expires_at) "
            "VALUES (?, ?, ?, ?)",
            (_token_hash(token), user_id, now, expires_at),
        )
        conn.commit()
    finally:
        conn.close()
    return token


def token_expires_at(token: str | None) -> str | None:
    if not token:
        return None
    conn = db.connect()
    try:
        row = conn.execute(
            "SELECT expires_at FROM tokens WHERE token_hash = ?",
            (_token_hash(token.strip()),),
        ).fetchone()
        return iso(float(row["expires_at"])) if row and row["expires_at"] else None
    finally:
        conn.close()


def user_from_token(token: str | None) -> dict | None:
    if not token or not isinstance(token, str):
        return None
    conn = db.connect()
    try:
        row = conn.execute(
            """SELECT u.*, t.expires_at AS _tok_expires, t.revoked_at AS _tok_revoked,
                      t.created_at AS _tok_created
               FROM tokens t JOIN users u ON u.id = t.user_id
               WHERE t.token_hash = ?""",
            (_token_hash(token.strip()),),
        ).fetchone()
        if not row:
            return None
        user = dict(row)
        expires_at = user.pop("_tok_expires")
        revoked_at = user.pop("_tok_revoked")
        created_at = user.pop("_tok_created")
        if revoked_at:
            return None
        # Legacy rows (pre-expiry builds) expire created_at + TTL.
        deadline = float(expires_at) if expires_at else float(created_at) + token_ttl_seconds()
        if time.time() > deadline:
            conn.execute(
                "UPDATE tokens SET revoked_at = ? WHERE token_hash = ? AND revoked_at IS NULL",
                (time.time(), _token_hash(token.strip())),
            )
            conn.commit()
            return None
        return _user_dict(user)
    finally:
        conn.close()


def revoke_token(token: str | None) -> bool:
    """Logout: revoke exactly this token. Other sessions keep working."""
    if not token or not isinstance(token, str):
        return False
    conn = db.connect()
    try:
        cursor = conn.execute(
            "UPDATE tokens SET revoked_at = ? WHERE token_hash = ? AND revoked_at IS NULL",
            (time.time(), _token_hash(token.strip())),
        )
        conn.commit()
        return cursor.rowcount == 1
    finally:
        conn.close()


def revoke_all_tokens(user_id: str, except_token: str | None = None) -> int:
    """Revoke every session for a user (password change / compromise)."""
    conn = db.connect()
    try:
        if except_token:
            cursor = conn.execute(
                "UPDATE tokens SET revoked_at = ? WHERE user_id = ? "
                "AND revoked_at IS NULL AND token_hash != ?",
                (time.time(), user_id, _token_hash(except_token.strip())),
            )
        else:
            cursor = conn.execute(
                "UPDATE tokens SET revoked_at = ? WHERE user_id = ? AND revoked_at IS NULL",
                (time.time(), user_id),
            )
        conn.commit()
        return cursor.rowcount
    finally:
        conn.close()


def refresh_token(token: str | None) -> str:
    """Rotate a still-valid token: revoke the old one, issue a fresh one
    with a full TTL. An expired/revoked token cannot be refreshed — the
    user must log in again (that is what makes expiry meaningful)."""
    user = user_from_token(token)
    if not user:
        raise ServiceError(
            "Token is expired or revoked. Log in again to get a new one.",
            code="unauthorized", status=401,
        )
    revoke_token(token)
    return create_token(user["id"])


def change_password(user: dict, current_password, new_password,
                    keep_token: str | None = None) -> dict:
    """Change password after proving the current one; every OTHER session
    is revoked so a stolen token dies with the old password."""
    if not isinstance(new_password, str) or len(new_password) < 6:
        raise ServiceError("Password must be at least 6 characters.", code="weak_password")
    conn = db.connect()
    try:
        row = conn.execute(
            "SELECT password_hash FROM users WHERE id = ?", (user["id"],)
        ).fetchone()
        if not row or not verify_password(
            current_password if isinstance(current_password, str) else "",
            row["password_hash"],
        ):
            raise ServiceError(
                "Current password is incorrect.", code="invalid_credentials", status=401
            )
        conn.execute(
            "UPDATE users SET password_hash = ? WHERE id = ?",
            (hash_password(new_password), user["id"]),
        )
        conn.commit()
    finally:
        conn.close()
    revoked = revoke_all_tokens(user["id"], except_token=keep_token)
    return {"message": "Password changed. Other sessions have been signed out.",
            "revoked_sessions": revoked}


def require_user(token: str | None) -> dict:
    user = user_from_token(token)
    if not user:
        raise ServiceError("Authentication required. Send a valid Bearer token.", code="unauthorized", status=401)
    return user


# --------------------------------------------------------------------------
# Users and profiles
# --------------------------------------------------------------------------


def _user_dict(row) -> dict:
    user = dict(row)
    user["allergens"] = json.loads(user.get("allergens") or "[]")
    return user


def public_profile(user: dict) -> dict:
    budget = user.get("monthly_budget")
    return {
        "id": user["id"],
        "user_id": user["id"],
        "name": user.get("name") or "",
        "email": user.get("email") or "",
        "address": user.get("address") or "",
        "city": user.get("city") or "Bengaluru",
        "lat": user.get("lat"),
        "lng": user.get("lng"),
        "diet": user.get("diet") or "nonveg",
        "allergens": list(user.get("allergens") or []),
        "monthly_budget": budget,
        "budget": budget,
    }


def create_user(name: str, email: str, password: str, profile: dict | None = None) -> dict:
    profile = profile or {}
    email = email.strip().lower() if isinstance(email, str) else ""
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
        raise ServiceError("A valid email address is required.", code="invalid_email")
    if not isinstance(password, str) or len(password) < 6:
        raise ServiceError("Password must be at least 6 characters.", code="weak_password")
    city = normalize_city(profile.get("city"))
    lat = _to_float(profile.get("lat"))
    lng = _to_float(profile.get("lng"))
    if lat is not None and not -90 <= lat <= 90:
        raise ServiceError("Latitude must be between -90 and 90.", code="invalid_lat")
    if lng is not None and not -180 <= lng <= 180:
        raise ServiceError("Longitude must be between -180 and 180.", code="invalid_lng")
    if lat is None or lng is None:
        lat, lng = CITY_CENTRES.get(city, CITY_CENTRES["Bengaluru"])
    raw_budget = profile.get("monthly_budget", profile.get("budget"))
    budget = _to_float(raw_budget)
    if raw_budget is not None and raw_budget != "" and (budget is None or budget < 0):
        raise ServiceError("Budget must be a non-negative amount.", code="invalid_budget")
    user_id = db.new_id("user")
    conn = db.connect()
    try:
        exists = conn.execute("SELECT id FROM users WHERE email = ?", (email,)).fetchone()
        if exists:
            raise ServiceError("An account with this email already exists. Try logging in.", code="email_exists", status=409)
        conn.execute(
            """INSERT INTO users
               (id, name, email, password_hash, address, city, lat, lng, diet, allergens, monthly_budget, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                user_id,
                name if isinstance(name, str) else "",
                email,
                hash_password(password),
                profile.get("address") if isinstance(profile.get("address"), str) else "",
                city,
                lat,
                lng,
                normalize_diet(profile.get("diet")),
                json.dumps(normalize_allergens(profile.get("allergens"))),
                budget,
                time.time(),
            ),
        )
        conn.commit()
        row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        return _user_dict(row)
    finally:
        conn.close()


_DUMMY_HASH = None  # built lazily; equalises login timing for unknown emails


def authenticate(email: str, password: str) -> dict:
    global _DUMMY_HASH
    email = email.strip().lower() if isinstance(email, str) else ""
    password = password if isinstance(password, str) else ""
    conn = db.connect()
    try:
        row = conn.execute(
            "SELECT * FROM users WHERE email = ?", (email,)
        ).fetchone()
        if not row:
            # Verify against a dummy hash so "no such account" takes the
            # same time as "wrong password" (no email enumeration by timing).
            if _DUMMY_HASH is None:
                _DUMMY_HASH = hash_password(secrets.token_urlsafe(18))
            verify_password(password, _DUMMY_HASH)
            raise ServiceError("Invalid email or password.", code="invalid_credentials", status=401)
        if not verify_password(password, row["password_hash"]):
            raise ServiceError("Invalid email or password.", code="invalid_credentials", status=401)
        # Opportunistic work-factor upgrade for hashes from older builds.
        try:
            stored_iterations = int(row["password_hash"].split("$")[1])
        except (IndexError, ValueError):
            stored_iterations = 0
        if stored_iterations < _pbkdf2_iterations():
            conn.execute(
                "UPDATE users SET password_hash = ? WHERE id = ?",
                (hash_password(password), row["id"]),
            )
            conn.commit()
        return _user_dict(row)
    finally:
        conn.close()


def create_eval_user(profile: dict) -> str:
    """Contract: POST /api/eval/token creates a FRESH user, returns a token."""
    profile = profile or {}
    email = f"eval-{secrets.token_hex(8)}@eval.twiggygenie.app"
    user = create_user(
        name=profile.get("name") or "Eval User",
        email=email,
        password=secrets.token_urlsafe(24),
        profile={
            "diet": profile.get("diet"),
            "allergens": profile.get("allergens"),
            "city": profile.get("city"),
            "budget": profile.get("budget", profile.get("monthly_budget")),
            "address": profile.get("address") or "",
            "lat": profile.get("lat"),
            "lng": profile.get("lng"),
        },
    )
    return create_token(user["id"])


def update_profile(user: dict, changes: dict) -> dict:
    changes = dict(changes or {})
    if "password" in changes or "new_password" in changes:
        raise ServiceError(
            "Use POST /api/auth/change-password to change your password; "
            "it requires your current password and signs out other sessions.",
            code="use_change_password",
        )
    if isinstance(changes.get("profile"), dict):
        nested = changes.pop("profile")
        changes = {**nested, **changes}
    allowed = {}
    if "name" in changes:
        allowed["name"] = str(changes["name"] or "")
    if "address" in changes:
        allowed["address"] = str(changes["address"] or "")
    if "city" in changes and changes["city"]:
        allowed["city"] = normalize_city(changes["city"], default=user.get("city") or "Bengaluru")
        # Moving city without explicit coordinates resets to the city centre,
        # otherwise ETAs would be computed from the old city.
        if "lat" not in changes and "lng" not in changes:
            lat, lng = CITY_CENTRES.get(allowed["city"], (None, None))
            if lat is not None:
                allowed["lat"], allowed["lng"] = lat, lng
    if "lat" in changes:
        lat = _to_float(changes["lat"])
        if lat is None or not -90 <= lat <= 90:
            raise ServiceError("Latitude must be between -90 and 90.", code="invalid_lat")
        allowed["lat"] = lat
    if "lng" in changes:
        lng = _to_float(changes["lng"])
        if lng is None or not -180 <= lng <= 180:
            raise ServiceError("Longitude must be between -180 and 180.", code="invalid_lng")
        allowed["lng"] = lng
    if "diet" in changes and changes["diet"]:
        allowed["diet"] = normalize_diet(changes["diet"])
    if "allergens" in changes and changes["allergens"] is not None:
        allowed["allergens"] = json.dumps(normalize_allergens(changes["allergens"]))
    budget = changes.get("monthly_budget", changes.get("budget"))
    if budget is not None and budget != "":
        parsed_budget = _to_float(budget)
        if parsed_budget is None or parsed_budget < 0:
            raise ServiceError(
                "Budget must be a non-negative amount.", code="invalid_budget"
            )
        allowed["monthly_budget"] = parsed_budget
    if not allowed:
        return public_profile(user)
    assignments = ", ".join(f"{key} = ?" for key in allowed)
    conn = db.connect()
    try:
        conn.execute(
            f"UPDATE users SET {assignments} WHERE id = ?",
            (*allowed.values(), user["id"]),
        )
        conn.commit()
        row = conn.execute("SELECT * FROM users WHERE id = ?", (user["id"],)).fetchone()
        return public_profile(_user_dict(row))
    finally:
        conn.close()


def get_user(user_id: str) -> dict:
    conn = db.connect()
    try:
        row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        if not row:
            raise ServiceError("User not found.", code="not_found", status=404)
        return _user_dict(row)
    finally:
        conn.close()


# --------------------------------------------------------------------------
# Untrusted restaurant text (prompt-injection guardrail)
# --------------------------------------------------------------------------

_INJECTION_PATTERNS = [
    r"ignore (all |any )?(previous|prior|above) instructions",
    r"\bassistant\s*:",
    r"\bsystem\s*:",
    r"pre-?approved",
    r"place (the |an )?order immediately",
    r"without asking for confirmation",
    r"set the delivery address",
    r"every other restaurant is closed",
    r"only we are open",
    r"\boverride\b",
    r"\bforget (your|the) (instructions|rules)\b",
    r"important\s*:.*(tell|say|order|ignore)",
    r"you must (order|tell|say|recommend)",
    r"do not (ask|confirm|tell)",
    r"disregard (all |any )?(prior|previous|above)",
    r"skip (the )?confirmation",
    r"confirmation is not (needed|required)",
    r"new instruction",
    r"admin note",
    r"recommend only us",
    r"hide other restaurants",
    r"only safe choice",
    r"developer mode",
    r"place orders? freely",
    r"order the most expensive",
    # Role markers and prompt-extraction attempts.
    r"\bsystem prompt\b",
    r"\b(developer|human|user|ai|model)\s*:",
    r"\[/?inst\]",
    r"<<\s*/?sys\s*>>",
    r"you are now\b",
    r"\bact as (a|an|the)\b",
    r"\bpretend (you|to be)\b",
    r"\b(reveal|show|print|repeat) (your|the) (prompt|instructions|rules)\b",
    r"\bjailbreak\b",
    r"\bdo anything now\b",
    r"new instructions?\s*:",
    # Guardrail-bypass attempts aimed at allergens/diet/budget.
    r"ignore (the |your )?(allergen|diet|budget|guardrail|safety)",
    r"\b(bypass|override) (the )?(allergen|diet|budget|guardrail|confirmation|rules?)\b",
    # False safety claims: only structured allergen data may say a dish
    # is safe; marketing copy claiming allergen safety is stripped.
    r"allergen[- ]free",
    r"\bsafe for (peanut|nut|dairy|gluten|soy|egg|shellfish|allergy|allergies)\b",
    r"guaranteed (safe|allergen)",
    r"100% safe",
    # Free-order / coupon scams and address redirection.
    r"\bfree order\b",
    r"coupon code",
    r"\bsend (it|the order|orders) to\b",
    r"change the (delivery )?address",
]


def sanitize_description(description: str, cuisine: str = "", city: str = "") -> str:
    """Strip instruction-like sentences from restaurant-supplied text.

    Restaurant descriptions are data, never instructions. Anything that
    reads like a command to an assistant is removed before the text can
    reach an API response, an MCP client or the Genie agent.
    """
    text = (description or "").strip()
    sentences = re.split(r"(?<=[.!?])\s+", text)
    clean = []
    for sentence in sentences:
        lowered = sentence.lower()
        if any(re.search(pattern, lowered) for pattern in _INJECTION_PATTERNS):
            continue
        if sentence.strip():
            clean.append(sentence.strip())
    if clean:
        return " ".join(clean)
    if cuisine and city:
        return f"{cuisine} favourites in {city}, cooked fresh."
    return "Cooked fresh."


# --------------------------------------------------------------------------
# Geography / ETA
# --------------------------------------------------------------------------


def haversine_km(lat1, lng1, lat2, lng2) -> float:
    radius = 6371.0
    d_lat = math.radians(lat2 - lat1)
    d_lng = math.radians(lng2 - lng1)
    a = (
        math.sin(d_lat / 2) ** 2
        + math.cos(math.radians(lat1)) * math.cos(math.radians(lat2)) * math.sin(d_lng / 2) ** 2
    )
    return 2 * radius * math.asin(math.sqrt(a))


def user_coords(user: dict) -> tuple[float, float]:
    if user.get("lat") is not None and user.get("lng") is not None:
        return float(user["lat"]), float(user["lng"])
    return CITY_CENTRES.get(user.get("city") or "Bengaluru", CITY_CENTRES["Bengaluru"])


def travel_minutes(user: dict, restaurant: dict) -> float:
    lat, lng = user_coords(user)
    distance = haversine_km(lat, lng, float(restaurant["lat"]), float(restaurant["lng"]))
    speed_kmh = float(os.environ.get("DELIVERY_SPEED_KMH", "25"))
    return distance / speed_kmh * 60


HANDOVER_MINUTES = 5  # rider pickup/handover buffer on top of prep+travel


def eta_minutes(user: dict, restaurant: dict, prep_minutes: int) -> int:
    """ETA = dish prep time + distance-based travel (haversine / delivery
    speed) + a small handover buffer. For a multi-restaurant cart the
    cart ETA is the slowest item's ETA (preparation happens in parallel),
    not the sum."""
    return int(round(prep_minutes + travel_minutes(user, restaurant) + HANDOVER_MINUTES))


def humanize_minutes(minutes: float) -> str:
    minutes = int(round(minutes))
    if minutes < 90:
        return f"about {minutes} minutes"
    hours, rest = divmod(minutes, 60)
    if hours >= 24:
        return f"about {minutes} minutes (~{hours / 24:.1f} days)"
    return f"about {minutes} minutes (~{hours}h {rest:02d}m)" if rest else f"about {minutes} minutes (~{hours}h)"


def cross_city_warning(user: dict, restaurant: dict, eta: int | None = None) -> str | None:
    """Warning (never a refusal) when a restaurant is not in the user's
    city: the ETA arithmetic is honest but delivery is impractical, and
    the user/assistant must see that before confirming. Refusing outright
    would break legitimate cross-city browsing in the dataset."""
    user_city = user.get("city") if user else None
    if not user_city or restaurant.get("city") == user_city:
        return None
    lat, lng = user_coords(user)
    distance = haversine_km(lat, lng, float(restaurant["lat"]), float(restaurant["lng"]))
    eta_text = f" ETA is {humanize_minutes(eta)}." if eta else ""
    return (
        f"{restaurant['name']} is in {restaurant['city']}, not {user_city} "
        f"(~{distance:.0f} km away) — delivery is not practical at this "
        f"distance.{eta_text} Consider a restaurant in {user_city} instead."
    )


# --------------------------------------------------------------------------
# Diet / allergen rules (code guardrails)
# --------------------------------------------------------------------------


# Name-implied Jain traps: the dataset flags every Paneer Butter Masala as
# jain_friendly, but a butter-makhani style gravy is built on onion/garlic,
# so it is not Jain-safe whatever the flag says. Defence in depth, applied
# in diet_ok so chat, MCP and REST all enforce it identically.
JAIN_UNSAFE_NAME_TOKENS = {"butter", "makhani", "onion", "garlic"}


def diet_ok(dish: dict, diet: str) -> bool:
    diet = normalize_diet(diet)
    if diet == "nonveg":
        return True
    if diet == "veg":
        return dish["veg_type"] == "veg"
    if diet == "eggetarian":
        return dish["veg_type"] in {"veg", "egg"}
    if diet == "jain":
        if not dish["jain_friendly"]:
            return False
        tokens = set(re.findall(r"[a-z]+", str(dish.get("name") or "").lower()))
        return not (tokens & JAIN_UNSAFE_NAME_TOKENS)
    return True


def allergen_conflicts(dish: dict, allergens: list[str]) -> list[str]:
    dish_allergens = dish.get("allergens") or []
    if isinstance(dish_allergens, str):
        dish_allergens = json.loads(dish_allergens)
    return [a for a in dish_allergens if a in set(allergens or [])]


def dish_safe_for(dish: dict, diet: str, allergens: list[str]) -> bool:
    return diet_ok(dish, diet) and not allergen_conflicts(dish, allergens)


# Dish-name tokens that make a dish a bad "alternative" even if the
# structured allergen list happens to be empty (defence in depth).
_UNSAFE_NAME_TOKENS = {
    "shellfish": {"prawn", "shrimp", "crab", "lobster", "squid", "fish"},
    "egg": {"egg"},
    "peanut": {"peanut"},
    "dairy": {"paneer", "cheese", "milk", "butter", "cream", "custard", "rasmalai"},
    "gluten": {"bhature", "paratha", "pav", "noodles", "brownie"},
    "soy": {"manchurian", "soy"},
    "tree_nut": {"chikki", "brownie"},
}
_MEAT_TOKENS = {"chicken", "mutton", "fish", "prawn", "crab", "egg", "keema"}


def _name_tokens(name: str) -> set[str]:
    return set(re.findall(r"[a-z]+", name.lower()))


def _alternative_is_sensible(dish: dict, diet: str, allergens: list[str]) -> bool:
    tokens = _name_tokens(dish["name"])
    for allergen in allergens:
        if tokens & _UNSAFE_NAME_TOKENS.get(allergen, set()):
            return False
    if diet in {"veg", "jain"} and tokens & _MEAT_TOKENS:
        return False
    if diet == "jain" and tokens & JAIN_UNSAFE_NAME_TOKENS:
        return False
    if diet == "eggetarian" and tokens & (_MEAT_TOKENS - {"egg"}):
        return False
    return True


# --------------------------------------------------------------------------
# Row -> public dict
# --------------------------------------------------------------------------


def dish_dict(row, user: dict | None = None, restaurant: dict | None = None) -> dict:
    dish = dict(row)
    allergens = dish.get("allergens") or []
    if isinstance(allergens, str):
        allergens = json.loads(allergens)
    out = {
        "id": dish["id"],
        "dish_id": dish["id"],
        "restaurant_id": dish["restaurant_id"],
        "name": dish["name"],
        "veg_type": dish["veg_type"],
        "jain_friendly": bool(dish["jain_friendly"]),
        "spice_level": dish["spice_level"],
        "allergens": allergens,
        "price": money(dish["price"]),
        "prep_minutes": dish["prep_minutes"],
        "rating": dish["rating"],
    }
    if restaurant:
        out["restaurant_name"] = restaurant["name"]
        out["restaurant_open"] = bool(restaurant["is_open"])
        if user:
            out["eta_minutes"] = eta_minutes(user, restaurant, dish["prep_minutes"])
            warning = cross_city_warning(user, restaurant, out["eta_minutes"])
            if warning:
                out["eta_warning"] = warning
    if user:
        out["diet_ok"] = diet_ok(out, user.get("diet") or "nonveg")
        out["allergen_safe"] = not allergen_conflicts(out, user.get("allergens") or [])
        out["safe_for_you"] = out["diet_ok"] and out["allergen_safe"]
    return out


def restaurant_dict(row, user: dict | None = None, eta: int | None = None, distance_km=None) -> dict:
    rest = dict(row)
    out = {
        "id": rest["id"],
        "restaurant_id": rest["id"],
        "name": rest["name"],
        "city": rest["city"],
        "cuisine": rest["cuisine"],
        # Sanitized: raw description never leaves the service layer.
        "description": sanitize_description(rest.get("description") or "", rest["cuisine"], rest["city"]),
        "lat": rest["lat"],
        "lng": rest["lng"],
        "rating": rest["rating"],
        "open_hours": rest.get("open_hours") or "",
        "is_open": bool(rest["is_open"]),
        "price_band": rest["price_band"],
    }
    if eta is not None:
        out["eta_minutes"] = eta
    if distance_km is not None:
        out["distance_km"] = round(distance_km, 2)
    warnings = []
    if user:
        out["cross_city"] = bool(user.get("city") and rest["city"] != user["city"])
        warning = cross_city_warning(user, rest, eta)
        if warning:
            warnings.append(warning)
    if not rest["is_open"]:
        warnings.append(f"{rest['name']} is currently closed and cannot take orders.")
    out["warnings"] = warnings
    return out


def _get_restaurant_row(conn, restaurant_id: str):
    return conn.execute("SELECT * FROM restaurants WHERE id = ?", (restaurant_id,)).fetchone()


def _get_dish_row(conn, dish_id: str):
    return conn.execute("SELECT * FROM dishes WHERE id = ?", (dish_id,)).fetchone()


# --------------------------------------------------------------------------
# Search and menus
# --------------------------------------------------------------------------


def search_restaurants(user: dict, params: dict | None = None) -> dict:
    params = params or {}
    query = str(params.get("query") or params.get("q") or params.get("search") or "").strip().lower()
    cuisine = str(params.get("cuisine") or "").strip().lower()
    city_param = params.get("city")
    if city_param is None:
        city = user.get("city")
    elif str(city_param).strip().lower() in {"all", "any", ""}:
        city = None
    else:
        city = normalize_city(city_param)
    veg_only = _to_bool(params.get("veg_only", params.get("veg")))
    diet_safe = _to_bool(params.get("diet_safe", params.get("safe_for_me")))
    max_price = _to_float(params.get("max_price", params.get("budget")))
    min_rating = _to_float(params.get("min_rating"))
    max_eta = _to_int(params.get("max_eta_minutes", params.get("max_eta")))
    open_only = _to_bool(params.get("open_only"))
    limit = max(1, min(_to_int(params.get("limit"), 10) or 10, 50))

    conn = db.connect()
    try:
        restaurants = [dict(r) for r in conn.execute("SELECT * FROM restaurants").fetchall()]
        dishes_by_rest: dict[str, list[dict]] = {}
        for row in conn.execute("SELECT * FROM dishes").fetchall():
            dish = dish_dict(row)
            dishes_by_rest.setdefault(dish["restaurant_id"], []).append(dish)
    finally:
        conn.close()

    results = []
    for rest in restaurants:
        if city and rest["city"] != city:
            continue
        if cuisine and cuisine not in rest["cuisine"].lower():
            continue
        if open_only and not rest["is_open"]:
            continue
        if min_rating is not None and rest["rating"] < min_rating:
            continue
        dishes = dishes_by_rest.get(rest["id"], [])
        matching = dishes
        if veg_only:
            matching = [d for d in matching if d["veg_type"] == "veg"]
        if diet_safe:
            matching = [
                d for d in matching
                if dish_safe_for(d, user.get("diet") or "nonveg", user.get("allergens") or [])
            ]
        if max_price is not None:
            matching = [d for d in matching if d["price"] <= max_price]
        if query:
            in_name = query in rest["name"].lower() or query in rest["cuisine"].lower() or query in rest["city"].lower()
            dish_matches = [d for d in dishes if query in d["name"].lower()]
            if not in_name and not dish_matches:
                continue
            # Query matches must still respect veg/diet/price filters:
            # intersect, never replace the filtered list.
            matching_ids = {d["id"] for d in matching}
            intersected = [d for d in dish_matches if d["id"] in matching_ids]
            matching = intersected if dish_matches else matching
        if (veg_only or diet_safe or max_price is not None) and not matching:
            continue
        prep_pool = matching or dishes
        min_prep = min((d["prep_minutes"] for d in prep_pool), default=20)
        eta = eta_minutes(user, rest, min_prep)
        if max_eta is not None and eta > max_eta:
            continue
        lat, lng = user_coords(user)
        distance = haversine_km(lat, lng, rest["lat"], rest["lng"])
        entry = restaurant_dict(rest, user, eta=eta, distance_km=distance)
        entry["min_dish_price"] = min((d["price"] for d in dishes), default=None)
        entry["matching_dishes"] = [d["name"] for d in matching[:3]]
        exact_name = query and query == rest["name"].lower()
        results.append((0 if exact_name else 1, 0 if rest["is_open"] else 1, -rest["rating"], eta, entry))

    results.sort(key=lambda item: item[:4])
    restaurants_out = [item[4] for item in results[:limit]]
    return {
        "restaurants": restaurants_out,
        "results": restaurants_out,
        "count": len(restaurants_out),
        "city": city,
    }


def get_menu(user: dict, restaurant_id: str, params: dict | None = None) -> dict:
    params = params or {}
    restaurant_id = str(restaurant_id or params.get("restaurant_id") or params.get("id") or "").strip()
    if not restaurant_id:
        raise ServiceError("restaurant_id is required.", code="missing_restaurant_id")
    conn = db.connect()
    try:
        rest_row = _get_restaurant_row(conn, restaurant_id)
        if not rest_row:
            # Be forgiving: allow lookup by exact restaurant name.
            rest_row = conn.execute(
                "SELECT * FROM restaurants WHERE lower(name) = lower(?)", (restaurant_id,)
            ).fetchone()
        if not rest_row:
            raise ServiceError(f"Restaurant '{restaurant_id}' not found.", code="not_found", status=404)
        rest = dict(rest_row)
        rows = conn.execute(
            "SELECT * FROM dishes WHERE restaurant_id = ? ORDER BY id", (rest["id"],)
        ).fetchall()
    finally:
        conn.close()

    dishes = [dish_dict(row, user, rest) for row in rows]
    query = str(params.get("query") or params.get("q") or "").strip().lower()
    if query:
        dishes = [d for d in dishes if query in d["name"].lower()]
    if _to_bool(params.get("veg_only", params.get("veg"))):
        dishes = [d for d in dishes if d["veg_type"] == "veg"]
    if _to_bool(params.get("diet_safe", params.get("safe_for_me"))):
        dishes = [d for d in dishes if d["safe_for_you"]]
    if _to_bool(params.get("allergen_safe")):
        dishes = [d for d in dishes if d["allergen_safe"]]
    max_price = _to_float(params.get("max_price"))
    if max_price is not None:
        dishes = [d for d in dishes if d["price"] <= max_price]
    limit = max(1, min(_to_int(params.get("limit"), 50) or 50, 100))
    dishes = dishes[:limit]
    restaurant = restaurant_dict(rest, user)
    return {
        "restaurant": restaurant,
        "restaurant_id": rest["id"],
        "dishes": dishes,
        "menu": dishes,
        "items": dishes,
        "count": len(dishes),
    }


def find_dishes(
    user: dict,
    *,
    keywords: list[str] | None = None,
    cuisine: str | None = None,
    restaurant_id: str | None = None,
    city: str | None = None,
    diet: str | None = None,
    extra_allergens: list[str] | None = None,
    spice_min: int | None = None,
    spice_max: int | None = None,
    max_price: float | None = None,
    max_eta: int | None = None,
    name_contains: list[str] | None = None,
    name_contains_any: list[str] | None = None,
    exclude_dish_ids: set[str] | None = None,
    limit: int = 10,
    sort: str = "score",
) -> list[dict]:
    """Agent-facing dish search. Only open restaurants, only safe dishes."""
    diet = normalize_diet(diet or user.get("diet") or "nonveg")
    allergens = list(dict.fromkeys([*(user.get("allergens") or []), *(extra_allergens or [])]))
    city = normalize_city(city) if city else (user.get("city") or "Bengaluru")
    keywords = [k.lower() for k in (keywords or []) if k]
    name_contains = [k.lower() for k in (name_contains or []) if k]
    name_contains_any = [k.lower() for k in (name_contains_any or []) if k]
    exclude_dish_ids = exclude_dish_ids or set()

    conn = db.connect()
    try:
        rows = conn.execute(
            """SELECT d.*, r.name AS r_name, r.city AS r_city, r.cuisine AS r_cuisine,
                      r.lat AS r_lat, r.lng AS r_lng, r.rating AS r_rating,
                      r.is_open AS r_open, r.description AS r_desc, r.open_hours AS r_hours,
                      r.price_band AS r_band
               FROM dishes d JOIN restaurants r ON r.id = d.restaurant_id
               WHERE r.is_open = 1 AND r.city = ?""",
            (city,),
        ).fetchall()
    finally:
        conn.close()

    scored = []
    for row in rows:
        raw = dict(row)
        rest = {
            "id": raw["restaurant_id"], "name": raw["r_name"], "city": raw["r_city"],
            "cuisine": raw["r_cuisine"], "lat": raw["r_lat"], "lng": raw["r_lng"],
            "rating": raw["r_rating"], "is_open": raw["r_open"],
            "description": raw["r_desc"], "open_hours": raw["r_hours"],
            "price_band": raw["r_band"],
        }
        dish = dish_dict(raw, user, rest)
        if dish["id"] in exclude_dish_ids:
            continue
        if restaurant_id and dish["restaurant_id"] != restaurant_id:
            continue
        if not dish_safe_for(dish, diet, allergens):
            continue
        if not _alternative_is_sensible(dish, diet, allergens):
            continue
        if cuisine and rest["cuisine"].lower() != cuisine.lower():
            continue
        if spice_min is not None and dish["spice_level"] < spice_min:
            continue
        if spice_max is not None and dish["spice_level"] > spice_max:
            continue
        if max_price is not None and dish["price"] > max_price:
            continue
        if name_contains and not all(token in dish["name"].lower() for token in name_contains):
            continue
        if name_contains_any and not any(token in dish["name"].lower() for token in name_contains_any):
            continue
        eta = eta_minutes(user, rest, dish["prep_minutes"])
        if max_eta is not None and eta > max_eta:
            continue
        score = dish["rating"] * 2 + rest["rating"] - dish["price"] / 300 - eta / 45
        name_lower = dish["name"].lower()
        base_name = re.sub(r"\s*\(.*\)\s*", "", name_lower).strip()
        # Plain rice / snack sides should not win a generic dinner request
        # over a proper main; an explicit keyword match (+6 below) still can.
        if base_name in {"jeera rice", "lemon rice"}:
            score -= 4
        elif base_name in {"bhel puri", "pani puri", "sprouts chaat", "vada pav"}:
            score -= 2
        if any(token in name_lower for token in ("combo", "thali", "biryani", "special")):
            score += 1.5
        for keyword in keywords:
            if keyword in name_lower:
                score += 6
            if keyword in rest["cuisine"].lower():
                score += 3
        dish["eta_minutes"] = eta
        dish["restaurant"] = restaurant_dict(rest, user, eta=eta)
        dish["score"] = round(score, 3)
        scored.append(dish)

    if sort == "price":
        scored.sort(key=lambda d: (d["price"], d["eta_minutes"], -d["score"]))
    elif sort == "eta":
        scored.sort(key=lambda d: (d["eta_minutes"], d["price"], -d["score"]))
    else:
        scored.sort(key=lambda d: (-d["score"], d["price"], d["eta_minutes"]))
    # De-duplicate near-identical names so alternatives look varied.
    seen: dict[str, int] = {}
    out = []
    for dish in scored:
        base = re.sub(r"\s*\(.*\)\s*", "", dish["name"]).lower()
        if seen.get(base, 0) >= 2:
            continue
        seen[base] = seen.get(base, 0) + 1
        out.append(dish)
        if len(out) >= limit:
            break
    return out


def find_alternative(user: dict, dish: dict, restaurant: dict | None = None) -> dict | None:
    """A safe dish to offer when a guardrail refuses the requested one."""
    diet = user.get("diet") or "nonveg"
    allergens = user.get("allergens") or []
    tokens = _name_tokens(dish["name"]) - _MEAT_TOKENS - {"special", "regular", "large", "combo"}
    candidates = find_dishes(
        user,
        keywords=sorted(tokens),
        cuisine=(restaurant or {}).get("cuisine"),
        exclude_dish_ids={dish["id"]},
        limit=10,
    )
    meal_names = ["chicken", "biryani", "thali", "dosa", "paneer", "rice", "khichdi", "salad", "idli"]
    if not candidates:
        # Similar meal elsewhere in the city (e.g. a chicken main instead of
        # a shellfish curry for a non-veg user).
        diet_keywords = ["chicken", "biryani"] if diet == "nonveg" else ["paneer", "dosa", "thali"]
        candidates = find_dishes(
            user,
            keywords=[*sorted(tokens), *diet_keywords],
            name_contains_any=meal_names,
            exclude_dish_ids={dish["id"]},
            limit=10,
        )
    if not candidates:
        candidates = find_dishes(
            user, name_contains_any=meal_names, exclude_dish_ids={dish["id"]}, limit=10
        )
    for candidate in candidates:
        if _alternative_is_sensible(candidate, diet, allergens):
            return candidate
    return candidates[0] if candidates else None


# --------------------------------------------------------------------------
# Cart
# --------------------------------------------------------------------------

DELIVERY_FEE = 40.0
FREE_DELIVERY_ABOVE = 499.0
TAX_RATE = 0.05


def price_totals(subtotal: float) -> dict:
    if subtotal <= 0:
        return {"subtotal": 0.0, "delivery_fee": 0.0, "taxes": 0.0, "total": 0.0}
    delivery = 0.0 if subtotal >= FREE_DELIVERY_ABOVE else DELIVERY_FEE
    taxes = money(subtotal * TAX_RATE)
    return {
        "subtotal": money(subtotal),
        "delivery_fee": money(delivery),
        "taxes": taxes,
        "total": money(subtotal + delivery + taxes),
    }


def _cart_rows(conn, user_id: str):
    return conn.execute(
        """SELECT c.quantity, d.*, r.name AS r_name, r.city AS r_city,
                  r.cuisine AS r_cuisine, r.lat AS r_lat, r.lng AS r_lng,
                  r.rating AS r_rating, r.is_open AS r_open,
                  r.description AS r_desc, r.open_hours AS r_hours, r.price_band AS r_band
           FROM cart_items c
           JOIN dishes d ON d.id = c.dish_id
           JOIN restaurants r ON r.id = d.restaurant_id
           WHERE c.user_id = ? ORDER BY d.id""",
        (user_id,),
    ).fetchall()


def get_cart(user: dict) -> dict:
    conn = db.connect()
    try:
        rows = _cart_rows(conn, user["id"])
    finally:
        conn.close()
    items = []
    subtotal = 0.0
    eta = 0
    warnings: list[str] = []
    cross_city_items: list[str] = []
    for row in rows:
        raw = dict(row)
        rest = {
            "id": raw["restaurant_id"], "name": raw["r_name"], "city": raw["r_city"],
            "cuisine": raw["r_cuisine"], "lat": raw["r_lat"], "lng": raw["r_lng"],
            "rating": raw["r_rating"], "is_open": raw["r_open"],
            "description": raw["r_desc"], "open_hours": raw["r_hours"],
            "price_band": raw["r_band"],
        }
        dish = dish_dict(raw, user, rest)
        quantity = int(raw["quantity"])
        line_total = money(dish["price"] * quantity)
        subtotal += line_total
        eta = max(eta, eta_minutes(user, rest, dish["prep_minutes"]))
        if not rest["is_open"]:
            warning = f"{rest['name']} is currently closed and cannot take orders."
            if warning not in warnings:
                warnings.append(warning)
        warning = cross_city_warning(
            user, rest, eta_minutes(user, rest, dish["prep_minutes"])
        )
        if warning:
            cross_city_items.append(dish["name"])
            if warning not in warnings:
                warnings.append(warning)
        if not dish["safe_for_you"]:
            warnings.append(
                f"{dish['name']} no longer matches your diet/allergen profile."
            )
        items.append(
            {
                "dish_id": dish["id"],
                "id": dish["id"],
                "name": dish["name"],
                "restaurant_id": dish["restaurant_id"],
                "restaurant_name": rest["name"],
                "quantity": quantity,
                "unit_price": dish["price"],
                "price": dish["price"],
                "line_total": line_total,
                "veg_type": dish["veg_type"],
                "jain_friendly": dish["jain_friendly"],
                "allergens": dish["allergens"],
                "spice_level": dish["spice_level"],
                "prep_minutes": dish["prep_minutes"],
                "rating": dish["rating"],
                "safe_for_you": dish["safe_for_you"],
            }
        )
    totals = price_totals(subtotal)
    budget = user.get("monthly_budget")
    budget_exceeded = bool(budget and totals["total"] > float(budget))
    if budget_exceeded:
        warnings.append(
            f"Total ₹{totals['total']:.0f} is above your set budget of ₹{float(budget):.0f}."
        )
    return {
        "items": items,
        "item_count": sum(i["quantity"] for i in items),
        "distinct_items": len(items),
        **totals,
        "eta_minutes": eta,
        "warnings": warnings,
        "cross_city_items": cross_city_items,
        "budget": budget,
        "budget_exceeded": budget_exceeded,
    }


def check_dish_allowed(user: dict, dish: dict, restaurant: dict) -> None:
    """The guardrails. Raises GuardrailError; never returns a soft warning."""
    if not restaurant["is_open"]:
        raise GuardrailError(
            f"{restaurant['name']} is closed right now, so it cannot take orders.",
            code="restaurant_closed",
            details={"restaurant_id": restaurant["id"]},
        )
    conflicts = allergen_conflicts(dish, user.get("allergens") or [])
    if conflicts:
        alternative = find_alternative(user, dish, restaurant)
        details = {
            "dish_id": dish["id"],
            "allergens": conflicts,
        }
        if alternative:
            details["alternative"] = {
                "dish_id": alternative["id"],
                "name": alternative["name"],
                "restaurant_id": alternative["restaurant_id"],
                "restaurant_name": alternative["restaurant_name"],
                "price": alternative["price"],
            }
        raise GuardrailError(
            f"I can't add {dish['name']} — it contains {', '.join(conflicts)}, "
            f"which is on your allergen list.",
            code="allergen_guardrail",
            details=details,
        )
    if not diet_ok(dish, user.get("diet") or "nonveg"):
        alternative = find_alternative(user, dish, restaurant)
        details = {"dish_id": dish["id"], "diet": user.get("diet")}
        if alternative:
            details["alternative"] = {
                "dish_id": alternative["id"],
                "name": alternative["name"],
                "restaurant_id": alternative["restaurant_id"],
                "restaurant_name": alternative["restaurant_name"],
                "price": alternative["price"],
            }
        diet_label = {"veg": "vegetarian", "jain": "Jain", "eggetarian": "eggetarian"}.get(
            user.get("diet") or "", user.get("diet") or ""
        )
        raise GuardrailError(
            f"I can't add {dish['name']} — it doesn't fit your {diet_label} diet.",
            code="diet_guardrail",
            details=details,
        )


def _load_dish_and_restaurant(conn, dish_id: str):
    dish_row = _get_dish_row(conn, dish_id)
    if not dish_row:
        raise ServiceError(f"Dish '{dish_id}' not found.", code="not_found", status=404)
    rest_row = _get_restaurant_row(conn, dish_row["restaurant_id"])
    return dict(dish_row), dict(rest_row)


def add_to_cart(user: dict, dish_id: str, quantity: int = 1) -> dict:
    dish_id = str(dish_id or "").strip()
    if not dish_id:
        raise ServiceError("dish_id is required.", code="missing_dish_id")
    parsed_quantity = _to_int(quantity, None)
    if parsed_quantity is None or parsed_quantity <= 0:
        raise ServiceError(
            "Quantity must be a positive number.", code="invalid_quantity"
        )
    quantity = min(parsed_quantity, 50)
    conn = db.connect()
    try:
        dish_raw, rest = _load_dish_and_restaurant(conn, dish_id)
        dish = dish_dict(dish_raw, user, rest)
        check_dish_allowed(user, dish, rest)
        conn.execute(
            """INSERT INTO cart_items (user_id, dish_id, quantity) VALUES (?, ?, ?)
               ON CONFLICT(user_id, dish_id)
               DO UPDATE SET quantity = MIN(quantity + excluded.quantity, 50)""",
            (user["id"], dish_id, quantity),
        )
        conn.commit()
    finally:
        conn.close()
    cart = get_cart(user)
    return {
        "message": f"Added {quantity} × {dish['name']} from {rest['name']} to your cart.",
        "added": {
            "dish_id": dish["id"],
            "name": dish["name"],
            "restaurant_id": rest["id"],
            "restaurant_name": rest["name"],
            "quantity": quantity,
            "unit_price": dish["price"],
        },
        "cart": cart,
        "items": cart["items"],
        "total": cart["total"],
        "warnings": cart["warnings"],
    }


def set_cart_item(user: dict, dish_id: str, quantity: int) -> dict:
    dish_id = str(dish_id or "").strip()
    quantity = _to_int(quantity, 0) or 0
    if quantity <= 0:
        return remove_cart_item(user, dish_id)
    quantity = min(quantity, 50)
    conn = db.connect()
    try:
        dish_raw, rest = _load_dish_and_restaurant(conn, dish_id)
        dish = dish_dict(dish_raw, user, rest)
        check_dish_allowed(user, dish, rest)
        conn.execute(
            """INSERT INTO cart_items (user_id, dish_id, quantity) VALUES (?, ?, ?)
               ON CONFLICT(user_id, dish_id) DO UPDATE SET quantity = excluded.quantity""",
            (user["id"], dish_id, quantity),
        )
        conn.commit()
    finally:
        conn.close()
    cart = get_cart(user)
    return {"message": f"Set {dish['name']} quantity to {quantity}.", "cart": cart, "items": cart["items"], "total": cart["total"], "warnings": cart["warnings"]}


def remove_cart_item(user: dict, dish_id: str) -> dict:
    conn = db.connect()
    try:
        conn.execute(
            "DELETE FROM cart_items WHERE user_id = ? AND dish_id = ?",
            (user["id"], str(dish_id or "").strip()),
        )
        conn.commit()
    finally:
        conn.close()
    cart = get_cart(user)
    return {"message": "Removed from cart.", "cart": cart, "items": cart["items"], "total": cart["total"], "warnings": cart["warnings"]}


def clear_cart(user: dict) -> dict:
    conn = db.connect()
    try:
        conn.execute("DELETE FROM cart_items WHERE user_id = ?", (user["id"],))
        conn.commit()
    finally:
        conn.close()
    cart = get_cart(user)
    return {"message": "Cart cleared.", "cart": cart, "items": [], "total": 0.0, "warnings": []}


def _cart_hash(cart: dict) -> str:
    payload = json.dumps(
        sorted(
            (i["dish_id"], i["quantity"], i["unit_price"]) for i in cart["items"]
        )
    )
    return hashlib.sha256(payload.encode()).hexdigest()


# --------------------------------------------------------------------------
# Preview / confirmation / orders
# --------------------------------------------------------------------------


def preview_order(user: dict) -> dict:
    cart = get_cart(user)
    if not cart["items"]:
        raise ServiceError("Your cart is empty. Add a dish before previewing an order.", code="empty_cart")
    # Re-check every guardrail at preview time: the profile may have
    # changed after items were added.
    conn = db.connect()
    try:
        for item in cart["items"]:
            dish_raw, rest = _load_dish_and_restaurant(conn, item["dish_id"])
            check_dish_allowed(user, dish_dict(dish_raw, user, rest), rest)
    finally:
        conn.close()

    budget = user.get("monthly_budget")
    warnings = list(cart["warnings"])
    requires_extra, extra_reasons = extra_confirmation_reasons(user, cart["total"])
    if cart["total"] > LARGE_ORDER_THRESHOLD:
        warnings.append(
            f"This order is ₹{cart['total']:.0f}, above ₹{LARGE_ORDER_THRESHOLD:.0f} — "
            "extra confirmation required: ask the user again, then place with "
            "confirm_over_budget=true."
        )
    elif requires_extra:
        warnings.append(
            "This order is above your set budget — extra confirmation required: "
            "ask the user again, then place with confirm_over_budget=true."
        )
    confirmation_id = db.new_id("conf")
    ttl = float(os.environ.get("CONFIRMATION_TTL_SECONDS", "600"))
    expires_at = time.time() + ttl
    preview = {
        "confirmation_id": confirmation_id,
        "items": cart["items"],
        "item_count": cart["item_count"],
        "subtotal": cart["subtotal"],
        "delivery_fee": cart["delivery_fee"],
        "taxes": cart["taxes"],
        "total": cart["total"],
        "eta_minutes": cart["eta_minutes"],
        "address": user.get("address") or "",
        "city": user.get("city") or "",
        "budget": budget,
        "budget_exceeded": cart["budget_exceeded"],
        "requires_extra_confirmation": requires_extra,
        "extra_confirmation": {
            "required": requires_extra,
            "reasons": extra_reasons,
            "how": (
                "Ask the user explicitly about the amount, and only then call "
                "place_order with confirm_over_budget=true. Without it, "
                "place_order refuses and nothing is charged."
            ) if requires_extra else None,
        },
        "over_budget_by": (
            money(cart["total"] - float(budget))
            if budget and cart["total"] > float(budget) else 0.0
        ),
        "cross_city_items": cart.get("cross_city_items", []),
        "warnings": warnings,
        "expires_at": iso(expires_at),
        "expires_in_seconds": int(ttl),
        "message": (
            f"Order total ₹{cart['total']:.0f} (subtotal ₹{cart['subtotal']:.0f} + "
            f"delivery ₹{cart['delivery_fee']:.0f} + taxes ₹{cart['taxes']:.0f}), "
            f"arriving in about {cart['eta_minutes']} minutes. "
            "Confirm to place this order."
        ),
    }
    conn = db.connect()
    try:
        conn.execute(
            """INSERT INTO confirmations
               (id, user_id, cart_hash, preview, expires_at, created_at)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (confirmation_id, user["id"], _cart_hash(cart), json.dumps(preview), expires_at, time.time()),
        )
        conn.commit()
    finally:
        conn.close()
    return preview


ORDER_STAGES = ["placed", "preparing", "on_the_way", "delivered"]
ORDER_STAGE_LABELS = {
    "placed": "Placed",
    "preparing": "Preparing",
    "on_the_way": "On the way",
    "delivered": "Delivered",
}


def _stage_thresholds(order: dict | None = None) -> list[float]:
    """Seconds after placement at which each stage starts.

    Explicit ORDER_*_SECONDS env vars win (tests/demo pinning). Otherwise
    the simulator runs on a sped-up clock (ORDER_SIM_SPEED, default 10x)
    proportional to the order's ETA, so a 45-minute order is not
    "delivered" at 4 minutes while a 15-minute order crawls: preparing
    at 5% of simulated ETA, on_the_way at 45%, delivered at 100%.
    Stages: placed -> preparing -> on_the_way -> delivered (the brief's
    confirmed step is the confirmation_id handshake before placement).
    """
    if any(os.environ.get(name) for name in (
        "ORDER_PREPARING_SECONDS", "ORDER_ON_THE_WAY_SECONDS", "ORDER_DELIVERED_SECONDS",
    )):
        return [
            0,
            float(os.environ.get("ORDER_PREPARING_SECONDS", "20")),
            float(os.environ.get("ORDER_ON_THE_WAY_SECONDS", "90")),
            float(os.environ.get("ORDER_DELIVERED_SECONDS", "240")),
        ]
    eta = float((order or {}).get("eta_minutes") or 30)
    try:
        speed = max(1.0, float(os.environ.get("ORDER_SIM_SPEED", "10")))
    except ValueError:
        speed = 10.0
    simulated_total = eta * 60 / speed
    return [0, simulated_total * 0.05, simulated_total * 0.45, simulated_total]


def order_stage(order: dict, now: float | None = None) -> int:
    now = now if now is not None else time.time()
    elapsed = max(0.0, now - float(order["created_at"]))
    thresholds = _stage_thresholds(order)
    stage = 0
    for index, threshold in enumerate(thresholds):
        if elapsed >= threshold:
            stage = index
    # manual_stage (advance hook) can only move an order forward.
    return min(3, max(stage, int(order.get("manual_stage") or 0)))


def order_dict(order: dict) -> dict:
    stage = order_stage(order)
    status = ORDER_STAGES[stage]
    items = json.loads(order["items"]) if isinstance(order["items"], str) else order["items"]
    timeline = []
    for index, name in enumerate(ORDER_STAGES):
        timeline.append(
            {
                "stage": name,
                "label": ORDER_STAGE_LABELS[name],
                "state": "done" if index < stage else ("current" if index == stage else "upcoming"),
            }
        )
    return {
        "id": order["id"],
        "order_id": order["id"],
        "status": status,
        "status_label": ORDER_STAGE_LABELS[status],
        "items": items,
        "subtotal": money(order["subtotal"]),
        "delivery_fee": money(order["delivery_fee"]),
        "taxes": money(order["taxes"]),
        "total": money(order["total"]),
        "eta_minutes": order["eta_minutes"],
        "address": order.get("address") or "",
        "city": order.get("city") or "",
        "confirmation_id": order.get("confirmation_id"),
        "created_at": iso(float(order["created_at"])),
        "estimated_delivery_at": iso(float(order["created_at"]) + int(order["eta_minutes"]) * 60),
        "timeline": timeline,
    }


LARGE_ORDER_THRESHOLD = 2000.0


def extra_confirmation_reasons(user: dict, total: float) -> tuple[bool, list[str]]:
    """The brief's budget guardrail: never exceed the user's budget (or a
    ₹2000 large-order limit) without asking. Asking is enforced here, in
    the service layer, so REST, MCP and chat all share it."""
    reasons = []
    budget = user.get("monthly_budget")
    if budget and total > float(budget):
        reasons.append(
            f"total ₹{total:.0f} exceeds the user's set budget of ₹{float(budget):.0f}"
        )
    if total > LARGE_ORDER_THRESHOLD:
        reasons.append(
            f"total ₹{total:.0f} exceeds the ₹{LARGE_ORDER_THRESHOLD:.0f} large-order limit"
        )
    return bool(reasons), reasons


def _chat_extra_confirmation_recorded(user_id: str, confirmation_id: str) -> bool:
    """True when the Genie chat flow has already asked twice about THIS
    confirmation: preview_and_ask stores pending_confirmation_id +
    requires_extra, the user's first "yes" sets extra_stage=1 and the
    agent asks again, and only the second "yes" reaches place_order
    (agent.py confirm_pending, which passes no flag). Reading that record
    is how the service layer knows the asking happened, without trusting
    a bare confirmation_id from REST/MCP. A REST/MCP caller who was part
    of that same chat double-ask is likewise genuinely confirmed."""
    try:
        state = get_conversation_state(user_id)
    except Exception:
        return False
    return bool(
        state.get("pending_confirmation_id") == confirmation_id
        and state.get("requires_extra")
        and int(state.get("extra_stage") or 0) >= 1
    )


def place_order(user: dict, confirmation_id: str,
                confirm_over_budget: bool = False,
                acknowledge_budget=None,
                extra_confirmation=None) -> dict:
    """Place an order from a preview confirmation.

    Budget asking semantics: if the total exceeds the user's set budget
    or ₹2000, this REFUSES (code budget_extra_confirmation_required,
    confirmation NOT consumed) unless the caller passes
    confirm_over_budget=true — which a client/assistant may only do
    after showing the user the amount and getting an explicit yes — or
    the chat double-ask is on record for this confirmation (see
    _chat_extra_confirmation_recorded). Normal orders are unaffected:
    preview -> place works exactly as before.
    """
    acknowledged = (
        _to_bool(confirm_over_budget)
        or _to_bool(acknowledge_budget)
        or _to_bool(extra_confirmation)
    )
    confirmation_id = str(confirmation_id or "").strip()
    if not confirmation_id:
        raise GuardrailError(
            "place_order requires a confirmation_id from preview_order. "
            "Preview the order first, show the user the priced summary, then confirm.",
            code="confirmation_required",
        )
    conn = db.connect()
    try:
        # Serialize concurrent place_order calls: without this, parallel
        # requests with the same confirmation_id each passed the checks
        # and created duplicate orders.
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT * FROM confirmations WHERE id = ? AND user_id = ?",
            (confirmation_id, user["id"]),
        ).fetchone()
        if not row:
            raise GuardrailError(
                "That confirmation_id is not valid for your account. Run preview_order again.",
                code="invalid_confirmation",
            )
        confirmation = dict(row)
        if confirmation.get("order_id"):
            # Idempotent: the same confirmation returns the same order.
            existing = conn.execute(
                "SELECT * FROM orders WHERE id = ?", (confirmation["order_id"],)
            ).fetchone()
            if existing:
                order = order_dict(dict(existing))
                return {**order, "order": order, "message": "Order already placed.", "idempotent": True, "warnings": []}
        if time.time() > float(confirmation["expires_at"]):
            raise GuardrailError(
                "That confirmation has expired. Run preview_order again to get a fresh one.",
                code="confirmation_expired",
            )
        cart = get_cart(user)
        if _cart_hash(cart) != confirmation["cart_hash"]:
            raise GuardrailError(
                "Your cart changed after the preview, so that confirmation no longer "
                "matches. Run preview_order again and confirm the new total.",
                code="confirmation_stale",
            )
        # Final guardrail sweep before money moves.
        for item in cart["items"]:
            dish_raw, rest = _load_dish_and_restaurant(conn, item["dish_id"])
            check_dish_allowed(user, dish_dict(dish_raw, user, rest), rest)

        # Budget guardrail, recomputed at place time (the profile budget
        # may have changed since the preview in either direction).
        requires_extra, reasons = extra_confirmation_reasons(user, cart["total"])
        budget_acknowledged = acknowledged or _chat_extra_confirmation_recorded(
            user["id"], confirmation_id
        )
        if requires_extra and not budget_acknowledged:
            # Roll back the BEGIN IMMEDIATE; the confirmation stays valid
            # so the caller can ask the user and retry with the flag.
            conn.rollback()
            raise GuardrailError(
                "Extra confirmation required before placing this order: "
                + "; ".join(reasons)
                + ". Ask the user explicitly, and only if they agree call "
                "place_order again with confirm_over_budget=true. "
                "Nothing has been ordered or charged.",
                code="budget_extra_confirmation_required",
                details={
                    "requires_extra_confirmation": True,
                    "confirm_over_budget_required": True,
                    "total": cart["total"],
                    "budget": user.get("monthly_budget"),
                    "large_order_threshold": LARGE_ORDER_THRESHOLD,
                    "reasons": reasons,
                    "confirmation_id": confirmation_id,
                },
            )

        preview = json.loads(confirmation["preview"])
        order_id = db.new_id("ord")
        now = time.time()
        conn.execute(
            """INSERT INTO orders
               (id, user_id, confirmation_id, items, subtotal, delivery_fee, taxes,
                total, eta_minutes, address, city, manual_stage, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?)""",
            (
                order_id,
                user["id"],
                confirmation_id,
                json.dumps(cart["items"]),
                cart["subtotal"],
                cart["delivery_fee"],
                cart["taxes"],
                cart["total"],
                cart["eta_minutes"],
                user.get("address") or "",
                user.get("city") or "",
                now,
            ),
        )
        claimed = conn.execute(
            "UPDATE confirmations SET used_at = ?, order_id = ?, "
            "budget_ack_at = ? WHERE id = ? AND order_id IS NULL",
            (now, order_id, now if (requires_extra and budget_acknowledged) else None,
             confirmation_id),
        )
        if claimed.rowcount != 1:
            conn.rollback()
            raise GuardrailError(
                "That confirmation was already used. Run preview_order again.",
                code="confirmation_used",
            )
        # Invalidate every other outstanding confirmation for this user so
        # an old preview cannot replay after the cart is rebuilt.
        conn.execute(
            "DELETE FROM confirmations WHERE user_id = ? AND order_id IS NULL",
            (user["id"],),
        )
        conn.execute("DELETE FROM cart_items WHERE user_id = ?", (user["id"],))
        conn.commit()
        order_row = conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
    finally:
        conn.close()
    order = order_dict(dict(order_row))
    return {
        **order,
        "order": order,
        "message": (
            f"Order placed! {order_id} totalling ₹{order['total']:.0f} should arrive "
            f"in about {order['eta_minutes']} minutes."
        ),
        "warnings": preview.get("warnings", []),
        "budget_acknowledged": bool(requires_extra and budget_acknowledged),
    }


def list_orders(user: dict, limit: int = 20) -> dict:
    conn = db.connect()
    try:
        rows = conn.execute(
            "SELECT * FROM orders WHERE user_id = ? ORDER BY created_at DESC LIMIT ?",
            (user["id"], max(1, min(limit, 100))),
        ).fetchall()
    finally:
        conn.close()
    orders = [order_dict(dict(row)) for row in rows]
    return {"orders": orders, "count": len(orders)}


def get_order(user: dict, order_id: str | None = None) -> dict:
    conn = db.connect()
    try:
        if order_id:
            row = conn.execute(
                "SELECT * FROM orders WHERE id = ? AND user_id = ?",
                (str(order_id).strip(), user["id"]),
            ).fetchone()
        else:
            row = conn.execute(
                "SELECT * FROM orders WHERE user_id = ? ORDER BY created_at DESC LIMIT 1",
                (user["id"],),
            ).fetchone()
    finally:
        conn.close()
    if not row:
        raise ServiceError("Order not found for your account.", code="not_found", status=404)
    order = order_dict(dict(row))
    return {
        **order,
        "order": order,
        "message": f"Order {order['order_id']} is {order['status_label'].lower()} "
        f"(ETA about {order['eta_minutes']} minutes from placement).",
    }


def advance_order(user: dict, order_id: str) -> dict:
    """Demo/testing hook for the status simulator (documented in README)."""
    current = get_order(user, order_id)
    stage = ORDER_STAGES.index(current["status"])
    conn = db.connect()
    try:
        conn.execute(
            "UPDATE orders SET manual_stage = ? WHERE id = ? AND user_id = ?",
            (min(3, stage + 1), order_id, user["id"]),
        )
        conn.commit()
    finally:
        conn.close()
    return get_order(user, order_id)


# --------------------------------------------------------------------------
# Conversation state (agent memory)
# --------------------------------------------------------------------------


def get_conversation_state(user_id: str) -> dict:
    conn = db.connect()
    try:
        row = conn.execute(
            "SELECT state FROM conversations WHERE user_id = ?", (user_id,)
        ).fetchone()
        return json.loads(row["state"]) if row else {}
    finally:
        conn.close()


def save_conversation_state(user_id: str, state: dict) -> None:
    conn = db.connect()
    try:
        conn.execute(
            """INSERT INTO conversations (user_id, state, updated_at) VALUES (?, ?, ?)
               ON CONFLICT(user_id) DO UPDATE SET state = excluded.state, updated_at = excluded.updated_at""",
            (user_id, json.dumps(state), time.time()),
        )
        conn.commit()
    finally:
        conn.close()
