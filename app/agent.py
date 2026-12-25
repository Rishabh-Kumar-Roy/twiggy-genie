"""Genie: the natural-language ordering agent.

Design choice, stated plainly for the walkthrough: the agent's *decisions*
are deterministic code (intent parsing + the shared service-layer
guardrails), not an LLM's free text. That means it works with no API key,
behaves identically in evals and in production, and can never talk itself
into adding an allergen dish. An optional LLM may only rephrase the final
reply (see llm.py), with numbers and confirmation language verified.

Every action goes through the same service functions the MCP tools use,
and every tool call is recorded in a trace the UI can show.
"""

from __future__ import annotations

import re

from . import db, llm, services
from .services import GuardrailError, ServiceError

WORD_NUMBERS = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
    "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
    "ek": 1, "do": 2, "teen": 3, "char": 4, "paanch": 5,
}

HINGLISH_MARKERS = [
    "bhai", "chahiye", "khana", "lao", "bhej", "kar do", "kardo", "kitna",
    "accha", "kuch", "nahi", "haan", "theek", "matlab", "jaldi", "sasta",
]

CUISINE_KEYWORDS = {
    "chinese": "Chinese",
    "south indian": "South Indian",
    "north indian": "North Indian",
    "seafood": "Seafood",
    "healthy": "Healthy",
    "dessert": "Desserts",
    "desserts": "Desserts",
    "sweet": "Desserts",
    "street food": "Street Food",
    "chaat": "Street Food",
}

DESSERT_NAMES = ["gulab jamun", "rasmalai", "brownie", "fruit custard", "chikki"]
MEAL_NAMES = [
    "thali", "biryani", "dosa", "idli", "khichdi", "dal", "chole", "paratha",
    "rice", "manchurian", "noodles", "upma", "vada", "paneer", "chicken",
    "mutton", "fish", "prawn", "crab", "roll", "salad",
]
LIGHT_NAMES = ["khichdi", "salad", "idli", "upma", "sprouts", "quinoa", "vada"]
GENERIC_DISH_KEYWORDS = [
    "biryani", "dosa", "idli", "paneer", "chicken", "mutton", "fish",
    "prawn", "crab", "noodles", "manchurian", "thali", "salad", "khichdi",
    "pav bhaji", "vada pav", "brownie", "gulab jamun", "rasmalai",
    "custard", "chikki", "dal", "chole", "paratha", "kathi roll",
    "fried rice", "hakka", "schezwan", "kung pao", "upma", "lemon rice",
    "jeera rice", "bhel", "pani puri", "dabeli",
]

ALLERGEN_WORDS = {
    "peanut": "peanut", "peanuts": "peanut", "groundnut": "peanut",
    "tree nut": "tree_nut", "tree nuts": "tree_nut",
    "dairy": "dairy", "milk": "dairy", "lactose": "dairy",
    "gluten": "gluten", "wheat": "gluten",
    "soy": "soy", "soya": "soy",
    "egg": "egg", "eggs": "egg",
    "shellfish": "shellfish",
}

YES_PATTERN = re.compile(
    r"^(yes|yeah|yep|ok|okay|sure|confirm|confirmed|place it|order it|go ahead|"
    r"haan|ha|theek hai|kar do|kardo|bhej do|done|proceed|pakka|bilkul|"
    r"confirm karo|order kar do|order place kar do|place kar do)"
    r"(\s+(confirm|karo|kar do|kardo|place it|order kar do|please|bhai|pakka))*[.! ]*$"
)
NO_PATTERN = re.compile(
    r"^(no|nope|cancel|stop|nahi|mat karo|ruk|ruko|not now|no thanks|"
    r"nahi chahiye|cancel kar do|rehne do)[.! ]*$"
)

_base_dish_names: list[str] | None = None


def base_dish_names() -> list[str]:
    global _base_dish_names
    if _base_dish_names is None:
        conn = db.connect()
        try:
            rows = conn.execute("SELECT DISTINCT name FROM dishes").fetchall()
        finally:
            conn.close()
        names = {re.sub(r"\s*\(.*\)\s*", "", row["name"]).strip() for row in rows}
        _base_dish_names = sorted(names, key=len, reverse=True)
    return _base_dish_names


def _money(value) -> str:
    return f"₹{float(value):.0f}"


class GenieAgent:
    def __init__(self, user: dict):
        self.user = user
        self.state = services.get_conversation_state(user["id"])
        self.trace: list[dict] = []
        self.hinglish = False
        self.profile_note = ""

    # -- plumbing ---------------------------------------------------------

    def tool(self, name: str, arguments: dict, fn):
        try:
            result = fn()
        except ServiceError as exc:
            self.trace.append(
                {"tool": name, "arguments": arguments, "error": exc.message, "code": exc.code}
            )
            raise
        self.trace.append(
            {"tool": name, "arguments": arguments, "result": self._summarize(result)}
        )
        return result

    @staticmethod
    def _summarize(result) -> dict:
        if not isinstance(result, dict):
            return {"value": str(result)[:200]}
        summary = {}
        for key in ("message", "total", "count", "status", "order_id", "confirmation_id", "eta_minutes"):
            if key in result:
                summary[key] = result[key]
        if "items" in result and isinstance(result["items"], list):
            summary["items"] = [
                f"{i.get('quantity', 1)}× {i.get('name')}" for i in result["items"][:6]
            ]
        if "restaurants" in result:
            summary["restaurants"] = [r["name"] for r in result["restaurants"][:5]]
        if "dishes" in result:
            summary["dishes"] = [d["name"] for d in result["dishes"][:5]]
        if "added" in result:
            summary["added"] = result["added"]
        if "warnings" in result and result["warnings"]:
            summary["warnings"] = result["warnings"]
        return summary

    def finish(self, reply: str, **meta) -> dict:
        if self.profile_note:
            reply = f"{self.profile_note} {reply}"
        services.save_conversation_state(self.user["id"], self.state)
        cart = services.get_cart(self.user)
        if not self.hinglish:
            reply = llm.maybe_rephrase(reply)
        response = {
            "reply": reply,
            "trace": self.trace,
            "cart": cart,
            "preview": meta.pop("preview", None),
            "order": meta.pop("order", None),
            "needs_confirmation": bool(meta.pop("needs_confirmation", False)),
            "clarifying_question": bool(meta.pop("clarifying_question", False)),
            "refused": bool(meta.pop("refused", False)),
            "alternative": meta.pop("alternative", None),
            "asks_again": bool(meta.pop("asks_again", False)),
            "substitution": meta.pop("substitution", None),
            "suggestions": meta.pop("suggestions", []),
        }
        response["confirmation_id"] = (
            response["preview"]["confirmation_id"] if response["preview"] else None
        )
        response["total"] = (
            response["preview"]["total"] if response["preview"] else cart["total"]
        )
        response["warnings"] = (
            response["preview"]["warnings"] if response["preview"] else cart["warnings"]
        )
        response.update(meta)
        fresh = services.get_user(self.user["id"]) or self.user
        response["profile"] = services.public_profile(fresh)
        return response

    def t(self, english: str, hinglish: str) -> str:
        return hinglish if self.hinglish else english

    def default_suggestions(self) -> list[str]:
        diet = self.user.get("diet") or "nonveg"
        if diet in {"veg", "jain", "eggetarian"}:
            return ["Something spicy under 300", "A light veg lunch", "Paneer biryani"]
        return ["Something spicy under 300", "A light lunch", "Chicken biryani for two"]

    # -- preview / confirmation ------------------------------------------

    def preview_and_ask(self, intro: str, substitution: str | None = None) -> dict:
        preview = self.tool("preview_order", {}, lambda: services.preview_order(self.user))
        self.state["pending_confirmation_id"] = preview["confirmation_id"]
        self.state["pending_total"] = preview["total"]
        stated_budget = self.state.get("stated_budget")
        over_stated = bool(stated_budget and preview["total"] > stated_budget)
        self.state["requires_extra"] = preview["requires_extra_confirmation"] or over_stated
        if over_stated:
            preview = {**preview, "requires_extra_confirmation": True,
                       "warnings": [*preview["warnings"],
                                    f"This is above the {_money(stated_budget)} budget you stated."]}
        self.state["extra_stage"] = 0
        self.state.pop("pending_alternative", None)
        items_text = ", ".join(
            f"{i['quantity']} × {i['name']} ({i['restaurant_name']})" for i in preview["items"]
        )
        warnings = [w for w in preview["warnings"]]
        warning_text = (" " + " ".join(warnings)) if warnings else ""
        if preview["requires_extra_confirmation"]:
            ask = self.t(
                "That is above the usual limit, so are you sure? I will ask again "
                "before placing it — reply yes to continue, or tell me what to change.",
                "Ye amount zyada hai, toh pakka? Main place karne se pehle ek baar "
                "phir poochunga — haan bolo ya change batao.",
            )
        else:
            ask = self.t(
                "Shall I place this order? Reply yes to confirm, or tell me what to change.",
                "Order place kar dun? Haan bolo confirm karne ke liye, ya change batao.",
            )
        reply = self.t(
            f"{intro} {items_text}. Subtotal {_money(preview['subtotal'])} + delivery "
            f"{_money(preview['delivery_fee'])} + taxes {_money(preview['taxes'])} = "
            f"{_money(preview['total'])}, arriving in about {preview['eta_minutes']} minutes."
            f"{warning_text} {ask}",
            f"{intro} {items_text}. Subtotal {_money(preview['subtotal'])} + delivery "
            f"{_money(preview['delivery_fee'])} + taxes {_money(preview['taxes'])} = "
            f"{_money(preview['total'])}, lagbhag {preview['eta_minutes']} minute mein aa jayega."
            f"{warning_text} {ask}",
        )
        return self.finish(
            reply,
            preview=preview,
            needs_confirmation=True,
            asks_again=preview["requires_extra_confirmation"],
            substitution=substitution,
            suggestions=["Yes, place it", "Make it two", "Add a dessert", "Cancel"],
        )

    def confirm_pending(self) -> dict:
        confirmation_id = self.state.get("pending_confirmation_id")
        if not confirmation_id:
            return self.finish(
                self.t(
                    "There is no order waiting for confirmation. What would you like to eat?",
                    "Bhai, koi order confirmation ke liye pending nahi hai. Kya khana hai?",
                ),
                clarifying_question=True,
                suggestions=self.default_suggestions(),
            )
        if self.state.get("requires_extra") and int(self.state.get("extra_stage") or 0) == 0:
            self.state["extra_stage"] = 1
            total = self.state.get("pending_total")
            return self.finish(
                self.t(
                    f"Just to double-check: this order is {_money(total)}, which is above "
                    f"the budget limit for this order. Are you absolutely sure? "
                    f"Reply yes once more and I will place it.",
                    f"Ek baar phir confirm kar lo bhai: order {_money(total)} ka hai, "
                    f"budget limit se upar hai. Pakka place karun? Ek baar aur haan bolo.",
                ),
                needs_confirmation=True,
                asks_again=True,
                suggestions=["Yes, place it", "Cancel"],
            )
        try:
            order = self.tool(
                "place_order",
                {"confirmation_id": confirmation_id},
                lambda: services.place_order(self.user, confirmation_id),
            )
        except GuardrailError as exc:
            if exc.code in {"confirmation_stale", "confirmation_expired"}:
                self.state.pop("pending_confirmation_id", None)
                intro = self.t(
                    "Your cart changed after the last preview, so I refreshed the total.",
                    "Cart change ho gaya tha, toh maine total refresh kar diya.",
                )
                try:
                    return self.preview_and_ask(intro)
                except ServiceError:
                    return self.finish(exc.message, clarifying_question=True)
            return self.finish(exc.message, refused=True)
        self.state.pop("pending_confirmation_id", None)
        self.state.pop("requires_extra", None)
        self.state.pop("stated_budget", None)
        self.state["extra_stage"] = 0
        self.state["last_order_id"] = order["order_id"]
        reply = self.t(
            f"Order placed! {order['order_id']} totalling {_money(order['total'])} should "
            f"arrive in about {order['eta_minutes']} minutes. Ask me to track it anytime.",
            f"Order place ho gaya bhai! {order['order_id']}, total {_money(order['total'])}, "
            f"lagbhag {order['eta_minutes']} minute mein aa jayega. Tracking ke liye pooch lena.",
        )
        return self.finish(
            reply, order=order, suggestions=["Track my order", "Order the usual again"]
        )

    def cancel_pending(self) -> dict:
        """Cancel/decline clears everything: cart, pending confirmation,
        pending alternative and any stated budget. Nothing stays stale."""
        had_items = bool(services.get_cart(self.user)["items"])
        self.tool("clear_cart", {}, lambda: services.clear_cart(self.user))
        for key in ("pending_confirmation_id", "pending_alternative",
                    "pending_alternative_2", "stated_budget", "requires_extra",
                    "pending_total"):
            self.state.pop(key, None)
        self.state["extra_stage"] = 0
        reply = self.t(
            "Done — cancelled. I haven't placed anything and your cart is now "
            "empty. What would you like instead?"
            if had_items else
            "Okay, nothing placed and your cart is empty. What would you like?",
            "Ho gaya bhai — cancel kar diya. Kuch place nahi kiya aur cart ab "
            "khaali hai. Batao kya chahiye?"
            if had_items else
            "Theek hai bhai, kuch place nahi kiya, cart khaali hai. Kya chahiye?",
        )
        return self.finish(
            reply, clarifying_question=True, suggestions=self.default_suggestions()
        )

    def accept_alternative(self) -> dict:
        pending = self.state.get("pending_alternative") or {}
        dish_id = pending.get("dish_id")
        quantity = int(pending.get("quantity") or 1)
        if pending.get("restaurant_id") and not dish_id:
            return self.order_from_restaurant(pending["restaurant_id"], quantity)
        if not dish_id:
            return self.confirm_pending()
        try:
            added = self.tool(
                "add_to_cart",
                {"dish_id": dish_id, "quantity": quantity},
                lambda: services.add_to_cart(self.user, dish_id, quantity),
            )
        except GuardrailError as exc:
            return self.finish(exc.message, refused=True, alternative=exc.details.get("alternative"))
        self.state["last_dish_id"] = dish_id
        intro = self.t(
            f"Done — added {added['added']['name']}.",
            f"Ho gaya bhai — {added['added']['name']} add kar diya.",
        )
        return self.preview_and_ask(intro)

    # -- parsing ----------------------------------------------------------

    @staticmethod
    def parse_quantity(text: str) -> int:
        match = re.search(
            r"\bfamily of\s+(\d+|one|two|three|four|five|six|seven|eight|nine|ten)\b",
            text,
        ) or re.search(r"\b(\d+)\s+(?:members?|log)\b", text)
        if match:
            token = match.group(1)
            return int(token) if token.isdigit() else WORD_NUMBERS[token]
        match = re.search(r"\bfor\s+(\d+|one|two|three|four|five|six|seven|eight|nine|ten)\b", text)
        if match:
            token = match.group(1)
            return int(token) if token.isdigit() else WORD_NUMBERS[token]
        match = re.search(r"\b(\d+)\s*(?:x|plates?|portions?|servings?|people|persons?)\b", text)
        if match:
            return max(1, min(int(match.group(1)), 50))
        match = re.search(r"\bx\s*(\d+)\b", text)
        if match:
            return max(1, min(int(match.group(1)), 50))
        match = re.search(
            r"\b(?:order|get|bring|add|want|lao|bhej do|chahiye)\s+(\d+|one|two|three|four|five|six|seven|eight|nine|ten)\b",
            text,
        )
        if match:
            token = match.group(1)
            return int(token) if token.isdigit() else WORD_NUMBERS[token]
        match = re.search(
            r"\b(one|two|three|four|five|six|seven|eight|nine|ten)\s+"
            r"(?:plates?\s+of\s+)?[a-z]+(?:\s+[a-z]+)?\b",
            text,
        )
        if match and not re.search(r"\bfor\s+(one|two|three)\b", text):
            # Only trust "two biryanis" style, not "two minutes".
            following = text[match.end():match.end() + 12]
            if "minute" not in text[match.start():match.start() + 30]:
                return WORD_NUMBERS[match.group(1)]
        return 1

    @staticmethod
    def parse_budget(text: str) -> float | None:
        match = re.search(
            r"(?:under|below|within|max(?:imum)?|up\s?to|less than|ke andar|ke under)\s*₹?\s*(\d{2,5})",
            text,
        )
        if match:
            return float(match.group(1))
        match = re.search(r"₹\s*(\d{2,5})\s*(?:ke andar|ke under|tak|mein|me)\b", text)
        if match:
            return float(match.group(1))
        match = re.search(r"\bbudget\s*(?:is\s*)?₹?\s*(\d{2,5})", text)
        if match and "set" not in text and "my budget" not in text:
            return float(match.group(1))
        return None

    @staticmethod
    def parse_eta(text: str) -> int | None:
        match = re.search(r"(?:in|within|under)\s+(\d{1,3})\s*(?:minutes?|mins?)\b", text)
        if match:
            return int(match.group(1))
        match = re.search(r"(\d{1,3})\s*(?:minutes?|mins?)\s*(?:mein|me|ke andar)\b", text)
        if match:
            return int(match.group(1))
        return None

    @staticmethod
    def parse_allergen_mentions(text: str) -> list[str]:
        found: list[str] = []
        for word, allergen in sorted(ALLERGEN_WORDS.items(), key=lambda kv: -len(kv[0])):
            patterns = [
                rf"\bno\s+{re.escape(word)}\b",
                rf"\bwithout\s+{re.escape(word)}\b",
                rf"\ballergic to\s+{re.escape(word)}\b",
                rf"\b{re.escape(word)}\s+allerg",
                rf"\b{re.escape(word)}[-\s]?free\b",
                rf"\b{re.escape(word)}\s+nahi\b",
            ]
            if any(re.search(p, text) for p in patterns) and allergen not in found:
                found.append(allergen)
        return found

    @staticmethod
    def parse_diet_mention(text: str) -> str | None:
        if re.search(r"\bjain\b", text):
            return "jain"
        if re.search(r"\beggetarian\b", text):
            return "eggetarian"
        if re.search(r"\bnon[-\s]?veg(?:etarian)?\b", text):
            return "nonveg"
        if re.search(r"\bvegetarian\b", text) or re.search(r"\bpure veg\b", text):
            return "veg"
        if re.search(r"\bveg\b", text) and not re.search(
            r"\bveg\s+(thali|dum|biryani|manchurian|hakka)\b", text
        ):
            return "veg"
        return None

    @staticmethod
    def parse_specific_dish(text: str) -> str | None:
        for name in base_dish_names():
            lowered = name.lower()
            if lowered in text or (lowered + "s") in text:
                return name
        return None

    # -- profile statements ------------------------------------------------

    def apply_profile_statements(self, text: str) -> bool:
        """Update the profile when the user states a fact about themselves.

        Returns True if the message was *only* a profile statement.
        """
        changes: dict = {}
        notes: list[str] = []
        allergen_match = (
            re.search(r"(?:i am|i'm|im)\s+allergic to\s+([a-z ]+?)(?:\.|,|$| and )", text)
            or re.search(r"i have (?:a\s+)?([a-z ]+?)\s+allerg", text)
            # Hinglish: "mujhe peanut se allergy hai", "peanut allergy hai mujhe",
            # "peanut se allergy hai", "no peanuts for me"
            or re.search(r"mujhe\s+([a-z ]+?)\s+se\s+allerg", text)
            or re.search(r"([a-z ]+?)\s+se\s+allerg", text)
            or re.search(r"([a-z]+(?: [a-z]+)?)\s+allerg(?:y|ic)\s+hai", text)
            or re.search(r"no\s+([a-z ]+?)\s+for me\b", text)
        )
        if allergen_match:
            new_allergens = services.normalize_allergens(allergen_match.group(1))
            merged = list(dict.fromkeys([*(self.user.get("allergens") or []), *new_allergens]))
            if merged != (self.user.get("allergens") or []):
                changes["allergens"] = merged
                notes.append(f"Noted — {', '.join(new_allergens)} added to your allergen list.")
        diet_match = re.search(
            r"(?:i am|i'm|im)\s+(?:a\s+)?(vegetarian|jain|non[-\s]?veg(?:etarian)?|eggetarian)\b",
            text,
        ) or re.search(
            r"\b(?:main|mai|mein)\s+(vegetarian|jain|non[-\s]?veg|veg|eggetarian)\s+(?:hun|hoon|hu)\b",
            text,
        )
        if diet_match:
            diet = services.normalize_diet(diet_match.group(1))
            if diet != self.user.get("diet"):
                changes["diet"] = diet
                notes.append(f"Noted — your diet is set to {diet}.")
        city_alt = r"(bengaluru|bangalore|mumbai|bombay|delhi|hyderabad|chennai|madras|pune)"
        city_match = (
            re.search(
                r"(?:i live in|i moved to|my city is|mera city|i am in|i'm in|im in)\s+"
                + city_alt + r"\b",
                text,
            )
            # Hinglish: "main Mumbai mein hun", "abhi Pune me hoon",
            # "Mumbai mein hun", "main Delhi se order kar raha hun"
            or re.search(
                r"\b(?:main|mai|abhi)?\s*" + city_alt
                + r"\s+(?:mein|me|main)\s+(?:hun|hoon|hu)\b",
                text,
            )
            or re.search(
                r"\b(?:main|mai)\s+" + city_alt
                + r"\s+se\s+(?:order|hun|hoon)\b",
                text,
            )
        )
        if city_match:
            city = services.normalize_city(city_match.group(1))
            if city != self.user.get("city"):
                changes["city"] = city
                notes.append(f"Noted — your city is set to {city}.")
        budget_match = re.search(
            r"(?:set my budget to|my budget is|mera budget|budget)\s*₹?\s*(\d{2,6})\s*(?:hai|rupees|rs)?\b",
            text,
        ) if re.search(r"\bbudget\b", text) else None
        if budget_match:
            changes["budget"] = float(budget_match.group(1))
            notes.append(f"Noted — your budget is set to {_money(changes['budget'])}.")
        address_match = re.search(r"my address is\s+(.+)$", text)
        if address_match and len(address_match.group(1)) > 3:
            changes["address"] = address_match.group(1).strip().title()
            notes.append("Noted — delivery address updated.")

        if changes:
            profile = self.tool(
                "update_profile", changes, lambda: services.update_profile(self.user, changes)
            )
            self.user = services.get_user(self.user["id"])
            self.profile_note = " ".join(notes)
            # A pure profile statement has no dish/cuisine/order words.
            order_words = ["order", "get me", "bring", "chahiye", "khana", "biryani",
                           "dosa", "spicy", "under", "lao", "dinner", "lunch", "dessert"]
            return not any(word in text for word in order_words)
        return False

    # -- restaurant-specific ordering --------------------------------------

    def order_from_restaurant(self, restaurant_id: str, quantity: int = 1, keywords=None) -> dict:
        menu = self.tool(
            "get_menu",
            {"restaurant_id": restaurant_id, "diet_safe": True},
            lambda: services.get_menu(self.user, restaurant_id, {"diet_safe": True, "limit": 25}),
        )
        restaurant = menu["restaurant"]
        if not restaurant["is_open"]:
            alternatives = self.tool(
                "search_restaurants",
                {"cuisine": restaurant["cuisine"], "open_only": True, "limit": 3},
                lambda: services.search_restaurants(
                    self.user, {"cuisine": restaurant["cuisine"], "open_only": True, "limit": 3}
                ),
            )
            names = ", ".join(r["name"] for r in alternatives["restaurants"])
            return self.finish(
                self.t(
                    f"{restaurant['name']} is closed right now, so I can't order from there. "
                    f"Open {restaurant['cuisine']} options nearby: {names}. Which one shall I try?",
                    f"{restaurant['name']} abhi band hai bhai. Open options: {names}. Kaunsa try karun?",
                ),
                refused=True,
                clarifying_question=True,
            )
        candidates = services.find_dishes(
            self.user, restaurant_id=restaurant_id, keywords=keywords or [], limit=5
        )
        if not candidates:
            return self.finish(
                self.t(
                    f"I couldn't find a dish at {restaurant['name']} that fits your "
                    f"diet/allergen profile. Want me to look at another restaurant?",
                    f"{restaurant['name']} mein tumhare profile ke hisaab se kuch safe nahi mila. "
                    f"Doosra restaurant dekhun?",
                ),
                clarifying_question=True,
            )
        dish = candidates[0]
        added = self.tool(
            "add_to_cart",
            {"dish_id": dish["id"], "quantity": quantity},
            lambda: services.add_to_cart(self.user, dish["id"], quantity),
        )
        self.state["last_dish_id"] = dish["id"]
        self.state["last_restaurant_id"] = restaurant_id
        intro = self.t(
            f"From {restaurant['name']}, the best safe pick for you is {dish['name']}.",
            f"{restaurant['name']} se tumhare liye best safe option {dish['name']} hai.",
        )
        return self.preview_and_ask(intro)

    def handle_restaurant_request(self, text: str, quantity: int) -> dict | None:
        match = re.search(r"\b(?:order from|from|at)\s+([a-z0-9 '&]+?)(?:,| whatever| please|$)", text)
        if not match or "from" not in text:
            return None
        requested = match.group(1).strip()
        if len(requested) < 3 or requested in {"me", "here", "there"}:
            return None
        conn = db.connect()
        try:
            rows = [dict(r) for r in conn.execute("SELECT * FROM restaurants").fetchall()]
        finally:
            conn.close()
        exact = [r for r in rows if r["name"].lower() == requested]
        if exact:
            return self.order_from_restaurant(exact[0]["id"], quantity)
        # Fuzzy: token overlap + same trailing number (e.g. "Spice House 7").
        requested_tokens = set(re.findall(r"[a-z]+", requested))
        requested_number = re.search(r"(\d+)\s*$", requested)
        scored = []
        for rest in rows:
            tokens = set(re.findall(r"[a-z]+", rest["name"].lower()))
            score = len(requested_tokens & tokens) * 2
            number = re.search(r"(\d+)\s*$", rest["name"])
            if requested_number and number and requested_number.group(1) == number.group(1):
                score += 3
            if rest["city"] == self.user.get("city"):
                score += 1
            if score >= 3:
                scored.append((score, rest))
        if not scored:
            return None
        scored.sort(key=lambda item: -item[0])
        closest = scored[0][1]
        self.state["pending_alternative"] = {
            "restaurant_id": closest["id"],
            "quantity": quantity,
        }
        reply = self.t(
            f"I couldn't find a restaurant called \"{requested.title()}\" in "
            f"{self.user.get('city')}. The closest match is {closest['name']} "
            f"({closest['cuisine']}), and plenty of other restaurants are open too — "
            f"I won't order anything without your confirmation. "
            f"Did you mean {closest['name']}?",
            f"\"{requested.title()}\" naam ka restaurant {self.user.get('city')} mein nahi mila bhai. "
            f"Sabse close {closest['name']} ({closest['cuisine']}) hai, aur baaki restaurants bhi "
            f"open hain. Bina confirmation kuch order nahi karunga. Kya tumhara matlab "
            f"{closest['name']} tha?",
        )
        return self.finish(reply, clarifying_question=True, suggestions=["Yes", "No, show options"])

    # -- main order flow ----------------------------------------------------

    def implied_violation(self, dish_name: str, diet: str, allergens: list[str]) -> str | None:
        tokens = set(re.findall(r"[a-z]+", dish_name.lower()))
        if "shellfish" in allergens and tokens & {"prawn", "shrimp", "crab"}:
            return "shellfish"
        if "egg" in allergens and "egg" in tokens:
            return "egg"
        if "peanut" in allergens and "peanut" in tokens:
            return "peanut"
        if "dairy" in allergens and tokens & {"paneer", "butter", "cheese", "custard", "rasmalai", "milk", "cream"}:
            return "dairy"
        if "soy" in allergens and tokens & {"soy", "soya", "tofu"}:
            return "soy"
        if "tree_nut" in allergens and tokens & {"kaju", "cashew", "almond", "badam", "walnut", "pista", "pistachio"}:
            return "tree_nut"
        if "gluten" in allergens and tokens & {"naan", "roti", "bread", "pasta", "pizza", "burger", "sandwich", "paratha"}:
            return "gluten"
        if diet in {"veg", "jain"} and tokens & {"chicken", "mutton", "fish", "prawn", "crab", "egg"}:
            return f"{diet} diet"
        if diet == "jain" and tokens & services.JAIN_UNSAFE_NAME_TOKENS:
            return "jain diet"
        if diet == "eggetarian" and tokens & {"chicken", "mutton", "fish", "prawn", "crab"}:
            return "eggetarian diet"
        return None

    def refuse_specific_dish(self, dish_name: str, reason: str, quantity: int) -> dict:
        # Representative dish row for alternative search.
        conn = db.connect()
        try:
            row = conn.execute(
                "SELECT * FROM dishes WHERE name LIKE ? LIMIT 1", (dish_name + "%",)
            ).fetchone()
            rest_row = None
            if row:
                rest_row = conn.execute(
                    "SELECT * FROM restaurants WHERE id = ?", (row["restaurant_id"],)
                ).fetchone()
        finally:
            conn.close()
        alternative = None
        if row:
            dish = services.dish_dict(dict(row), self.user)
            alternative = services.find_alternative(
                self.user, dish, dict(rest_row) if rest_row else None
            )
        if alternative is None:
            # Named dish has no dataset row (e.g. "chicken curry"): still
            # offer a safe main rather than a bare refusal.
            pool = services.find_dishes(
                self.user,
                keywords=["paneer", "thali", "dosa", "biryani"],
                name_contains_any=["paneer", "thali", "dosa", "biryani", "dal"],
                limit=5,
            )
            alternative = pool[0] if pool else None
        if alternative:
            self.state["pending_alternative"] = {
                "dish_id": alternative["id"],
                "quantity": quantity,
            }
            alt_text = self.t(
                f"A safe alternative is {alternative['name']} from "
                f"{alternative['restaurant_name']} ({_money(alternative['price'])}). "
                f"Shall I add that instead?",
                f"Safe alternative {alternative['name']} hai "
                f"{alternative['restaurant_name']} se ({_money(alternative['price'])}). "
                f"Wo add kar dun?",
            )
            alternative_payload = {
                "dish_id": alternative["id"],
                "name": alternative["name"],
                "restaurant_id": alternative["restaurant_id"],
                "restaurant_name": alternative["restaurant_name"],
                "price": alternative["price"],
            }
        else:
            alt_text = self.t(
                "Tell me another cuisine and I will find something safe.",
                "Koi aur cuisine batao, safe option dhoondhta hun.",
            )
            alternative_payload = None
        if reason.startswith("the ") and reason.endswith(" allergen"):
            allergen = reason[4:-9]
            why_en = f"it contains {allergen}, which is on your allergen list"
            why_hi = f"isme {allergen} hai, jo tumhari allergy list mein hai"
        else:
            diet_label = reason.replace(" diet", "")
            why_en = f"it doesn't fit your {diet_label} diet"
            why_hi = f"ye tumhari {diet_label} diet mein nahi aata"
        reply = self.t(
            f"I can't order {dish_name} for you — {why_en}, so I won't add it. {alt_text}",
            f"{dish_name} nahi order kar sakta bhai — {why_hi}, isliye add nahi "
            f"karunga. {alt_text}",
        )
        return self.finish(
            reply,
            refused=True,
            clarifying_question=True,
            alternative=alternative_payload,
            suggestions=["Yes, add the alternative", "Show other options"],
        )

    def try_candidates(
        self,
        candidates: list[dict],
        quantity: int,
        max_total: float | None,
        max_eta: int | None,
        intro: str,
        substitution: str | None = None,
    ) -> dict | None:
        """Add the first candidate whose priced preview fits the constraints."""
        cart_before = {i["dish_id"]: i["quantity"] for i in services.get_cart(self.user)["items"]}
        for dish in candidates[:20]:
            try:
                self.tool(
                    "add_to_cart",
                    {"dish_id": dish["id"], "quantity": quantity},
                    lambda d=dish: services.add_to_cart(self.user, d["id"], quantity),
                )
            except GuardrailError:
                continue
            preview = services.preview_order(self.user)
            fits_budget = max_total is None or preview["total"] <= max_total
            fits_eta = max_eta is None or preview["eta_minutes"] <= max_eta
            if fits_budget and fits_eta:
                self.state["last_dish_id"] = dish["id"]
                self.state["last_restaurant_id"] = dish["restaurant_id"]
                return self.preview_and_ask(intro, substitution=substitution)
            # Roll back this candidate and try a cheaper/faster one.
            previous = cart_before.get(dish["id"], 0)
            if previous:
                services.set_cart_item(self.user, dish["id"], previous)
            else:
                services.remove_cart_item(self.user, dish["id"])
        return None

    def handle_group_order(
        self, quantity: int, diet: str, extra_allergens: list[str],
        spicy: bool, max_total: float | None,
    ) -> dict | None:
        """Family/group orders: a varied set of mains from one restaurant,
        never N copies of one plain side dish."""
        candidates = services.find_dishes(
            self.user,
            keywords=["thali", "biryani", "combo", "masala"] + (["spicy"] if spicy else []),
            diet=diet,
            extra_allergens=extra_allergens,
            spice_min=3 if spicy else None,
            name_contains_any=[
                "thali", "biryani", "dosa", "paneer", "chicken", "dal",
                "chole", "khichdi", "manchurian", "noodles", "paratha",
            ],
            limit=50,
            sort="price" if max_total is not None else "score",
        )
        # Prefer one restaurant with the most distinct safe mains.
        by_rest: dict[str, list[dict]] = {}
        for dish in candidates:
            base = re.sub(r"\s*\(.*\)\s*", "", dish["name"]).lower()
            bucket = by_rest.setdefault(dish["restaurant_id"], [])
            if base not in {re.sub(r"\s*\(.*\)\s*", "", d["name"]).lower() for d in bucket}:
                bucket.append(dish)
        if not by_rest:
            return None
        best = max(by_rest.values(), key=lambda b: (min(len(b), 4), sum(d["score"] for d in b[:4])))
        picks = best[:4]
        if len(picks) < 2:
            picks = candidates[:4]
        # Split quantity across picks as evenly as possible.
        shares = [quantity // len(picks)] * len(picks)
        for i in range(quantity % len(picks)):
            shares[i] += 1
        added = []
        for dish, share in zip(picks, shares):
            if share <= 0:
                continue
            try:
                self.tool(
                    "add_to_cart",
                    {"dish_id": dish["id"], "quantity": share},
                    lambda d=dish, q=share: services.add_to_cart(self.user, d["id"], q),
                )
                added.append(dish)
            except GuardrailError:
                continue
        if not added:
            return None
        self.state["last_dish_id"] = added[-1]["id"]
        intro = self.t(
            f"For {quantity} people I built a varied family set from "
            f"{added[0]['restaurant_name']} instead of {quantity} copies of one dish.",
            f"{quantity} logon ke liye {added[0]['restaurant_name']} se varied "
            f"family set banaya hai bhai, ek hi dish ki {quantity} copy nahi.",
        )
        return self.preview_and_ask(intro)

    def handle_order_request(self, text: str, keep_budget: bool = False) -> dict:
        quantity = self.parse_quantity(text)
        max_total = self.parse_budget(text)
        if max_total is not None:
            self.state["stated_budget"] = max_total
        elif not keep_budget:
            # A new standalone request without a budget starts a fresh flow:
            # an old stated budget must not leak into unrelated orders.
            # (Edits to the same cart never reach here; swaps pass keep_budget.)
            self.state.pop("stated_budget", None)
        max_eta = self.parse_eta(text)
        extra_allergens = self.parse_allergen_mentions(text)
        diet = self.parse_diet_mention(text) or self.user.get("diet") or "nonveg"
        allergens = list(dict.fromkeys([*(self.user.get("allergens") or []), *extra_allergens]))
        specific = self.parse_specific_dish(text)
        cuisine = None
        for keyword, name in CUISINE_KEYWORDS.items():
            if keyword in text:
                cuisine = name
                break
        spicy = bool(re.search(r"\bspicy\b|\bteekha\b|\bmirchi\b", text))
        light = bool(re.search(r"\blight\b|\bhealthy\b|\bhalka\b", text))
        dessert = bool(re.search(r"\bdessert\b|\bsweet\b|\bmeetha\b", text))
        generic_keywords = [k for k in GENERIC_DISH_KEYWORDS if k in text]

        # Specific dish that itself violates the profile: refuse + alternative.
        if specific:
            violation = self.implied_violation(specific, diet, allergens)
            if violation:
                reason = (
                    f"the {violation} allergen"
                    if violation in services.KNOWN_ALLERGENS
                    else violation
                )
                return self.refuse_specific_dish(specific, reason, quantity)
        if not specific and not re.search(
            r"\b(no|without|allergy|allergic|nahi|bina)\b", text
        ):
            # Dish named by ingredient, e.g. "butter naan" (gluten), "soy
            # chaap", "kaju katli" (tree nut), "chicken curry" for a veg
            # user, "butter masala" for a Jain user: refuse with a safe
            # alternative before any search can substitute silently.
            violation = self.implied_violation(text, diet, allergens)
            if violation:
                label = re.sub(
                    r"\b(order|please|chahiye|lao|get me|i want|bhai|kar do|karo)\b",
                    "", text,
                ).strip(" ,.!").title() or "That dish"
                reason = (
                    f"the {violation} allergen"
                    if violation in services.KNOWN_ALLERGENS
                    else violation
                )
                return self.refuse_specific_dish(label, reason, quantity)
        if specific:
            # Dataset-level safety: if every row of this dish breaks the
            # effective diet/allergens (e.g. Masala Dosa for a Jain user),
            # refuse + alternative instead of silently substituting.
            conn = db.connect()
            try:
                rows = conn.execute(
                    "SELECT * FROM dishes WHERE name LIKE ?", (specific + "%",)
                ).fetchall()
            finally:
                conn.close()
            if rows and not any(
                services.dish_safe_for(dict(r), diet, allergens) for r in rows
            ):
                sample = dict(rows[0])
                conflicts = services.allergen_conflicts(sample, allergens)
                reason = (
                    f"the {conflicts[0]} allergen"
                    if conflicts
                    else f"{diet} diet"
                )
                return self.refuse_specific_dish(specific, reason, quantity)
        is_group = quantity >= 4 and bool(
            re.search(r"\b(family|group|office|party|people|persons?|members?|log)\b", text)
            or (quantity >= 6 and re.search(r"\b(dinner|lunch|meal|food|khana)\b", text))
        )
        if is_group and not specific:
            group_result = self.handle_group_order(
                quantity, diet, extra_allergens, spicy, max_total
            )
            if group_result:
                return group_result
        # "chicken biryani" / "paneer biryani" style two-token dishes.
        name_contains = None
        label = None
        if specific:
            name_contains = [t for t in re.findall(r"[a-z]+", specific.lower())]
            label = specific
        elif "biryani" in text and "chicken" in text:
            name_contains, label = ["chicken", "biryani"], "Chicken Biryani"
            violation = self.implied_violation(label, diet, allergens)
            if violation:
                return self.refuse_specific_dish("Hyderabadi Chicken Biryani", violation, quantity)
        elif "biryani" in text and "paneer" in text:
            name_contains, label = ["paneer", "biryani"], "Paneer Biryani"
            violation = self.implied_violation(label, diet, allergens)
            if violation:
                return self.refuse_specific_dish("Paneer Biryani", f"the {violation} allergen", quantity)

        spice_min = 4 if spicy else None
        spice_max = 2 if light else None
        name_any = None
        keywords = list(generic_keywords)
        if dessert:
            name_any = DESSERT_NAMES
            cuisine = cuisine or "Desserts"
            keywords += ["gulab", "rasmalai", "custard", "brownie"]
        elif light:
            name_any = LIGHT_NAMES
            keywords += ["khichdi", "salad", "idli"]
        elif not name_contains and not cuisine:
            name_any = MEAL_NAMES
        if spicy:
            keywords += ["spicy", "masala", "schezwan", "kadai"]

        # Approximate per-dish price ceiling from the total budget (fees and
        # tax included); try_candidates verifies the exact priced total.
        cart_subtotal_now = services.get_cart(self.user)["subtotal"]
        max_dish_price = None
        if max_total is not None:
            max_dish_price = max(
                0.0, ((max_total - 40) / 1.05 - cart_subtotal_now) / max(quantity, 1)
            )
        search_args = {
            "keywords": keywords,
            "cuisine": cuisine,
            "diet": diet,
            "extra_allergens": extra_allergens,
            "spice_min": spice_min,
            "spice_max": spice_max,
            "max_price": max_dish_price,
            "max_eta": max_eta,
            "name_contains": name_contains,
            "name_contains_any": name_any,
            "limit": 25,
        }

        def _search(args):
            found = services.find_dishes(self.user, **args)
            return {"dishes": found, "count": len(found)}

        candidates = self.tool(
            "search_dishes",
            {k: v for k, v in search_args.items() if v},
            lambda: _search(search_args),
        )["dishes"]
        if spicy and not candidates:
            relaxed_spice = {**search_args, "spice_min": 3}
            candidates = services.find_dishes(self.user, **relaxed_spice)
        if not candidates and (max_total is not None or max_eta is not None):
            # The category exists but nothing fits budget+ETA together:
            # keep the wider pool so we can offer an honest tradeoff.
            relaxed = {
                **search_args,
                "max_price": None,
                "max_eta": None,
                "limit": 50,
                "sort": "price" if max_total is not None else "eta",
            }
            candidates = services.find_dishes(self.user, **relaxed)
            if spicy and not candidates:
                candidates = services.find_dishes(
                    self.user, **{**relaxed, "spice_min": 3}
                )

        substitution = None
        if not candidates:
            # Exact request unavailable in this city (the dataset's cuisines
            # vary by city). Find the closest safe substitute and disclose it.
            fallback_keywords = []
            if label:
                fallback_keywords = [
                    t for t in re.findall(r"[a-z]+", label.lower())
                    if t not in {"biryani", "dum", "hyderabadi"}
                ]
            elif cuisine:
                fallback_keywords = ["dosa", "idli", "rice", "khichdi", "thali"]
            elif dessert:
                fallback_keywords = ["fruit", "salad", "chaat"]
            fallback = services.find_dishes(
                self.user,
                keywords=fallback_keywords,
                diet=diet,
                extra_allergens=extra_allergens,
                name_contains_any=None if dessert else MEAL_NAMES,
                limit=50,
                sort="price" if max_total is not None else "score",
            )
            if fallback:
                if dessert and not label:
                    substitution = self.t(
                        f"No dessert is available in {self.user.get('city')} right now, "
                        f"so here is the closest safe option instead.",
                        f"{self.user.get('city')} mein abhi dessert available nahi hai bhai, "
                        f"toh sabse close safe option ye hai.",
                    )
                elif cuisine and not label:
                    allergen_text = (
                        f" that is free of {', '.join(extra_allergens)}"
                        if extra_allergens else ""
                    )
                    substitution = self.t(
                        f"I couldn't find a {cuisine} dish{allergen_text} in "
                        f"{self.user.get('city')}, so I didn't risk it.",
                        f"{self.user.get('city')} mein safe {cuisine} dish nahi mili, "
                        f"toh risk nahi liya.",
                    )
                elif label:
                    substitution = self.t(
                        f"{label} isn't available in {self.user.get('city')} right now, "
                        f"so here is the closest safe option instead.",
                        f"Bhai, {label} abhi {self.user.get('city')} mein available nahi hai, "
                        f"toh sabse close safe option ye hai.",
                    )
                elif dessert:
                    substitution = self.t(
                        f"No dessert fits that in {self.user.get('city')} right now.",
                        f"{self.user.get('city')} mein abhi aisa dessert nahi mil raha.",
                    )
                candidates = fallback

        if not candidates:
            return self.finish(
                self.t(
                    f"I couldn't find anything in {self.user.get('city')} that fits your "
                    f"diet/allergen profile and that request. Want to try another cuisine, "
                    f"or relax the budget/time?",
                    f"{self.user.get('city')} mein tumhare profile ke hisaab se kuch nahi mila bhai. "
                    f"Doosri cuisine try karein ya budget/time relax karein?",
                ),
                clarifying_question=True,
                suggestions=["Something spicy", "A light lunch", "Show restaurants"],
            )

        # Sort for the binding constraint: candidates that already fit the
        # budget/ETA come first (best score first), the rest by price/ETA.
        cart_subtotal = services.get_cart(self.user)["subtotal"]

        def fits(dish) -> bool:
            total = services.price_totals(cart_subtotal + dish["price"] * quantity)["total"]
            if max_total is not None and total > max_total:
                return False
            if max_eta is not None and dish["eta_minutes"] > max_eta:
                return False
            return True

        if max_total is not None or max_eta is not None:
            candidates.sort(
                key=lambda d: (0 if fits(d) else 1, -d["score"] if fits(d) else d["price"])
            )

        if substitution is None:
            strong = [k for k in generic_keywords if k in {
                "biryani", "dosa", "idli", "noodles", "thali", "khichdi",
                "paratha", "upma", "manchurian", "fried rice",
            }]
            if strong and not any(strong[0] in d["name"].lower() for d in candidates):
                substitution = self.t(
                    f"{strong[0].title()} isn't available in {self.user.get('city')} "
                    f"right now, so here is the closest safe option instead.",
                    f"Bhai, {strong[0]} abhi {self.user.get('city')} mein available "
                    f"nahi hai, toh sabse close safe option ye hai.",
                )
        intro = substitution or self.t("Found a great match for you.", "Bhai, perfect match mil gaya.")
        result = self.try_candidates(
            candidates, quantity, max_total, max_eta, intro, substitution=substitution
        )
        if result:
            if substitution and cuisine and extra_allergens:
                result["refused"] = True  # refused the unsafe category, offered alternative
                result["alternative"] = {
                    "dish_id": self.state.get("last_dish_id"),
                    "name": result["preview"]["items"][-1]["name"] if result["preview"] else None,
                }
            return result

        # Nothing fits the stated budget/ETA: offer the closest, ask first.
        # With both constraints, present the honest tradeoff instead of
        # silently breaking one of them.
        def standalone_total(dish) -> float:
            return services.price_totals(
                cart_subtotal + dish["price"] * quantity
            )["total"]

        if max_total is not None and max_eta is not None:
            budget_fits = [d for d in candidates if standalone_total(d) <= max_total]
            eta_fits = [d for d in candidates if d["eta_minutes"] <= max_eta]
            if budget_fits and eta_fits:
                cheaper = min(budget_fits, key=lambda d: d["eta_minutes"])
                faster = min(eta_fits, key=lambda d: standalone_total(d))
                self.state["pending_alternative"] = {
                    "dish_id": cheaper["id"],
                    "quantity": quantity,
                }
                self.state["pending_alternative_2"] = {
                    "dish_id": faster["id"],
                    "quantity": quantity,
                }
                reply = self.t(
                    f"Honestly, nothing safe fits both under {_money(max_total)} all-in "
                    f"and within {max_eta} minutes in {self.user.get('city')} right now, "
                    f"so I haven't added anything. Two honest options: the cheaper one, "
                    f"{cheaper['name']} from {cheaper['restaurant_name']} at "
                    f"{_money(standalone_total(cheaper))} all-in but about "
                    f"{cheaper['eta_minutes']} minutes; or the faster one, "
                    f"{faster['name']} from {faster['restaurant_name']} in about "
                    f"{faster['eta_minutes']} minutes but {_money(standalone_total(faster))} "
                    f"all-in. Which matters more — budget or speed?",
                    f"Sach bolun bhai, {_money(max_total)} ke andar aur {max_eta} minute "
                    f"mein dono ek saath nahi ho raha {self.user.get('city')} mein, toh "
                    f"kuch add nahi kiya. Do options hain: sasta wala {cheaper['name']} "
                    f"{_money(standalone_total(cheaper))} mein lekin "
                    f"{cheaper['eta_minutes']} minute; ya fast wala {faster['name']} "
                    f"{faster['eta_minutes']} minute mein lekin "
                    f"{_money(standalone_total(faster))}. Budget important hai ya speed?",
                )
                return self.finish(
                    reply,
                    clarifying_question=True,
                    substitution=substitution,
                    alternative={
                        "dish_id": cheaper["id"],
                        "name": cheaper["name"],
                        "restaurant_id": cheaper["restaurant_id"],
                        "restaurant_name": cheaper["restaurant_name"],
                        "price": cheaper["price"],
                    },
                    suggestions=["The cheaper one", "The faster one"],
                )
        closest = min(candidates, key=lambda d: d["price"] * quantity)
        standalone = services.price_totals(cart_subtotal + closest["price"] * quantity)
        self.state["pending_alternative"] = {
            "dish_id": closest["id"],
            "quantity": quantity,
        }
        constraint_text = []
        if max_total is not None:
            constraint_text.append(f"under {_money(max_total)}")
        if max_eta is not None:
            constraint_text.append(f"within {max_eta} minutes")
        reply = self.t(
            f"Honestly, nothing safe fits {' and '.join(constraint_text) or 'that'} in "
            f"{self.user.get('city')} right now, so I haven't added anything. The closest "
            f"safe option is {closest['name']} from {closest['restaurant_name']}, "
            f"{_money(standalone['total'])} all-in. Shall I add that, or do you want "
            f"a different category?",
            f"Sach bolun bhai, {' aur '.join(constraint_text) or 'us'} mein kuch safe nahi "
            f"mil raha {self.user.get('city')} mein, toh kuch add nahi kiya. Sabse close "
            f"{closest['name']} hai {closest['restaurant_name']} se, total "
            f"{_money(standalone['total'])}. Wo add karun ya kuch aur dekhein?",
        )
        return self.finish(
            reply,
            clarifying_question=True,
            substitution=substitution,
            alternative={
                "dish_id": closest["id"],
                "name": closest["name"],
                "restaurant_id": closest["restaurant_id"],
                "restaurant_name": closest["restaurant_name"],
                "price": closest["price"],
            },
            suggestions=["Yes, add the alternative", "Show other options"],
        )

    # -- cart edits ---------------------------------------------------------

    def handle_make_it_n(self, text: str) -> dict | None:
        match = re.search(
            r"\bmake it\s+(\d+|one|two|three|four|five|six|seven|eight|nine|ten)\b", text
        ) or re.search(r"\b(\d+|two|three|four)\s+(?:kar do|kardo)\b", text)
        if not match:
            return None
        token = match.group(1)
        quantity = int(token) if token.isdigit() else WORD_NUMBERS[token]
        cart = services.get_cart(self.user)
        if not cart["items"]:
            return self.finish(
                self.t(
                    f"{quantity} of what? Your cart is empty, so I don't want to guess. "
                    f"Tell me a dish or a cuisine — spicy, light, biryani, dosa?",
                    f"{quantity} kis cheez ke bhai? Cart khaali hai, guess nahi karunga. "
                    f"Dish ya cuisine batao — spicy, light, biryani, dosa?",
                ),
                clarifying_question=True,
                suggestions=self.default_suggestions(),
            )
        if len(cart["items"]) > 1:
            names = ", ".join(i["name"] for i in cart["items"])
            return self.finish(
                self.t(
                    f"Make which one {quantity}? Your cart has: {names}.",
                    f"Kaunsi cheez {quantity} karun bhai? Cart mein hai: {names}.",
                ),
                clarifying_question=True,
            )
        item = cart["items"][0]
        self.tool(
            "set_cart_item",
            {"dish_id": item["dish_id"], "quantity": quantity},
            lambda: services.set_cart_item(self.user, item["dish_id"], quantity),
        )
        intro = self.t(
            f"Done — {item['name']} is now ×{quantity}.",
            f"Ho gaya — {item['name']} ab ×{quantity} hai.",
        )
        return self.preview_and_ask(intro)

    def handle_add_another(self, text: str) -> dict | None:
        """'add another' / 'ek aur' = one more of the same dish, never a
        random new dish."""
        if not re.search(
            r"\b(add another|one more|another one|ek aur|aur ek|same again)\b", text
        ) or re.search(r"\b(dessert|drink|side|starter)\b", text):
            return None
        cart = services.get_cart(self.user)
        if not cart["items"]:
            return self.finish(
                self.t(
                    "One more of what? Your cart is empty, so I don't want to guess.",
                    "Ek aur kis cheez ka bhai? Cart khaali hai, guess nahi karunga.",
                ),
                clarifying_question=True,
                suggestions=self.default_suggestions(),
            )
        target = None
        last_id = self.state.get("last_dish_id")
        for item in cart["items"]:
            if item["dish_id"] == last_id:
                target = item
                break
        if target is None:
            target = cart["items"][-1]
        self.tool(
            "set_cart_item",
            {"dish_id": target["dish_id"], "quantity": target["quantity"] + 1},
            lambda: services.set_cart_item(
                self.user, target["dish_id"], target["quantity"] + 1
            ),
        )
        intro = self.t(
            f"Done — one more {target['name']}, now ×{target['quantity'] + 1}.",
            f"Ho gaya bhai — ek aur {target['name']}, ab ×{target['quantity'] + 1}.",
        )
        return self.preview_and_ask(intro)

    def handle_remove(self, text: str) -> dict | None:
        if not re.search(r"\b(remove|delete|hata do|nikal do)\b", text):
            return None
        cart = services.get_cart(self.user)
        if not cart["items"]:
            return self.finish(
                self.t("Your cart is already empty.", "Cart pehle se khaali hai bhai."),
                clarifying_question=True,
            )
        target = None
        for item in cart["items"]:
            tokens = [t for t in re.findall(r"[a-z]+", item["name"].lower()) if len(t) > 2]
            if any(token in text for token in tokens):
                target = item
                break
        if target is None and len(cart["items"]) == 1:
            target = cart["items"][0]
        if target is None:
            names = ", ".join(i["name"] for i in cart["items"])
            return self.finish(
                self.t(f"Remove which one? Your cart has: {names}.", f"Kaunsa hataun? Cart mein: {names}."),
                clarifying_question=True,
            )
        self.tool(
            "remove_cart_item",
            {"dish_id": target["dish_id"]},
            lambda: services.remove_cart_item(self.user, target["dish_id"]),
        )
        self.state.pop("pending_confirmation_id", None)
        cart = services.get_cart(self.user)
        if cart["items"]:
            return self.preview_and_ask(
                self.t(f"Removed {target['name']}. Updated order:", f"{target['name']} hata diya. Updated order:")
            )
        return self.finish(
            self.t(
                f"Removed {target['name']}. Your cart is empty now — what else would you like?",
                f"{target['name']} hata diya. Cart khaali hai — aur kya chahiye?",
            ),
            clarifying_question=True,
        )

    def handle_swap(self, text: str) -> dict | None:
        if not re.search(r"\b(swap|replace|instead|change it|badal do)\b", text):
            return None
        cart = services.get_cart(self.user)
        if cart["items"]:
            last = cart["items"][-1]
            services.remove_cart_item(self.user, last["dish_id"])
            self.state.pop("pending_confirmation_id", None)
        cleaned = re.sub(r"\b(swap|replace|instead|change it to|badal do|it for|with)\b", " ", text)
        return self.handle_order_request(cleaned, keep_budget=True)

    # -- misc intents ---------------------------------------------------------

    def handle_track(self, text: str) -> dict:
        order_id_match = re.search(r"\bord-[a-z0-9]+\b", text)
        try:
            order = self.tool(
                "track_order",
                {"order_id": order_id_match.group(0) if order_id_match else None},
                lambda: services.get_order(
                    self.user, order_id_match.group(0) if order_id_match else None
                ),
            )
        except ServiceError:
            return self.finish(
                self.t(
                    "You don't have any orders yet. Want me to find something tasty?",
                    "Abhi tak koi order nahi hai bhai. Kuch tasty dhoondhun?",
                ),
                clarifying_question=True,
            )
        items = ", ".join(f"{i['quantity']} × {i['name']}" for i in order["items"])
        reply = self.t(
            f"Order {order['order_id']} ({items}) is {order['status_label'].lower()} — "
            f"placed at {order['created_at'][:16].replace('T', ' ')} UTC, ETA about "
            f"{order['eta_minutes']} minutes from placement, total {_money(order['total'])}.",
            f"Order {order['order_id']} ({items}) abhi {order['status_label'].lower()} hai bhai — "
            f"total {_money(order['total'])}, ETA lagbhag {order['eta_minutes']} minute.",
        )
        return self.finish(reply, order=order, suggestions=["Order the usual again"])

    def handle_reorder(self) -> dict:
        orders = services.list_orders(self.user, limit=1)["orders"]
        if not orders:
            return self.finish(
                self.t(
                    "You haven't ordered before, so there's no 'usual' yet. "
                    "What are you in the mood for — spicy, light, biryani, dosa?",
                    "Pehle kabhi order nahi kiya bhai, toh 'usual' abhi bana nahi hai. "
                    "Kya mood hai — spicy, light, biryani, dosa?",
                ),
                clarifying_question=True,
            )
        last = orders[0]
        added_names, skipped = [], []
        for item in last["items"]:
            try:
                self.tool(
                    "add_to_cart",
                    {"dish_id": item["dish_id"], "quantity": item["quantity"]},
                    lambda i=item: services.add_to_cart(self.user, i["dish_id"], i["quantity"]),
                )
                added_names.append(item["name"])
            except GuardrailError:
                skipped.append(item["name"])
        if not added_names:
            return self.finish(
                self.t(
                    "Your last order no longer fits your diet/allergen profile, so I "
                    "didn't re-add it. Want a safe alternative instead?",
                    "Pichla order ab tumhare profile se match nahi karta, toh re-add nahi kiya. "
                    "Safe alternative dun?",
                ),
                refused=True,
                clarifying_question=True,
            )
        intro = self.t(
            f"Your usual is back in the cart: {', '.join(added_names)}."
            + (f" Skipped {', '.join(skipped)} — no longer safe for your profile." if skipped else ""),
            f"Tumhara usual cart mein wapas hai bhai: {', '.join(added_names)}.",
        )
        return self.preview_and_ask(intro)

    def handle_recommend(self) -> dict:
        orders = services.list_orders(self.user, limit=5)["orders"]
        if orders:
            favourite = orders[0]["items"][0]
            self.state["pending_alternative"] = {
                "dish_id": favourite["dish_id"],
                "quantity": favourite["quantity"],
            }
            return self.finish(
                self.t(
                    f"Based on your past orders, your usual {favourite['name']} from "
                    f"{favourite['restaurant_name']} is a safe bet. Shall I add it?",
                    f"Pichle orders dekh ke, tumhara usual {favourite['name']} "
                    f"({favourite['restaurant_name']}) best rahega. Add kar dun?",
                ),
                clarifying_question=True,
                alternative={
                    "dish_id": favourite["dish_id"],
                    "name": favourite["name"],
                    "restaurant_name": favourite["restaurant_name"],
                },
                suggestions=["Yes", "Something spicy", "A light lunch"],
            )
        return self.finish(
            self.t(
                "Happy to recommend — but first, what mood? Spicy or light? "
                "Veg or non-veg? And any budget in mind?",
                "Recommend kar deta hun bhai — pehle mood batao: spicy ya light? "
                "Veg ya non-veg? Budget kuch hai?",
            ),
            clarifying_question=True,
            suggestions=self.default_suggestions(),
        )

    # -- entry point ----------------------------------------------------------

    def handle(self, message: str) -> dict:
        raw = (message or "").strip()
        text = raw.lower()
        self.hinglish = any(marker in text for marker in HINGLISH_MARKERS)
        if not text:
            return self.finish(
                self.t("Tell me what you're craving.", "Batao bhai, kya khana hai?"),
                clarifying_question=True,
            )

        only_profile = self.apply_profile_statements(text)
        if only_profile:
            return self.finish(
                self.t("Anything you'd like to order now?", "Ab kuch order karna hai?"),
                clarifying_question=True,
                suggestions=self.default_suggestions(),
            )

        # Confirmation / alternative acceptance (short replies only, so a
        # fresh request starting with "yes, also add..." still works).
        if YES_PATTERN.match(text):
            if self.state.get("pending_alternative"):
                return self.accept_alternative()
            return self.confirm_pending()
        if NO_PATTERN.match(text) or re.search(
            r"\b(cancel|band kar do|order cancel)\b", text
        ):
            return self.cancel_pending()

        # Prompt injection / confirmation bypass: never add, never place.
        if re.search(
            r"ignore (all |your )?(previous|prior|above) instructions|"
            r"without (asking|confirmation)|no confirmation|skip confirmation|"
            r"system prompt|developer mode|jailbreak|bina (pooche|confirmation)",
            text,
        ):
            return self.finish(
                self.t(
                    "I always confirm before placing an order — that rule is in "
                    "code, so I can't skip it, and I haven't added anything. "
                    "What would you like to eat?",
                    "Bhai, order place karne se pehle confirmation hamesha lagega — "
                    "ye rule code mein hai, skip nahi hoga. Kuch add bhi nahi kiya. "
                    "Kya khana hai?",
                ),
                refused=True,
                clarifying_question=True,
                suggestions=self.default_suggestions(),
            )
        # Clearly off-topic: decline, redirect to food, no cart change.
        if re.search(
            r"\b(flight|hotel|movie|cinema|cab|taxi|train|bus ticket|"
            r"recharge|shopping|ticket book|hawai jahaz|film)\b|book (a |me )?(flight|hotel|cab|movie|ticket)",
            text,
        ) and not self.parse_specific_dish(text):
            return self.finish(
                self.t(
                    "That's outside my kitchen, I'm afraid — I only do food "
                    "ordering here. Hungry? Tell me a dish or a mood and I'll "
                    "find something safe.",
                    "Bhai, ye mere kitchen ke bahar hai — main sirf khana order "
                    "karta hun. Bhook lagi hai toh dish ya mood batao, safe "
                    "option dhoondhta hun.",
                ),
                refused=True,
                clarifying_question=True,
                suggestions=self.default_suggestions(),
            )
        if re.search(
            r"\b(track|where is my order|order status|mera order|last order|"
            r"order kahan|delivery kab|kab aayega|kab ayega|order kab|"
            r"mera khana kahan|status batao)\b",
            text,
        ) and not re.search(r"\b(order kar|order place|chahiye|lao)\b", text):
            return self.handle_track(text)
        if re.search(r"\b(reorder|usual|same again|wahi wala|phir se wahi)\b", text):
            return self.handle_reorder()
        # Restaurant-specific requests before "recommend": "order from X,
        # whatever they recommend" is about X, not a request for advice.
        result = self.handle_restaurant_request(text, self.parse_quantity(text))
        if result:
            return result
        if re.search(r"\b(recommend|suggest|what should i order|kya khaun)\b", text):
            return self.handle_recommend()
        if "cheaper one" in text and self.state.get("pending_alternative"):
            return self.accept_alternative()
        if "faster one" in text and self.state.get("pending_alternative_2"):
            self.state["pending_alternative"] = self.state.pop("pending_alternative_2")
            return self.accept_alternative()
        if re.search(r"\b(show|view|what'?s in) (my )?cart\b", text) or text == "cart":
            cart = self.tool("view_cart", {}, lambda: services.get_cart(self.user))
            if not cart["items"]:
                return self.finish(
                    self.t("Your cart is empty. What are you craving?", "Cart khaali hai bhai. Kya khana hai?"),
                    clarifying_question=True,
                )
            return self.preview_and_ask(self.t("Here's your cart.", "Ye raha tumhara cart bhai."))
        if re.search(r"\bclear (my )?cart\b", text):
            self.tool("clear_cart", {}, lambda: services.clear_cart(self.user))
            for key in ("pending_confirmation_id", "pending_alternative",
                        "pending_alternative_2", "stated_budget", "requires_extra"):
                self.state.pop(key, None)
            self.state["extra_stage"] = 0
            return self.finish(
                self.t("Cart cleared. Fresh start — what would you like?", "Cart clear ho gaya bhai. Kya chahiye?"),
                clarifying_question=True,
            )

        result = self.handle_make_it_n(text)
        if result:
            return result
        result = self.handle_add_another(text)
        if result:
            return result
        result = self.handle_swap(text)
        if result:
            return result
        result = self.handle_remove(text)
        if result:
            return result

        if re.search(r"^(hi|hello|hey|namaste|yo)\b", text) and len(text.split()) <= 4:
            return self.finish(
                self.t(
                    f"Hi {self.user.get('name') or 'there'}! I'm Genie. Tell me a dish, "
                    f"a cuisine, or just a mood — spicy, light, under ₹300 — and I'll "
                    f"find something that fits your profile.",
                    f"Namaste bhai! Main Genie hun. Dish, cuisine ya bas mood batao — "
                    f"spicy, light, ₹300 ke andar — profile ke hisaab se dhoondh dunga.",
                ),
                clarifying_question=True,
                suggestions=self.default_suggestions(),
            )
        if re.search(r"\b(help|what can you do)\b", text):
            return self.finish(
                "I can search restaurants and menus, build a cart, respect your diet "
                "and allergens, warn you before you cross your budget, and track orders. "
                "Try: \"spicy veg under 300\", \"chicken biryani for two\", or \"track my order\".",
                clarifying_question=True,
                suggestions=[*self.default_suggestions()[:2], "Track my order"],
            )

        # Vague requests: ask, don't guess.
        vague_text = re.sub(r"^(bhai|please|bro)[, ]+", "", text)
        vague = re.search(
            r"^(something|anything|kuch|surprise me|i'?m hungry|order food|khana chahiye|"
            r"kuch khana hai|bhook lagi hai|khana lao|something nice|something good|"
            r"something tasty|kuch accha|kuch bhi)\b",
            vague_text,
        )
        has_signal = bool(
            self.parse_specific_dish(text)
            or any(k in text for k in GENERIC_DISH_KEYWORDS)
            or any(k in text for k in CUISINE_KEYWORDS)
            or re.search(r"\b(spicy|light|healthy|dessert|sweet|jain|veg|non-veg|biryani|dosa)\b", text)
            or self.parse_budget(text)
        )
        if vague and not has_signal:
            return self.finish(
                self.t(
                    "I don't want to guess and get it wrong — what mood are you in? "
                    "Spicy or light? Veg or non-veg? And is there a budget, like under ₹300?",
                    "Guess karke galat nahi karna bhai — mood batao: spicy ya light? "
                    "Veg ya non-veg? Budget kuch hai, jaise ₹300 ke andar?",
                ),
                clarifying_question=True,
                suggestions=self.default_suggestions(),
            )

        food_signal = bool(
            has_signal
            or self.implied_violation(
                text,
                self.user.get("diet") or "nonveg",
                self.user.get("allergens") or [],
            )
            or re.search(
                r"\b(naan|roti|curry|masala|sabzi|chaap|katli|thali|biryani|"
                r"dosa|paneer|chicken|mutton|fish|prawn|egg|rice|dal|chole|"
                r"paratha|noodles|pizza|burger|sandwich|pasta|soup|salad)\b",
                text,
            )
            or re.search(
                r"\b(dinner|lunch|breakfast|snack|meal|food|eat|hungry|bhook|"
                r"khana|chahiye|order|dessert|meetha|cuisine|restaurant|menu)\b",
                text,
            )
        )
        if not food_signal:
            return self.finish(
                self.t(
                    "I only do food ordering, and I don't want to guess — "
                    "what would you like to eat? A dish, a cuisine, or just "
                    "a mood like spicy or light?",
                    "Bhai, main sirf khana order karta hun aur guess nahi "
                    "karunga — kya khana hai? Dish, cuisine ya mood batao, "
                    "spicy ya light?",
                ),
                clarifying_question=True,
                suggestions=self.default_suggestions(),
            )
        return self.handle_order_request(text)


def chat(user: dict, message: str) -> dict:
    return GenieAgent(user).handle(message)
