"use strict";
/* Twiggy Genie frontend: auth, streaming Genie chat with tool trace,
   live cart, profile, restaurant browsing, order tracking (SSE), voice. */

const state = {
  token: localStorage.getItem("twiggy_token") || null,
  profile: null,
  cart: null,
  preview: null,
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
    throw error;
  }
  return data;
}


/* ---------------- app shell: views, drawer, toasts ---------------- */
function switchView(view) {
  document.body.dataset.view = view;
  const section = view === "cart" ? "genie" : view;
  ["genie", "restaurants", "orders"].forEach((name) => {
    $("view-" + name).hidden = name !== section;
  });
  document.querySelectorAll("[data-view-btn]").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.viewBtn === view);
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

function openProfile() {
  $("profile-drawer").hidden = false;
  $("drawer-overlay").hidden = false;
  $("profile-name").focus();
}
function closeProfile() {
  $("profile-drawer").hidden = true;
  $("drawer-overlay").hidden = true;
}
function closeMenu() {
  $("menu-panel").hidden = true;
  $("menu-overlay").hidden = true;
}
$("user-chip").addEventListener("click", openProfile);
$("mobile-profile-btn").addEventListener("click", openProfile);
$("profile-close").addEventListener("click", closeProfile);
$("drawer-overlay").addEventListener("click", closeProfile);
$("menu-overlay").addEventListener("click", closeMenu);
document.addEventListener("keydown", (event) => {
  if (event.key === "Escape") { closeProfile(); closeMenu(); }
});

/* ---------------- health ---------------- */
async function checkHealth() {
  try {
    const health = await fetch("/health").then((r) => r.json());
    const pill = $("health-pill");
    pill.textContent = `● live · ${health.restaurants} restaurants · ${health.dishes} dishes`;
    pill.classList.add("pill-ok");
    $("mcp-endpoint").textContent = window.location.origin + "/mcp";
    $("mcp-endpoint-footer").textContent = window.location.origin + "/mcp";
  } catch {
    $("health-pill").textContent = "service unreachable";
  }
}

/* ---------------- auth ---------------- */
function setAuthMode(mode) {
  state.authMode = mode;
  $("tab-login").classList.toggle("active", mode === "login");
  $("tab-signup").classList.toggle("active", mode === "signup");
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
  await Promise.all([refreshCart(), refreshOrders(), browseRestaurants()]);
  addMessage(
    "genie",
    `Hi ${data.profile.name || "there"}! I'm Genie. Your profile says ${data.profile.diet}` +
      (data.profile.allergens.length
        ? ` with allergens: ${data.profile.allergens.join(", ")}. `
        : ". ") +
      "Tell me a dish, a cuisine, or just a mood — I'll find something safe and " +
      "always confirm before placing an order."
  );
  setSuggestions(dietSuggestions());
}

function showAuth() {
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
  try {
    onAuthed(await api("/api/auth/demo", { method: "POST", body: "{}" }));
  } catch (err) {
    showAuthError(err.message);
  }
});
$("logout-btn").addEventListener("click", () => {
  state.token = null;
  state.profile = null;
  localStorage.removeItem("twiggy_token");
  if (state.orderStreamAbort) state.orderStreamAbort.abort();
  showAuth();
});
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
  try {
    onAuthed(await api(path, { method: "POST", body: JSON.stringify(payload) }));
  } catch (err) {
    showAuthError(err.message);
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

function speak(text) {
  if (!$("speak-toggle").checked || !("speechSynthesis" in window)) return;
  window.speechSynthesis.cancel();
  const utterance = new SpeechSynthesisUtterance(text.replace(/₹/g, "rupees "));
  utterance.rate = 1.02;
  window.speechSynthesis.speak(utterance);
}

/* Parse an SSE stream from a fetch response body. */
async function readSse(response, handlers) {
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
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

async function sendChat(message) {
  const text = (message || "").trim();
  if (!text) return;
  addMessage("user", text);
  $("chat-input").value = "";
  setSuggestions([]);
  const bubble = addMessage("genie", "");
  const trace = [];
  let reply = "";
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
      tool_call: (data) => trace.push({ tool: data.tool, arguments: data.arguments }),
      tool_result: (data) => {
        const entry = [...trace].reverse().find((t) => t.tool === data.tool && !t.result && !t.error);
        if (entry) {
          if (data.error) entry.error = data.error;
          else entry.result = data.result;
        }
      },
      cart_update: (cart) => renderCart(cart),
      order_update: () => refreshOrders(),
      text: (data) => {
        reply += data.chunk;
        bubble.textContent = reply;
        $("messages").scrollTop = $("messages").scrollHeight;
      },
      done: (data) => {
        reply = data.reply;
        state.preview = data.preview;
        renderCart(data.cart);
        setSuggestions(data.suggestions);
        if (data.profile) applyProfile(data.profile);
        refreshProfile();
        if (data.order) refreshOrders();
      },
    });
  } catch (err) {
    // Fallback to the non-streaming endpoint.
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
      if (data.order) refreshOrders();
    } catch (fallbackErr) {
      reply = "Sorry, something went wrong: " + fallbackErr.message;
    }
  }
  bubble.remove();
  addMessage("genie", reply, trace);
  speak(reply);
}

$("chat-form").addEventListener("submit", (event) => {
  event.preventDefault();
  sendChat($("chat-input").value);
});

/* Voice input (Web Speech API, graceful fallback). */
let voiceListening = false;
$("voice-btn").addEventListener("click", async () => {
  const Recognition = window.SpeechRecognition || window.webkitSpeechRecognition;
  const note = $("voice-note");
  const btn = $("voice-btn");
  const input = $("chat-input");
  if (voiceListening) return;
  if (!Recognition) {
    note.hidden = false;
    note.textContent = "Voice input isn't supported in this browser — typing works great too.";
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
      return;
    }
  }
  voiceListening = true;
  btn.disabled = true;
  btn.classList.add("listening");
  btn.setAttribute("aria-pressed", "true");
  const finish = () => {
    voiceListening = false;
    btn.disabled = false;
    btn.classList.remove("listening");
    btn.removeAttribute("aria-pressed");
  };
  let session = 0;
  const listen = (lang, isRetry) => {
    const mySession = ++session;
    const recognition = new Recognition();
    recognition.lang = lang;
    recognition.continuous = false;
    recognition.interimResults = true;
    recognition.maxAlternatives = 1;
    let sent = false;
    note.hidden = false;
    note.textContent = "Listening… speak now.";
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
        note.hidden = true;
        finish();
        sendChat(final.trim());
      }
    };
    recognition.onerror = (event) => {
      const code = event && event.error;
      if (code === "aborted") return; // user/system stopped it; stay silent
      if (code === "no-speech" && !isRetry) {
        listen("hi-IN", true); // one automatic retry in Hindi
        return;
      }
      note.hidden = false;
      note.textContent =
        code === "not-allowed" || code === "service-not-allowed"
          ? "Microphone is blocked. Allow mic access for this site in your browser's site settings, then tap the mic again."
          : code === "no-speech"
            ? "Couldn't hear anything — speak a bit closer to the mic and try again."
            : code === "network"
              ? "Speech service is unreachable right now — please type your order instead."
              : code === "audio-capture"
                ? "No microphone found — connect one, or type your order."
                : "Couldn't hear that — please try again or type.";
    };
    recognition.onend = () => {
      if (mySession !== session) return; // a retry session took over
      if (!sent && note.textContent.startsWith("Listening")) note.hidden = true;
      finish();
    };
    try {
      recognition.start();
    } catch {
      note.hidden = false;
      note.textContent = "Couldn't start voice input — please try again or type.";
      finish();
    }
  };
  listen("en-IN", false);
});

/* ---------------- cart ---------------- */
async function refreshCart() {
  try {
    const data = await api("/api/cart");
    renderCart(data.cart || data);
  } catch { /* not logged in yet */ }
}

function renderCart(cart) {
  state.cart = cart;
  const count = cart && cart.items ? cart.items.reduce((n, i) => n + i.quantity, 0) : 0;
  ["cart-badge", "cart-badge-mobile"].forEach((id) => {
    const badge = $(id);
    badge.textContent = count;
    badge.hidden = count === 0;
  });
  const body = $("cart-body");
  const actions = $("cart-actions");
  if (!cart || !cart.items.length) {
    body.innerHTML = '<div class="empty-state"><strong>Your cart is empty</strong>Ask Genie for something tasty, or browse restaurants and add from a menu.</div>';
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
              <button data-qty="${item.dish_id}|${item.quantity - 1}" aria-label="Decrease">−</button>
              <span>${item.quantity}</span>
              <button data-qty="${item.dish_id}|${item.quantity + 1}" aria-label="Increase">+</button>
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
      const [dishId, qty] = button.dataset.qty.split("|");
      const data = await api(`/api/cart/items/${dishId}`, {
        method: "PUT",
        body: JSON.stringify({ quantity: Number(qty) }),
      });
      state.preview = null;
      renderCart(data.cart);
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
    confirmBtn.addEventListener("click", async () => {
      try {
        const order = await api("/api/orders", {
          method: "POST",
          body: JSON.stringify({ confirmation_id: state.preview.confirmation_id }),
        });
        state.preview = null;
        addMessage("genie", order.message);
        toast(order.message, "success");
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
  const data = await api("/api/cart", { method: "DELETE" });
  state.preview = null;
  renderCart(data.cart);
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
    const body = $("orders-body");
    const mini = $("tracking-mini");
    if (!data.orders.length) {
      body.innerHTML = '<div class="card empty-state"><strong>No orders yet</strong>Place one with Genie and live tracking will show up here.</div>';
      mini.innerHTML = '<p class="muted">No orders yet. Your live tracking will appear here.</p>';
      return;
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
        </div>`;
    body.innerHTML = data.orders.map((order) => orderHtml(order, false)).join("");
    mini.innerHTML = orderHtml(data.orders[0], true);
    document.querySelectorAll("[data-advance]").forEach((button) => {
      button.addEventListener("click", async () => {
        await api(`/api/orders/${button.dataset.advance}/advance`, { method: "POST", body: "{}" });
        refreshOrders();
      });
    });
    document.querySelectorAll("[data-watch]").forEach((button) => {
      button.addEventListener("click", () => watchOrder(button.dataset.watch));
    });
  } catch { /* ignore */ }
}
$("refresh-orders-btn").addEventListener("click", refreshOrders);

/* Live order tracking over SSE; updates the panel and announces in chat. */
async function watchOrder(orderId) {
  if (state.orderStreamAbort) state.orderStreamAbort.abort();
  const controller = new AbortController();
  state.orderStreamAbort = controller;
  try {
    const response = await fetch(`/api/orders/${orderId}/events`, {
      headers: { Authorization: "Bearer " + state.token },
      signal: controller.signal,
    });
    if (!response.ok) return;
    await readSse(response, {
      order_update: (order) => {
        refreshOrders();
        addMessage("system", `Order ${order.order_id}: ${order.status_label}`);
        if (order.status === "delivered") {
          addMessage("genie", `Delivered! Enjoy your meal. Want the usual again next time?`);
          setSuggestions(["Order the usual again", "Track my order"]);
        }
      },
    });
  } catch { /* aborted or offline */ }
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
  grid.innerHTML = '<p class="muted">Loading restaurants…</p>';
  try {
    const data = await api("/api/restaurants?" + params.toString());
    if (!data.restaurants.length) {
      grid.innerHTML = '<p class="muted">No restaurants match. Try another city or cuisine.</p>';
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
            <button class="btn btn-secondary btn-small" data-menu="${r.id}" ${r.is_open ? "" : "disabled"}>
              ${r.is_open ? "View menu" : "Closed"}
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
  panel.hidden = false;
  $("menu-overlay").hidden = false;
  body.innerHTML = '<p class="muted">Loading menu…</p>';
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
            <button class="btn btn-primary btn-small" data-add="${dish.id}">Add</button>
          </div>
        </div>`
      )
      .join("");
    body.querySelectorAll("[data-add]").forEach((button) => {
      button.addEventListener("click", async () => {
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
if (state.token) {
  api("/api/profile")
    .then((data) => onAuthed({ token: state.token, profile: data.profile }))
    .catch(() => {
      state.token = null;
      localStorage.removeItem("twiggy_token");
      showAuth();
    });
} else if (bootParams.get("demo") === "1") {
  api("/api/auth/demo", { method: "POST", body: "{}" })
    .then(onAuthed)
    .catch(() => showAuth());
} else {
  showAuth();
}
