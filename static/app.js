"use strict";
/* Twiggy Genie frontend: auth, streaming Genie chat with tool trace,
   live cart, profile, restaurant browsing, order tracking (SSE), voice. */

const state = {
  token: localStorage.getItem("twiggy_token") || null,
  profile: null,
  cart: null,
  preview: null,
  orders: [],
  authMode: "login",
  orderStreamAbort: null,
};

const $ = (id) => document.getElementById(id);
const money = (v) => "₹" + Math.round(Number(v || 0));
const esc = (s) =>
  String(s ?? "").replace(/[&<>"']/g, (c) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  }[c]));

async function api(path, options = {}) {
  const headers = { "Content-Type": "application/json", ...(options.headers || {}) };
  if (state.token) headers.Authorization = "Bearer " + state.token;
  const response = await fetch(path, { ...options, headers });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    const error = new Error(data.error || data.message || `Request failed (${response.status})`);
    error.data = data;
    error.status = response.status;
    // Session died mid-use (e.g. server restart): back to login cleanly
    // instead of leaving silently dead controls on screen.
    if (response.status === 401 && state.token && !path.startsWith("/api/auth/")) {
      state.token = null;
      state.profile = null;
      localStorage.removeItem("twiggy_token");
      showAuth();
      toast("Session expire ho gaya — log in again, khana wait kar raha hai.", "error");
    }
    throw error;
  }
  return data;
}


/* ---------------- app shell: views, drawer, toasts ---------------- */
function switchView(view) {
  if (!["genie", "restaurants", "orders", "cart"].includes(view)) view = "genie";
  document.body.dataset.view = view;
  const section = view === "cart" ? "genie" : view;
  ["genie", "restaurants", "orders"].forEach((name) => {
    $("view-" + name).hidden = name !== section;
  });
  document.querySelectorAll("[data-view-btn]").forEach((btn) => {
    const isActive = btn.dataset.viewBtn === view;
    btn.classList.toggle("active", isActive);
    if (btn.classList.contains("nav-btn") || btn.classList.contains("mobile-btn")) {
      if (isActive) btn.setAttribute("aria-current", "page");
      else btn.removeAttribute("aria-current");
    }
  });
  if (view === "orders") refreshOrders();
  window.scrollTo({ top: 0, behavior: "smooth" });
}
document.querySelectorAll("[data-view-btn]").forEach((btn) => {
  btn.addEventListener("click", (event) => {
    event.preventDefault();
    switchView(btn.dataset.viewBtn);
  });
});

function toast(message, kind = "") {
  const box = $("toasts");
  const el = document.createElement("div");
  el.className = "toast" + (kind ? " toast-" + kind : "");
  el.textContent = message;
  box.appendChild(el);
  setTimeout(() => el.remove(), 5200);
}

/* Order-placed celebration: vanilla DOM, auto-dismiss, reduced-motion safe. */
function celebrateOrder(order) {
  try {
    if (document.querySelector(".celebration")) return;
    const reduced = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    const overlay = document.createElement("div");
    overlay.className = "celebration";
    overlay.setAttribute("role", "dialog");
    overlay.setAttribute("aria-label", "Order placed");
    const total = order && order.total ? ` · ${money(order.total)}` : "";
    const eta = order && order.eta_minutes ? `Lagbhag ${order.eta_minutes} minute mein aa jayega.` : "Kitchen ko bol diya hai.";
    overlay.innerHTML =
      `<div class="celebration-card"><div class="big">🎉🍽️</div>` +
      `<h2>Order place ho gaya!</h2><p class="muted">${eta}${total}</p>` +
      `<button class="btn btn-primary" type="button">Track karte hain</button></div>`;
    if (!reduced) {
      const emojis = ["🍕", "🍔", "🌮", "🍜", "🧁", "🎉", "✨"];
      for (let i = 0; i < 22; i += 1) {
        const piece = document.createElement("span");
        piece.className = "confetti";
        piece.textContent = emojis[i % emojis.length];
        piece.style.left = `${Math.random() * 100}vw`;
        piece.style.animationDuration = `${1.8 + Math.random() * 1.6}s`;
        piece.style.animationDelay = `${Math.random() * 0.5}s`;
        overlay.appendChild(piece);
      }
    }
    const dismiss = () => overlay.remove();
    overlay.addEventListener("click", dismiss);
    document.body.appendChild(overlay);
    setTimeout(dismiss, reduced ? 2600 : 4200);
  } catch { /* celebration must never break ordering */ }
}

let lastFocused = null;
function openProfile() {
  lastFocused = document.activeElement;
  $("profile-drawer").hidden = false;
  $("drawer-overlay").hidden = false;
  $("profile-name").focus();
}
function closeProfile() {
  if ($("profile-drawer").hidden) return;
  $("profile-drawer").hidden = true;
  $("drawer-overlay").hidden = true;
  if (lastFocused && document.contains(lastFocused)) lastFocused.focus();
}
function closeMenu() {
  if ($("menu-panel").hidden) return;
  $("menu-panel").hidden = true;
  $("menu-overlay").hidden = true;
  if (lastFocused && document.contains(lastFocused)) lastFocused.focus();
}
/* Keep Tab inside whichever dialog is open (both claim aria-modal). */
document.addEventListener("keydown", (event) => {
  if (event.key !== "Tab") return;
  const dialog = !$("profile-drawer").hidden
    ? $("profile-drawer")
    : !$("menu-panel").hidden
      ? $("menu-panel")
      : null;
  if (!dialog) return;
  const focusable = [...dialog.querySelectorAll(
    "button, input, select, [tabindex]:not([tabindex='-1'])"
  )].filter((el) => !el.disabled && el.offsetParent !== null);
  if (!focusable.length) return;
  const first = focusable[0];
  const last = focusable[focusable.length - 1];
  if (event.shiftKey && document.activeElement === first) {
    event.preventDefault();
    last.focus();
  } else if (!event.shiftKey && document.activeElement === last) {
    event.preventDefault();
    first.focus();
  }
});
$("user-chip").addEventListener("click", openProfile);
$("mobile-profile-btn").addEventListener("click", openProfile);
$("profile-close").addEventListener("click", closeProfile);
$("drawer-overlay").addEventListener("click", closeProfile);
$("menu-overlay").addEventListener("click", closeMenu);
document.addEventListener("keydown", (event) => {
  if (event.key === "Escape") { closeProfile(); closeMenu(); }
});

/* ---------------- health ---------------- */
async function checkHealth(attempt = 0) {
  try {
    const health = await fetch("/health").then((r) => {
      if (!r.ok) throw new Error("health " + r.status);
      return r.json();
    });
    const pill = $("health-pill");
    pill.textContent = `● live · ${health.restaurants} restaurants · ${health.dishes} dishes`;
    pill.classList.add("pill-ok");
    $("mcp-endpoint").textContent = window.location.origin + "/mcp";
    $("mcp-endpoint-footer").textContent = window.location.origin + "/mcp";
  } catch {
    // Free-tier cold starts can fail the first probe; retry before
    // declaring the service unreachable.
    if (attempt < 2) {
      $("health-pill").textContent = "waking the server…";
      setTimeout(() => checkHealth(attempt + 1), 4000);
    } else {
      $("health-pill").textContent = "service unreachable";
    }
  }
}

/* ---------------- auth ---------------- */
function setAuthMode(mode) {
  state.authMode = mode;
  $("tab-login").classList.toggle("active", mode === "login");
  $("tab-signup").classList.toggle("active", mode === "signup");
  $("tab-login").setAttribute("aria-selected", String(mode === "login"));
  $("tab-signup").setAttribute("aria-selected", String(mode === "signup"));
  $("name-field").hidden = mode === "login";
  $("signup-fields").hidden = mode === "login";
  $("auth-submit").textContent = mode === "login" ? "Log in" : "Create account";
  $("auth-error").hidden = true;
}

function applyProfile(profile) {
  if (!profile) return;
  state.profile = profile;
  const chip = $("user-chip");
  chip.hidden = false;
  chip.textContent = `${profile.name || profile.email} · ${profile.city}`;
  fillProfileForm(profile);
}

async function refreshProfile() {
  try {
    const data = await api("/api/profile");
    applyProfile(data.profile || data);
  } catch { /* keep last known profile */ }
}

function dietSuggestions() {
  const diet = (state.profile && state.profile.diet) || "nonveg";
  if (["veg", "jain", "eggetarian"].includes(diet)) {
    return ["Something spicy under 300", "Paneer biryani", "A light veg lunch", "Bhai, khana chahiye"];
  }
  return ["Something spicy under 300", "Chicken biryani for two", "A light lunch", "Bhai, khana chahiye"];
}

async function onAuthed(data) {
  state.token = data.token;
  state.profile = data.profile;
  localStorage.setItem("twiggy_token", data.token);
  $("auth-panel").hidden = true;
  $("app").hidden = false;
  $("mobile-nav").hidden = false;
  $("cart-btn").hidden = false;
  $("logout-btn").hidden = false;
  switchView(new URLSearchParams(window.location.search).get("view") || "genie");
  const chip = $("user-chip");
  chip.hidden = false;
  chip.textContent = `${data.profile.name || data.profile.email} · ${data.profile.city}`;
  fillProfileForm(data.profile);
  const [, orders] = await Promise.all([refreshCart(), refreshOrders(), browseRestaurants()]);
  const allergens = data.profile.allergens || [];
  // Preference memory, made visible: if there is a past order, name the
  // usual up front and offer it as a one-tap suggestion.
  const usual = orders && orders.length && orders[0].items.length ? orders[0].items[0] : null;
  addMessage(
    "genie",
    `Hi ${data.profile.name || "there"}! I'm Genie. Your profile says ${data.profile.diet}` +
      (allergens.length ? ` with allergens: ${allergens.join(", ")}. ` : ". ") +
      (usual
        ? `Your usual is ${usual.name} — say "order the usual again" and I'll set it up. `
        : "") +
      "Tell me a dish, a cuisine, or just a mood — I'll find something safe and " +
      "always confirm before placing an order. Bolo, aaj kya khaana hai?"
  );
  setSuggestions(usual ? ["Order the usual again", ...dietSuggestions()] : dietSuggestions());
  // Resume live tracking for an in-progress order after a reload.
  if (orders && orders.length && orders[0].status !== "delivered") {
    watchOrder(orders[0].order_id);
  }
}

function showAuth() {
  // Clear the previous user's UI so nothing leaks into the next login.
  state.cart = null;
  state.preview = null;
  $("messages").innerHTML = "";
  setSuggestions([]);
  renderCart(null);
  $("orders-body").innerHTML = "";
  $("tracking-mini").innerHTML = "";
  $("auth-panel").hidden = false;
  $("app").hidden = true;
  $("mobile-nav").hidden = true;
  $("cart-btn").hidden = true;
  $("logout-btn").hidden = true;
  $("user-chip").hidden = true;
  closeProfile();
  closeMenu();
}

$("tab-login").addEventListener("click", () => setAuthMode("login"));
$("tab-signup").addEventListener("click", () => setAuthMode("signup"));
$("demo-btn").addEventListener("click", async () => {
  const btn = $("demo-btn");
  if (btn.disabled) return;
  btn.disabled = true;
  const label = btn.textContent;
  btn.textContent = "Waking the server…";
  try {
    await onAuthed(await api("/api/auth/demo", { method: "POST", body: "{}" }));
  } catch (err) {
    showAuthError(err.message);
  } finally {
    btn.disabled = false;
    btn.textContent = label;
  }
});
function doLogout() {
  state.token = null;
  state.profile = null;
  state.orders = [];
  localStorage.removeItem("twiggy_token");
  if (state.orderStreamAbort) state.orderStreamAbort.abort();
  if ("speechSynthesis" in window) {
    try { window.speechSynthesis.cancel(); } catch { /* no TTS */ }
  }
  showAuth();
}
$("logout-btn").addEventListener("click", doLogout);
$("drawer-logout-btn").addEventListener("click", doLogout);
function showAuthError(message) {
  const el = $("auth-error");
  el.textContent = message;
  el.hidden = false;
}
$("auth-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const payload = {
    email: $("auth-email").value.trim(),
    password: $("auth-password").value,
  };
  let path = "/api/auth/login";
  if (state.authMode === "signup") {
    path = "/api/auth/signup";
    payload.name = $("auth-name").value.trim();
    payload.city = $("auth-city").value;
    payload.diet = $("auth-diet").value;
    payload.allergens = $("auth-allergens").value.split(",").map((s) => s.trim()).filter(Boolean);
    payload.budget = $("auth-budget").value ? Number($("auth-budget").value) : null;
    payload.address = $("auth-address").value.trim();
  }
  const submit = $("auth-submit");
  if (submit.disabled) return;
  submit.disabled = true;
  try {
    await onAuthed(await api(path, { method: "POST", body: JSON.stringify(payload) }));
  } catch (err) {
    showAuthError(err.message);
  } finally {
    submit.disabled = false;
  }
});

/* ---------------- profile ---------------- */
function fillProfileForm(profile) {
  $("profile-name").value = profile.name || "";
  $("profile-address").value = profile.address || "";
  $("profile-city").value = profile.city || "Pune";
  $("profile-diet").value = profile.diet || "nonveg";
  $("profile-allergens").value = (profile.allergens || []).join(", ");
  $("profile-budget").value = profile.budget ?? "";
}
$("profile-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const payload = {
    name: $("profile-name").value.trim(),
    address: $("profile-address").value.trim(),
    city: $("profile-city").value,
    diet: $("profile-diet").value,
    allergens: $("profile-allergens").value.split(",").map((s) => s.trim()).filter(Boolean),
    budget: $("profile-budget").value ? Number($("profile-budget").value) : null,
  };
  try {
    const data = await api("/api/profile", { method: "PUT", body: JSON.stringify(payload) });
    state.profile = data.profile;
    $("profile-note").textContent = "Saved. Guardrails now use this profile everywhere — web, chat and MCP.";
    toast("Profile saved. Guardrails now use it everywhere.", "success");
    $("user-chip").textContent = `${data.profile.name || data.profile.email} · ${data.profile.city}`;
    await refreshCart();
  } catch (err) {
    $("profile-note").textContent = err.message;
  }
});

/* ---------------- chat ---------------- */
function addMessage(role, text, trace) {
  const wrap = $("messages");
  const div = document.createElement("div");
  div.className = "msg msg-" + role;
  div.textContent = text;
  if (trace && trace.length) {
    const details = document.createElement("details");
    details.className = "trace";
    const items = trace
      .map((entry) => {
        const args = Object.keys(entry.arguments || {}).length
          ? ` <code>${esc(JSON.stringify(entry.arguments))}</code>`
          : "";
        const outcome = entry.error
          ? ` → <strong>refused:</strong> ${esc(entry.error)}`
          : entry.result && entry.result.message
            ? ` → ${esc(entry.result.message)}`
            : "";
        return `<li><code>${esc(entry.tool)}</code>${args}${outcome}</li>`;
      })
      .join("");
    details.innerHTML = `<summary>Tool calls (${trace.length})</summary><ul>${items}</ul>`;
    div.appendChild(details);
  }
  wrap.appendChild(div);
  wrap.scrollTop = wrap.scrollHeight;
  return div;
}

function setSuggestions(suggestions) {
  const box = $("suggestions");
  box.innerHTML = "";
  (suggestions || []).forEach((text) => {
    const chip = document.createElement("button");
    chip.className = "chip";
    chip.type = "button";
    chip.textContent = text;
    chip.addEventListener("click", () => sendChat(text));
    box.appendChild(chip);
  });
}

/* ---------------- speak replies (TTS) ----------------
   Clean the reply into something a human would say, pick a voice that
   matches the reply's language (Hinglish -> hi-IN, else en-IN), and
   queue it sentence by sentence so it sounds like talking, not like a
   narrator reading punctuation aloud. */
let cachedVoices = [];
function loadVoices() {
  try {
    cachedVoices = window.speechSynthesis.getVoices() || [];
  } catch { cachedVoices = []; }
  return cachedVoices;
}
if ("speechSynthesis" in window) {
  loadVoices(); // often empty on first call; voiceschanged fills it in
  if (typeof window.speechSynthesis.addEventListener === "function") {
    window.speechSynthesis.addEventListener("voiceschanged", loadVoices);
  } else {
    window.speechSynthesis.onvoiceschanged = loadVoices;
  }
  const speakToggle = $("speak-toggle");
  if (speakToggle) {
    speakToggle.addEventListener("change", () => {
      if (!speakToggle.checked) {
        try { window.speechSynthesis.cancel(); } catch { /* no TTS */ }
      }
    });
  }
}

function cleanForSpeech(text) {
  let out = String(text ?? "");
  out = out
    .replace(/!\[([^\]]*)\]\([^)]*\)/g, "$1") // markdown image -> alt text
    .replace(/\[([^\]]+)\]\([^)]*\)/g, "$1") // markdown link -> link text
    .replace(/https?:\/\/\S+/gi, " ") // URLs are not speakable
    .replace(/\border\s+ord[-_ ]?[a-z0-9]{4,}\b/gi, "your order")
    .replace(/\bord[-_ ]?[a-z0-9]{4,}\b/gi, "your order") // ord-xxxx ids
    .replace(/~(\d)/g, "about $1")
    .replace(/(\d)\s*\/\s*(\d)/g, "$1 out of $2") // spice 3/5
    .replace(/₹\s*(\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?/g, "$1 rupees")
    .replace(/₹/g, " rupees ")
    .replace(/(\d)\s*[×✕]\s*(\d+)/g, "$1, quantity $2") // 2 × 3 style
    .replace(/\s*[×✕]\s*(\d+)/g, ", quantity $1") // Paneer × 2
    .replace(/(\d+)\s*[×✕]\s*(?=[A-Za-z])/g, "$1 ") // 1 × Butter Chicken
    .replace(/[×✕]/g, " quantity ")
    .replace(/\s*=\s*/g, " is ") // totals: taxes 14 = 340 rupees
    .replace(/(\d+(?:\.\d+)?)\s*%/g, "$1 percent")
    .replace(/(\d)\s*min\b/gi, "$1 minutes")
    .replace(/\bETA\b/g, "estimated time")
    .replace(/(\d)\.(\d)/g, "$1 point $2") // 4.5 rating, not a full stop
    .replace(/(\d)\.(\d)/g, "$1 point $2")
    .replace(/≥/g, " at least ")
    .replace(/≤/g, " at most ")
    .replace(/[*_`#>|~^=<>\\]/g, " ") // markdown / symbol noise
    .replace(/^\s*[-+•]\s+/gm, "") // bullet markers
    .replace(/[\u{1F000}-\u{1FAFF}\u{2600}-\u{27BF}\uFE0F\u200D]/gu, " ") // emoji
    .replace(/[:;]-?[)DP(]/g, ". ") // emoticons like :( :) end the sentence
    .replace(/[([{]/g, ", ") // brackets become a natural pause, content kept
    .replace(/[)\]}]/g, ", ")
    .replace(/\s*[—–]\s*/g, ", ") // em/en dashes
    .replace(/\s+-\s+/g, ", ")
    .replace(/_/g, " ")
    .replace(/\s*\/\s*/g, ", ") // veg/non-veg, and/or
    .replace(/&/g, " and ")
    .replace(/\+/g, " plus ")
    .replace(/["“”‘’]/g, "")
    .replace(/\.{3,}|…/g, ". ")
    .replace(/\s+/g, " ")
    .replace(/\s+([,.!?;:])/g, "$1")
    .replace(/([,;:])(\s*[,;:])+/g, "$1")
    .replace(/,\s*([.!?])/g, "$1")
    .replace(/\.\s*\./g, ".")
    .replace(/^[\s,;:]+/, "")
    .trim()
    .replace(/(^|[.!?]\s+)([a-z])/g, (m, pre, ch) => pre + ch.toUpperCase());
  return out;
}

/* Hinglish replies deserve a Hindi voice; English ones an Indian
   English voice. Strong Hinglish words count double so one "bhai"
   is enough, while stray weak words need company. */
function detectSpeechLang(text) {
  const raw = String(text ?? "");
  if (/[\u0900-\u097F]/.test(raw)) return "hi-IN"; // Devanagari
  const strong = new Set([
    "bhai", "chahiye", "khana", "khaana", "khaali", "arre", "matlab",
    "nahi", "nahin", "haan", "rakho", "dikhao", "batao", "bolo", "karein",
    "karo", "sasta", "mehenga", "bhook", "pet", "intezaar", "gadbad",
    "milega", "hoga", "raha", "rahi", "gaya", "gayi", "aaj", "abhi",
    "kuch", "thoda", "bahut", "toh", "bhi", "aur", "yaar", "bas",
    "dun", "doon", "karun", "jayega", "aayega", "logon", "wala", "wali",
  ]);
  const weak = new Set([
    "hai", "hain", "kya", "kar", "mein", "ka", "ki", "ke", "ko", "se",
    "aur", "ya", "ho", "tha", "thi", "ge", "ga", "gi", "na", "mat",
  ]);
  let score = 0;
  raw.toLowerCase().replace(/[^a-z\s]/g, " ").split(/\s+/).forEach((word) => {
    if (strong.has(word)) score += 2;
    else if (weak.has(word)) score += 1;
  });
  return score >= 2 ? "hi-IN" : "en-IN";
}

function pickVoice(lang) {
  const voices = cachedVoices.length ? cachedVoices : loadVoices();
  if (!voices.length) return null;
  const norm = (v) => String(v.lang || "").toLowerCase().replace(/_/g, "-");
  const score = (voice) => {
    const voiceLang = norm(voice);
    let points = 0;
    if (voiceLang === lang.toLowerCase()) points += 100;
    else if (voiceLang.startsWith(lang.slice(0, 2))) points += 60;
    else if (voiceLang.startsWith("en-in")) points += 40; // Indian English fallback
    else if (voiceLang.startsWith("en")) points += 20;
    if (/india|indian|hindi/i.test(voice.name || "")) points += 15;
    if (/google|microsoft|natural|neural|premium|enhanced/i.test(voice.name || "")) points += 8;
    if (voice.default) points += 1;
    return points;
  };
  const best = [...voices].sort((a, b) => score(b) - score(a))[0];
  return score(best) > 0 ? best : null;
}

function speak(text) {
  const toggle = $("speak-toggle");
  if (!toggle || !toggle.checked || !("speechSynthesis" in window)) return;
  try {
    const cleaned = cleanForSpeech(text);
    if (!cleaned) return;
    const lang = detectSpeechLang(text);
    const voice = pickVoice(lang);
    window.speechSynthesis.cancel(); // never talk over the last reply
    // Sentence chunks keep prosody natural and dodge Chrome's habit of
    // cutting off very long utterances; over-long sentences split on
    // commas too.
    const sentences = cleaned.match(/[^.!?]+[.!?]+|[^.!?]+$/g) || [cleaned];
    const chunks = [];
    sentences.forEach((sentence) => {
      let rest = sentence.trim();
      while (rest.length > 180) {
        const cut = rest.lastIndexOf(",", 180);
        if (cut < 60) break;
        chunks.push(rest.slice(0, cut + 1).trim());
        rest = rest.slice(cut + 1).trim();
      }
      if (rest) chunks.push(rest);
    });
    chunks.forEach((chunk) => {
      const utterance = new SpeechSynthesisUtterance(chunk);
      if (voice) utterance.voice = voice;
      utterance.lang = (voice && voice.lang) || lang;
      utterance.rate = lang === "hi-IN" ? 0.98 : 1.0;
      utterance.pitch = 1.02;
      window.speechSynthesis.speak(utterance);
    });
  } catch { /* TTS is a bonus; never break the chat over it */ }
}

/* Parse an SSE stream from a fetch response body. */
async function readSse(response, handlers) {
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true }).replace(/\r\n/g, "\n");
    let boundary;
    while ((boundary = buffer.indexOf("\n\n")) >= 0) {
      const block = buffer.slice(0, boundary);
      buffer = buffer.slice(boundary + 2);
      let event = "message";
      let data = "";
      block.split("\n").forEach((line) => {
        if (line.startsWith("event:")) event = line.slice(6).trim();
        if (line.startsWith("data:")) data += line.slice(5).trim();
      });
      if (data && handlers[event]) {
        try { handlers[event](JSON.parse(data)); } catch { /* heartbeat */ }
      }
    }
  }
}

let chatBusy = false;
async function sendChat(message) {
  const text = (message || "").trim();
  if (!text || chatBusy) return;
  chatBusy = true;
  $("chat-send").disabled = true;
  addMessage("user", text);
  $("chat-input").value = "";
  setSuggestions([]);
  const bubble = addMessage("genie", "Genie soch raha hai…");
  bubble.classList.add("msg-typing");
  const trace = [];
  let reply = "";
  let sawEvent = false;
  let sawDone = false;
  try {
    const response = await fetch("/api/genie/chat/stream", {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        Authorization: "Bearer " + state.token,
      },
      body: JSON.stringify({ message: text }),
    });
    if (!response.ok) throw new Error("Chat request failed (" + response.status + ")");
    await readSse(response, {
      tool_call: (data) => { sawEvent = true; trace.push({ tool: data.tool, arguments: data.arguments }); },
      tool_result: (data) => {
        const entry = [...trace].reverse().find((t) => t.tool === data.tool && !t.result && !t.error);
        if (entry) {
          if (data.error) entry.error = data.error;
          else entry.result = data.result;
        }
      },
      cart_update: (cart) => { sawEvent = true; renderCart(cart); },
      order_update: () => refreshOrders(),
      text: (data) => {
        sawEvent = true;
        reply += data.chunk;
        bubble.textContent = reply;
        $("messages").scrollTop = $("messages").scrollHeight;
      },
      done: (data) => {
        sawEvent = true;
        sawDone = true;
        reply = data.reply;
        state.preview = data.preview;
        renderCart(data.cart);
        setSuggestions(data.suggestions);
        if (data.profile) applyProfile(data.profile);
        refreshProfile();
        if (data.order) { refreshOrders(); watchOrder(data.order.order_id); celebrateOrder(data.order); }
      },
    });
    if (!sawDone) throw new Error("stream ended early");
  } catch (err) {
    if (sawEvent) {
      // The server already acted on this message; re-sending it would
      // execute the same action twice. Show the error, resync the cart.
      reply = reply || "Arre, connection beech mein drop ho gaya — ghabrao mat, your cart is up to date on the right. Please check before repeating that.";
      refreshCart();
      bubble.remove();
      addMessage("genie", reply, trace);
      speak(reply);
      chatBusy = false;
      $("chat-send").disabled = false;
      return;
    }
    // No events received: safe to fall back to the non-streaming endpoint.
    try {
      const data = await api("/api/genie/chat", {
        method: "POST",
        body: JSON.stringify({ message: text }),
      });
      reply = data.reply;
      trace.push(...(data.trace || []));
      state.preview = data.preview;
      renderCart(data.cart);
      setSuggestions(data.suggestions);
      if (data.profile) applyProfile(data.profile);
      refreshProfile();
      if (data.order) { refreshOrders(); celebrateOrder(data.order); }
    } catch (fallbackErr) {
      reply = "Arre, kuch gadbad ho gayi — " + fallbackErr.message + ". Ek baar phir try karo?";
    }
  }
  bubble.remove();
  addMessage("genie", reply, trace);
  speak(reply);
  chatBusy = false;
  $("chat-send").disabled = false;
}

$("chat-form").addEventListener("submit", (event) => {
  event.preventDefault();
  sendChat($("chat-input").value);
});

/* Voice input (Web Speech API, graceful fallback).
   Chrome's speech service is a network service, so a transient
   "network" error gets one automatic retry before we fall back to
   typing. Tapping the mic again stops listening. Every failure path
   ends with the button reset and focus in the text box, so voice can
   never leave the chat stuck. */
let voiceListening = false;
let activeRecognition = null;
$("voice-btn").addEventListener("click", async () => {
  const Recognition = window.SpeechRecognition || window.webkitSpeechRecognition;
  const note = $("voice-note");
  const btn = $("voice-btn");
  const input = $("chat-input");
  if (voiceListening) {
    // Second tap = stop. onend does the cleanup.
    if (activeRecognition) {
      try { activeRecognition.stop(); } catch { /* already stopped */ }
    }
    return;
  }
  if (!Recognition) {
    note.hidden = false;
    note.textContent =
      "Voice input isn't supported in this browser (Chrome works best) — typing works great too, bolo likh ke.";
    input.focus();
    return;
  }
  // Ask for mic permission up front so a blocked mic shows a clear,
  // actionable error instead of a generic recognition failure.
  if (navigator.mediaDevices && navigator.mediaDevices.getUserMedia) {
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      stream.getTracks().forEach((track) => track.stop());
    } catch (err) {
      note.hidden = false;
      note.textContent =
        err && err.name === "NotFoundError"
          ? "No microphone found — connect one, or type your order."
          : "Microphone is blocked. Allow mic access for this site in your browser's site settings, then tap the mic again.";
      input.focus();
      return;
    }
  }
  voiceListening = true;
  btn.classList.add("listening");
  btn.setAttribute("aria-pressed", "true");
  btn.setAttribute("aria-label", "Stop voice input");
  const finish = () => {
    voiceListening = false;
    activeRecognition = null;
    btn.classList.remove("listening");
    btn.removeAttribute("aria-pressed");
    btn.setAttribute("aria-label", "Voice input");
  };
  let session = 0;
  const listen = (lang, attempt) => {
    const mySession = ++session;
    const recognition = new Recognition();
    activeRecognition = recognition;
    recognition.lang = lang;
    recognition.continuous = false;
    recognition.interimResults = true;
    recognition.maxAlternatives = 1;
    let sent = false;
    let settled = false;
    note.hidden = false;
    note.textContent = attempt === "network-retry"
      ? "Speech service hiccup — ek baar phir try kar raha hoon, speak now."
      : "Listening… speak now. (English ya Hinglish, dono chalega.)";
    recognition.onresult = (event) => {
      let interim = "";
      let final = "";
      for (let i = event.resultIndex; i < event.results.length; i += 1) {
        const result = event.results[i];
        if (result.isFinal) final += result[0].transcript;
        else interim += result[0].transcript;
      }
      const heard = (final || interim).trim();
      if (heard) {
        input.value = heard;
        note.textContent = "Heard: " + heard;
      }
      if (final.trim() && !sent) {
        sent = true;
        settled = true;
        note.hidden = true;
        finish();
        sendChat(final.trim());
      }
    };
    recognition.onerror = (event) => {
      const code = event && event.error;
      if (code === "aborted") return; // user/system stopped it; onend cleans up
      if (code === "no-speech" && attempt === "first") {
        settled = true;
        listen("hi-IN", "hindi-retry"); // one automatic retry in Hindi
        return;
      }
      if (code === "network" && attempt !== "network-retry") {
        // Chrome's recogniser needs its network speech service; one
        // short-delay retry rides out transient failures.
        settled = true;
        note.hidden = false;
        note.textContent = "Speech service hiccup — retrying once…";
        setTimeout(() => {
          if (voiceListening && mySession === session) listen(lang, "network-retry");
        }, 700);
        return;
      }
      settled = true;
      note.hidden = false;
      note.textContent =
        code === "not-allowed" || code === "service-not-allowed"
          ? "Microphone is blocked. Allow mic access for this site in your browser's site settings, then tap the mic again."
          : code === "no-speech"
            ? "Couldn't hear anything — speak a bit closer to the mic and try again."
            : code === "network"
              ? "Speech service is unreachable right now (it needs Chrome's network service) — type your order instead, Genie samajh jayega."
              : code === "audio-capture"
                ? "No microphone found — connect one, or type your order."
                : "Couldn't hear that — please try again or type.";
      finish();
      input.focus();
    };
    recognition.onend = () => {
      if (mySession !== session) return; // a retry session took over
      if (settled) return; // sent, final error, or a retry is pending
      if (note.textContent.startsWith("Listening")) note.hidden = true;
      finish();
    };
    try {
      recognition.start();
    } catch {
      note.hidden = false;
      note.textContent = "Couldn't start voice input — please try again or type.";
      finish();
      input.focus();
    }
  };
  listen("en-IN", "first");
});

/* ---------------- cart ---------------- */
async function refreshCart() {
  try {
    const data = await api("/api/cart");
    renderCart(data.cart || data);
  } catch { /* not logged in yet */ }
}

let lastCartTotal = null;
function renderCart(cart) {
  state.cart = cart;
  const newTotal = cart && cart.items && cart.items.length ? cart.total : 0;
  if (lastCartTotal !== null && newTotal !== lastCartTotal && newTotal > 0) {
    const card = document.querySelector(".rail .card");
    if (card) {
      card.classList.remove("cart-pulse");
      void card.offsetWidth;
      card.classList.add("cart-pulse");
    }
  }
  lastCartTotal = newTotal;
  const count = cart && cart.items ? cart.items.reduce((n, i) => n + i.quantity, 0) : 0;
  ["cart-badge", "cart-badge-mobile"].forEach((id) => {
    const badge = $(id);
    badge.textContent = count;
    badge.hidden = count === 0;
  });
  const body = $("cart-body");
  const actions = $("cart-actions");
  if (!cart || !cart.items.length) {
    body.innerHTML = '<div class="empty-state"><strong>Cart khaali hai, pet bhi.</strong>Kuch order karein? Ask Genie for something tasty, or browse restaurants and add from a menu.</div>';
    actions.innerHTML = "";
    return;
  }
  body.innerHTML =
    cart.items
      .map(
        (item) => `
        <div class="cart-item">
          <div>
            <strong>${esc(item.name)}</strong>
            <div class="muted small">${esc(item.restaurant_name)} · ${money(item.unit_price)} each</div>
            <div class="qty-controls">
              <button data-qty="${item.dish_id}|${item.quantity - 1}" aria-label="Decrease quantity of ${esc(item.name)}">−</button>
              <span aria-label="Quantity ${item.quantity}">${item.quantity}</span>
              <button data-qty="${item.dish_id}|${item.quantity + 1}" aria-label="Increase quantity of ${esc(item.name)}">+</button>
            </div>
          </div>
          <strong>${money(item.line_total)}</strong>
        </div>`
      )
      .join("") +
    `<div class="totals">
       <div><span>Subtotal</span><span>${money(cart.subtotal)}</span></div>
       <div><span>Delivery ${cart.delivery_fee === 0 ? "(free ≥ ₹499)" : ""}</span><span>${money(cart.delivery_fee)}</span></div>
       <div><span>Taxes (5%)</span><span>${money(cart.taxes)}</span></div>
       <div class="grand"><span>Total</span><span>${money(cart.total)}</span></div>
       <div class="muted"><span>ETA</span><span>~${cart.eta_minutes} min</span></div>
     </div>` +
    (cart.warnings && cart.warnings.length
      ? `<div class="warning">${cart.warnings.map(esc).join("<br>")}</div>`
      : "");
  body.querySelectorAll("[data-qty]").forEach((button) => {
    button.addEventListener("click", async () => {
      if (button.disabled) return;
      body.querySelectorAll("[data-qty]").forEach((b) => { b.disabled = true; });
      try {
        const [dishId, qty] = button.dataset.qty.split("|");
        const data = await api(`/api/cart/items/${dishId}`, {
          method: "PUT",
          body: JSON.stringify({ quantity: Number(qty) }),
        });
        state.preview = null;
        renderCart(data.cart);
      } catch (err) {
        toast(err.message, "error");
        refreshCart();
      }
    });
  });
  actions.innerHTML = `
    <button id="preview-btn" class="btn btn-secondary btn-block">Preview order</button>
    ${state.preview ? `<button id="confirm-btn" class="btn btn-primary btn-block">Confirm & place order · ${money(state.preview.total)}</button>` : ""}`;
  $("preview-btn").addEventListener("click", async () => {
    try {
      state.preview = await api("/api/orders/preview", { method: "POST", body: "{}" });
      addMessage("genie", state.preview.message +
        (state.preview.warnings.length ? " " + state.preview.warnings.join(" ") : ""));
      renderCart(state.cart);
    } catch (err) {
      addMessage("genie", err.message);
    }
  });
  const confirmBtn = $("confirm-btn");
  if (confirmBtn) {
    // Budget guardrail: over-budget / large orders need an explicit second
    // confirmation in the UI, mirroring the chat double-ask. First click
    // arms it and explains; second click sends confirm_over_budget.
    if (state.preview.requires_extra_confirmation) {
      confirmBtn.textContent =
        `Above your budget — sure? Place anyway · ${money(state.preview.total)}`;
    }
    confirmBtn.addEventListener("click", async () => {
      if (confirmBtn.disabled) return;
      if (state.preview.requires_extra_confirmation && !confirmBtn.dataset.armed) {
        confirmBtn.dataset.armed = "1";
        confirmBtn.textContent =
          `Pakka? Tap again to place · ${money(state.preview.total)}`;
        addMessage("genie",
          "Ye total tumhare budget se upar hai. Pakka place karun? " +
          "Confirm button dobara dabao, ya cart halka kar lo.");
        return;
      }
      confirmBtn.disabled = true;
      try {
        const order = await api("/api/orders", {
          method: "POST",
          body: JSON.stringify({
            confirmation_id: state.preview.confirmation_id,
            confirm_over_budget: Boolean(state.preview.requires_extra_confirmation),
          }),
        });
        state.preview = null;
        addMessage("genie", order.message + " Bas, kitchen ko bol diya hai — ab tracking dekhte raho.");
        toast(order.message, "success"); celebrateOrder(order);
        await Promise.all([refreshCart(), refreshOrders()]);
        watchOrder(order.order_id);
      } catch (err) {
        addMessage("genie", err.message);
        state.preview = null;
        renderCart(state.cart);
      }
    });
  }
}

$("clear-cart-btn").addEventListener("click", async () => {
  try {
    const data = await api("/api/cart", { method: "DELETE" });
    state.preview = null;
    renderCart(data.cart);
  } catch (err) {
    toast(err.message, "error");
  }
});

/* ---------------- orders ---------------- */
function timelineHtml(order) {
  return `<div class="timeline">${order.timeline
    .map((step) => `<div class="timeline-step ${step.state}">${esc(step.label)}</div>`)
    .join("")}</div>`;
}

async function refreshOrders() {
  try {
    const data = await api("/api/orders");
    state.orders = data.orders;
    const body = $("orders-body");
    const mini = $("tracking-mini");
    if (!data.orders.length) {
      body.innerHTML = '<div class="card empty-state"><strong>No orders yet — pet khaali, list bhi khaali.</strong>Place one with Genie and live tracking will show up here.</div>';
      mini.innerHTML = '<p class="muted">No orders yet — pet khaali, tracking bhi khaali. Your live tracking will appear here once you order.</p>';
      return data.orders;
    }
    const orderHtml = (order, compact) => `
        <div class="${compact ? "" : "order-card"}">
          <div class="order-top">
            <strong>${esc(order.order_id)}</strong>
            <span class="badge ${order.status === "delivered" ? "badge-open" : ""}">${esc(order.status_label)}</span>
          </div>
          <div class="muted small">${order.items.map((i) => `${i.quantity} × ${esc(i.name)}`).join(", ")}
            · ${money(order.total)} · ETA ~${order.eta_minutes} min</div>
          ${timelineHtml(order)}
          ${order.status !== "delivered"
            ? `<button class="btn btn-ghost btn-small" data-advance="${order.order_id}">Simulate next stage</button>
               <button class="btn btn-ghost btn-small" data-watch="${order.order_id}">Live updates</button>`
            : ""}
          <button class="btn btn-secondary btn-small" data-reorder="${order.order_id}"
            aria-label="Reorder ${esc(order.items.map((i) => i.name).join(", "))}">Reorder</button>
        </div>`;
    body.innerHTML = data.orders.map((order) => orderHtml(order, false)).join("");
    mini.innerHTML = orderHtml(data.orders[0], true);
    document.querySelectorAll("[data-advance]").forEach((button) => {
      button.addEventListener("click", async () => {
        if (button.disabled) return;
        button.disabled = true;
        try {
          await api(`/api/orders/${button.dataset.advance}/advance`, { method: "POST", body: "{}" });
        } catch (err) {
          toast(err.message, "error");
        }
        refreshOrders();
      });
    });
    document.querySelectorAll("[data-watch]").forEach((button) => {
      button.addEventListener("click", () => {
        toast("Live tracking on — updates will land in the Genie chat.", "success");
        watchOrder(button.dataset.watch);
      });
    });
    document.querySelectorAll("[data-reorder]").forEach((button) => {
      button.addEventListener("click", () => reorderOrder(button.dataset.reorder, button));
    });
    return data.orders;
  } catch { return state.orders; }
}
$("refresh-orders-btn").addEventListener("click", refreshOrders);

/* One-tap reorder of any past order, through the same cart API (so
   allergen/diet/closed guardrails still refuse in code). Items are
   added to the current cart; nothing is placed without preview +
   explicit confirmation, exactly like every other path. */
async function reorderOrder(orderId, button) {
  const order = state.orders.find((o) => o.order_id === orderId);
  if (!order || (button && button.disabled)) return;
  if (button) button.disabled = true;
  const added = [];
  const skipped = [];
  let cart = null;
  for (const item of order.items) {
    try {
      const data = await api("/api/cart/items", {
        method: "POST",
        body: JSON.stringify({ dish_id: item.dish_id, quantity: item.quantity }),
      });
      cart = data.cart;
      added.push(item.name);
    } catch (err) {
      skipped.push(`${item.name} (${err.message})`);
    }
  }
  state.preview = null;
  if (added.length) {
    // Fetch a real preview so the cart's Confirm button carries a valid
    // confirmation_id — a chat "yes" would have no pending confirmation
    // to act on after a REST-side reorder.
    try {
      state.preview = await api("/api/orders/preview", { method: "POST", body: "{}" });
    } catch { state.preview = null; }
  }
  if (cart) renderCart(cart);
  else refreshCart();
  // On mobile the cart is its own tab; on desktop it sits beside chat.
  switchView(window.matchMedia("(max-width: 860px)").matches && added.length ? "cart" : "genie");
  if (added.length) {
    addMessage(
      "genie",
      `Wahi wala phir se! Added ${added.join(", ")} to your cart` +
        (skipped.length ? `. Skipped ${skipped.join("; ")}` : "") +
        (state.preview
          ? `. ${state.preview.message} Confirm button cart mein ready hai — order tabhi, jab tum haan bolo.`
          : ". Preview kar lo cart se, phir confirm.")
    );
    toast("Reorder added to cart — preview ready, confirm when you are.", "success");
    setSuggestions([]);
  } else {
    addMessage(
      "genie",
      `Arre, that order can't be re-added right now: ${skipped.join("; ")}. ` +
        "Kuch aur safe option dun?"
    );
    setSuggestions(dietSuggestions());
  }
  if (button) button.disabled = false;
}

/* Live order tracking over SSE; updates the panel and announces each
   status change in chat. The first snapshot is a baseline, not an
   announcement (the user was just told the order was placed), and a
   dropped stream reconnects a few times instead of going silent. */
async function watchOrder(orderId, reconnects = 0, lastStatus = null) {
  if (state.orderStreamAbort) state.orderStreamAbort.abort();
  const controller = new AbortController();
  state.orderStreamAbort = controller;
  let delivered = lastStatus === "delivered";
  try {
    const response = await fetch(`/api/orders/${orderId}/events`, {
      headers: { Authorization: "Bearer " + state.token },
      signal: controller.signal,
    });
    if (!response.ok) return;
    await readSse(response, {
      order_update: (order) => {
        refreshOrders();
        if (order.status === lastStatus) return;
        const isBaseline = lastStatus === null;
        lastStatus = order.status;
        if (order.status === "delivered") delivered = true;
        if (isBaseline) return;
        if (order.status === "delivered") {
          addMessage("genie", "Delivered! Khana aa gaya, ab phone side mein — enjoy your meal. Want the usual again next time?");
          setSuggestions(["Order the usual again", "Track my order"]);
        } else {
          addMessage("system", `Order ${order.order_id}: ${order.status_label} — bas thoda intezaar.`);
        }
      },
    });
  } catch { /* aborted or offline */ }
  if (!delivered && !controller.signal.aborted && state.token && reconnects < 3) {
    setTimeout(() => {
      if (state.orderStreamAbort === controller) watchOrder(orderId, reconnects + 1, lastStatus);
    }, 3000 * (reconnects + 1));
  }
}

/* ---------------- restaurants & menus ---------------- */
async function browseRestaurants() {
  const params = new URLSearchParams();
  const query = $("browse-query").value.trim();
  const city = $("browse-city").value;
  const cuisine = $("browse-cuisine").value;
  if (query) params.set("query", query);
  if (city) params.set("city", city);
  if (cuisine) params.set("cuisine", cuisine);
  if ($("browse-rating").value) params.set("min_rating", $("browse-rating").value);
  if ($("browse-price").value) params.set("max_price", $("browse-price").value);
  if ($("browse-veg").checked) params.set("veg_only", "true");
  if ($("browse-open").checked) params.set("open_only", "true");
  params.set("limit", "24");
  const grid = $("restaurants");
  grid.innerHTML = '<p class="muted">Loading restaurants… ek minute, menu khol raha hoon.</p>';
  try {
    const data = await api("/api/restaurants?" + params.toString());
    if (!data.restaurants.length) {
      grid.innerHTML = '<p class="muted">Arre, yahan kuch nahi mila. Try another city or cuisine — khana kahin toh hoga.</p>';
      return;
    }
    const artFor = (cuisine) => ({
      "North Indian": 0, "Healthy": 1, "Biryani": 2, "Seafood": 3,
      "Street Food": 4, "Desserts": 5, "South Indian": 6, "Chinese": 7,
    }[cuisine] ?? 0);
    grid.innerHTML = data.restaurants
      .map(
        (r) => `
        <article class="restaurant">
          <div class="restaurant-art art-${artFor(r.cuisine)}" aria-hidden="true">
            <span class="art-initial">${esc(r.name.charAt(0))}</span>
            <span class="art-cuisine">${esc(r.cuisine)}</span>
          </div>
          <div class="restaurant-body">
            <h3>${esc(r.name)}</h3>
            <div class="tags">
              <span class="badge badge-rating">★ ${r.rating}</span>
              <span class="badge ${r.is_open ? "badge-open" : "badge-closed"}">${r.is_open ? "Open" : "Closed"}</span>
              <span class="badge">${esc(r.city)}</span>
              <span class="badge">${"₹".repeat(r.price_band || 1)}</span>
            </div>
            <p class="muted small">${esc(r.description)}</p>
            <div class="restaurant-meta">ETA ~${r.eta_minutes} min · ${r.distance_km} km · dishes from ${money(r.min_dish_price)}</div>
            <button class="btn btn-secondary btn-small" data-menu="${r.id}"
              aria-label="View menu of ${esc(r.name)}${r.is_open ? "" : " (currently closed)"}">
              ${r.is_open ? "View menu" : "View menu · closed"}
            </button>
          </div>
        </article>`
      )
      .join("");
    grid.querySelectorAll("[data-menu]").forEach((button) => {
      button.addEventListener("click", () => showMenu(button.dataset.menu));
    });
  } catch (err) {
    grid.innerHTML = `<p class="error">${esc(err.message)}</p>`;
  }
}
$("browse-form").addEventListener("submit", (event) => {
  event.preventDefault();
  browseRestaurants();
});

async function showMenu(restaurantId) {
  const panel = $("menu-panel");
  const body = $("menu-body");
  lastFocused = document.activeElement;
  panel.hidden = false;
  $("menu-overlay").hidden = false;
  $("menu-close").focus();
  body.innerHTML = '<p class="muted">Loading menu… khana list aa rahi hai.</p>';
  try {
    const data = await api(`/api/restaurants/${restaurantId}/menu`);
    $("menu-title").textContent = `${data.restaurant.name} · ${data.restaurant.cuisine} · ${data.restaurant.city}`;
    body.innerHTML = data.dishes
      .map(
        (dish) => `
        <div class="menu-item">
          <div>
            <strong>${esc(dish.name)}</strong>
            <span class="badge ${dish.safe_for_you ? "badge-safe" : "badge-unsafe"}">
              ${dish.safe_for_you ? "Safe for you" : "Not for your profile"}</span>
            <div class="tags">
              <span class="badge">${esc(dish.veg_type)}${dish.jain_friendly ? " · jain" : ""}</span>
              <span class="badge">spice ${dish.spice_level}/5</span>
              <span class="badge">★ ${dish.rating}</span>
              <span class="badge">${dish.prep_minutes} min prep</span>
              ${dish.allergens.map((a) => `<span class="badge badge-unsafe">${esc(a)}</span>`).join("")}
            </div>
          </div>
          <div class="menu-price">
            <div><strong>${money(dish.price)}</strong></div>
            <button class="btn btn-primary btn-small" data-add="${dish.id}"
              aria-label="Add ${esc(dish.name)} to cart">Add</button>
          </div>
        </div>`
      )
      .join("");
    body.querySelectorAll("[data-add]").forEach((button) => {
      button.addEventListener("click", async () => {
        if (button.disabled) return;
        button.disabled = true;
        try {
          const data = await api("/api/cart/items", {
            method: "POST",
            body: JSON.stringify({ dish_id: button.dataset.add, quantity: 1 }),
          });
          state.preview = null;
          renderCart(data.cart);
          toast(data.message, "success");
          addMessage("genie", data.message + (data.warnings.length ? " " + data.warnings.join(" ") : ""));
        } catch (err) {
          // Guardrail refusal, with the safe alternative if one exists.
          const alt = err.data && err.data.alternative;
          toast(err.message, "error");
          addMessage(
            "genie",
            err.message +
              (alt
                ? ` A safe alternative is ${alt.name} from ${alt.restaurant_name} (${money(alt.price)}). Ask me in chat and I'll add it.`
                : "")
          );
        } finally {
          button.disabled = false;
        }
      });
    });
  } catch (err) {
    body.innerHTML = `<p class="error">${esc(err.message)}</p>`;
  }
}
$("menu-close").addEventListener("click", closeMenu);

/* ---------------- boot ---------------- */
checkHealth();
setAuthMode("login");
const bootParams = new URLSearchParams(window.location.search);
if (bootParams.get("demo") === "1") {
  // Deep link must land in the demo even with a stale/own token present.
  api("/api/auth/demo", { method: "POST", body: "{}" })
    .then(onAuthed)
    .catch(() => showAuth());
} else if (state.token) {
  api("/api/profile")
    .then((data) => onAuthed({ token: state.token, profile: data.profile }))
    .catch(() => {
      state.token = null;
      localStorage.removeItem("twiggy_token");
      showAuth();
    });
} else {
  showAuth();
}
