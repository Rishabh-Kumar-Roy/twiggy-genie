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
    "chatpata", "chatpati", "teekha", "mirchi",
]

CUISINE_KEYWORDS = {
    "italian": "Italian",
    "mexican": "Mexican",
    "continental": "Continental",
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
    "jeera rice", "bhel", "pani puri", "dabeli", "rice", "kebab",
    "pizza", "burger", "pasta", "sandwich", "soup", "tofu", "uttapam",
    "pulao", "rajma", "mushroom", "egg",
]

def generic_keywords_in(text: str) -> list[str]:
    """Dish keywords present as whole words. Substring matching made
    "price kam karo" a rice order ("rice" in "price") and "veggie" an
    egg order — keyword presence must be word-bounded."""
    return [
        keyword for keyword in GENERIC_DISH_KEYWORDS
        if re.search(rf"\b{re.escape(keyword)}\b", text)
    ]


STARTER_NAMES = [
    "tikka", "kebab", "manchurian", "roll", "vada", "chaat", "bhel",
    "pani puri", "dabeli", "fry",
]

# A named protein can be satisfied by a dish whose name implies it
# (Rogan Josh is the mutton dish; the name never says "mutton").
KEYWORD_SYNONYMS = {
    "mutton": ["mutton", "rogan"],
    "kebab": ["kebab", "tikka"],
}

# Main-course dishes/cuisines the seeded menu does not carry at all.
# Asking for one gets a disclosure plus the closest safe alternative
# offered (swap with a cart, add on an empty cart) — never a silent
# substitute added beside, or duplicating, the current main.
# gap -> (alternative keywords, alternative name fragments)
UNAVAILABLE_MAINS = {
    "pizza": (["paneer", "thali"], ["paneer", "thali"]),
    "burger": (["kathi roll", "vada pav", "roll"], ["roll", "vada"]),
    "pasta": (["noodles", "manchurian"], ["noodles", "manchurian"]),
    "sandwich": (["kathi roll", "vada pav", "roll"], ["roll", "vada"]),
    "soup": (["khichdi", "dal", "upma"], ["khichdi", "dal", "upma"]),
    "tofu": (["paneer"], ["paneer"]),
    "italian": (["noodles", "manchurian", "schezwan"],
                ["noodles", "manchurian", "rice"]),
    "mexican": (["kathi roll", "chaat", "roll"], ["roll", "chaat", "bhel"]),
    "continental": (["salad", "khichdi", "grilled"],
                    ["salad", "khichdi", "bowl"]),
}

# Closest honest alternative for an unavailable side/drink. Breads map
# to paratha (a real bread on the menu); drinks have no drink
# alternative, so a dessert is offered only as an explicit non-drink.
SIDE_ALTERNATIVES = {
    "roti": (["paratha"], ["paratha"]),
    "naan": (["paratha"], ["paratha"]),
    "garlic bread": (["paratha", "paneer"], ["paratha", "paneer"]),
    "extra cheese": (["paneer"], ["paneer"]),
    "fries": (["vada pav", "bhel"], ["vada", "bhel", "dabeli"]),
    "raita": (["salad", "sprouts"], ["salad", "sprouts"]),
    "papad": (["chaat", "bhel"], ["chaat", "bhel"]),
    "pickle": (["chaat", "bhel"], ["chaat", "bhel"]),
    "achaar": (["chaat", "bhel"], ["chaat", "bhel"]),
    "coffee": (["gulab", "rasmalai", "brownie"], DESSERT_NAMES),
    "coke": (["gulab", "rasmalai", "brownie"], DESSERT_NAMES),
    "cola": (["gulab", "rasmalai", "brownie"], DESSERT_NAMES),
    "cold drink": (["gulab", "rasmalai", "brownie"], DESSERT_NAMES),
    "lassi": (["rasmalai", "custard"], DESSERT_NAMES),
    "buttermilk": (["rasmalai", "custard"], DESSERT_NAMES),
}
DRINK_SIDES = {"coffee", "coke", "cola", "cold drink", "lassi", "buttermilk"}

# Common typos / voice-transcription slips, normalized before parsing so
# "chiken only" narrows the cart instead of falling through to a guess.
TYPO_FIXES = {
    "chiken": "chicken", "chikken": "chicken", "panner": "paneer",
    "paner": "paneer", "buter": "butter", "biriyani": "biryani",
    "biryanni": "biryani", "dossa": "dosa", "sastaa": "sasta",
    "cheep": "cheap", "onli": "only", "schezwan": "schezwan",
    "sezwan": "schezwan", "szechuan": "schezwan", "noodels": "noodles",
    "muton": "mutton", "vegg": "veg", "jaink": "jain",
    "chatpataa": "chatpata", "teekhaa": "teekha",
    "piza": "pizza", "burgar": "burger", "cofee": "coffee",
    "toffu": "tofu", "itallian": "italian", "sandwitch": "sandwich",
    "quantiti": "quantity", "cancle": "cancel", "confim": "confirm",
    "trak": "track", "desert": "dessert", "dessrt": "dessert",
    "yess": "yes", "okayy": "okay", "hanji": "haan ji",
    "khali": "khaali",
}

# Sides/drinks the seeded menu simply does not carry. Asking for one must
# get an honest "not on the menu", never a duplicate main dish.
UNAVAILABLE_SIDES = [
    "roti", "naan", "raita", "coffee", "coke", "cola", "fries",
    "cold drink", "lassi", "buttermilk", "papad", "pickle", "achaar",
    "extra cheese", "garlic bread",
]

# Food words that can be the object of a narrowing ("chicken only") or a
# negation ("chicken nahi", "no chicken", "bina paneer").
FOOD_TOKENS = [
    "chicken", "mutton", "fish", "prawn", "crab", "egg", "paneer",
    "biryani", "dosa", "idli", "noodles", "rice", "thali", "dal",
    "chole", "rajma", "sabzi", "mushroom", "uttapam", "pulao", "kebab",
    "tikka", "pizza", "burger", "pasta", "sandwich", "soup", "salad",
    "paratha", "khichdi", "manchurian", "butter", "masala", "tofu",
    "legs", "wings", "starter", "dessert", "meetha",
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

# Patterns below match normalize_input() output: no punctuation, so
# "Yes, place it" arrives as "yes place it" and must confirm. Both are
# compositional: any sequence of confirm/cancel cores and fillers
# ("please place it", "haan ji", "sure go ahead", "nahi rehne do",
# "mat order karo") is one intent — a fresh request naming a dish can
# never match, because dish words are not cores or fillers.
_FILLER = r"(?:please|bhai|ji|bro|arre|arey|bas|toh|yaar)"
_YES_CORE = (
    r"(?:yes add the alternative|add the alternative|yes swap it in|"
    r"swap it in|order place kar do|order place karo|place the order|"
    r"order kar do|confirm kar do|place kar do|place karo|place it|"
    r"place order|order it|go ahead|confirm karo|theek hai|kar do|"
    r"bhej do|add kar do|done hai|ok hai|yes|yeah|yep|okay|ok|sure|"
    r"confirm|confirmed|haan|kardo|done|proceed|pakka|bilkul|chalega|"
    r"theek|add it)"
)
YES_PATTERN = re.compile(
    rf"^(?:{_FILLER}\s+)*{_YES_CORE}(?:\s+(?:{_YES_CORE}|{_FILLER}))*\s*$"
)
_NO_CORE = (
    r"(?:cancel kar do|cancel karo|order cancel karo|order cancel|"
    r"mat order karo|order mat karo|mat place karo|place mat karo|"
    r"band kar do|nahi chahiye|rehne do|mat karo|not now|no thanks|"
    r"ruk jao|nope|cancel|stop|nahi|no|ruk|ruko)"
)
NO_PATTERN = re.compile(
    rf"^(?:{_FILLER}\s+)*{_NO_CORE}(?:\s+(?:{_NO_CORE}|{_FILLER}))*\s*$"
)

# Hinglish spelling variants, canonicalized in normalize_input so every
# handler only ever sees one spelling ("nahin" and "nahi" are one intent).
HINGLISH_VARIANTS = {
    "nahin": "nahi", "nahii": "nahi",
    "chahie": "chahiye", "chaiye": "chahiye", "chahiyee": "chahiye",
    "haa": "haan", "haaan": "haan", "ha": "haan", "han": "haan",
    "karado": "kar do", "kardoo": "kar do", "rakhdo": "rakh do",
    "dikhaao": "dikhao", "dikhaoo": "dikhao", "dikhado": "dikhao",
    "bataao": "batao", "laao": "lao", "bhejoo": "bhejo",
    "bhookh": "bhook", "bukh": "bhook", "khanaa": "khana",
    "tikha": "teekha", "teekhaa": "teekha", "chatpataa": "chatpata",
    "logon": "log", "logo": "log",
    "acchaa": "accha", "theekh": "theek", "jaldee": "jaldi",
    "doosra": "dusra", "doosri": "dusri",
}

_CONTRACTIONS = {
    "i'm": "i am", "what's": "what is", "don't": "do not",
    "can't": "can not", "won't": "will not", "it's": "it is",
    "that's": "that is", "there's": "there is",
}


def normalize_input(message: str) -> str:
    """Canonical form every handler consumes; raw text is display-only.

    Lowercase, expand contractions, canonicalize "non-veg" -> "nonveg",
    strip punctuation (commas/full-stops/hyphens/apostrophes) to spaces
    — so "Yes, place it", "quantity -3" (typo) and "under-300" parse
    like their clean forms — then fix Hinglish variants and typos.
    Numbers and ₹ amounts survive untouched.
    """
    text = (message or "").strip().lower()
    for contraction, expanded in _CONTRACTIONS.items():
        text = text.replace(contraction, expanded)
    text = re.sub(r"\bnon[-\s]?veg(?:etarian)?\b", "nonveg", text)
    text = re.sub(r"\bnon\s+vegetarian\b", "nonveg", text)
    text = re.sub(r"[^a-z0-9₹&\s]", " ", text)
    text = re.sub(r"\bnon\s+veg\b", "nonveg", text)
    # "2x kar do" / "biryani x2" quantity shorthand.
    text = re.sub(r"\b(\d+)\s*x\b", r"\1 x", text)
    for variant, canonical in {**HINGLISH_VARIANTS, **TYPO_FIXES}.items():
        text = re.sub(rf"\b{variant}\b", canonical, text)
    return re.sub(r"\s+", " ", text).strip()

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
        self.profile_changes: dict = {}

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

    @staticmethod
    def sanitize_user_text(text: str) -> str:
        """Internal API/tool vocabulary must never reach the user.
        Service-layer warnings are written for MCP clients (they name
        flags like confirm_over_budget); chat replies get plain words.
        """
        replacements = [
            (r"[^.]*confirm_over_budget[^.]*\.", ""),
            (r"[^.]*requires_extra_confirmation[^.]*\.", ""),
            (r"[^.]*extra confirmation required[^.]*\.", ""),
            (r"\bconfirm_over_budget\s*=\s*true\b", "your confirmation"),
            (r"\bconfirmation_id\b", "confirmation"),
            (r"\bplace_order\b", "place the order"),
            (r"\badd_to_cart\b", "add to cart"),
            (r"\bpreview_order\b", "preview"),
            (r"\bview_cart\b", "cart"),
            (r"\bsearch_restaurants\b", "search"),
            (r"\bget_menu\b", "menu"),
            (r"\btrack_order\b", "tracking"),
            (r"\bget_profile\b", "profile"),
            (r"\bupdate_profile\b", "profile update"),
        ]
        for pattern, replacement in replacements:
            text = re.sub(pattern, replacement, text, flags=re.IGNORECASE)
        return re.sub(r"\s+", " ", text).strip()

    def finish(self, reply: str, **meta) -> dict:
        if self.profile_note:
            reply = f"{self.profile_note} {reply}"
        reply = self.sanitize_user_text(reply)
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
        self.state.pop("pending_alternative_2", None)
        self._clear_pending_clarification()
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
        # Last line of defence: if the profile/city changed after the
        # preview (chat or MCP), never place a cart that no longer fits
        # — fix it and re-preview instead.
        if self._unsafe_cart_items():
            self.profile_note = (
                f"{self.profile_note} Your cart no longer fits your "
                f"profile/city, so I fixed it before placing anything."
            ).strip()
            return self.reconcile_profile_change()
        confirmation_id = self.state.get("pending_confirmation_id")
        if not confirmation_id:
            return self.finish(
                self.t(
                    "There is no order waiting for confirmation. What would you like to eat?",
                    "koi order confirmation ke liye pending nahi hai. Kya khana hai?",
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
                    f"Ek baar phir confirm kar lo: order {_money(total)} ka hai, "
                    f"budget limit se upar hai. Pakka place karun? Ek baar aur haan bolo.",
                ),
                needs_confirmation=True,
                asks_again=True,
                suggestions=["Yes, place it", "Cancel"],
            )
        try:
            # If the double-ask happened (extra_stage>=1), the user has now
            # explicitly confirmed over-budget twice — pass the flag so the
            # service layer records the acknowledgement.
            ack = bool(self.state.get("requires_extra")) and int(
                self.state.get("extra_stage") or 0
            ) >= 1
            order = self.tool(
                "place_order",
                {"confirmation_id": confirmation_id, "confirm_over_budget": ack},
                lambda: services.place_order(
                    self.user, confirmation_id, confirm_over_budget=ack
                ),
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
                    "pending_total", "cart_diet", "mood_spicy", "swap_exclude",
                    "negated_food", "pending_options",
                    "pending_clarification"):
            self.state.pop(key, None)
        self.state["extra_stage"] = 0
        reply = self.t(
            "Done — cancelled. I haven't placed anything and your cart is now "
            "empty. What would you like instead?"
            if had_items else
            "Okay, nothing placed and your cart is empty. What would you like?",
            "Ho gaya — cancel kar diya. Kuch place nahi kiya aur cart ab "
            "khaali hai. Batao kya chahiye?"
            if had_items else
            "Theek hai, kuch place nahi kiya, cart khaali hai. Kya chahiye?",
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
        if pending.get("mode") == "swap":
            # The alternative replaces the current main (a dessert the
            # user already chose stays); it never lands beside it as a
            # duplicate main.
            cart = services.get_cart(self.user)
            mains = [
                i for i in cart["items"]
                if not any(n in i["name"].lower() for n in DESSERT_NAMES)
            ] or cart["items"]
            self._clear_items(mains)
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
            f"Ho gaya — {added['added']['name']} add kar diya.",
        )
        return self.preview_and_ask(intro)

    # -- pending clarifying questions -------------------------------------
    #
    # Live bug (27 Dec): cart had Gulab Jamun + Schezwan Fried Rice,
    # "Make it two" -> Genie asked "Make which one 2?" -> user answered
    # "both" -> off-topic decline. A clarifying question must remember
    # what it asked: the next short answer resolves it (both/dono,
    # first/second, dish name, yes/no, number), never a decline.

    def _set_pending_clarification(self, kind: str, **context) -> None:
        self.state["pending_clarification"] = {"type": kind, **context}

    def _clear_pending_clarification(self) -> None:
        self.state.pop("pending_clarification", None)

    @staticmethod
    def _base_name(name: str) -> str:
        return re.sub(r"\s*\(.*\)\s*", "", name).strip()

    def _candidate_chips(self, items: list[dict]) -> list[str]:
        return [self._base_name(i["name"]) for i in items] + ["Both"]

    def _select_candidates(
        self, text: str, items: list[dict]
    ) -> list[dict] | None:
        """Resolve both/first/second/number/dish-name against candidates."""
        if not items:
            return None
        if re.search(
            r"\b(both|dono|dono ko|dono hi|sab|sabko|all|all of them|"
            r"both of them|each one|har ek)\b", text
        ):
            return list(items)
        ordinal = None
        if re.search(r"\b(first|pehla|pehli|1st|ek number|number ek)\b", text):
            ordinal = 0
        elif re.search(r"\b(second|dusra|dusri|doosra|2nd|do number|number do)\b", text):
            ordinal = 1
        elif re.search(r"\b(third|teesra|teesri|3rd)\b", text):
            ordinal = 2
        elif re.fullmatch(r"(?:option\s+)?([1-9])", text):
            ordinal = int(text[-1]) - 1
        if ordinal is not None:
            return [items[ordinal]] if ordinal < len(items) else None
        if re.search(r"\b(last|aakhri|akhri)\b", text):
            return [items[-1]]
        # Dish-name partial: best unique token overlap, generic tokens
        # (combo/special) don't count.
        generic = {"combo", "special", "the", "wala", "wali"}
        text_tokens = set(re.findall(r"[a-z]+", text)) - generic
        scored = []
        for item in items:
            name_tokens = (
                set(re.findall(r"[a-z]+", self._base_name(item["name"]).lower()))
                - generic
            )
            scored.append((len(text_tokens & name_tokens), item))
        best = max(score for score, _ in scored)
        if best:
            winners = [item for score, item in scored if score == best]
            if len(winners) == 1:
                return winners
            # e.g. "rice" matching one, "fried rice" matching one;
            # a tie means the answer named a shared word — take all
            # tied only if the user said a full shared phrase.
            return winners if len(text_tokens) > 1 else None
        return None

    def _reask_pending(self, pending: dict) -> dict:
        kind = pending.get("type")
        cart = services.get_cart(self.user)
        items = [
            i for i in cart["items"]
            if i["dish_id"] in (pending.get("dish_ids") or [])
        ]
        if kind == "which_item_quantity" and items:
            names = ", ".join(i["name"] for i in items)
            return self.finish(
                self.t(
                    f"Make which one {pending.get('quantity')}? {names} — "
                    f"or both?",
                    f"Kaunsi cheez {pending.get('quantity')} karun? "
                    f"{names} — ya dono?",
                ),
                clarifying_question=True,
                suggestions=self._candidate_chips(items),
            )
        if kind == "which_item_remove" and items:
            names = ", ".join(i["name"] for i in items)
            return self.finish(
                self.t(
                    f"Remove which one? {names} — or both?",
                    f"Kaunsa hataun? {names} — ya dono?",
                ),
                clarifying_question=True,
                suggestions=self._candidate_chips(items),
            )
        if kind == "swap_or_keep":
            return self.finish(
                self.t(
                    "Swap it for that option, or keep your cart as it is?",
                    "Swap kar dun, ya cart waisa hi rakhein?",
                ),
                clarifying_question=True,
                suggestions=["Swap it", "Keep this", "Yes, place it"],
            )
        return self.finish(
            self.t(
                "Sorry, I didn't catch that — could you say it again?",
                "Samajh nahi aaya — ek baar phir batao?",
            ),
            clarifying_question=True,
            suggestions=self.default_suggestions(),
        )

    def _is_new_intent(self, text: str) -> bool:
        """A fresh order/diet/category request, not an answer to the
        pending question ("nonveg khilao" after a swap offer is a new
        instruction, "swap" is the answer)."""
        if text in {
            "swap it", "keep this", "yes swap it in", "swap it in",
            "yes add the alternative", "add the alternative",
            "the cheaper one", "the faster one", "cheaper one",
            "faster one", "both", "dono", "sasta wala", "budget wala",
            "budget important hai", "fast wala", "speed wala",
            "jaldi wala",
        }:
            return False
        return bool(
            self._has_order_signal(text)
            or re.search(
                r"\b(veg|nonveg|jain|egg|chicken|mutton|paneer|biryani|"
                r"dosa|khilao|khana|chahiye|lao|order|dinner|lunch|"
                r"breakfast|cuisine|restaurant|menu|sasta|budget|"
                r"allergy|peanut|spicy|chatpata|dessert|meetha)\b",
                text,
            )
        )

    def handle_pending_clarification(self, text: str) -> dict | None:
        pending = self.state.get("pending_clarification") or {}
        kind = pending.get("type")
        # Alternative/tradeoff offers are pending questions too, stored
        # in pending_alternative(_2); resolve their answers here so a
        # plain "no" keeps the cart instead of cancelling everything.
        if not kind and self.state.get("pending_alternative"):
            kind = "alternative_offer"
            pending = {"type": kind}
        if not kind and self.state.get("pending_options"):
            kind = "option_pick"
            pending = {"type": kind}
        if not kind:
            return None
        # Cancel always wins and clears the pending question.
        if re.search(r"\b(cancel|band kar do|order cancel)\b", text):
            self._clear_pending_clarification()
            return None
        cart = services.get_cart(self.user)

        if kind in {"which_item_quantity", "which_item_remove"}:
            items = [
                i for i in cart["items"]
                if i["dish_id"] in (pending.get("dish_ids") or [])
            ]
            if not items:
                # Stale: cart changed under the question.
                self._clear_pending_clarification()
                if len(text.split()) <= 4:
                    return self.finish(
                        self.t(
                            "Your cart changed since I asked, so that "
                            "question no longer applies. What would you "
                            "like to do with your cart?",
                            "Cart change ho gaya, toh wo sawaal ab apply "
                            "nahi hota. Cart ke saath kya karna hai?",
                        ),
                        clarifying_question=True,
                        suggestions=self.default_suggestions(),
                    )
                return None
            selected = self._select_candidates(text, items)
            if selected is None:
                if len(text.split()) <= 4 and not self._has_order_signal(text):
                    return self._reask_pending(pending)
                self._clear_pending_clarification()
                return None
            self._clear_pending_clarification()
            if kind == "which_item_quantity":
                quantity = int(pending.get("quantity") or 1)
                for item in selected:
                    self.tool(
                        "set_cart_item",
                        {"dish_id": item["dish_id"], "quantity": quantity},
                        lambda i=item: services.set_cart_item(
                            self.user, i["dish_id"], quantity
                        ),
                    )
                names = ", ".join(
                    f"{self._base_name(i['name'])} ×{quantity}"
                    for i in selected
                )
                return self.preview_and_ask(self.t(
                    f"Done — {names}. Updated order:",
                    f"Ho gaya — {names}. Updated order:",
                ))
            for item in selected:
                self.tool(
                    "remove_cart_item",
                    {"dish_id": item["dish_id"]},
                    lambda i=item: services.remove_cart_item(
                        self.user, i["dish_id"]
                    ),
                )
            self.state.pop("pending_confirmation_id", None)
            names = ", ".join(self._base_name(i["name"]) for i in selected)
            if services.get_cart(self.user)["items"]:
                return self.preview_and_ask(self.t(
                    f"Removed {names}. Updated order:",
                    f"{names} hata diya. Updated order:",
                ))
            return self.finish(
                self.t(
                    f"Removed {names}. Your cart is empty now — what "
                    f"else would you like?",
                    f"{names} hata diya. Cart khaali hai — aur kya "
                    f"chahiye?",
                ),
                clarifying_question=True,
                suggestions=self.default_suggestions(),
            )

        if kind == "swap_or_keep":
            if self._is_new_intent(text):
                self._clear_pending_clarification()
                return None
            if re.search(r"\b(place it|place order|order kar do|confirm)\b", text):
                self._clear_pending_clarification()
                return self.confirm_pending()
            if re.search(
                r"\b(swap|badal|change kar|dusra|option se|yes|haan|"
                r"kar do|kardo)\b", text
            ) and not re.search(r"\b(keep|rakho|rakhein|nahi|no)\b", text):
                label = pending.get("label") or "nonveg"
                self._clear_pending_clarification()
                result = self.handle_bare_category(label)
                if result:
                    return result
                return self.preview_and_ask(self.t(
                    "Keeping your cart as it is. Updated order:",
                    "Cart waisa hi rakha. Updated order:",
                ))
            if re.search(
                r"\b(keep|rakho|rakhein|yahi|waisa hi|nahi|no|rehne do)\b",
                text,
            ):
                self._clear_pending_clarification()
                if cart["items"]:
                    return self.preview_and_ask(self.t(
                        "Done — keeping your cart as it is. Updated order:",
                        "Ho gaya — cart waisa hi rakha. Updated order:",
                    ))
                return self.finish(
                    self.t(
                        "Okay, nothing added. What would you like?",
                        "Theek hai, kuch add nahi kiya. Kya chahiye?",
                    ),
                    clarifying_question=True,
                    suggestions=self.default_suggestions(),
                )
            if len(text.split()) <= 4 and not self._has_order_signal(text):
                return self._reask_pending(pending)
            self._clear_pending_clarification()
            return None

        if kind == "alternative_offer":
            if self._is_new_intent(text):
                self.state.pop("pending_alternative", None)
                self.state.pop("pending_alternative_2", None)
                return None
            tradeoff = bool(self.state.get("pending_alternative_2"))
            if re.search(r"\b(show other options|show options|other options|aur options|options dikhao)\b", text):
                return None  # existing handler lists alternatives
            if tradeoff and re.search(
                r"\b(both|dono|sab|all)\b", text
            ):
                return self.finish(
                    self.t(
                        "Pick one of the two — the cheaper one or the "
                        "faster one?",
                        "Dono mein se ek choose karo — sasta wala ya "
                        "fast wala?",
                    ),
                    clarifying_question=True,
                    suggestions=["The cheaper one", "The faster one"],
                )
            if tradeoff and (
                re.search(r"\b(faster|fast|jaldi|speed|quick|eta|second|dusra|2)\b", text)
                and not re.search(r"\b(cheaper|sasta|budget|first|pehla|1)\b", text)
            ):
                self.state["pending_alternative"] = self.state.pop(
                    "pending_alternative_2"
                )
                return self.accept_alternative()
            if re.search(
                r"\b(swap|add|yes|haan|kar do|kardo|cheaper|sasta|"
                r"budget|first|pehla|theek hai|ok|okay|sure|chalega)\b",
                text,
            ) and not re.search(r"\b(nahi|no|keep|rakho|rakhein)\b", text):
                return self.accept_alternative()
            if re.search(
                r"\b(no|nahi|keep|rakho|rakhein|yahi|waisa hi|rehne do|"
                r"mat karo)\b", text
            ):
                self.state.pop("pending_alternative", None)
                self.state.pop("pending_alternative_2", None)
                if cart["items"]:
                    return self.preview_and_ask(self.t(
                        "Done — keeping your cart as it is. Updated order:",
                        "Ho gaya — cart waisa hi rakha. Updated order:",
                    ))
                return self.finish(
                    self.t(
                        "Okay, nothing added. What would you like instead?",
                        "Theek hai, kuch add nahi kiya. Kya chahiye?",
                    ),
                    clarifying_question=True,
                    suggestions=self.default_suggestions(),
                )
            if len(text.split()) <= 4 and not self._has_order_signal(text):
                return self.finish(
                    self.t(
                        "Shall I go with that option, or keep things "
                        "as they are?",
                        "Wo option le lun, ya waisa hi rakhein?",
                    ),
                    clarifying_question=True,
                    suggestions=(
                        ["The cheaper one", "The faster one"]
                        if tradeoff
                        else ["Yes, swap it in", "Keep this"]
                    ),
                )
            return None

        if kind == "option_pick":
            if self._is_new_intent(text) and not self._select_candidates(
                text,
                [
                    {"dish_id": i, "name": ""}
                    for i in (self.state.get("pending_options") or [])
                ],
            ):
                # Dish-name picks are handled below; anything else
                # naming food is a fresh request.
                if not self.parse_specific_dish(text):
                    self.state.pop("pending_options", None)
                    return None
            option_ids = self.state.get("pending_options") or []
            conn = db.connect()
            try:
                rows = {
                    row["id"]: dict(row)
                    for row in conn.execute(
                        "SELECT * FROM dishes WHERE id IN (%s)"
                        % ",".join("?" * len(option_ids)),
                        option_ids,
                    ).fetchall()
                } if option_ids else {}
            finally:
                conn.close()
            options = [
                {"dish_id": dish_id, "name": rows[dish_id]["name"]}
                for dish_id in option_ids if dish_id in rows
            ]
            if not options:
                self.state.pop("pending_options", None)
                return None
            selected = self._select_candidates(text, options)
            if selected and len(selected) == 1:
                return self.handle_pending_option_pick(
                    self._base_name(selected[0]["name"]).lower()
                )
            if selected and len(selected) > 1:
                names = ", ".join(
                    self._base_name(o["name"]) for o in options
                )
                return self.finish(
                    self.t(
                        f"Pick one of these: {names}.",
                        f"Inmein se ek choose karo: {names}.",
                    ),
                    clarifying_question=True,
                    suggestions=[
                        self._base_name(o["name"]) for o in options
                    ],
                )
            if len(text.split()) <= 4 and not self._has_order_signal(text):
                names = ", ".join(
                    self._base_name(o["name"]) for o in options
                )
                return self.finish(
                    self.t(
                        f"Which one? {names}.",
                        f"Kaunsa wala? {names}.",
                    ),
                    clarifying_question=True,
                    suggestions=[
                        self._base_name(o["name"]) for o in options
                    ],
                )
            self.state.pop("pending_options", None)
            return None
        return None

    # -- parsing ----------------------------------------------------------

    @staticmethod
    def parse_quantity(text: str) -> int:
        match = re.search(
            r"\bfamily of\s+(\d+|one|two|three|four|five|six|seven|eight|nine|ten)\b",
            text,
        ) or re.search(
            r"\b(\d+|ek|do|teen|char|paanch|one|two|three|four|five|six|"
            r"seven|eight|nine|ten)\s+(?:members?|log|people|persons?)\b",
            text,
        )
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
        match = re.search(r"\bx\s*(\d+)\b", text) or re.search(
            r"\b(\d+)\s+x\b", text
        )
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
        # "within/under 20 minutes" is an ETA, not a ₹20 budget.
        not_minutes = r"(?!\s*(?:minutes?|mins?)\b)"
        match = re.search(
            r"(?:under|below|within|max(?:imum)?|up\s?to|less than|ke andar|ke under)"
            r"\s*₹?\s*(\d{2,5})" + not_minutes,
            text,
        )
        if match:
            return float(match.group(1))
        match = re.search(
            r"₹?\s*(\d{2,5})\s*(?:ke andar|ke under|se kam|se zyada nahi|tak)\b",
            text,
        )
        if match:
            return float(match.group(1))
        match = re.search(r"₹\s*(\d{2,5})\s*(?:mein|me)\b", text)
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
                rf"\b{re.escape(word)}\s?free\b",
                rf"\b{re.escape(word)}\s+nahi\b",
                rf"\bbina\s+{re.escape(word)}\b",
                rf"\b{re.escape(word)}\s+(?:ke\s+)?bina\b",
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
        if re.search(r"\bnonveg\b", text):
            return "nonveg"
        if re.search(r"\bvegetarian\b", text) or re.search(r"\bpure veg\b", text):
            return "veg"
        # "veg biryani" / "veg thali" is a diet statement too: the
        # substitute for an unavailable veg dish must never be chicken.
        if re.search(r"\bveg\b", text):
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

    def apply_profile_statements(self, text: str, raw: str = "") -> bool:
        """Update the profile when the user states a fact about themselves.

        Returns True if the message was *only* a profile statement.
        ``text`` is normalized; ``raw`` only preserves a free-form address.
        """
        changes: dict = {}
        notes: list[str] = []
        allergen_match = (
            re.search(
                r"(?:i am|im)\s+allergic to\s+([a-z ]+?)"
                r"(?:$| and | spicy| khana| chahiye| please| bhai| under| order)",
                text,
            )
            or re.search(r"i have (?:a\s+)?([a-z ]+?)\s+allerg", text)
            # Hinglish: "mujhe peanut se allergy hai", "peanut allergy hai mujhe",
            # "peanut se allergy hai", "no peanuts for me"
            or re.search(r"mujhe\s+([a-z ]+?)\s+se\s+allerg", text)
            or re.search(r"([a-z ]+?)\s+se\s+allerg", text)
            or re.search(r"([a-z]+(?: [a-z]+)?)\s+allerg(?:y|ic)\s+hai", text)
            or re.search(r"allerg(?:y|ic)\s+hai\s+([a-z]+)\s+se\b", text)
            or re.search(r"no\s+([a-z ]+?)\s+for me\b", text)
        )
        if allergen_match:
            new_allergens = services.normalize_allergens(allergen_match.group(1))
            merged = list(dict.fromkeys([*(self.user.get("allergens") or []), *new_allergens]))
            if merged != (self.user.get("allergens") or []):
                changes["allergens"] = merged
                notes.append(f"Noted — {', '.join(new_allergens)} added to your allergen list.")
        diet_match = re.search(
            r"(?:i am|im)\s+(?:a\s+)?(vegetarian|jain|nonveg|eggetarian)\b",
            text,
        ) or re.search(
            r"\b(?:main|mai|mein)\s+(vegetarian|jain|nonveg|veg|eggetarian)\s+(?:hun|hoon|hu)\b",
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
                r"(?:i live in|i moved to|my city is|mera city|i am in|im in)\s+"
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
        address_match = re.search(
            r"my address is\s+(.+)$", (raw or text).strip().lower()
        )
        if address_match and len(address_match.group(1)) > 3:
            changes["address"] = address_match.group(1).strip().title()
            notes.append("Noted — delivery address updated.")

        if changes:
            self.profile_changes = changes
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
                    f"{restaurant['name']} abhi band hai. Open options: {names}. Kaunsa try karun?",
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
        match = re.search(r"\b(?:order from|from|at)\s+([a-z0-9 &]+?)(?: whatever| please|$)", text)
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
            f"\"{requested.title()}\" naam ka restaurant {self.user.get('city')} mein nahi mila. "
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
            f"{dish_name} nahi order kar sakta — {why_hi}, isliye add nahi "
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
        if not candidates:
            # Strict diets (Jain in Pune: only idli/upma qualify) need
            # the wider main-dish pool, or the group falls back to N
            # copies of one plain dish.
            candidates = services.find_dishes(
                self.user,
                diet=diet,
                extra_allergens=extra_allergens,
                spice_min=3 if spicy else None,
                name_contains_any=MEAL_NAMES,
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
            f"family set banaya hai, ek hi dish ki {quantity} copy nahi.",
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
        diet_mention = self.parse_diet_mention(text)
        if diet_mention:
            # "spicy veg under 300" then "actually under 200" must stay
            # veg: remember the stated diet for later refinements.
            if diet_mention == "nonveg":
                self.state.pop("cart_diet", None)
            else:
                self.state["cart_diet"] = diet_mention
        diet = diet_mention or self._effective_diet()
        allergens = list(dict.fromkeys([*(self.user.get("allergens") or []), *extra_allergens]))
        specific = self.parse_specific_dish(text)
        # A remembered cart diet ("veg only" earlier) is a preference for
        # this cart, not the profile diet. An explicit new dish that
        # breaks the remembered preference but fits the actual profile
        # ("chicken biryani" from a nonveg user) overrides it — it must
        # never be refused as "your veg diet". Guardrail refusals are
        # only for the real profile diet.
        if specific and self.state.get("negated_food") and (
            self.state["negated_food"] in specific.lower()
        ):
            # Explicitly ordering it again overrides the old negation.
            self.state.pop("negated_food", None)
        profile_diet = self.user.get("diet") or "nonveg"
        cart_diet = self.state.get("cart_diet")
        if cart_diet and not diet_mention and not re.search(
            r"\b(nahi|no|without|bina)\b", text
        ):
            requested = specific or text
            if self.implied_violation(requested, cart_diet, []) and not (
                self.implied_violation(requested, profile_diet, [])
            ):
                self.state.pop("cart_diet", None)
                diet = profile_diet
            elif self.implied_violation(requested, profile_diet, allergens):
                diet = profile_diet
        cuisine = None
        for keyword, name in CUISINE_KEYWORDS.items():
            if keyword in text:
                cuisine = name
                break
        # "Chatpata" = tangy-spicy: same mood as spicy/teekha, never a
        # generic request the agent has to guess at. It is a moderate
        # heat though — spice level 3+, not the extra-hot floor of 4.
        chatpata = bool(re.search(r"\bchatpat[ai]\b", text))
        spicy = chatpata or bool(re.search(r"\bspicy\b|\bteekha\b|\bmirchi\b", text))
        if spicy:
            # Remember the mood so later refinements ("veg only", "sasta")
            # replace with something equally chatpata, not something bland.
            self.state["mood_spicy"] = True
        light = bool(re.search(r"\blight\b|\bhealthy\b|\bhalka\b", text))
        dessert = bool(re.search(r"\bdessert\b|\bsweet\b|\bmeetha\b", text))
        starter = bool(re.search(r"\bstarters?\b", text))
        cheap = bool(re.search(
            r"\b(sasta|sasti|cheap|kam price|budget friendly)\b", text
        ))
        generic_keywords = generic_keywords_in(text)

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
            or re.search(r"\bfor\s+(\d+|four|five|six|seven|eight|nine|ten)\b", text)
            or "ke liye" in text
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

        spice_min = (3 if chatpata else 4) if spicy else None
        spice_max = 2 if light else None
        name_any = None
        keywords = list(generic_keywords)
        if dessert:
            name_any = DESSERT_NAMES
            cuisine = cuisine or "Desserts"
            keywords += ["gulab", "rasmalai", "custard", "brownie"]
        elif starter:
            name_any = STARTER_NAMES
            keywords += STARTER_NAMES
        elif light:
            name_any = LIGHT_NAMES
            keywords += ["khichdi", "salad", "idli"]
        elif not name_contains and not cuisine:
            proteins = [k for k in ("chicken", "mutton", "fish", "prawn",
                                    "crab", "egg", "paneer") if k in text]
            expanded = [
                fragment
                for protein in proteins
                for fragment in KEYWORD_SYNONYMS.get(protein, [protein])
            ]
            name_any = expanded or MEAL_NAMES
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
            # "sasta khana" / "cheap veg lunch" as a fresh order means
            # the cheapest safe main, not a dead-end about an empty cart.
            "sort": "price" if cheap else "score",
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
        widened_beyond_mains = False
        if (
            not candidates
            and (max_total is not None or max_eta is not None)
            and name_any == MEAL_NAMES
            and not specific and not label and not cuisine
            and not dessert and not light and not starter
            # An explicit meal request ("spicy main course / dinner
            # under 300 in 30") must not be answered with a snack;
            # it gets the honest budget-vs-speed tradeoff instead.
            and not re.search(
                r"\b(main course|main dish|dinner|lunch|breakfast|meal)\b",
                text,
            )
        ):
            # Hard constraints outrank meal-ness. A generic mood request
            # ("something spicy under 300 in 30 minutes") first searches
            # mains; if no main fits budget+ETA, widen to every safe
            # dish (street-food snacks included) under the *same*
            # diet/allergen/spice/budget/ETA constraints before asking
            # the user to bend a constraint. Bengaluru veg/no-peanut:
            # no spicy main fits ₹300+30min, but Pani Puri (spice 3)
            # does at ₹136.60 all-in, ETA 25 — disclosed as a snack.
            widened = services.find_dishes(
                self.user,
                **{
                    **search_args,
                    "name_contains_any": None,
                    "spice_min": 3 if spicy else spice_min,
                },
            )
            non_dessert = [
                d for d in widened
                if not any(n in d["name"].lower() for n in DESSERT_NAMES)
            ]
            if non_dessert:
                candidates = non_dessert
                widened_beyond_mains = True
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
                        f"{self.user.get('city')} mein abhi dessert available nahi hai, "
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
                        f"{label} abhi {self.user.get('city')} mein available nahi hai, "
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
                    f"{self.user.get('city')} mein tumhare profile ke hisaab se kuch nahi mila. "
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

        def keyword_match(dish) -> bool:
            name = dish["name"].lower()
            return any(
                fragment in name
                for keyword in generic_keywords
                for fragment in KEYWORD_SYNONYMS.get(keyword, [keyword])
            )

        if max_total is not None or max_eta is not None:
            candidates.sort(
                key=lambda d: (
                    0 if fits(d) else 1,
                    0 if keyword_match(d) else 1,
                    -d["score"] if fits(d) else d["price"],
                )
            )

        if widened_beyond_mains and candidates and not any(
            fragment in candidates[0]["name"].lower() for fragment in MEAL_NAMES
        ):
            # The only fit is a snack/light bite, not a main: say so in
            # the preview instead of presenting it as a full meal.
            constraint_bits = []
            if max_total is not None:
                constraint_bits.append(f"under {_money(max_total)} all-in")
            if max_eta is not None:
                constraint_bits.append(f"within {max_eta} minutes")
            constraint_text = " and ".join(constraint_bits)
            substitution = self.t(
                f"Honestly, no safe main dish fits {constraint_text} in "
                f"{self.user.get('city')} right now — the only safe option "
                f"that fits is a snack, not a main, so here it is with "
                f"that caveat. Tell me if you'd rather bend the budget or "
                f"the time for a full main instead:",
                f"Sach bolun, {constraint_text} mein koi safe main "
                f"dish nahi mil rahi {self.user.get('city')} mein — jo "
                f"option fit hota hai wo snack hai, main nahi, toh wahi "
                f"dikha raha hun. Full main chahiye toh budget ya time "
                f"thoda relax karna padega, bata dena:",
            )
        if substitution is None and generic_keywords and candidates:
            # Any explicitly named dish/protein the served candidate
            # does not contain is a substitution and must be disclosed
            # ("mutton" in Pune used to silently become butter chicken;
            # Rogan Josh now satisfies it via KEYWORD_SYNONYMS).
            served_name = candidates[0]["name"].lower()
            missing = [
                keyword for keyword in generic_keywords
                if not any(
                    fragment in served_name
                    for fragment in KEYWORD_SYNONYMS.get(keyword, [keyword])
                )
            ]
            if missing:
                substitution = self.t(
                    f"{missing[0].title()} isn't available in {self.user.get('city')} "
                    f"right now, so here is the closest safe option instead.",
                    f"{missing[0]} abhi {self.user.get('city')} mein available "
                    f"nahi hai, toh sabse close safe option ye hai.",
                )
        # Explicit category is strict: a nonveg request must never be
        # answered with a veg dish, however the search widened.
        if diet_mention == "nonveg" and not specific:
            candidates = [
                d for d in candidates if d.get("veg_type") == "nonveg"
            ]
            if not candidates:
                return self.finish(
                    self.t(
                        f"I couldn't find a non-veg dish in "
                        f"{self.user.get('city')} that fits your profile "
                        f"right now, so I haven't added anything. Want "
                        f"to try a veg option instead?",
                        f"{self.user.get('city')} mein profile ke "
                        f"hisaab se non-veg dish nahi mili, toh kuch add "
                        f"nahi kiya. Veg option try karein?",
                    ),
                    clarifying_question=True,
                    suggestions=self.default_suggestions(),
                )
        # Unavailable dish + non-empty cart: disclose and offer the
        # substitute, never add it beside the cart without consent
        # (explicit 'add/bhi' still adds). Empty-cart substitution
        # with disclosure stays as before.
        cart_now = services.get_cart(self.user)
        if (
            substitution
            and cart_now["items"]
            and quantity <= 1
            and not specific
            and not re.search(r"\b(add|bhi|saath|also)\b", text)
            and candidates
        ):
            alternative = candidates[0]
            mains = [
                i for i in cart_now["items"]
                if not any(n in i["name"].lower() for n in DESSERT_NAMES)
            ] or cart_now["items"]
            self.state["pending_alternative"] = {
                "dish_id": alternative["id"],
                "quantity": mains[0]["quantity"],
                "mode": "swap",
            }
            self.state.pop("pending_alternative_2", None)
            reply = self.t(
                f"{substitution} The closest safe alternative is "
                f"{alternative['name']} from "
                f"{alternative['restaurant_name']} "
                f"({_money(alternative['price'])}). I haven't added "
                f"anything — shall I swap it in for {mains[0]['name']}, "
                f"or keep your cart as it is?",
                f"{substitution} Sabse close safe alternative "
                f"{alternative['name']} hai "
                f"{alternative['restaurant_name']} se "
                f"({_money(alternative['price'])}). Kuch add nahi "
                f"kiya — {mains[0]['name']} ki jagah swap kar dun, ya "
                f"cart waisa hi rakhein?",
            )
            return self.finish(
                reply,
                clarifying_question=True,
                substitution=substitution,
                alternative={
                    "dish_id": alternative["id"],
                    "name": alternative["name"],
                    "restaurant_id": alternative["restaurant_id"],
                    "restaurant_name": alternative["restaurant_name"],
                    "price": alternative["price"],
                },
                suggestions=["Yes, swap it in", "Show other options"],
            )
        intro = substitution or self.t("Found a great match for you.", "perfect match mil gaya.")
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
                    f"Sach bolun, {_money(max_total)} ke andar aur {max_eta} minute "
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
            f"Sach bolun, {' aur '.join(constraint_text) or 'us'} mein kuch safe nahi "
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
        ) or re.search(
            r"\b(?:quantity\s+)?(\d+|ek|do|teen|char|paanch|one|two|three|four|five)"
            r"\s+(?:plate\s+)?(?:kar do|kardo|rakho)\b",
            text,
        ) or re.search(r"\bsirf\s+(ek|one|1)\s+(?:hi\s+)?rakho\b", text) \
            or re.search(r"\bquantity\s+(\d+|one|two|three|four|five)\b", text) \
            or re.search(r"^\s*sirf\s+(ek|do|teen|char|one|two|three|four|\d+)\s*(?:hi)?\s*$", text) \
            or re.search(r"\b(\d+)\s+x\s+(?:kar do|kardo|rakho)\b", text) \
            or re.search(r"^\s*(\d+)\s+x\s*$", text) \
            or re.search(r"\b(?:sirf\s+)?(\d+|do|teen|char|paanch)\s+log\b", text)
        if not match:
            return None
        if re.search(r"\blog\b", text) and (
            self._has_order_signal(text)
            or self.parse_diet_mention(text)
            or re.search(r"\b(khana|chahiye|dinner|lunch)\b", text)
        ):
            # "jain khana 4 log ke liye" is a fresh group order, not a
            # resize of the current cart; only a bare "sirf 2 log" is.
            return None
        token = match.group(1)
        quantity = int(token) if token.isdigit() else WORD_NUMBERS[token]
        cart = services.get_cart(self.user)
        # People-count resize of a family set: keep that many dishes.
        if len(cart["items"]) > 1 and re.search(r"\blog\b", text):
            if quantity >= len(cart["items"]):
                return self.preview_and_ask(self.t(
                    f"Your cart already has {len(cart['items'])} dishes for "
                    f"{quantity} people — nothing added. Updated order:",
                    f"Cart mein pehle se {len(cart['items'])} dish hain "
                    f"{quantity} logon ke liye — kuch add nahi kiya. "
                    f"Updated order:",
                ))
            self._clear_items(cart["items"][quantity:])
            return self.preview_and_ask(self.t(
                f"Done — trimmed to {quantity} dishes for {quantity} "
                f"people. Updated order:",
                f"Ho gaya — {quantity} logon ke hisaab se "
                f"{quantity} dish kar di. Updated order:",
            ))
        if not cart["items"]:
            return self.finish(
                self.t(
                    f"{quantity} of what? Your cart is empty, so I don't want to guess. "
                    f"Tell me a dish or a cuisine — spicy, light, biryani, dosa?",
                    f"{quantity} kis cheez ke? Cart khaali hai, guess nahi karunga. "
                    f"Dish ya cuisine batao — spicy, light, biryani, dosa?",
                ),
                clarifying_question=True,
                suggestions=self.default_suggestions(),
            )
        if len(cart["items"]) > 1:
            names = ", ".join(i["name"] for i in cart["items"])
            self._set_pending_clarification(
                "which_item_quantity",
                quantity=quantity,
                dish_ids=[i["dish_id"] for i in cart["items"]],
            )
            return self.finish(
                self.t(
                    f"Make which one {quantity}? Your cart has: {names}.",
                    f"Kaunsi cheez {quantity} karun? Cart mein hai: {names}.",
                ),
                clarifying_question=True,
                suggestions=self._candidate_chips(cart["items"]),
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
            r"\b(add another|one more|another one|ek aur|aur ek|same again|"
            r"ek plate aur|aur ek plate|one more plate)\b", text
        ) or re.search(r"\b(dessert|drink|side|starter)\b", text):
            return None
        cart = services.get_cart(self.user)
        if not cart["items"]:
            return self.finish(
                self.t(
                    "One more of what? Your cart is empty, so I don't want to guess.",
                    "Ek aur kis cheez ka? Cart khaali hai, guess nahi karunga.",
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
            f"Ho gaya — ek aur {target['name']}, ab ×{target['quantity'] + 1}.",
        )
        return self.preview_and_ask(intro)

    def handle_quantity_adjust(self, text: str) -> dict | None:
        """'quantity badha do' / 'ek kam karo': ±1 on the current item,
        never a new dish and never a guess on an empty cart."""
        increase = re.search(
            r"\b(quantity badha|badha do|badhao|increase (the )?quantity|"
            r"quantity increase)\b", text
        )
        decrease = re.search(
            r"\b(quantity kam|kam kar do|kam karo|ek kam|ek plate kam|"
            r"one less|reduce (the )?quantity|quantity reduce|"
            r"quantity ghata)\b", text
        )
        multiplier = None
        if re.search(r"\b(double|twice|dugna)\b", text):
            multiplier = 2
        elif re.search(r"\b(triple|tiguna)\b", text):
            multiplier = 3
        elif re.search(r"\bhalf\b|\baadha\b", text):
            multiplier = 0.5
        if not increase and not decrease and multiplier is None:
            return None
        if self.parse_specific_dish(text):
            return None
        cart = services.get_cart(self.user)
        if not cart["items"] and multiplier is not None and (
            self._has_order_signal(text)
        ):
            return None  # "double chicken" fresh is an order, not an edit
        if not cart["items"]:
            return self.finish(
                self.t(
                    "Your cart is empty, so there's no quantity to change. "
                    "What would you like to eat?",
                    "Cart khaali hai, quantity change karne ko kuch "
                    "hai hi nahi. Kya khana hai?",
                ),
                clarifying_question=True,
                suggestions=self.default_suggestions(),
            )
        target = cart["items"][-1]
        for item in cart["items"]:
            if item["dish_id"] == self.state.get("last_dish_id"):
                target = item
                break
        if multiplier is not None:
            new_quantity = max(1, min(50, round(target["quantity"] * multiplier)))
        else:
            new_quantity = target["quantity"] + (1 if increase else -1)
        if new_quantity <= 0:
            self.tool(
                "remove_cart_item",
                {"dish_id": target["dish_id"]},
                lambda: services.remove_cart_item(self.user, target["dish_id"]),
            )
            self.state.pop("pending_confirmation_id", None)
            if services.get_cart(self.user)["items"]:
                return self.preview_and_ask(self.t(
                    f"Done — removed {target['name']}. Updated order:",
                    f"Ho gaya — {target['name']} hata diya. Updated order:",
                ))
            return self.finish(
                self.t(
                    f"Done — removed {target['name']}. Your cart is empty "
                    f"now — what else would you like?",
                    f"Ho gaya — {target['name']} hata diya. Cart "
                    f"khaali hai — aur kya chahiye?",
                ),
                clarifying_question=True,
            )
        self.tool(
            "set_cart_item",
            {"dish_id": target["dish_id"], "quantity": new_quantity},
            lambda: services.set_cart_item(
                self.user, target["dish_id"], new_quantity
            ),
        )
        intro = self.t(
            f"Done — {target['name']} is now ×{new_quantity}.",
            f"Ho gaya — {target['name']} ab ×{new_quantity} hai.",
        )
        return self.preview_and_ask(intro)

    def handle_remove(self, text: str) -> dict | None:
        if not re.search(r"\b(remove|delete|hata do|nikal do)\b", text):
            return None
        cart = services.get_cart(self.user)
        if not cart["items"]:
            return self.finish(
                self.t("Your cart is already empty.", "Cart pehle se khaali hai."),
                clarifying_question=True,
            )
        target = None
        if re.search(r"\b(dessert|meetha|sweet)\b", text):
            for item in cart["items"]:
                if any(n in item["name"].lower() for n in DESSERT_NAMES):
                    target = item
                    break
        if target is None and re.search(
            r"\b(last wala|ye wala|isko|ise|this one|that one)\b", text
        ):
            target = cart["items"][-1]
        if target is None:
            for item in cart["items"]:
                tokens = [t for t in re.findall(r"[a-z]+", item["name"].lower()) if len(t) > 2]
                if any(token in text for token in tokens):
                    target = item
                    break
        if target is None and len(cart["items"]) == 1:
            target = cart["items"][0]
        if target is None:
            names = ", ".join(i["name"] for i in cart["items"])
            self._set_pending_clarification(
                "which_item_remove",
                dish_ids=[i["dish_id"] for i in cart["items"]],
            )
            return self.finish(
                self.t(f"Remove which one? Your cart has: {names}.", f"Kaunsa hataun? Cart mein: {names}."),
                clarifying_question=True,
                suggestions=self._candidate_chips(cart["items"]),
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

    # -- constraint refinements: REPLACE, never add -------------------------
    #
    # Live bug (26 Dec): "chatpata khana" -> Butter Chicken; "veg only" ->
    # Kadai Paneer ADDED beside the chicken; "sasta chahiye" -> bill went
    # up. A constraint refinement is an edit to the existing cart, not a
    # new order: violating items come out, a suitable replacement goes in,
    # and a cheaper request must make the priced total go DOWN.

    def _find_replacement(
        self, item: dict, diet: str, max_unit_price: float | None = None,
        must_lower_total_from: float | None = None,
        extra_allergens: list[str] | None = None,
        max_eta: int | None = None,
        spice_min_floor: int | None = None,
        spice_max: int | None = None,
        name_contains_any: list[str] | None = None,
        sort: str = "score",
        exclude_extra: set[str] | None = None,
        exclude_same_base: bool = False,
    ) -> dict | None:
        """Best substitute for one cart item: same mood (spice), safe for
        the effective diet/allergens, optionally strictly cheaper."""
        cart = services.get_cart(self.user)
        exclude = {i["dish_id"] for i in cart["items"]} | (exclude_extra or set())
        # An explicit spice ceiling/floor (kam teekha / aur teekha / light)
        # overrides the remembered spicy mood; never relax it silently.
        spicy = spice_max is None and spice_min_floor is None and (
            bool(self.state.get("mood_spicy")) or item.get("spice_level", 0) >= 3
        )
        keywords = ["spicy", "masala", "kadai", "schezwan"] if spicy else []
        # Prefer the same restaurant (one delivery, same kitchen style),
        # then anywhere in the city; keep the spice floor first, relax it
        # only if nothing chatpata exists. A diet replacement should also
        # not quietly cost more than what it replaced: try at-or-below the
        # old price first, relax only if nothing fits. For a faster ETA
        # the whole city is searched first, sorted by ETA.
        price_caps = (
            [max_unit_price] if max_unit_price is not None
            else [item["unit_price"], None]
        )
        restaurants = (
            (None, item.get("restaurant_id")) if max_eta is not None
            else (item.get("restaurant_id"), None)
        )
        if spice_min_floor is not None:
            spice_attempts = [spice_min_floor]
        elif spicy:
            spice_attempts = [3, None]
        else:
            spice_attempts = [None]
        attempts = []
        for price_cap in price_caps:
            for restaurant_id in restaurants:
                for spice_min in spice_attempts:
                    attempts.append((price_cap, restaurant_id, spice_min))
        # A dessert is replaced by a dessert, not silently by a main.
        if name_contains_any:
            mains = name_contains_any
        elif any(n in item["name"].lower() for n in DESSERT_NAMES):
            mains = DESSERT_NAMES
        else:
            mains = [
                "thali", "biryani", "dosa", "khichdi", "dal", "chole",
                "paratha", "manchurian", "noodles", "paneer", "chicken",
                "mutton", "fish", "prawn", "roll", "fried rice", "idli",
            ]
        seen: set[str] = set()
        for price_cap, restaurant_id, spice_min in attempts:
            candidates = services.find_dishes(
                self.user,
                keywords=keywords,
                restaurant_id=restaurant_id,
                diet=diet,
                extra_allergens=extra_allergens,
                spice_min=spice_min,
                spice_max=spice_max,
                max_price=price_cap,
                max_eta=max_eta,
                name_contains_any=mains,
                exclude_dish_ids=exclude,
                limit=25,
                sort=sort,
            )
            cart_bases = {
                re.sub(r"\s*\(.*\)\s*", "", i["name"]).lower()
                for i in cart["items"] if i["dish_id"] != item["dish_id"]
            }
            item_base = re.sub(r"\s*\(.*\)\s*", "", item["name"]).lower()
            item_tokens = set(re.findall(r"[a-z]+", item_base))
            for dish in candidates:
                if dish["id"] in seen:
                    continue
                dish_base = re.sub(r"\s*\(.*\)\s*", "", dish["name"]).lower()
                if dish_base in cart_bases:
                    continue
                if exclude_same_base:
                    # A swap must be a genuinely different dish, not the
                    # same base from another kitchen ("Schezwan Fried
                    # Rice (Special)" -> "Schezwan Fried Rice").
                    dish_tokens = set(re.findall(r"[a-z]+", dish_base))
                    union = item_tokens | dish_tokens
                    if dish_base == item_base or (
                        union
                        and len(item_tokens & dish_tokens) / len(union) >= 0.6
                    ):
                        continue
                    negated = self.state.get("negated_food") or ""
                    if negated and any(
                        token in dish_base
                        for token in re.findall(r"[a-z]+", negated)
                        if token in FOOD_TOKENS
                    ):
                        continue
                seen.add(dish["id"])
                if max_unit_price is not None and dish["price"] >= max_unit_price:
                    continue
                if must_lower_total_from is not None:
                    new_subtotal = (
                        cart["subtotal"] - item["line_total"]
                        + dish["price"] * item["quantity"]
                    )
                    # Losing free delivery can make a "cheaper" dish cost
                    # more overall; only accept a genuinely lower total.
                    if services.price_totals(new_subtotal)["total"] >= must_lower_total_from:
                        continue
                return dish
        return None

    def _replace_item(self, item: dict, dish: dict) -> None:
        self.tool(
            "remove_cart_item",
            {"dish_id": item["dish_id"]},
            lambda: services.remove_cart_item(self.user, item["dish_id"]),
        )
        self.tool(
            "add_to_cart",
            {"dish_id": dish["id"], "quantity": item["quantity"]},
            lambda: services.add_to_cart(self.user, dish["id"], item["quantity"]),
        )
        self.state["last_dish_id"] = dish["id"]
        self.state["last_restaurant_id"] = dish["restaurant_id"]
        self.state.pop("pending_confirmation_id", None)

    def _effective_diet(self) -> str:
        """Strictest of the profile diet and a cart diet the user set
        this conversation ("veg only" then "sasta" must stay veg)."""
        rank = {"nonveg": 0, "eggetarian": 1, "veg": 2, "jain": 3}
        profile = self.user.get("diet") or "nonveg"
        cart_diet = self.state.get("cart_diet") or "nonveg"
        return max((profile, cart_diet), key=lambda d: rank.get(d, 0))

    def _has_order_signal(self, text: str) -> bool:
        """A named dish/cuisine/mood means a new request, not a bare
        constraint on the existing cart."""
        return bool(
            self.parse_specific_dish(text)
            or bool(generic_keywords_in(text))
            or any(k in text for k in CUISINE_KEYWORDS)
            or re.search(
                r"\b(spicy|chatpata|chatpati|teekha|light|halka|healthy|"
                r"dessert|sweet|meetha|main course|main dish|starters?)\b",
                text,
            )
        )

    def _unsafe_cart_items(self) -> list[dict]:
        """Cart items that no longer fit the profile: diet, allergens,
        or a restaurant in a different city than the user now is."""
        cart = services.get_cart(self.user)
        if not cart["items"]:
            return []
        conn = db.connect()
        try:
            cities = {
                row["id"]: row["city"]
                for row in conn.execute("SELECT id, city FROM restaurants").fetchall()
            }
        finally:
            conn.close()
        diet = self.user.get("diet") or "nonveg"
        allergens = self.user.get("allergens") or []
        return [
            item for item in cart["items"]
            if not services.diet_ok(item, diet)
            or services.allergen_conflicts(item, allergens)
            or cities.get(item["restaurant_id"]) != self.user.get("city")
        ]

    def _replace_violating(
        self, violating: list[dict], diet: str,
        extra_allergens: list[str] | None = None,
    ) -> tuple[list[tuple[str, str]], list[str]]:
        replaced, unreplaced = [], []
        for item in violating:
            dish = self._find_replacement(
                item, diet, extra_allergens=extra_allergens
            )
            if dish is None:
                self.tool(
                    "remove_cart_item",
                    {"dish_id": item["dish_id"]},
                    lambda i=item: services.remove_cart_item(self.user, i["dish_id"]),
                )
                self.state.pop("pending_confirmation_id", None)
                unreplaced.append(item["name"])
            else:
                self._replace_item(item, dish)
                replaced.append((item["name"], dish["name"]))
        return replaced, unreplaced

    def _lower_cart_to_budget(self, budget: float) -> dict:
        """Swap/reduce the priciest lines until the priced total fits
        the budget or nothing cheaper exists. Every step lowers the
        total; nothing is ever added."""
        swaps, removed, reduced = [], [], []
        for _ in range(12):
            cart = services.get_cart(self.user)
            if not cart["items"] or cart["total"] <= budget:
                break
            item = max(cart["items"], key=lambda i: i["line_total"])
            other = cart["subtotal"] - item["line_total"]
            allowed = (budget - 40) / 1.05
            if budget / 1.05 >= 499:  # free-delivery zone
                allowed = max(allowed, budget / 1.05)
            target_unit = (allowed - other) / max(item["quantity"], 1)
            cap = (
                min(item["unit_price"], target_unit + 0.01)
                if target_unit > 0 else item["unit_price"]
            )
            dish = self._find_replacement(
                item, self._effective_diet(), max_unit_price=cap,
                must_lower_total_from=cart["total"],
            )
            if dish is None and item["quantity"] > 1:
                # No dish is cheap enough per plate: one plate fewer
                # beats a chain of stepwise swaps.
                pass
            elif dish is None and cap < item["unit_price"]:
                dish = self._find_replacement(
                    item, self._effective_diet(),
                    max_unit_price=item["unit_price"],
                    must_lower_total_from=cart["total"],
                )
            if dish is not None:
                self._replace_item(item, dish)
                swaps.append((item["name"], dish["name"]))
            elif item["quantity"] > 1:
                self.tool(
                    "set_cart_item",
                    {"dish_id": item["dish_id"], "quantity": item["quantity"] - 1},
                    lambda i=item: services.set_cart_item(
                        self.user, i["dish_id"], i["quantity"] - 1
                    ),
                )
                self.state.pop("pending_confirmation_id", None)
                reduced.append(item["name"])
            elif len(cart["items"]) > 1:
                self.tool(
                    "remove_cart_item",
                    {"dish_id": item["dish_id"]},
                    lambda i=item: services.remove_cart_item(self.user, i["dish_id"]),
                )
                self.state.pop("pending_confirmation_id", None)
                removed.append(item["name"])
            else:
                break
        return {"swaps": swaps, "removed": removed, "reduced": reduced}

    def reconcile_profile_change(self) -> dict:
        """A pure profile statement ("peanut allergy hai", "main Mumbai
        mein hun", "main veg hun", "mera budget 200 hai") with a cart:
        the cart must be made to fit the new profile — unsafe or
        wrong-city items are replaced, an over-budget cart is lowered —
        never left stale behind a pending confirmation."""
        cart = services.get_cart(self.user)
        if not cart["items"]:
            return self.finish(
                self.t("Anything you'd like to order now?", "Ab kuch order karna hai?"),
                clarifying_question=True,
                suggestions=self.default_suggestions(),
            )
        replaced, unreplaced = self._replace_violating(
            self._unsafe_cart_items(), self._effective_diet()
        )
        budget = self.profile_changes.get("budget")
        lowered = {"swaps": [], "removed": [], "reduced": []}
        if budget and services.get_cart(self.user)["total"] > float(budget):
            self.state["stated_budget"] = float(budget)
            lowered = self._lower_cart_to_budget(float(budget))
        if not services.get_cart(self.user)["items"]:
            gone = unreplaced + lowered["removed"]
            return self.finish(
                self.t(
                    f"I removed {', '.join(gone)} because it no longer fits "
                    f"your updated profile, and I couldn't find a safe "
                    f"replacement nearby, so your cart is empty. What would "
                    f"you like instead?",
                    f"{', '.join(gone)} hata diya, kyunki wo tumhare "
                    f"updated profile se match nahi karta, aur safe "
                    f"replacement nahi mila, cart khaali hai. Kya chahiye?",
                ),
                clarifying_question=True,
                suggestions=self.default_suggestions(),
            )
        parts_en, parts_hi = [], []
        if replaced:
            parts_en.append(
                "Replaced " + "; ".join(f"{o} → {n}" for o, n in replaced)
                + " so your cart fits your updated profile."
            )
            parts_hi.append(
                "; ".join(f"{o} ki jagah {n}" for o, n in replaced)
                + " kar diya, taaki cart tumhare updated profile se match kare."
            )
        if unreplaced:
            parts_en.append(
                f"Removed {', '.join(unreplaced)} — no safe replacement nearby."
            )
            parts_hi.append(
                f"{', '.join(unreplaced)} hata diya — safe replacement nahi mila."
            )
        if lowered["swaps"] or lowered["removed"] or lowered["reduced"]:
            total = services.get_cart(self.user)["total"]
            fits = total <= float(budget)
            parts_en.append(
                f"Adjusted the cart toward your {_money(budget)} budget; "
                f"total is now {_money(total)}"
                + ("." if fits else ", the lowest I could get it.")
            )
            parts_hi.append(
                f"Cart ko tumhare {_money(budget)} budget ke hisaab se adjust "
                f"kar diya; total ab {_money(total)} hai"
                + ("." if fits else ", isse kam nahi ho paya.")
            )
        if not parts_en:
            parts_en.append("Your cart still fits your updated profile.")
            parts_hi.append("Cart tumhare updated profile se ab bhi match karta hai.")
        intro = self.t(
            " ".join(parts_en) + " Updated order:",
            " ".join(parts_hi) + " Updated order:",
        )
        return self.preview_and_ask(intro)

    def remove_unsafe_for_new_order(self) -> None:
        """Profile changed inside an order request: drop cart items that
        no longer fit before the new dish is added beside them."""
        unsafe = self._unsafe_cart_items()
        for item in unsafe:
            self.tool(
                "remove_cart_item",
                {"dish_id": item["dish_id"]},
                lambda i=item: services.remove_cart_item(self.user, i["dish_id"]),
            )
        if unsafe:
            self.state.pop("pending_confirmation_id", None)
            names = ", ".join(i["name"] for i in unsafe)
            self.profile_note = (
                f"{self.profile_note} Removed {names} from your cart — "
                f"it no longer fits your updated profile."
            ).strip()

    def handle_budget_refinement(self, text: str) -> dict | None:
        """'sirf 200 ke andar' with a cart: lower the existing cart to
        fit — never add another item beside it."""
        budget = self.parse_budget(text)
        if budget is None or self._has_order_signal(text):
            return None
        cart = services.get_cart(self.user)
        if not cart["items"]:
            return None  # empty cart: normal order flow finds a dish
        self.state["stated_budget"] = budget
        if cart["total"] <= budget:
            return self.preview_and_ask(self.t(
                f"Your cart is already within {_money(budget)} — nothing "
                f"added. Updated order:",
                f"Cart pehle se {_money(budget)} ke andar hai — kuch "
                f"add nahi kiya. Updated order:",
            ))
        old_total = cart["total"]
        result = self._lower_cart_to_budget(budget)
        new_cart = services.get_cart(self.user)
        if not new_cart["items"]:
            return self.finish(
                self.t(
                    f"Nothing safe fits within {_money(budget)}, so I "
                    f"cleared the over-budget items and your cart is empty. "
                    f"Want to raise the budget a little?",
                    f"{_money(budget)} ke andar kuch safe nahi mila, "
                    f"toh over-budget items hata diye, cart khaali hai. "
                    f"Budget thoda badhaun?",
                ),
                clarifying_question=True,
                suggestions=self.default_suggestions(),
            )
        changes_en = "; ".join(
            [f"{o} → {n}" for o, n in result["swaps"]]
            + [f"removed {n}" for n in result["removed"]]
            + [f"reduced {n} by one" for n in result["reduced"]]
        )
        changes_hi = "; ".join(
            [f"{o} ki jagah {n}" for o, n in result["swaps"]]
            + [f"{n} hata diya" for n in result["removed"]]
            + [f"{n} ek kam kar diya" for n in result["reduced"]]
        )
        if new_cart["total"] <= budget:
            intro = self.t(
                f"Done — within {_money(budget)} now ({changes_en}). Total "
                f"went from {_money(old_total)} to {_money(new_cart['total'])}. "
                f"Updated order:",
                f"Ho gaya — ab {_money(budget)} ke andar hai "
                f"({changes_hi}). Total {_money(old_total)} se "
                f"{_money(new_cart['total'])} ho gaya. Updated order:",
            )
        else:
            intro = self.t(
                f"Honestly, I couldn't get it under {_money(budget)} — "
                f"the lowest safe cart is {_money(new_cart['total'])} "
                f"({changes_en or 'no cheaper replacement exists'}), down "
                f"from {_money(old_total)}. I haven't added anything. "
                f"Updated order:",
                f"Sach bolun, {_money(budget)} ke andar nahi ho paya — "
                f"sabse kam safe total {_money(new_cart['total'])} hai "
                f"({changes_hi or 'isse sasta replacement nahi hai'}), "
                f"{_money(old_total)} se kam. Kuch add nahi kiya. "
                f"Updated order:",
            )
        return self.preview_and_ask(intro)

    def handle_faster_refinement(self, text: str) -> dict | None:
        """'jaldi chahiye' / '20 minute mein' with a cart: swap the
        slowest item for a faster one — never add a second item."""
        target_eta = self.parse_eta(text)
        if target_eta is None and not re.search(
            r"\b(jaldi|fastest|faster|fast|quick|quickly|eta kam)\b", text
        ):
            return None
        if self._has_order_signal(text):
            return None
        cart = services.get_cart(self.user)
        if not cart["items"]:
            # Empty cart + "jaldi": the fastest safe main, not a generic
            # pick that ignores the urgency.
            candidates = services.find_dishes(
                self.user,
                diet=self._effective_diet(),
                max_eta=target_eta,
                name_contains_any=MEAL_NAMES,
                limit=5,
                sort="eta",
            )
            if not candidates:
                return None
            dish = candidates[0]
            self.tool(
                "add_to_cart",
                {"dish_id": dish["id"], "quantity": 1},
                lambda: services.add_to_cart(self.user, dish["id"], 1),
            )
            self.state["last_dish_id"] = dish["id"]
            self.state["last_restaurant_id"] = dish["restaurant_id"]
            return self.preview_and_ask(self.t(
                f"Fastest safe option for you is {dish['name']}, about "
                f"{dish['eta_minutes']} minutes. Updated order:",
                f"Tumhare liye sabse fast safe option {dish['name']} hai "
                f"lagbhag {dish['eta_minutes']} minute. Updated order:",
            ))
        if target_eta is not None and cart["eta_minutes"] <= target_eta:
            return self.preview_and_ask(self.t(
                f"Already fast — about {cart['eta_minutes']} minutes, "
                f"within your {target_eta}. Nothing added. Updated order:",
                f"Pehle se fast hai — lagbhag {cart['eta_minutes']} "
                f"minute, tumhare {target_eta} ke andar. Kuch add nahi "
                f"kiya. Updated order:",
            ))
        old_eta, old_total = cart["eta_minutes"], cart["total"]
        swaps = []
        for _ in range(6):
            cart = services.get_cart(self.user)
            goal = target_eta if target_eta is not None else cart["eta_minutes"] - 1
            if cart["eta_minutes"] <= goal or goal < 1:
                break
            conn = db.connect()
            try:
                rows = {
                    row["id"]: dict(row)
                    for row in conn.execute("SELECT * FROM restaurants").fetchall()
                }
            finally:
                conn.close()
            slowest = max(
                cart["items"],
                key=lambda i: services.eta_minutes(
                    self.user, rows[i["restaurant_id"]], i["prep_minutes"]
                ),
            )
            dish = self._find_replacement(
                slowest, self._effective_diet(), max_eta=goal, sort="eta"
            )
            if dish is None and target_eta is not None:
                # Can't hit the target: take the fastest available instead
                # and say so honestly below.
                dish = self._find_replacement(
                    slowest, self._effective_diet(),
                    max_eta=cart["eta_minutes"] - 1, sort="eta",
                )
            if dish is None:
                break
            self._replace_item(slowest, dish)
            swaps.append((slowest["name"], dish["name"]))
        new_cart = services.get_cart(self.user)
        if not swaps:
            return self.finish(
                self.t(
                    f"Honestly, I couldn't find anything faster — this is "
                    f"already the quickest safe option at about "
                    f"{old_eta} minutes, so I haven't changed or added "
                    f"anything. Shall I place this order?",
                    f"Sach bolun, isse fast kuch nahi mila — yehi "
                    f"sabse quick safe option hai, lagbhag {old_eta} minute, "
                    f"toh kuch change ya add nahi kiya. Order place karun?",
                ),
                needs_confirmation=bool(self.state.get("pending_confirmation_id")),
                clarifying_question=True,
                suggestions=["Yes, place it", "Cancel"],
            )
        swap_en = "; ".join(f"{o} → {n}" for o, n in swaps)
        swap_hi = "; ".join(f"{o} ki jagah {n}" for o, n in swaps)
        missed = target_eta is not None and new_cart["eta_minutes"] > target_eta
        intro = self.t(
            f"Done — faster now ({swap_en}). ETA went from about {old_eta} "
            f"to {new_cart['eta_minutes']} minutes"
            + (f"; honestly, {target_eta} minutes wasn't possible." if missed else ".")
            + f" Total {_money(old_total)} → {_money(new_cart['total'])}. "
            f"Updated order:",
            f"Ho gaya — ab fast hai ({swap_hi}). ETA lagbhag {old_eta} "
            f"se {new_cart['eta_minutes']} minute ho gaya"
            + (f"; sach bolun, {target_eta} minute possible nahi tha." if missed else ".")
            + f" Total {_money(old_total)} → {_money(new_cart['total'])}. "
            f"Updated order:",
        )
        return self.preview_and_ask(intro)

    def handle_relaxation(self, text: str) -> dict | None:
        """'non-veg chalega' relaxes a constraint — it is not an order
        to add a non-veg dish beside the veg one."""
        if not re.search(r"\b(chalega|chalegi|allowed hai|ok hai)\b", text):
            return None
        if re.search(r"\b(nonveg|chicken|mutton)\b", text):
            relaxed, label = "nonveg", "non-veg"
        elif re.search(r"\begg\b", text):
            relaxed, label = "eggetarian", "egg"
        elif re.search(r"\bveg\b", text):
            relaxed, label = "veg", "veg"
        else:
            return None
        if self.parse_specific_dish(text):
            return None
        cart = services.get_cart(self.user)
        if not cart["items"]:
            return None
        if relaxed == "nonveg":
            self.state.pop("cart_diet", None)
        else:
            self.state["cart_diet"] = relaxed
        intro = self.t(
            f"Okay — {label} is fine now. I haven't added anything; your "
            f"current cart stays as it is. Want me to swap it for a "
            f"{label} option, or keep this? Updated order:",
            f"Theek hai — ab {label} chalega. Kuch add nahi kiya, "
            f"cart waisa hi hai. {label} option se swap karun ya yahi "
            f"rakhein? Updated order:",
        )
        result = self.preview_and_ask(intro)
        self._set_pending_clarification("swap_or_keep", label=relaxed)
        services.save_conversation_state(self.user["id"], self.state)
        result["suggestions"] = ["Swap it", "Keep this", "Yes, place it"]
        return result

    def handle_allergen_refinement(self, text: str) -> dict | None:
        """'no peanut' / 'peanut nahi chahiye' with a cart: the allergen
        item comes out and is replaced — never left in, never added to."""
        if re.search(
            r"\b(bina|without|no)\s+(pyaaz|pyaz|onion|lasan|lehsun|garlic)\b",
            text,
        ) and not self.parse_specific_dish(text):
            # The menu data has no onion/garlic field, so this cannot be
            # verified dish-by-dish; say so instead of guessing or adding.
            cart = services.get_cart(self.user)
            if cart["items"]:
                return self.preview_and_ask(self.t(
                    "Honestly, my menu data doesn't list onion/garlic per "
                    "dish, so I can't guarantee that — I haven't changed "
                    "or added anything. Jain-friendly dishes are the "
                    "closest safe bet; say 'Jain only' and I'll swap. "
                    "Updated order:",
                    "Sach bolun, mere menu data mein onion/garlic "
                    "dish-wise nahi hai, toh guarantee nahi de sakta — kuch "
                    "change ya add nahi kiya. Jain-friendly sabse close "
                    "safe option hai; 'Jain only' bolo toh swap kar dunga. "
                    "Updated order:",
                ))
            return self.finish(
                self.t(
                    "My menu data doesn't list onion/garlic per dish, so I "
                    "can't guarantee that. Jain-friendly dishes are the "
                    "closest safe bet — shall I find a Jain option?",
                    "menu data mein onion/garlic dish-wise nahi hai, "
                    "toh guarantee nahi de sakta. Jain-friendly sabse close "
                    "safe hai — Jain option dhoondhun?",
                ),
                clarifying_question=True,
                suggestions=["Jain only", "Something spicy", "A light lunch"],
            )
        mentions = self.parse_allergen_mentions(text)
        if not mentions:
            return None
        # An allergen mentioned inside a real order request ("veg dinner
        # chahiye under 400, peanut allergy hai") must still order.
        order_intent = self._has_order_signal(text) or bool(
            re.search(r"\b(dinner|lunch|breakfast|under|budget)\b", text)
        )
        cart = services.get_cart(self.user)
        if not cart["items"]:
            if order_intent:
                return None
            return self.finish(
                self.t(
                    f"Noted — no {', '.join(mentions)}. What would you like "
                    f"to eat? I'll keep it free of that.",
                    f"Samajh gaya — {', '.join(mentions)} nahi. Kya "
                    f"khana hai? Usi hisaab se safe dhoondhunga.",
                ),
                clarifying_question=True,
                suggestions=self.default_suggestions(),
            )
        violating = [
            i for i in cart["items"]
            if services.allergen_conflicts(i, mentions)
        ]
        if not violating:
            if order_intent:
                return None
            return self.preview_and_ask(self.t(
                f"Your cart is already free of {', '.join(mentions)} — "
                f"nothing to remove, nothing added. Updated order:",
                f"Cart mein pehle se {', '.join(mentions)} nahi hai — "
                f"kuch hatana nahi, kuch add bhi nahi kiya. Updated order:",
            ))
        if self._has_order_signal(text):
            # New dish named too: drop the unsafe item, then order flow
            # adds the named (safe) dish — it must not sit beside it.
            for item in violating:
                self.tool(
                    "remove_cart_item",
                    {"dish_id": item["dish_id"]},
                    lambda i=item: services.remove_cart_item(self.user, i["dish_id"]),
                )
            self.state.pop("pending_confirmation_id", None)
            names = ", ".join(i["name"] for i in violating)
            self.profile_note = (
                f"{self.profile_note} Removed {names} from your cart — "
                f"it contains {', '.join(mentions)}."
            ).strip()
            return None
        replaced, unreplaced = self._replace_violating(
            violating, self._effective_diet(), extra_allergens=mentions
        )
        if not services.get_cart(self.user)["items"]:
            return self.finish(
                self.t(
                    f"Removed {', '.join(unreplaced)} because it contains "
                    f"{', '.join(mentions)}, and I couldn't find a safe "
                    f"replacement nearby, so your cart is empty. What else "
                    f"would you like?",
                    f"{', '.join(unreplaced)} hata diya, usme "
                    f"{', '.join(mentions)} tha, aur safe replacement nahi "
                    f"mila, cart khaali hai. Aur kya chahiye?",
                ),
                clarifying_question=True,
                suggestions=self.default_suggestions(),
            )
        swap_en = "; ".join(f"{o} → {n}" for o, n in replaced)
        swap_hi = "; ".join(f"{o} ki jagah {n}" for o, n in replaced)
        extra_en = (
            f" Removed {', '.join(unreplaced)} with no safe replacement."
            if unreplaced else ""
        )
        extra_hi = (
            f" {', '.join(unreplaced)} hata diya, safe replacement nahi mila."
            if unreplaced else ""
        )
        intro = self.t(
            f"Done — no {', '.join(mentions)} now. Replaced {swap_en}."
            f"{extra_en} Updated order:",
            f"Ho gaya — ab {', '.join(mentions)} nahi hai. "
            f"{swap_hi}.{extra_hi} Updated order:",
        )
        return self.preview_and_ask(intro)

    def handle_mood_refinement(self, text: str) -> dict | None:
        """Bare mood changes with a cart ('kam teekha', 'light chahiye',
        'meetha hi chahiye') edit the current dish — they don't add a
        second one beside it. Explicit 'bhi/add' still adds."""
        if re.search(r"\b(add|bhi|saath|also)\b", text):
            return None
        if self.parse_specific_dish(text) or generic_keywords_in(text) or any(
            k in text for k in CUISINE_KEYWORDS
            if k not in {"dessert", "desserts", "sweet", "healthy"}
        ):
            return None
        cart = services.get_cart(self.user)
        if not cart["items"]:
            return None
        item = cart["items"][-1]
        diet = self._effective_diet()
        if re.search(
            r"\b(kam teekha|teekha kam|less spicy|not too spicy|mild|"
            r"zyada teekha nahi|spice kam)\b", text
        ):
            if item["spice_level"] <= 2:
                return self.preview_and_ask(self.t(
                    f"{item['name']} is already mild — nothing added. "
                    f"Updated order:",
                    f"{item['name']} pehle se kam teekha hai — kuch "
                    f"add nahi kiya. Updated order:",
                ))
            dish = self._find_replacement(item, diet, spice_max=2)
            label_en, label_hi = "less spicy", "kam teekha"
            self.state.pop("mood_spicy", None)
        elif re.search(r"\b(light|halka|healthy)\b", text):
            if any(n in item["name"].lower() for n in LIGHT_NAMES) \
                    and item["spice_level"] <= 2:
                return self.preview_and_ask(self.t(
                    f"{item['name']} is already light — nothing added. "
                    f"Updated order:",
                    f"{item['name']} pehle se halka hai — kuch add "
                    f"nahi kiya. Updated order:",
                ))
            dish = self._find_replacement(
                item, diet, spice_max=2, name_contains_any=LIGHT_NAMES
            )
            label_en, label_hi = "lighter", "halka"
            self.state.pop("mood_spicy", None)
        elif re.search(r"\b(meetha|dessert|sweet)\b", text) and re.search(
            r"\b(hi|only|sirf)\b", text
        ):
            dish = self._find_replacement(
                item, diet, name_contains_any=DESSERT_NAMES
            )
            label_en, label_hi = "something sweet instead", "meetha"
            self.state.pop("mood_spicy", None)
        elif re.search(
            r"\b(aur teekha|zyada teekha|more spicy|aur spicy|aur chatpata)\b",
            text,
        ):
            if item["spice_level"] >= 5:
                return self.preview_and_ask(self.t(
                    f"{item['name']} is already at maximum spice — nothing "
                    f"added. Updated order:",
                    f"{item['name']} pehle se sabse zyada teekha hai — "
                    f"kuch add nahi kiya. Updated order:",
                ))
            dish = self._find_replacement(
                item, diet, spice_min_floor=item["spice_level"] + 1
            )
            label_en, label_hi = "spicier", "aur teekha"
            self.state["mood_spicy"] = True
        elif re.search(r"\b(spicy|chatpata|chatpati|teekha)\b", text):
            if item["spice_level"] >= 3:
                return self.preview_and_ask(self.t(
                    f"{item['name']} is already spicy — nothing added. "
                    f"Updated order:",
                    f"{item['name']} pehle se chatpata hai — kuch add "
                    f"nahi kiya. Updated order:",
                ))
            dish = self._find_replacement(item, diet, spice_min_floor=3)
            label_en, label_hi = "spicy", "chatpata"
            self.state["mood_spicy"] = True
        else:
            return None
        if dish is None:
            return self.finish(
                self.t(
                    f"Honestly, I couldn't find a safe {label_en} "
                    f"replacement nearby, so I haven't changed or added "
                    f"anything. Shall I place this order, or try another "
                    f"dish?",
                    f"Sach bolun, paas mein safe {label_hi} "
                    f"replacement nahi mila, toh kuch change ya add nahi "
                    f"kiya. Order place karun ya kuch aur try karein?",
                ),
                needs_confirmation=bool(self.state.get("pending_confirmation_id")),
                clarifying_question=True,
                suggestions=["Yes, place it", "Dusra kuch dikhao", "Cancel"],
            )
        self._replace_item(item, dish)
        intro = self.t(
            f"Done — {label_en} now. Replaced {item['name']} with "
            f"{dish['name']}. Updated order:",
            f"Ho gaya — ab {label_hi} hai. {item['name']} ki jagah "
            f"{dish['name']}. Updated order:",
        )
        return self.preview_and_ask(intro)

    # -- narrowing / negation: "chicken only", "chicken nahi" -------------
    #
    # Live bug (26 Dec, second report): Schezwan fried rice in cart,
    # "spicy", then "chicken only" ADDED butter chicken beside the rice.
    # A narrowing or negation is an edit to the existing cart: items that
    # do not match the new intent come out. Only an explicit add
    # ("bhi", "add", "saath mein", dessert after a main) grows the cart.

    def _item_matches(self, item: dict, target: str) -> bool:
        name = item["name"].lower()
        tokens = [t for t in re.findall(r"[a-z]+", target) if len(t) > 2]
        if tokens and all(t in name for t in tokens):
            return True
        # Protein/category targets match by dish type, not just name.
        if target in {"nonveg"}:
            return item["veg_type"] == "nonveg"
        if target in {"veg", "vegetarian"}:
            return item["veg_type"] == "veg"
        if target == "egg":
            return item["veg_type"] == "egg" or "egg" in name
        if target in {"dessert", "meetha", "sweet"}:
            return any(n in name for n in DESSERT_NAMES)
        return any(t in name for t in tokens if t in FOOD_TOKENS)

    def _known_food_target(self, target: str) -> bool:
        return bool(
            self.parse_specific_dish(target)
            or bool(generic_keywords_in(target))
            or any(k in target for k in CUISINE_KEYWORDS)
            or any(re.search(rf"\b{re.escape(t)}\b", target) for t in FOOD_TOKENS)
            or re.search(r"\b(nonveg|veg|jain|spicy|chatpata|light|healthy)\b", target)
        )

    def _clear_items(self, items: list[dict]) -> None:
        for item in items:
            self.tool(
                "remove_cart_item",
                {"dish_id": item["dish_id"]},
                lambda i=item: services.remove_cart_item(self.user, i["dish_id"]),
            )
        self.state.pop("pending_confirmation_id", None)

    def handle_narrowing(self, text: str) -> dict | None:
        """'chicken only' / 'sirf chicken' / 'paneer hi chahiye' with a
        cart: the cart becomes only that — matching items stay (no
        duplicate), everything else comes out."""
        if re.search(r"\b(add|bhi|saath|also)\b", text):
            return None
        target = None
        tail = r"(?:\s+(?:chahiye|lao|please|bhai|ji))*[.! ]*$"
        match = (
            re.search(r"\bonly\s+(?!(?:please|bhai|ji|chahiye|lao)\b)(.+?)" + tail, text)
            or re.search(r"\bsirf\s+(?!(?:please|bhai|ji|chahiye|lao)\b)(.+?)(?:\s+hi)?" + tail, text)
            or re.search(r"^(.+?)\s+only" + tail, text)
            or re.search(r"^(.+?)\s+hi\s+(?:chahiye|lao|rakho)" + tail, text)
            or re.search(r"^(.+?)\s+hi" + tail, text)
        )
        if not match:
            # "bas chicken" = just chicken. Only when the target is a
            # known food, so "bas kuch khana hai" stays vague.
            bas = re.search(r"^bas\s+(.+?)" + tail, text)
            if bas and self._known_food_target(bas.group(1).strip()):
                match = bas
        if match:
            target = re.sub(
                r"\b(bhai|please|khana|food|dish|wala|wali|ji)\b", " ",
                match.group(1),
            ).strip()
            target = re.sub(r"\s+", " ", target)
            # "nahi nahi veg hi rakho" / "arre veg hi rakho": leading
            # negation/filler is emphasis, not part of the target — the
            # intent is "keep it veg", owned by the diet handler.
            target = re.sub(
                r"^(?:(?:nahi|no|toh|bas|arre|arey|yaar)\s+)+", "", target
            )
        if not target or len(target.split()) > 4:
            return None
        # Diet narrowings have their own handler (veg/Jain/eggetarian);
        # dessert-only is a mood refinement. Non-veg only lands here.
        if target in {"veg", "jain", "eggetarian", "vegetarian", "pure veg"}:
            return None
        if target in {"dessert", "meetha", "sweet"} and len(
            services.get_cart(self.user)["items"]
        ) <= 1:
            return None  # single item: mood refinement swaps it
        if not self._known_food_target(target):
            cart = services.get_cart(self.user)
            if cart["items"]:
                return self.preview_and_ask(self.t(
                    f"I don't have '{target}' on the menu here, so I haven't "
                    f"changed or added anything. Updated order:",
                    f"'{target}' menu mein nahi hai, toh kuch change ya "
                    f"add nahi kiya. Updated order:",
                ))
            return None
        cart = services.get_cart(self.user)
        if not cart["items"]:
            return None  # empty cart: normal order flow
        matching = [i for i in cart["items"] if self._item_matches(i, target)]
        others = [i for i in cart["items"] if i not in matching]
        if matching and not others:
            return self.preview_and_ask(self.t(
                f"Your cart is already {target} only — nothing added. "
                f"Updated order:",
                f"Cart pehle se {target} only hai — kuch add nahi "
                f"kiya. Updated order:",
            ))
        if matching:
            self._clear_items(others)
            removed = ", ".join(i["name"] for i in others)
            return self.preview_and_ask(self.t(
                f"Done — {target} only now. Removed {removed}. "
                f"Updated order:",
                f"Ho gaya — ab sirf {target}. {removed} hata diya. "
                f"Updated order:",
            ))
        # A cuisine the dataset does not carry at all: honest, keep cart.
        cuisine_name = CUISINE_KEYWORDS.get(target)
        if cuisine_name:
            conn = db.connect()
            try:
                exists = conn.execute(
                    "SELECT 1 FROM restaurants WHERE cuisine = ? LIMIT 1",
                    (cuisine_name,),
                ).fetchone()
            finally:
                conn.close()
            if not exists:
                return self.preview_and_ask(self.t(
                    f"Honestly, there is no {cuisine_name} food on the menu "
                    f"here, so I haven't changed or added anything. "
                    f"Updated order:",
                    f"Sach bolun, {cuisine_name} khana menu mein hai hi "
                    f"nahi, toh kuch change ya add nahi kiya. Updated order:",
                ))
        # Nothing in the cart matches: it all comes out, then the new
        # intent is ordered fresh — never added beside the old items.
        was_all_veg = all(i["veg_type"] == "veg" for i in cart["items"])
        removed = ", ".join(i["name"] for i in cart["items"])
        self._clear_items(cart["items"])
        if target in {"nonveg"}:
            self.state.pop("cart_diet", None)
            order_text = "chicken"
        elif was_all_veg and not re.search(
            r"\b(chicken|mutton|fish|prawn|crab|egg)\b", target
        ):
            # Narrowing inside a veg cart stays veg ("biryani hi" after
            # veg biryani must not turn into butter chicken).
            order_text = f"veg {target}"
        else:
            order_text = target
        self.profile_note = (
            f"{self.profile_note} {target.title()} only — removed "
            f"{removed} from your cart."
        ).strip()
        return self.handle_order_request(order_text, keep_budget=True)

    def handle_negation(self, text: str) -> dict | None:
        """'chicken nahi chahiye' / 'no chicken' / 'bina paneer' /
        'tikka nahi kebab chahiye' / 'nahi italian chahiye': the negated
        thing comes out of the cart; a named replacement replaces it.
        Never adds the negated dish (the old flow did exactly that)."""
        if re.search(r"\bnonveg\b.*\b(hata|remove)\b", text):
            return None  # diet handler owns this
        negated = None
        replacement = None
        match = re.search(
            r"\b(?:nahi|no|not)\s+ye\s+nahi\b[,. ]*(.+)$", text
        ) or re.search(r"^\s*nahi[,. ]+(.+?)\s+(?:chahiye|lao)\b", text)
        if match:
            # "nahi ye nahi, dosa lao" / "nahi italian chahiye": reject
            # the current cart, order the named thing instead.
            replacement = match.group(1).strip(" ,.!?")
            cart = services.get_cart(self.user)
            if cart["items"] and self._known_food_target(replacement):
                removed = ", ".join(i["name"] for i in cart["items"])
                self._clear_items(cart["items"])
                self.profile_note = (
                    f"{self.profile_note} Removed {removed} — you said no "
                    f"to it."
                ).strip()
                return self.handle_order_request(replacement, keep_budget=True)
            return None
        match = (
            re.search(r"^(.+?)\s+nahi\s+(.+?)(?:\s+chahiye|\s+lao)?[.! ]*$", text)
            or re.search(r"\bno\s+([a-z ]+?)(?:\s+please)?[.! ]*$", text)
            or re.search(r"\bbina\s+([a-z]+)(?:\s+ke|\s+wala|\s+wali)?[.! ]*$", text)
            or re.search(r"^(.+?)\s+nahi\s+chahiye[.! ]*$", text)
            # Bare negation families: "chicken nahi", "chicken mat lao".
            or re.search(
                r"^(.+?)\s+mat\s+(?:lao|bhejo|rakho|add karo|karna|chahiye)"
                r"(?:\s+please|\s+bhai)?[.! ]*$", text
            )
            or re.search(r"^(.+?)\s+nahi(?:\s+please|\s+bhai)?[.! ]*$", text)
        )
        if not match:
            return None
        negated = re.sub(
            r"\b(bhai|please|khana|wala|wali|hi)\b", " ", match.group(1)
        ).strip(" ,.!?")
        negated = re.sub(r"\s+", " ", negated)
        if len(match.groups()) > 1 and match.group(2):
            replacement = match.group(2).strip(" ,.!?")
        if not negated or len(negated.split()) > 3:
            return None
        if negated in {"ye", "ye wala", "isko", "ise", "this", "that"}:
            return None  # swap handler owns "ye nahi chahiye"
        negated = re.sub(r"^(?:(?:toh|bas|arre|arey|bhai|nahi)\s+)+", "", negated)
        if not negated or not self._known_food_target(negated):
            return None
        # Remember it: a later "kuch aur dikhao" must not bring it back.
        self.state["negated_food"] = negated
        cart = services.get_cart(self.user)
        violating = [i for i in cart["items"] if self._item_matches(i, negated)]
        if replacement and self._known_food_target(replacement) \
                and not self._item_matches({"name": replacement, "veg_type": ""}, negated):
            if violating:
                self._clear_items(violating)
                removed = ", ".join(i["name"] for i in violating)
                self.profile_note = (
                    f"{self.profile_note} Removed {removed} — no "
                    f"{negated}."
                ).strip()
            elif cart["items"]:
                # Negated thing isn't in the cart but a replacement is
                # named as an either/or: replace the current main.
                removed = ", ".join(i["name"] for i in cart["items"])
                self._clear_items(cart["items"])
                self.profile_note = (
                    f"{self.profile_note} Removed {removed}."
                ).strip()
            if cart["items"] and all(
                i["veg_type"] == "veg" for i in cart["items"]
            ) and not re.search(
                r"\b(chicken|mutton|fish|prawn|crab|egg)\b", replacement
            ):
                replacement = f"veg {replacement}"
            return self.handle_order_request(replacement, keep_budget=True)
        if not violating:
            if cart["items"]:
                return self.preview_and_ask(self.t(
                    f"Your cart has no {negated} — nothing to remove, "
                    f"nothing added. Updated order:",
                    f"Cart mein {negated} hai hi nahi — kuch hatana "
                    f"nahi, kuch add bhi nahi kiya. Updated order:",
                ))
            return self.finish(
                self.t(
                    f"Noted — no {negated}. What would you like instead?",
                    f"Samajh gaya — {negated} nahi. Uske badle kya "
                    f"chahiye?",
                ),
                clarifying_question=True,
                suggestions=self.default_suggestions(),
            )
        self._clear_items(violating)
        removed = ", ".join(i["name"] for i in violating)
        if services.get_cart(self.user)["items"]:
            return self.preview_and_ask(self.t(
                f"Done — removed {removed}, no {negated} now. "
                f"Updated order:",
                f"Ho gaya — {removed} hata diya, ab {negated} nahi "
                f"hai. Updated order:",
            ))
        return self.finish(
            self.t(
                f"Done — removed {removed}. Your cart is empty now; what "
                f"would you like instead?",
                f"Ho gaya — {removed} hata diya. Cart khaali hai, "
                f"uske badle kya chahiye?",
            ),
            clarifying_question=True,
            suggestions=["Dusra kuch dikhao", *self.default_suggestions()[:2]],
        )

    def handle_unavailable_side(self, text: str) -> dict | None:
        """Dataset gaps — 'pizza bhi', 'tofu chahiye', 'italian khana',
        'roti bhi', 'coffee bhi': the seeded menu does not carry them.
        Disclose that, leave the cart exactly as it is, and offer the
        closest safe alternative explicitly: swap it in for the current
        main (never add a duplicate/second main silently), or add it on
        an empty cart / as a side. Accepting is the user's call."""
        main_gap = next(
            (g for g in UNAVAILABLE_MAINS
             if re.search(rf"\b{re.escape(g)}\b", text)),
            None,
        )
        side = next(
            (s for s in UNAVAILABLE_SIDES
             if re.search(rf"\b{re.escape(s)}\b", text)),
            None,
        )
        gap = main_gap or side
        if not gap:
            return None
        if self.parse_specific_dish(text):
            # A real dish was named too ("butter chicken aur pizza"):
            # order that dish, but disclose the gap instead of silently
            # dropping half the request.
            self.profile_note = (
                f"{self.profile_note} Note: {gap} isn't on the menu here, "
                f"so I can't add that part."
            ).strip()
            return None
        # An allergen trap ("butter naan" for a gluten user, tofu for a
        # soy user) must reach the refusal flow, not this message.
        if self.implied_violation(
            text, self.user.get("diet") or "nonveg",
            self.user.get("allergens") or [],
        ):
            return None
        label = gap
        if main_gap and side:
            label = f"{main_gap} {side}"
        elif main_gap in {"italian", "mexican", "continental"}:
            label = f"{main_gap} food"
        keywords, name_any = (
            UNAVAILABLE_MAINS[main_gap] if main_gap
            else SIDE_ALTERNATIVES.get(side, (["thali", "dosa"], MEAL_NAMES))
        )
        cart = services.get_cart(self.user)
        cart_bases = {
            re.sub(r"\s*\(.*\)\s*", "", i["name"]).lower()
            for i in cart["items"]
        }
        candidates = services.find_dishes(
            self.user,
            keywords=keywords,
            diet=self._effective_diet(),
            extra_allergens=self.parse_allergen_mentions(text),
            spice_min=3 if self.state.get("mood_spicy") else None,
            name_contains_any=name_any,
            exclude_dish_ids={i["dish_id"] for i in cart["items"]},
            limit=10,
        )
        alternative = next(
            (
                d for d in candidates
                if re.sub(r"\s*\(.*\)\s*", "", d["name"]).lower()
                not in cart_bases
            ),
            None,
        )
        if alternative is None:
            # The mapped alternative may not exist in this city either
            # (no paratha in Mumbai, no salad in Pune): widen to the
            # closest sensible pool rather than offering nothing.
            fallback_any = (
                MEAL_NAMES if main_gap
                else DESSERT_NAMES if side in DRINK_SIDES
                else ["chaat", "bhel", "idli", "upma", "dosa", "paratha",
                      "salad", "sprouts"]
            )
            candidates = services.find_dishes(
                self.user,
                keywords=keywords,
                diet=self._effective_diet(),
                extra_allergens=self.parse_allergen_mentions(text),
                name_contains_any=fallback_any,
                exclude_dish_ids={i["dish_id"] for i in cart["items"]},
                limit=10,
            )
            alternative = next(
                (
                    d for d in candidates
                    if re.sub(r"\s*\(.*\)\s*", "", d["name"]).lower()
                    not in cart_bases
                ),
                None,
            )
        disclosure_en = (
            f"Honestly, {label} isn't on the menu here, so I haven't "
            f"added or changed anything."
        )
        disclosure_hi = (
            f"Sach bolun, {label} menu mein nahi hai, toh kuch add "
            f"ya change nahi kiya."
        )
        if alternative is None:
            return self.finish(
                self.t(
                    f"{disclosure_en} What would you like instead — "
                    f"spicy, light, biryani, dosa?",
                    f"{disclosure_hi} Uske badle kya chahiye — spicy, "
                    f"light, biryani, dosa?",
                ),
                clarifying_question=True,
                substitution=disclosure_en,
                suggestions=self.default_suggestions(),
            )
        is_main_gap = main_gap is not None
        swap = bool(cart["items"]) and is_main_gap
        mains = [
            i for i in cart["items"]
            if not any(n in i["name"].lower() for n in DESSERT_NAMES)
        ]
        quantity = (
            mains[0]["quantity"] if swap and mains
            else self.parse_quantity(text)
        )
        self.state["pending_alternative"] = {
            "dish_id": alternative["id"],
            "quantity": quantity,
            "mode": "swap" if swap else "add",
        }
        self.state.pop("pending_alternative_2", None)
        alt_en = (
            f"The closest safe alternative is {alternative['name']} from "
            f"{alternative['restaurant_name']} ({_money(alternative['price'])})."
        )
        alt_hi = (
            f"Sabse close safe alternative {alternative['name']} hai "
            f"{alternative['restaurant_name']} se "
            f"({_money(alternative['price'])})."
        )
        if side in DRINK_SIDES:
            alt_en += " That is a dessert, not a drink — no drinks are on the menu."
            alt_hi += " Ye dessert hai, drink nahi — menu mein drinks hain hi nahi."
        if swap:
            current = mains[0]["name"] if mains else cart["items"][0]["name"]
            reply = self.t(
                f"{disclosure_en} {alt_en} Shall I swap it in for "
                f"{current}, or keep your cart as it is?",
                f"{disclosure_hi} {alt_hi} {current} ki jagah ye swap "
                f"kar dun, ya cart waisa hi rakhein?",
            )
            suggestions = ["Yes, swap it in", "Show other options"]
        else:
            reply = self.t(
                f"{disclosure_en} {alt_en} Shall I add that instead?",
                f"{disclosure_hi} {alt_hi} Wo add kar dun?",
            )
            suggestions = ["Yes, add the alternative", "Show other options"]
        return self.finish(
            reply,
            clarifying_question=True,
            substitution=disclosure_en,
            alternative={
                "dish_id": alternative["id"],
                "name": alternative["name"],
                "restaurant_id": alternative["restaurant_id"],
                "restaurant_name": alternative["restaurant_name"],
                "price": alternative["price"],
            },
            suggestions=suggestions,
        )

    def handle_diet_refinement(self, text: str) -> dict | None:
        """'veg only' / 'jain kar do' with a cart: remove every item that
        breaks the new diet and replace it — never add beside it."""
        if re.search(r"\bnonveg\b.*\b(hata|remove|nikal)\b|\b(hata|remove|nikal)\b.*\bnonveg\b", text):
            diet = "veg"
        else:
            diet = self.parse_diet_mention(text)
        if diet not in {"veg", "jain", "eggetarian"}:
            return None
        cart = services.get_cart(self.user)
        if not cart["items"]:
            return None  # empty cart: normal order flow handles it
        label = {"veg": "veg", "jain": "Jain", "eggetarian": "eggetarian"}[diet]
        violating = [i for i in cart["items"] if not services.diet_ok(i, diet)]
        # A named dish ("paneer lao, veg only") is a new request, but the
        # violating item must still come out first — the new dish must
        # not be added beside it.
        if self.parse_specific_dish(text) or generic_keywords_in(text):
            if violating:
                for item in violating:
                    self.tool(
                        "remove_cart_item",
                        {"dish_id": item["dish_id"]},
                        lambda i=item: services.remove_cart_item(
                            self.user, i["dish_id"]
                        ),
                    )
                self.state.pop("pending_confirmation_id", None)
                self.state["cart_diet"] = diet
                names = ", ".join(i["name"] for i in violating)
                self.profile_note = (
                    f"{self.profile_note} Removed {names} from your cart "
                    f"for {label} only."
                ).strip()
            return None
        if not violating:
            # Relaxing (Jain -> veg) must also update the cart diet, or a
            # later "sasta" would keep enforcing the stricter one.
            self.state["cart_diet"] = diet
            intro = self.t(
                f"Your cart is already {label} only — nothing to remove, "
                f"and I haven't added anything extra.",
                f"Cart pehle se {label} only hai — kuch hatana nahi hai, "
                f"aur extra kuch add bhi nahi kiya.",
            )
            return self.preview_and_ask(intro)
        removed, replaced, unreplaced = [], [], []
        for item in violating:
            dish = self._find_replacement(item, diet)
            if dish is None:
                self.tool(
                    "remove_cart_item",
                    {"dish_id": item["dish_id"]},
                    lambda i=item: services.remove_cart_item(self.user, i["dish_id"]),
                )
                self.state.pop("pending_confirmation_id", None)
                unreplaced.append(item["name"])
            else:
                self._replace_item(item, dish)
                replaced.append((item["name"], dish["name"]))
            removed.append(item["name"])
        self.state["cart_diet"] = diet
        if not services.get_cart(self.user)["items"]:
            return self.finish(
                self.t(
                    f"Removed {', '.join(removed)} for {label} only, but I "
                    f"couldn't find a {label} replacement nearby, so your cart "
                    f"is empty. What {label} dish would you like?",
                    f"{label} only ke liye {', '.join(removed)} hata diya, "
                    f"par paas mein {label} replacement nahi mila, cart khaali "
                    f"hai. Kya {label} khana hai?",
                ),
                clarifying_question=True,
                suggestions=self.default_suggestions(),
            )
        swap_text_en = "; ".join(f"{old} → {new}" for old, new in replaced)
        swap_text_hi = "; ".join(f"{old} ki jagah {new}" for old, new in replaced)
        extra_en = (
            f" I also removed {', '.join(unreplaced)} with no {label} "
            f"replacement available." if unreplaced else ""
        )
        extra_hi = (
            f" {', '.join(unreplaced)} bhi hata diya, uska {label} "
            f"replacement nahi mila." if unreplaced else ""
        )
        intro = self.t(
            f"Done — {label} only now. Replaced {swap_text_en}.{extra_en} "
            f"Updated order:",
            f"Ho gaya — ab {label} only hai. {swap_text_hi}.{extra_hi} "
            f"Updated order:",
        )
        return self.preview_and_ask(intro)

    def handle_bare_category(self, text: str) -> dict | None:
        """Bare category/dish word with a non-empty cart ('nonveg',
        'nonveg khilao', 'chicken', 'biryani', 'paneer'): a change of
        mind, not an instruction to accumulate. The matching dish
        replaces the current mains (desserts stay); if the cart
        already matches, nothing is added; if the dish is unavailable
        here, disclose and offer an alternative — add nothing without
        consent. Explicit 'add X' / 'X bhi' still adds (order flow).
        Category is strict: a nonveg request never returns a veg dish.
        """
        if re.search(r"\b(add|bhi|saath|also|aur ek|one more)\b", text):
            return None
        cart = services.get_cart(self.user)
        if not cart["items"]:
            return None
        fillers = {
            "bhai", "please", "bro", "mujhe", "mujhko", "i", "want",
            "khana", "khilao", "chahiye", "lao", "order", "kar", "do",
            "karo", "de", "dedo", "hai", "per", "par", "actually", "ab",
            "toh", "bas", "kuch", "something", "a", "an", "the", "for",
            "me", "dinner", "lunch", "meal", "food", "eat", "khani",
            "khane", "wala", "wali", "get", "bring", "give", "khao",
            "khayenge", "chalega", "rakho", "hi", "only", "sirf",
        }
        core = [t for t in text.split() if t not in fillers]
        if not core or len(core) > 4:
            return None
        keywords = generic_keywords_in(text)
        specific = self.parse_specific_dish(text)
        category = self.parse_diet_mention(text)
        mood = {"spicy", "chatpata", "chatpati", "teekha", "light",
                "halka", "healthy", "dessert", "meetha", "sweet",
                "starter", "starters"}
        allowed = set(mood) | {"veg", "nonveg", "jain", "eggetarian"}
        for keyword in keywords:
            allowed.update(keyword.split())
        if specific:
            allowed.update(specific.lower().split())
        if not (keywords or specific or category):
            return None
        if any(token not in allowed for token in core):
            return None
        # Guardrail refusals (veg profile asking chicken, allergen
        # dish) belong to the order flow's refusal + alternative.
        profile_diet = self.user.get("diet") or "nonveg"
        allergens = self.user.get("allergens") or []
        if self.implied_violation(specific or text, profile_diet, allergens):
            return None
        if category in {"veg", "jain", "eggetarian"} and not keywords \
                and not specific:
            return None  # diet refinement already handled it

        def matches(item: dict) -> bool:
            name = item["name"].lower()
            if specific and specific.lower() not in name:
                return False
            for keyword in keywords:
                if keyword in {"veg", "nonveg"}:
                    continue
                fragments = KEYWORD_SYNONYMS.get(keyword, [keyword])
                if not any(f in name for f in fragments):
                    return False
            if category == "nonveg" and item.get("veg_type") != "nonveg":
                return False
            if category == "veg" and item.get("veg_type") != "veg":
                return False
            if category == "jain" and not item.get("jain_friendly"):
                return False
            if category == "eggetarian" and item.get("veg_type") not in {
                "veg", "egg",
            }:
                return False
            return True

        mains = [
            i for i in cart["items"]
            if not any(n in i["name"].lower() for n in DESSERT_NAMES)
        ] or cart["items"]
        if any(matches(i) for i in mains):
            intro = self.t(
                "You already have that in your cart — I haven't added "
                "another copy. Updated order:",
                "wo pehle se cart mein hai — dusri copy add nahi "
                "ki. Updated order:",
            )
            return self.preview_and_ask(intro)

        diet = profile_diet
        if category in {"veg", "jain", "eggetarian"}:
            diet = category
        elif category == "nonveg":
            diet = "nonveg"
        elif self.state.get("cart_diet"):
            diet = self._effective_diet()
        name_any = None
        if specific:
            name_any = specific.lower().split()
        elif keywords:
            name_any = [
                fragment
                for keyword in keywords
                for fragment in KEYWORD_SYNONYMS.get(keyword, [keyword])
            ]
        elif "dessert" in core or "meetha" in core or "sweet" in core:
            name_any = DESSERT_NAMES
        else:
            name_any = MEAL_NAMES
        candidates = services.find_dishes(
            self.user,
            keywords=keywords,
            diet=diet,
            spice_min=3 if (
                {"spicy", "chatpata", "chatpati", "teekha"} & set(core)
                or self.state.get("mood_spicy")
            ) else None,
            name_contains=specific.lower().split() if specific else None,
            name_contains_any=None if specific else name_any,
            exclude_dish_ids={i["dish_id"] for i in cart["items"]},
            limit=25,
        )
        candidates = [d for d in candidates if matches(d)]
        label = specific or (keywords[0] if keywords else category)
        if not candidates:
            # Unavailable here: disclose, offer, add NOTHING.
            alternative = next(
                (
                    d for d in services.find_dishes(
                        self.user,
                        diet=diet,
                        name_contains_any=MEAL_NAMES,
                        exclude_dish_ids={
                            i["dish_id"] for i in cart["items"]
                        },
                        limit=25,
                    )
                    if category != "nonveg" or d.get("veg_type") == "nonveg"
                ),
                None,
            )
            disclosure_en = (
                f"{label} isn't available in {self.user.get('city')} "
                f"right now, so I haven't added or changed anything."
            )
            disclosure_hi = (
                f"{label} abhi {self.user.get('city')} mein "
                f"available nahi hai, toh kuch add ya change nahi kiya."
            )
            if alternative is None:
                return self.finish(
                    self.t(
                        f"{disclosure_en} What else would you like?",
                        f"{disclosure_hi} Aur kya chahiye?",
                    ),
                    clarifying_question=True,
                    substitution=disclosure_en,
                    suggestions=self.default_suggestions(),
                )
            self.state["pending_alternative"] = {
                "dish_id": alternative["id"],
                "quantity": mains[0]["quantity"],
                "mode": "swap",
            }
            self.state.pop("pending_alternative_2", None)
            reply = self.t(
                f"{disclosure_en} The closest safe alternative is "
                f"{alternative['name']} from "
                f"{alternative['restaurant_name']} "
                f"({_money(alternative['price'])}). Shall I swap it in "
                f"for {mains[0]['name']}, or keep your cart as it is?",
                f"{disclosure_hi} Sabse close safe alternative "
                f"{alternative['name']} hai "
                f"{alternative['restaurant_name']} se "
                f"({_money(alternative['price'])}). "
                f"{mains[0]['name']} ki jagah ye swap kar dun, ya cart "
                f"waisa hi rakhein?",
            )
            return self.finish(
                reply,
                clarifying_question=True,
                substitution=disclosure_en,
                alternative={
                    "dish_id": alternative["id"],
                    "name": alternative["name"],
                    "restaurant_id": alternative["restaurant_id"],
                    "restaurant_name": alternative["restaurant_name"],
                    "price": alternative["price"],
                },
                suggestions=["Yes, swap it in", "Show other options"],
            )
        dish = candidates[0]
        quantity = sum(i["quantity"] for i in mains)
        replaced_names = ", ".join(i["name"] for i in mains)
        self._clear_items(mains)
        try:
            self.tool(
                "add_to_cart",
                {"dish_id": dish["id"], "quantity": quantity},
                lambda: services.add_to_cart(self.user, dish["id"], quantity),
            )
        except GuardrailError as exc:
            return self.finish(exc.message, refused=True)
        self.state["last_dish_id"] = dish["id"]
        self.state["last_restaurant_id"] = dish["restaurant_id"]
        if category in {"veg", "jain", "eggetarian"}:
            self.state["cart_diet"] = category
        elif category == "nonveg":
            self.state.pop("cart_diet", None)
        intro = self.t(
            f"Done — replaced {replaced_names} with {dish['name']} "
            f"instead of adding beside it. Updated order:",
            f"Ho gaya — {replaced_names} ki jagah {dish['name']} "
            f"kar diya, saath mein add nahi kiya. Updated order:",
        )
        return self.preview_and_ask(intro)

    def handle_cheaper_refinement(self, text: str) -> dict | None:
        """'sasta chahiye' / 'make it cheaper' with a cart: swap the most
        expensive item for a cheaper one so the total goes DOWN. Never
        add an item; if nothing cheaper exists, change nothing."""
        if not re.search(
            r"\b(sasta|sasti|cheaper|cheap|less expensive|price kam|kam price|"
            r"thoda kam|budget kam|mehenga hai|too expensive|expensive hai)\b",
            text,
        ):
            return None
        # "the cheaper one" answering a pending tradeoff is handled earlier.
        if "cheaper one" in text and self.state.get("pending_alternative"):
            return None
        cart = services.get_cart(self.user)
        if not cart["items"] and (
            self._has_order_signal(text)
            or re.search(r"\b(khana|lunch|dinner|breakfast|meal|food|veg)\b", text)
        ):
            # "sasta khana chahiye" / "cheap veg lunch" on an empty cart
            # is a fresh cheap order, not a refinement of nothing.
            return None
        if cart["items"] and (
            self.parse_specific_dish(text)
            or bool(generic_keywords_in(text))
        ):
            return None  # named dish: order flow, sorted cheap
        if not cart["items"]:
            return self.finish(
                self.t(
                    "Your cart is empty, so there's nothing to make cheaper. "
                    "Tell me a dish or a budget — like under ₹300 — and I'll "
                    "find something that fits.",
                    "Cart khaali hai, sasta karne ko kuch hai hi nahi. "
                    "Dish ya budget batao — jaise ₹300 ke andar — usi hisaab "
                    "se dhoondhta hun.",
                ),
                clarifying_question=True,
                suggestions=self.default_suggestions(),
            )
        old_total = cart["total"]
        # Effective diet: a cart the user just made veg/Jain stays that way.
        diet = self.state.get("cart_diet") or self.user.get("diet") or "nonveg"
        if diet == "nonveg" and all(i["veg_type"] == "veg" for i in cart["items"]):
            diet = "veg"
        # Most expensive line first; fall through to the next item only if
        # the priciest one has no cheaper substitute.
        for item in sorted(cart["items"], key=lambda i: -i["line_total"]):
            dish = self._find_replacement(
                item,
                diet,
                max_unit_price=item["unit_price"],
                must_lower_total_from=old_total,
            )
            if dish is None:
                continue
            self._replace_item(item, dish)
            new_total = services.get_cart(self.user)["total"]
            intro = self.t(
                f"Done — replaced {item['name']} ({_money(item['unit_price'])}) "
                f"with {dish['name']} ({_money(dish['price'])}). Total went "
                f"down from {_money(old_total)} to {_money(new_total)}. "
                f"Updated order:",
                f"Ho gaya — {item['name']} ({_money(item['unit_price'])}) "
                f"ki jagah {dish['name']} ({_money(dish['price'])}) kar diya. "
                f"Total {_money(old_total)} se kam hokar {_money(new_total)} "
                f"ho gaya. Updated order:",
            )
            return self.preview_and_ask(intro)
        return self.finish(
            self.t(
                f"Honestly, I couldn't find a cheaper safe replacement — your "
                f"cart is already at the low end, so I haven't changed "
                f"anything. Total stays {_money(old_total)}. Shall I place "
                f"this order, or try a different dish?",
                f"Sach bolun, isse sasta safe replacement nahi mila — "
                f"cart pehle se low end pe hai, toh kuch change nahi kiya. "
                f"Total {_money(old_total)} hi rahega. Order place karun ya "
                f"kuch aur try karein?",
            ),
            needs_confirmation=bool(self.state.get("pending_confirmation_id")),
            clarifying_question=True,
            suggestions=["Yes, place it", "Show other options", "Cancel"],
        )

    def _alternative_dishes(self, limit: int = 3) -> list[dict]:
        """Safe mains for 'show me something else': respects the
        remembered spicy mood, effective diet and negated food, and
        never repeats a dish already in the cart."""
        cart = services.get_cart(self.user)
        exclude = {i["dish_id"] for i in cart["items"]}
        pending = self.state.get("pending_alternative") or {}
        if pending.get("dish_id"):
            exclude.add(pending["dish_id"])
        spicy = bool(self.state.get("mood_spicy"))
        candidates = services.find_dishes(
            self.user,
            keywords=["spicy", "masala", "kadai", "schezwan"] if spicy else [],
            diet=self._effective_diet(),
            spice_min=3 if spicy else None,
            name_contains_any=MEAL_NAMES,
            exclude_dish_ids=exclude,
            limit=25,
        )
        negated = self.state.get("negated_food") or ""
        negated_tokens = [
            t for t in re.findall(r"[a-z]+", negated) if t in FOOD_TOKENS
        ]
        cart_bases = {
            re.sub(r"\s*\(.*\)\s*", "", i["name"]).lower() for i in cart["items"]
        }
        picked, seen_bases = [], set()
        for dish in candidates:
            base = re.sub(r"\s*\(.*\)\s*", "", dish["name"]).lower()
            if base in seen_bases or base in cart_bases:
                continue
            if any(token in base for token in negated_tokens):
                continue
            if any(n in base for n in DESSERT_NAMES):
                continue
            seen_bases.add(base)
            picked.append(dish)
            if len(picked) >= limit:
                break
        return picked

    def handle_swap(self, text: str) -> dict | None:
        """'dusra kuch dikhao' / 'change karo' / 'swap karo': replace the
        current item with a *different* dish. With a named dish/mood
        ('change karke dosa lao') that dish replaces it instead."""
        if not re.search(
            r"\b(swap|replace|instead|change it|change karo|change kar do|"
            r"change karke|badal do|badal ke|badal kar|badlo|dusra|doosra|"
            r"kuch aur dikhao|aur option|something else|ye nahi chahiye|ye nahi|"
            r"ye wala nahi|pasand nahi|different option|different dish)\b",
            text,
        ) or re.search(r"\b(dusra|doosra)\s+plate\b", text):
            return None
        cart = services.get_cart(self.user)
        if not cart["items"]:
            if self._has_order_signal(text):
                return None
            if not (self.state.get("negated_food")
                    or self.state.get("mood_spicy")):
                # No prior context: a bare "dusra" on a fresh empty
                # cart adds nothing and asks instead of guessing.
                return self.finish(
                    self.t(
                        "There's nothing in your cart to change yet. "
                        "What would you like to eat?",
                        "Cart mein change karne ko kuch hai hi nahi "
                        ". Kya khana hai?",
                    ),
                    clarifying_question=True,
                    suggestions=self.default_suggestions(),
                )
            # Empty cart with context is not a dead end: "toh kuch aur
            # dikhao" after removing paneer still wants a (spicy,
            # paneer-free) option.
            options = self._alternative_dishes(limit=1)
            if not options:
                return self.finish(
                    self.t(
                        "I couldn't find a safe alternative nearby. What "
                        "cuisine shall I try?",
                        "Paas mein safe alternative nahi mila. "
                        "Kaunsi cuisine try karun?",
                    ),
                    clarifying_question=True,
                    suggestions=self.default_suggestions(),
                )
            dish = options[0]
            self.tool(
                "add_to_cart",
                {"dish_id": dish["id"], "quantity": 1},
                lambda: services.add_to_cart(self.user, dish["id"], 1),
            )
            self.state["last_dish_id"] = dish["id"]
            self.state["last_restaurant_id"] = dish["restaurant_id"]
            negated = self.state.get("negated_food")
            intro = self.t(
                f"Here's another option"
                + (f" without {negated}" if negated else "")
                + f": {dish['name']}.",
                f"Ye raha dusra option"
                + (f", {negated} ke bina" if negated else "")
                + f": {dish['name']}.",
            )
            return self.preview_and_ask(intro)
        last = cart["items"][-1]
        # "swap the paneer for tofu": named-out, named-in. If the named-in
        # dish is not on the menu, say so and change nothing.
        swap_for = re.search(
            r"\b(?:swap|replace|change)\s+(?:the\s+)?([a-z ]+?)\s+(?:for|with|se)\s+([a-z ]+?)[.! ]*$",
            text,
        )
        if swap_for:
            out_target = swap_for.group(1).strip()
            in_target = swap_for.group(2).strip()
            if not self._known_food_target(in_target) or in_target in {
                "tofu", "quinoa bowl",
            }:
                return self.preview_and_ask(self.t(
                    f"Honestly, {in_target} isn't on the menu here, so I "
                    f"haven't changed or added anything. Updated order:",
                    f"Sach bolun, {in_target} menu mein nahi hai, toh "
                    f"kuch change ya add nahi kiya. Updated order:",
                ))
            out_items = [
                i for i in cart["items"] if self._item_matches(i, out_target)
            ] or [last]
            removed = ", ".join(i["name"] for i in out_items)
            self._clear_items(out_items)
            self.profile_note = (
                f"{self.profile_note} Swapped out {removed}."
            ).strip()
            return self.handle_order_request(in_target, keep_budget=True)
        cleaned = re.sub(
            r"\b(swap|replace|instead|change it to|change karo|change kar do|"
            r"change karke|badal do|badal ke|badal kar|badlo|dusra|doosra|"
            r"kuch aur dikhao|aur option dikhao|"
            r"something else|ye nahi chahiye|ye wala nahi|pasand nahi|"
            r"it for|with|karke|dikhao|show me|show)\b",
            " ",
            text,
        )
        if self._has_order_signal(cleaned):
            services.remove_cart_item(self.user, last["dish_id"])
            self.state.pop("pending_confirmation_id", None)
            return self.handle_order_request(cleaned, keep_budget=True)
        # Bare change: a genuinely different dish, and repeated "dusra"
        # cycles forward instead of bouncing back to the previous one.
        seen = set(self.state.get("swap_exclude") or [])
        dish = self._find_replacement(
            last, self._effective_diet(), exclude_extra=seen,
            exclude_same_base=True,
        )
        if dish is None and seen:
            dish = self._find_replacement(
                last, self._effective_diet(), exclude_same_base=True
            )
            seen = set()
        if dish is None:
            return self.finish(
                self.t(
                    f"Honestly, I couldn't find a different safe option "
                    f"nearby, so I haven't changed or added anything — "
                    f"{last['name']} stays. Shall I place this order?",
                    f"Sach bolun, paas mein doosra safe option nahi "
                    f"mila, toh kuch change ya add nahi kiya — "
                    f"{last['name']} hi rahega. Order place karun?",
                ),
                needs_confirmation=bool(self.state.get("pending_confirmation_id")),
                clarifying_question=True,
                suggestions=["Yes, place it", "Cancel"],
            )
        seen.add(last["dish_id"])
        self.state["swap_exclude"] = sorted(seen)[-10:]
        self._replace_item(last, dish)
        intro = self.t(
            f"Done — changed it. Replaced {last['name']} with "
            f"{dish['name']}. Updated order:",
            f"Ho gaya — change kar diya. {last['name']} ki jagah "
            f"{dish['name']}. Updated order:",
        )
        return self.preview_and_ask(intro)

    # -- misc intents ---------------------------------------------------------

    def handle_show_options(self, text: str) -> dict | None:
        """'Show other options' / 'No, show options' / 'Show restaurants'
        (all emitted as suggestion chips): list real alternatives
        instead of falling through to a guess or an off-topic decline.
        Picking a listed dish replaces the current main, never adds
        beside it."""
        if re.search(r"\b(show|dikhao)\b.*\brestaurants?\b", text) or text in {
            "restaurants", "restaurant list",
        }:
            result = self.tool(
                "search_restaurants",
                {"open_only": True, "limit": 5},
                lambda: services.search_restaurants(
                    self.user, {"open_only": True, "limit": 5}
                ),
            )
            restaurants = result["restaurants"]
            if not restaurants:
                return self.finish(
                    self.t(
                        f"No open restaurants in {self.user.get('city')} "
                        f"right now. Want me to look in another city?",
                        f"{self.user.get('city')} mein abhi koi restaurant "
                        f"open nahi hai.",
                    ),
                    clarifying_question=True,
                    suggestions=self.default_suggestions(),
                )
            names = ", ".join(
                f"{r['name']} ({r['cuisine']})" for r in restaurants
            )
            return self.finish(
                self.t(
                    f"Open near you in {self.user.get('city')}: {names}. "
                    f"Tap one and I'll pick a safe dish from there.",
                    f"{self.user.get('city')} mein open hain: {names}. "
                    f"Ek choose karo, wahan se safe dish dhoondh dunga.",
                ),
                clarifying_question=True,
                suggestions=[
                    f"Order from {r['name']}" for r in restaurants[:3]
                ],
            )
        if not re.search(
            r"\b(show other options|show options|other options|"
            r"aur options|options dikhao|no show options)\b",
            text,
        ):
            return None
        # The user declined the pending alternative; don't re-offer it.
        self.state.pop("pending_alternative", None)
        self.state.pop("pending_alternative_2", None)
        options = self._alternative_dishes(limit=3)
        if not options:
            return self.finish(
                self.t(
                    "I couldn't find other safe options nearby. Tell me "
                    "a cuisine and I'll keep looking.",
                    "Paas mein aur safe options nahi mile. Cuisine "
                    "batao, dhoondhta hun.",
                ),
                clarifying_question=True,
                suggestions=self.default_suggestions(),
            )
        self.state["pending_options"] = [d["id"] for d in options]
        listing = ", ".join(
            f"{re.sub(r'\\s*\\(.*\\)\\s*', '', d['name']).strip()} "
            f"({_money(d['price'])}, {d['restaurant_name']})"
            for d in options
        )
        return self.finish(
            self.t(
                f"Here are other safe options: {listing}. Tap one and "
                f"I'll swap it in.",
                f"Ye rahe dusre safe options: {listing}. Ek tap "
                f"karo, swap kar dunga.",
            ),
            clarifying_question=True,
            suggestions=[
                re.sub(r"\s*\(.*\)\s*", "", d["name"]).strip() for d in options
            ],
        )

    def handle_pending_option_pick(self, text: str) -> dict | None:
        """Tapping a dish name from 'show other options' swaps it in
        for the current main (or adds it on an empty cart)."""
        option_ids = self.state.get("pending_options") or []
        if not option_ids:
            return None
        specific = self.parse_specific_dish(text)
        if not specific or specific.lower() not in text:
            return None
        conn = db.connect()
        try:
            rows = {
                row["id"]: dict(row)
                for row in conn.execute(
                    "SELECT * FROM dishes WHERE id IN (%s)"
                    % ",".join("?" * len(option_ids)),
                    option_ids,
                ).fetchall()
            }
        finally:
            conn.close()
        picked = next(
            (
                rows[dish_id]
                for dish_id in option_ids
                if dish_id in rows
                and re.sub(r"\s*\(.*\)\s*", "", rows[dish_id]["name"])
                .strip()
                .lower()
                == specific.lower()
            ),
            None,
        )
        if picked is None:
            return None
        self.state.pop("pending_options", None)
        cart = services.get_cart(self.user)
        quantity = cart["items"][-1]["quantity"] if cart["items"] else 1
        if cart["items"]:
            self._clear_items(cart["items"])
        try:
            added = self.tool(
                "add_to_cart",
                {"dish_id": picked["id"], "quantity": quantity},
                lambda: services.add_to_cart(self.user, picked["id"], quantity),
            )
        except GuardrailError as exc:
            return self.finish(exc.message, refused=True)
        self.state["last_dish_id"] = picked["id"]
        intro = self.t(
            f"Done — swapped in {added['added']['name']}.",
            f"Ho gaya — {added['added']['name']} swap kar diya.",
        )
        return self.preview_and_ask(intro)

    def handle_track(self, text: str) -> dict:
        # Normalized text turned "ord-abc123" into "ord abc123".
        order_id_match = re.search(r"\bord\s+([a-z0-9]+)\b", text)
        order_id = f"ord-{order_id_match.group(1)}" if order_id_match else None
        try:
            order = self.tool(
                "track_order",
                {"order_id": order_id},
                lambda: services.get_order(self.user, order_id),
            )
        except ServiceError:
            return self.finish(
                self.t(
                    "You don't have any orders yet. Want me to find something tasty?",
                    "Abhi tak koi order nahi hai. Kuch tasty dhoondhun?",
                ),
                clarifying_question=True,
            )
        items = ", ".join(f"{i['quantity']} × {i['name']}" for i in order["items"])
        reply = self.t(
            f"Order {order['order_id']} ({items}) is {order['status_label'].lower()} — "
            f"placed at {order['created_at'][:16].replace('T', ' ')} UTC, ETA about "
            f"{order['eta_minutes']} minutes from placement, total {_money(order['total'])}.",
            f"Order {order['order_id']} ({items}) abhi {order['status_label'].lower()} hai — "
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
                    "Pehle kabhi order nahi kiya, toh 'usual' abhi bana nahi hai. "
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
            f"Tumhara usual cart mein wapas hai: {', '.join(added_names)}.",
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
                "Recommend kar deta hun — pehle mood batao: spicy ya light? "
                "Veg ya non-veg? Budget kuch hai?",
            ),
            clarifying_question=True,
            suggestions=self.default_suggestions(),
        )

    # -- entry point ----------------------------------------------------------

    def handle(self, message: str) -> dict:
        raw = (message or "").strip()
        text = normalize_input(raw)
        self.hinglish = any(marker in text for marker in HINGLISH_MARKERS)
        if self.hinglish:
            self.state["hinglish"] = True
        elif self.state.get("hinglish") and len(text.split()) <= 4:
            # Short follow-ups ("veg only") keep the conversation's language.
            self.hinglish = True
        if not text:
            return self.finish(
                self.t("Tell me what you're craving.", "Batao, kya khana hai?"),
                clarifying_question=True,
            )

        only_profile = self.apply_profile_statements(text, raw=raw)
        if only_profile:
            # With a cart, a profile change must reconcile the cart
            # (allergen/diet/city/budget), not leave it stale.
            return self.reconcile_profile_change()
        if self.profile_changes:
            self.remove_unsafe_for_new_order()

        # A pending clarifying question owns the next short answer:
        # "both" after "Make which one 2?" resolves it, never declines.
        result = self.handle_pending_clarification(text)
        if result:
            return result

        # Declining a pending alternative/tradeoff but keeping the cart
        # ("yahi rakho") is neither a confirm nor a cancel-everything.
        if self.state.get("pending_alternative") and re.search(
            r"\b(yahi rakho|yahi wala rakho|keep it|keep this|keep the cart|"
            r"cart waisa hi|original hi rakho)\b", text
        ):
            self.state.pop("pending_alternative", None)
            self.state.pop("pending_alternative_2", None)
            if services.get_cart(self.user)["items"]:
                return self.preview_and_ask(self.t(
                    "Done — keeping your cart as it is. Updated order:",
                    "Ho gaya — cart waisa hi rakha. Updated order:",
                ))
            return self.finish(
                self.t(
                    "Okay, nothing added. What would you like instead?",
                    "Theek hai, kuch add nahi kiya. Kya chahiye?",
                ),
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
            r"\b(cancel|band kar do|order cancel|order mat karo|"
            r"mat order karo|mat karo order|mat place karo|"
            r"ruk jao|rukjao)\b",
            text,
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
                    "order place karne se pehle confirmation hamesha lagega — "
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
                    "ye mere kitchen ke bahar hai — main sirf khana order "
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
        if self.state.get("pending_alternative_2"):
            # Budget-vs-speed tradeoff answers in either language:
            # "sasta wala" / "budget important hai" vs "speed wala" /
            # "jaldi wala" — not a fresh cheaper/faster refinement.
            if re.search(
                r"\b(cheaper|sasta|sasti|budget|kam price|price wala)\b", text
            ) and not self._has_order_signal(text):
                return self.accept_alternative()
            if re.search(
                r"\b(faster|fast|jaldi|speed|quick|eta)\b", text
            ) and not self._has_order_signal(text):
                self.state["pending_alternative"] = self.state.pop(
                    "pending_alternative_2"
                )
                return self.accept_alternative()
        if "cheaper one" in text and self.state.get("pending_alternative"):
            return self.accept_alternative()
        if "faster one" in text and self.state.get("pending_alternative_2"):
            self.state["pending_alternative"] = self.state.pop("pending_alternative_2")
            return self.accept_alternative()
        result = self.handle_show_options(text)
        if result:
            return result
        result = self.handle_pending_option_pick(text)
        if result:
            return result
        if re.search(
            r"\b(show|view|what is in|dikhao|batao)\b.*\bcart\b|"
            r"\bcart\b.*\b(dikhao|batao)\b|^(mera|my) cart$|^cart$",
            text,
        ) and not re.search(r"\b(clear|khaali|saaf)\b", text):
            cart = self.tool("view_cart", {}, lambda: services.get_cart(self.user))
            if not cart["items"]:
                return self.finish(
                    self.t("Your cart is empty. What are you craving?", "Cart khaali hai. Kya khana hai?"),
                    clarifying_question=True,
                )
            return self.preview_and_ask(self.t("Here's your cart.", "Ye raha tumhara cart."))
        if re.search(
            r"\bcart\b.*\b(clear|khaali|saaf)\b|"
            r"\b(clear|khaali|saaf)\b.*\bcart\b", text
        ):
            self.tool("clear_cart", {}, lambda: services.clear_cart(self.user))
            for key in ("pending_confirmation_id", "pending_alternative",
                        "pending_alternative_2", "stated_budget", "requires_extra",
                        "cart_diet", "mood_spicy", "swap_exclude",
                        "negated_food", "pending_options",
                        "pending_clarification"):
                self.state.pop(key, None)
            self.state["extra_stage"] = 0
            return self.finish(
                self.t("Cart cleared. Fresh start — what would you like?", "Cart clear ho gaya. Kya chahiye?"),
                clarifying_question=True,
            )

        # Constraint refinements edit the existing cart (replace, never
        # add) and must run before the order flow can add beside it.
        # Allergen/budget/ETA/relaxation first: they are hard constraints.
        for handler in (
            self.handle_allergen_refinement,
            self.handle_relaxation,
            self.handle_budget_refinement,
            self.handle_faster_refinement,
            self.handle_negation,
            self.handle_make_it_n,
            self.handle_narrowing,
            self.handle_unavailable_side,
            self.handle_diet_refinement,
            self.handle_bare_category,
            self.handle_cheaper_refinement,
            self.handle_mood_refinement,
            self.handle_swap,
            self.handle_add_another,
            self.handle_quantity_adjust,
            self.handle_remove,
        ):
            result = handler(text)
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

        # Vague requests: ask, don't guess. Fillers ("mujhe", "bhai",
        # "toh") must not defeat this — "mujhe bhook lagi hai" is just
        # as vague as "bhook lagi hai".
        vague_text = re.sub(
            r"^(?:(?:bhai|please|bro|mujhe|toh|bas|arre|arey|yaar|main|i)\s+)+",
            "",
            text,
        )
        vague = re.search(
            r"\b(something|anything|surprise me|am hungry|hungry|order food|"
            r"khana chahiye|kuch khana hai|bhook lagi|bhook hai|khana lao|"
            r"kuch accha|kuch bhi|kuch khana|pet bharna hai)\b",
            vague_text,
        ) or re.match(r"^(kuch|khana|food)\b", vague_text)
        has_signal = bool(
            self.parse_specific_dish(text)
            or bool(generic_keywords_in(text))
            or any(k in text for k in CUISINE_KEYWORDS)
            or re.search(r"\b(spicy|chatpata|chatpati|teekha|light|halka|healthy|dessert|sweet|meetha|jain|veg|nonveg|biryani|dosa|main course|starters?|sasta|sasti|cheap)\b", text)
            or self.parse_budget(text)
        )
        if vague and not has_signal:
            return self.finish(
                self.t(
                    "I don't want to guess and get it wrong — what mood are you in? "
                    "Spicy or light? Veg or non-veg? And is there a budget, like under ₹300?",
                    "Guess karke galat nahi karna — mood batao: spicy ya light? "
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
                r"khana|chahiye|order|dessert|meetha|cuisine|restaurant|menu|"
                r"main course|main dish)\b",
                text,
            )
        )
        if not food_signal:
            return self.finish(
                self.t(
                    "I only do food ordering, and I don't want to guess — "
                    "what would you like to eat? A dish, a cuisine, or just "
                    "a mood like spicy or light?",
                    "main sirf khana order karta hun aur guess nahi "
                    "karunga — kya khana hai? Dish, cuisine ya mood batao, "
                    "spicy ya light?",
                ),
                clarifying_question=True,
                suggestions=self.default_suggestions(),
            )
        return self.handle_order_request(text)


def chat(user: dict, message: str) -> dict:
    return GenieAgent(user).handle(message)
