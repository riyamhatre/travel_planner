/* TravelTogether frontend: plain JS, no build step. Talks to the FastAPI
   backend on the same origin. Add ?demo=1 to run with sample data. */

const DEMO = new URLSearchParams(location.search).has("demo");
const REDUCED = matchMedia("(prefers-reduced-motion: reduce)").matches;
const INTERESTS = ["food", "cafes", "nature", "museums", "shopping", "entertainment", "nightlife"];
const CUISINES = ["pizza", "chinese", "thai", "mexican", "italian", "japanese", "korean", "indian", "halal", "vegetarian"];
const FLAP_CHARS = " ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789:.,-'&()";
const PLACEHOLDER_HOODS = ["DUMBO", "WILLIAMSBURG", "ASTORIA", "WEST VILLAGE", "HARLEM", "CHINATOWN"];

const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const money = (n) => `$${Number(n).toFixed(2)}`;

const state = {
  tripId: null,
  me: null,
  trip: null,
  hoods: [],
  deck: [],
  deckKind: "destination",
  deckTotal: 0,
  deckMore: false,
  saving: Promise.resolve(),  // votes still being sent
  files: [],
  itinerary: null,
  day: 0,
};

const store = {
  get(k) { try { return localStorage.getItem(k); } catch { return null; } },
  set(k, v) { try { localStorage.setItem(k, v); } catch { /* storage unavailable */ } },
};

/* ================================================================== */
/* API                                                                 */
/* ================================================================== */
async function api(path, opts = {}) {
  if (DEMO) return demoApi(path, opts);
  const res = await fetch(path, opts);
  if (!res.ok) {
    let detail = `Error ${res.status}`;
    try {
      const j = await res.json();
      detail = typeof j.detail === "string" ? j.detail : (j.detail?.[0]?.msg ?? JSON.stringify(j.detail));
    } catch { /* not JSON */ }
    throw Object.assign(new Error(detail), { status: res.status });
  }
  return res.json();
}
const post = (path, body) => api(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });

/* ================================================================== */
/* Split-flap board                                                    */
/* ================================================================== */
function makeFlaps(container, n) {
  container.innerHTML = "";
  for (let i = 0; i < n; i++) {
    const c = document.createElement("span");
    c.className = "cell";
    c.textContent = " ";
    container.appendChild(c);
  }
  return [...container.children];
}

function setFlaps(cells, text, { stagger = 18, spins = 6, align = "left" } = {}) {
  const t = text.toUpperCase();
  const target = (align === "right" ? t.padStart(cells.length, " ") : t.padEnd(cells.length, " ")).slice(0, cells.length);
  cells.forEach((cell, i) => {
    const want = FLAP_CHARS.includes(target[i]) ? target[i] : " ";
    if (cell.textContent === want) return;
    if (REDUCED) { cell.textContent = want; return; }
    let n = 0;
    const total = spins + Math.floor(Math.random() * 4);
    const tick = () => {
      cell.classList.remove("flip");
      void cell.offsetWidth;
      cell.classList.add("flip");
      n++;
      cell.textContent = n >= total ? want : FLAP_CHARS[(Math.random() * FLAP_CHARS.length) | 0];
      if (n < total) setTimeout(tick, 55);
    };
    setTimeout(tick, i * stagger);
  });
}

function bullet(line) {
  if (!line) return "";
  const bus = line.vehicle && line.vehicle.includes("BUS");
  return `<span class="bullet${bus ? " bus" : ""}" style="--c:${esc(line.color || "#808183")};--t:${esc(line.text_color || "#fff")}" title="${esc(line.name)} ${bus ? "bus" : "train"}">${esc(line.name)}</span>`;
}

function renderBoard(rows) {
  const ol = $("#boardRows");
  ol.innerHTML = "";
  rows.slice(0, 6).forEach((r, idx) => {
    const li = document.createElement("li");
    li.innerHTML = `<button class="board-row" type="button"><span class="flaps nm"></span><span class="board-lines">${(r.lines || []).slice(0, 4).map(bullet).join("")}</span><span class="flaps mins"></span></button>`;
    ol.appendChild(li);
    const nm = makeFlaps($(".nm", li), 14);
    const mins = makeFlaps($(".mins", li), 3);
    setTimeout(() => setFlaps(nm, r.name), 200 + idx * 130);
    setTimeout(() => setFlaps(mins, r.travel_min != null ? String(r.travel_min) : "", { align: "right" }), 600 + idx * 130);
    if (r.id) $("button", li).addEventListener("click", () => focusCard(r.id));
    else $("button", li).disabled = true;
  });
}

function tickClock() {
  $("#clock").textContent = new Date().toLocaleTimeString("en-US", { hour: "numeric", minute: "2-digit", timeZone: "America/New_York" });
}

/* ================================================================== */
/* Setup / join                                                        */
/* ================================================================== */
function chipGroup(el, values, selected = []) {
  el.innerHTML = "";
  values.forEach((v) => {
    const b = document.createElement("button");
    b.type = "button";
    b.className = "chip";
    b.textContent = v;
    b.setAttribute("aria-pressed", String(selected.includes(v)));
    b.addEventListener("click", () => b.setAttribute("aria-pressed", String(b.getAttribute("aria-pressed") !== "true")));
    el.appendChild(b);
  });
}
const chosen = (el) => $$(".chip[aria-pressed='true']", el).map((b) => b.textContent);

function wireControls() {
  chipGroup($("#interests"), INTERESTS);
  chipGroup($("#cuisines"), CUISINES);
  $$(".stepper").forEach((st) => {
    const out = $("output", st);
    const [min, max] = [1, 7]; // days
    $$("button", st).forEach((b) => b.addEventListener("click", () => {
      out.textContent = Math.min(max, Math.max(min, Number(out.textContent) + Number(b.dataset.d)));
      showBudget();
    }));
  });
  $$("#priceLevel button").forEach((b) => b.addEventListener("click", () => {
    $$("#priceLevel button").forEach((x) => x.setAttribute("aria-checked", String(x === b)));
  }));
  const sync = (input, out, fmt) => { const f = () => (out.textContent = fmt(input.value)); input.addEventListener("input", f); f(); };
  sync($("#maxTravel"), $("#maxTravelOut"), (v) => `${v} min`);
  $("#budget").addEventListener("input", showBudget);
  showBudget();
  const d = new Date();
  const sat = new Date(d); sat.setDate(d.getDate() + ((6 - d.getDay() + 7) % 7 || 7));
  $("#startDate").value = sat.toISOString().slice(0, 10);
}

/* "$240 total, about $80 a day": the budget covers the whole trip, not each day */
function showBudget() {
  const total = Number($("#budget").value);
  const days = state.trip?.request.duration_days ?? Number($("#days").textContent);  // joining: the trip's own length
  $("#budgetOut").textContent = days > 1 ? `$${total} total, about $${Math.round(total / days)} a day` : `$${total}`;
}

function readMember() {
  return {
    name: $("#memberName").value.trim().replace(/\s+/g, " "),
    budget_cap_usd: Number($("#budget").value),
    interests: chosen($("#interests")),
    cuisines: chosen($("#cuisines")),
    veto: $("#veto").value.trim() || null,
  };
}

function setStatus(el, msg, error = false) {
  el.textContent = msg;
  el.classList.toggle("error", error);
}

async function onSetup(e) {
  e.preventDefault();
  const status = $("#setupStatus");
  const member = readMember();
  if (!member.name) return setStatus(status, "Add your name so friends know who voted.", true);
  const btn = $("#setupBtn");
  btn.disabled = true;
  try {
    if (state.tripId) {
      setStatus(status, "Joining the trip…");
      await post(`/trips/${state.tripId}/members`, member);
    } else {
      const start = $("#startLocation").value.trim();
      if (!start) { btn.disabled = false; return setStatus(status, "Add where you're starting from.", true); }
      setStatus(status, "Creating your trip…");
      const res = await post("/trips", {
        start_location: start,
        start_date: $("#startDate").value,
        duration_days: Number($("#days").textContent),
        max_travel_min: Number($("#maxTravel").value),
        max_price_level: Number($("#priceLevel [aria-checked='true']").dataset.v),
        members: [member],
        notes: $("#tripNotes").value.trim() || null,
      });
      state.tripId = res.trip_id;
      if (!DEMO) history.replaceState(null, "", res.invite_path);
    }
    state.me = member.name;
    store.set(`tt:${state.tripId}:me`, member.name);
    setStatus(status, "");
    await enterTrip();
  } catch (err) {
    setStatus(status, err.message, true);
    if (err.status === 409) await offerReturn(member.name);
  } finally {
    btn.disabled = false;
  }
}

/* The name is taken: either a second Alex, or the same Alex on another device */
async function offerReturn(name) {
  const trip = await api(`/trips/${state.tripId}`).catch(() => null);
  const taken = trip?.request.members.find((m) => m.name.toLowerCase() === name.toLowerCase())?.name;
  if (!taken) return;
  const b = document.createElement("button");
  b.type = "button";
  b.className = "btn-ghost small";
  b.textContent = `I'm that ${taken}, take me back in`;
  b.addEventListener("click", () => {
    state.me = taken;
    store.set(`tt:${state.tripId}:me`, taken);
    enterTrip();
  });
  $("#setupStatus").append(" ", b);
}

/* The organizer (whoever created the trip) builds the plan; everyone else submits when done.
   Name-based like the rest of the app: there are no accounts. */
const organizer = () => state.trip?.request.members[0]?.name;
const isOrganizer = () => !!state.me && state.me === organizer();
const hasSubmitted = (name) => (state.trip?.submitted || []).includes(name);

function renderGo() {
  const org = isOrganizer();
  $("#buildBtn").hidden = !org;
  $("#submitBtn").hidden = org;
  if (org) {
    const waiting = state.trip.request.members.slice(1).filter((m) => !hasSubmitted(m.name)).map((m) => m.name);
    $("#goNote").textContent = waiting.length
      ? `Still choosing: ${waiting.join(", ")}. Wait until everyone has submitted. Anyone who joins later isn't in the plan until you build it again.`
      : "Wait until everyone has joined and submitted. Anyone who joins later isn't in the plan until you build it again.";
  } else {
    const done = hasSubmitted(state.me);
    const btn = $("#submitBtn");
    if (!btn.classList.contains("busy")) {
      btn.disabled = done;
      btn.textContent = done ? "Submitted ✓" : "Submit my preferences";
    }
    $("#goNote").textContent = done
      ? `Thanks! ${organizer()} will build the plan once everyone has submitted. It shows up here. You can keep swiping: votes still count.`
      : `Swipe and add any social posts first, then press Submit. ${organizer()} builds the plan once everyone has submitted.`;
  }
}

async function submitPreferences() {
  const btn = $("#submitBtn");
  btn.disabled = true;
  btn.classList.add("busy");
  btn.textContent = "Submitting…";
  try {
    if (pendingImport()) {  // links/screenshots added but "Find the places" never pressed
      setStatus($("#buildStatus"), "Adding the places from your social posts first…");
      await onImport();
    }
    const res = await post(`/trips/${state.tripId}/submit`, { member: state.me });
    state.trip.submitted = res.submitted;
    setStatus($("#buildStatus"), "");
  } catch (err) {
    setStatus($("#buildStatus"), `Couldn't submit: ${err.message}`, true);
  } finally {
    btn.classList.remove("busy");
    renderGo();
    renderCrew();
  }
}

async function enterTrip() {
  $("#setup").hidden = true;
  $("#discover").hidden = false;
  $("#crew").hidden = false;
  $("#planGo").hidden = false;
  $("#inviteBtn").hidden = false;
  const url = `${location.origin}/join/${state.tripId}${DEMO ? "?demo=1" : ""}`;
  $("#inviteUrl").value = url;
  markSteps();
  await refreshTrip();
  await loadDestinations();
  $("#discover").scrollIntoView({ behavior: REDUCED ? "auto" : "smooth" });
}

async function openJoin(tripId) {
  state.tripId = tripId;
  try {
    state.trip = await api(`/trips/${tripId}`);
  } catch (err) {
    setStatus($("#setupStatus"), `${err.message}`, true);
    return;
  }
  const r = state.trip.request;
  const me = store.get(`tt:${tripId}:me`);
  if (me && r.members.some((m) => m.name === me)) {
    state.me = me;
    return enterTrip();
  }
  $("#setupTitle").textContent = `Join ${r.members[0].name}'s trip`;
  const note = $("#joinNote");
  note.hidden = false;
  note.textContent = `${r.duration_days} day${r.duration_days > 1 ? "s" : ""} from ${r.start_date}, starting at ${r.start_location}.`;
  $(".trip-only").hidden = true;
  showBudget();
  $("#setupBtn").textContent = "Join the trip";
}

/* ================================================================== */
/* Crew + votes                                                        */
/* ================================================================== */
async function refreshTrip() {
  state.trip = await api(`/trips/${state.tripId}`);
  renderCrew();
  renderGo();
  if (state.me) showGroupPlan();
}

/* Show the plan a friend built (or rebuilt), without scrolling the page away from what I'm doing */
function showGroupPlan() {
  if ($("#buildBtn").disabled) return;  // my own build is running
  const latest = state.trip.itinerary;
  const isNew = latest && (!state.itinerary || new Date(latest.built_at) > new Date(state.itinerary.built_at));
  if (isNew) {
    state.itinerary = latest;
    if (state.day >= latest.days.length) state.day = 0;  // a friend's swap shouldn't flip me to another day
    renderItinerary({ scroll: false });
    markSteps();
    $("#buildBtn").textContent = "Rebuild with the latest votes";
    setStatus($("#buildStatus"), "Your group's latest plan is below.");
  }
  if (!state.itinerary) return;
  const missing = state.trip.request.members.map((m) => m.name).filter((n) => !(n in state.itinerary.member_fit));
  if (missing.length) {
    setStatus($("#buildStatus"), isOrganizer()
      ? `This plan was made before ${missing.join(", ")} joined. Rebuild it to include everyone's budget and vetoes.`
      : `This plan was made before ${missing.join(", ")} joined. ${organizer()} can rebuild it to include everyone.`);
  }
}

function renderCrew() {
  const t = state.trip;
  const members = t.request.members;
  const min = t.budget_per_person_usd;
  $("#groupCap").innerHTML = `Group budget <strong>$${min}</strong> per person`;
  $("#members").innerHTML = members.map((m, i) => `
    <li class="${members.length > 1 && m.budget_cap_usd === min ? "tightest" : ""}">
      <span><span class="who">${esc(m.name)}${m.name === state.me ? " (you)" : ""}</span>
        ${i === 0 ? `<span class="state">organizer</span>` : hasSubmitted(m.name) ? `<span class="state ready">✓ submitted</span>` : `<span class="state">still choosing</span>`}
        <br><span class="likes">${esc(m.interests.join(", ") || "no interests picked")}</span></span>
      <span class="amt">$${m.budget_cap_usd}</span>
    </li>`).join("");
  const top = Object.entries(t.votes || {})
    .map(([id, v]) => ({ id, name: v.name || id, score: (v.like || 0) + (v.save || 0) * 0.5 - (v.dislike || 0), v }))
    .filter((x) => x.score > 0)
    .sort((a, b) => b.score - a.score)
    .slice(0, 6);
  $("#votes").innerHTML = top.length
    ? top.map((x) => `<li>${esc(x.name)}<span class="n">${x.v.like || 0} like${x.v.like === 1 ? "" : "s"}${x.v.save ? `, ${x.v.save} saved` : ""}</span></li>`).join("")
    : `<li class="empty">No votes yet. Start swiping.</li>`;
  markSteps();
}

function markSteps() {
  const done = {
    setup: !!state.tripId,
    discover: Object.keys(state.trip?.votes || {}).length > 0,
    crew: (state.trip?.request.members.length || 0) > 1,
    plan: !!state.itinerary,
  };
  $$(".route li").forEach((li) => li.classList.toggle("done", !!done[li.dataset.step]));
  const n = Object.values(done).filter(Boolean).length;
  $(".route ol").style.setProperty("--progress", `${Math.max(0, n - 1) / 3 * 100}%`);
}

async function copyInvite() {
  const url = $("#inviteUrl").value;
  try {
    await navigator.clipboard.writeText(url);
    $("#inviteBtn").textContent = "Invite link copied";
    setTimeout(() => ($("#inviteBtn").textContent = "Copy invite link"), 1500);
  } catch {
    $("#inviteUrl").select();
  }
}

/* ================================================================== */
/* Discover: swipe deck                                                */
/* ================================================================== */
async function loadDestinations() {
  showDeckMessage("Checking subway times to every neighborhood…");
  try {
    state.hoods = await api(`/trips/${state.tripId}/destinations`);
  } catch (err) {
    return showDeckMessage(err.message);
  }
  renderBoard(state.hoods);
  $("#boardFoot").textContent = `Minutes by subway, bus or walking from ${state.trip.request.start_location}. Source: Google Routes.`;
  updateHoodPicker();
  await dealCards("destination");
}

/* Ask the server for this member's next few cards. It skips what they already voted on. */
async function dealCards(kind, hood = "") {
  await state.saving;
  const q = new URLSearchParams({ member: state.me, kind, ...(hood && { hood }) });
  try {
    const { cards, more } = await api(`/trips/${state.tripId}/deck?${q}`);
    state.deckMore = more;
    setDeck(cards, kind);
  } catch (err) {
    showDeckMessage(err.message);
  }
}

function updateHoodPicker() {
  const liked = state.hoods.filter((h) => { const v = state.trip?.votes?.[h.id]; return v && (v.like || v.save); });
  const sel = $("#hoodPick");
  const current = sel.value;
  sel.innerHTML = `<option value="">Best for your plan</option>` + liked.map((h) => `<option value="${esc(h.id)}">${esc(h.name)}</option>`).join("");
  if (liked.some((h) => h.id === current)) sel.value = current;
  $("#tabPlaces").disabled = state.hoods.length === 0;
}

async function showPlaces() {
  selectTab("places");
  showDeckMessage("Finding places and events…");
  await dealCards("place", $("#hoodPick").value);
}

function selectTab(which) {
  $("#tabHoods").setAttribute("aria-selected", String(which === "hoods"));
  $("#tabPlaces").setAttribute("aria-selected", String(which === "places"));
  $("#hoodPickWrap").hidden = which !== "places";
}

function showDeckMessage(msg, buttons = []) {
  state.deck = [];
  $("#deckCount").textContent = "";
  $("#deck").innerHTML = `<div class="deck-empty"><div><p>${esc(msg)}</p><div class="next"></div></div></div>`;
  buttons.forEach(([label, onClick]) => {
    const b = document.createElement("button");
    b.type = "button";
    b.className = "btn-ghost small";
    b.textContent = label;
    b.addEventListener("click", onClick);
    $("#deck .next").appendChild(b);
  });
}

function setDeck(items, kind) {
  state.deck = items;
  state.deckKind = kind;
  state.deckTotal = items.length;
  renderDeck();
}

function focusCard(id) {
  selectTab("hoods");
  const all = state.hoods;
  const i = all.findIndex((h) => h.id === id);
  if (i < 0) return;
  const rest = state.deckKind === "destination" ? state.deck.filter((h) => h.id !== id) : [];
  setDeck([all[i], ...rest], "destination");
  $("#discover").scrollIntoView({ behavior: REDUCED ? "auto" : "smooth" });
}

/* Photo on top of a card. If it can't load, the card just shows without one. */
function photoHTML(x) {
  const src = x.photo_url || (x.photo_name && `/trips/${state.tripId}/photo?item=${encodeURIComponent(x.id)}`);
  if (!src) return "";
  return `<div class="photo"><img src="${esc(src)}" alt="" draggable="false" referrerpolicy="no-referrer" onload="if (this.naturalWidth < 50) this.parentNode.remove()" onerror="this.parentNode.remove()">${x.photo_credit ? `<span>Photo: ${esc(x.photo_credit)}, Google Maps</span>` : ""}</div>`;
}

function hoodCardHTML(h) {
  const facts = h.facts || [];
  const travelSrc = facts.find((f) => f.key.endsWith("travel_min"))?.source || "Google Routes";
  return `
    ${photoHTML(h)}
    <p class="kind">${esc(h.borough)}</p>
    <h3>${esc(h.name)}</h3>
    <p class="desc">${esc(h.blurb)}</p>
    <div class="tags">${h.tags.map((t) => `<span class="tag">${esc(t)}</span>`).join("")}</div>
    <div class="meta">
      <div><strong>${h.travel_min} min</strong> from your start ${(h.lines || []).map(bullet).join("")}</div>
      <div class="src">Travel time: ${esc(travelSrc)}. Tags curated by TravelTogether.</div>
    </div>`;
}

function placeCardHTML(c) {
  const f = (suffix) => (c.facts || []).find((x) => x.key.endsWith(suffix));
  const cost = f("cost_usd");
  const hours = f("hours");
  const today = Array.isArray(hours?.value) ? hours.value[(new Date(state.trip.request.start_date + "T12:00").getDay() + 6) % 7] : null;
  const kindLabel = { food: "Restaurant", cafe: "Cafe", activity: "Thing to do", nightlife: "Bar", event: "Live event" }[c.kind] || c.kind;
  const hood = state.hoods.find((h) => h.id === c.neighborhood_id)?.name;
  const maps = c.kind !== "event" && f(".name")?.url;
  return `
    ${photoHTML(c)}
    <p class="kind">${esc(kindLabel)}${hood ? ` near ${esc(hood)}` : ""}</p>
    <h3>${esc(c.name)}</h3>
    ${c.description ? `<p class="desc">${esc(c.description)}${c.description_source ? ` <span class="src">${esc(c.description_source)}</span>` : ""}</p>` : ""}
    <div class="tags">${[...(c.tags || [])].map((t) => `<span class="tag">${esc(t)}</span>`).join("")}</div>
    <div class="meta">
      ${c.rating ? `<div>Rating <strong>${esc(f("rating")?.value || c.rating)}</strong></div>` : ""}
      ${c.kind === "event" && c.fixed_start ? `<div>Starts <strong>${esc(fmtDateTime(c.fixed_start))}</strong></div>` : ""}
      <div>Cost <strong>${!cost ? "not listed" : costLabel(c)}</strong>${cost ? ` <span class="src">${cost.url ? `<a href="${esc(cost.url)}" target="_blank" rel="noopener">${esc(cost.source)}</a>` : esc(cost.source)}</span>` : ""}</div>
      ${today ? `<div class="src">${esc(today)}</div>` : ""}
      ${c.address ? `<div class="src">${esc(c.address)}</div>` : ""}
      ${maps ? `<div><a href="${esc(maps)}" target="_blank" rel="noopener">See it on Google Maps</a></div>` : ""}
      ${c.ticket_url ? `<div><a href="${esc(c.ticket_url)}" target="_blank" rel="noopener">Tickets and details</a></div>` : ""}
    </div>`;
}

function renderDeck() {
  const deck = $("#deck");
  deck.innerHTML = "";
  if (!state.deck.length) {
    const toPlan = ["Go to the plan", () => $("#planGo").scrollIntoView({ behavior: REDUCED ? "auto" : "smooth", block: "center" })];
    if (state.deckKind === "destination") {
      if (!state.hoods.length) return showDeckMessage("No neighborhoods are in reach. Start a new trip with a longer ride time, under More options.");
      return showDeckMessage("Neighborhoods done. Next, a few places.", [
        ["Swipe on places", showPlaces],
        ...(state.deckMore ? [["More neighborhoods", () => dealCards("destination")]] : []),
      ]);
    }
    return showDeckMessage("That's enough to plan with. You can stop here.", [
      toPlan, ...(state.deckMore ? [["More places", showPlaces]] : []),
    ]);
  }
  $("#deckCount").textContent = `${state.deckTotal - state.deck.length + 1} of ${state.deckTotal}`;
  state.deck.slice(0, 2).reverse().forEach((item, i, arr) => {
    const el = document.createElement("article");
    const isTop = i === arr.length - 1;
    el.className = `card ${isTop ? "top" : "behind"}`;
    el.innerHTML = (state.deckKind === "destination" ? hoodCardHTML(item) : placeCardHTML(item)) +
      `<span class="verdict yes">Like</span><span class="verdict no">Skip</span><span class="verdict save">Saved</span>`;
    if (isTop) {
      el.tabIndex = 0;
      el.setAttribute("aria-label", `${item.name}. Right arrow to like, left to skip, up to save.`);
      attachDrag(el);
    }
    deck.appendChild(el);
  });
}

function attachDrag(card) {
  let sx = 0, sy = 0, dx = 0, dy = 0, dragging = false;
  card.addEventListener("pointerdown", (e) => {
    if (e.target.closest("a")) return;
    dragging = true; sx = e.clientX; sy = e.clientY;
    card.setPointerCapture(e.pointerId);
    card.classList.add("dragging");
  });
  card.addEventListener("pointermove", (e) => {
    if (!dragging) return;
    dx = e.clientX - sx; dy = e.clientY - sy;
    card.style.transform = `translate(${dx}px, ${dy}px) rotate(${dx / 18}deg)`;
    $(".verdict.yes", card).style.opacity = Math.max(0, Math.min(1, dx / 100));
    $(".verdict.no", card).style.opacity = Math.max(0, Math.min(1, -dx / 100));
    $(".verdict.save", card).style.opacity = Math.max(0, Math.min(1, -dy / 100 - Math.abs(dx) / 200));
  });
  const end = () => {
    if (!dragging) return;
    dragging = false;
    card.classList.remove("dragging");
    if (dx > 100) swipe("like");
    else if (dx < -100) swipe("dislike");
    else if (dy < -100) swipe("save");
    else { card.style.transform = ""; $$(".verdict", card).forEach((v) => (v.style.opacity = 0)); }
    dx = dy = 0;
  };
  card.addEventListener("pointerup", end);
  card.addEventListener("pointercancel", end);
}

async function swipe(action) {
  const item = state.deck[0];
  const card = $("#deck .card.top");
  if (!item || !card) return;
  const out = { like: "translate(140%, 0) rotate(18deg)", dislike: "translate(-140%, 0) rotate(-18deg)", save: "translate(0, -130%)" }[action];
  $(`.verdict.${{ like: "yes", dislike: "no", save: "save" }[action]}`, card).style.opacity = 1;
  card.classList.add("gone");
  card.style.transform = out;
  state.deck.shift();
  setTimeout(renderDeck, REDUCED ? 0 : 280);

  const kind = state.deckKind === "destination" ? "destination" : item.kind === "event" ? "event" : "place";
  const vote = post(`/trips/${state.tripId}/swipes`, { member: state.me, item_id: item.id, kind, action, name: item.name });
  state.saving = Promise.allSettled([state.saving, vote]);
  try {
    const res = await vote;
    state.trip.votes = { ...(state.trip.votes || {}), [item.id]: { ...res.votes, name: item.name } };
    renderCrew();
    if (kind === "destination") updateHoodPicker();
  } catch (err) {
    setStatus($("#buildStatus"), `Your vote didn't save: ${err.message}`, true);
  }
}

/* ================================================================== */
/* Social import                                                       */
/* ================================================================== */
function addFiles(list) {
  [...list].filter((f) => f.type.startsWith("image/")).forEach((f) => {
    state.files.push(f);
    const li = document.createElement("li");
    li.innerHTML = `<img alt="${esc(f.name)}" src="${URL.createObjectURL(f)}">`;
    $("#thumbs").appendChild(li);
  });
  updateImportBtn();
}

/* What "Find the places" will read, e.g. "1 link, caption, 2 screenshots" */
function pendingImport() {
  const text = $("#importText").value.trim();
  const links = (text.match(/https?:\/\/\S+/g) || []).length;
  const caption = text.replace(/https?:\/\/\S+/g, "").trim().length > 0;
  const n = state.files.length;
  return [links && `${links} link${links > 1 ? "s" : ""}`, caption && "caption", n && `${n} screenshot${n > 1 ? "s" : ""}`]
    .filter(Boolean).join(", ");
}

function updateImportBtn() {
  const what = pendingImport();
  const btn = $("#importBtn");
  if (btn.textContent === "Reading…") return;
  btn.disabled = !what;
  btn.textContent = what ? `Find the places (${what})` : "Find the places";
  $("#importHint").textContent = what ? "" : "Add a link, caption or screenshot first.";
}

async function onImport(e) {
  e?.preventDefault();
  const text = $("#importText").value.trim();
  if (!text && !state.files.length) return;
  const btn = $("#importBtn");
  btn.disabled = true;
  btn.textContent = "Reading…";
  const fd = new FormData();
  fd.append("text", text);
  state.files.forEach((f) => fd.append("images", f));
  try {
    const res = await api(`/trips/${state.tripId}/import`, { method: "POST", body: fd });
    $("#importResults").innerHTML =
      res.results.map((r) => r.verified
        ? `<li><span class="ok">Added</span> ${esc(r.candidate.name)} <span class="note">from ${esc(r.extracted.source.toLowerCase())}: "${esc(r.extracted.evidence)}"</span></li>`
        : `<li><span class="no">Not found in NYC</span> ${esc(r.extracted.name)}</li>`).join("") +
      res.notices.map((n) => `<li class="note">${esc(n)}</li>`).join("") +
      (!res.results.length && !res.notices.length ? `<li class="note">No places were named in that post.</li>` : "");
    $("#importText").value = "";
    state.files = [];
    $("#thumbs").innerHTML = "";
    await refreshTrip();
  } catch (err) {
    $("#importResults").innerHTML = `<li><span class="no">Import failed:</span> ${esc(err.message)}</li>`;
  } finally {
    btn.textContent = "Find the places";
    updateImportBtn();
  }
}

/* ================================================================== */
/* Itinerary                                                           */
/* ================================================================== */
async function buildItinerary() {
  const btn = $("#buildBtn");
  const status = $("#buildStatus");
  btn.disabled = true;
  btn.textContent = "Building…";
  if (pendingImport()) {  // links/screenshots added but "Find the places" never pressed
    setStatus(status, "Adding the places from your social posts first…");
    await onImport();
  }
  setStatus(status, "Checking opening hours, subway routes and your budget. This can take 30 seconds.");
  try {
    state.itinerary = await api(`/trips/${state.tripId}/itinerary`, { method: "POST" });
    state.day = 0;
    renderItinerary();
    markSteps();
    setStatus(status, "");
  } catch (err) {
    setStatus(status, `Couldn't build the itinerary: ${err.message}`, true);
  } finally {
    btn.disabled = false;
    btn.textContent = "Rebuild with the latest votes";
  }
}

const hhmm = (iso) => {
  const [h, m] = iso.slice(11, 16).split(":").map(Number);
  return `${((h + 11) % 12) + 1}:${String(m).padStart(2, "0")} ${h < 12 ? "AM" : "PM"}`;
};
const fmtDate = (d) => new Date(`${d}T12:00`).toLocaleDateString("en-US", { weekday: "short", month: "short", day: "numeric" });
const fmtDateTime = (iso) => `${fmtDate(iso.slice(0, 10))}, ${hhmm(iso.replace(" ", "T"))}`;

function costLabel(c) {
  if (!c.price_known) return "Price n/a";
  if (c.price_basis === "typical") return `~${money(c.cost_per_person_usd)} (assumed)`;
  if (c.price_basis === "web_estimate") return c.cost_per_person_usd ? `~${money(c.cost_per_person_usd)} est.` : "Free (est.)";
  return c.cost_per_person_usd ? money(c.cost_per_person_usd) : "Free";
}

function rideHTML(leg) {
  if (!leg) return "";
  const steps = leg.steps.map((s) => s.mode === "WALK"
    ? `<li class="walk">Walk ${s.minutes} min</li>`
    : `<li>${bullet(s.line)} ${esc(s.from_stop || "")} to ${esc(s.to_stop || "")}${s.stops ? `, ${s.stops} stop${s.stops > 1 ? "s" : ""}` : ""}${s.headsign ? ` toward ${esc(s.headsign)}` : ""}</li>`).join("");
  const why = (leg.facts || []).find((f) => f.key.endsWith("fare_usd"))?.source || "";
  const free = /free transfer/.test(why) ? "free transfer" : /weekly cap/.test(why) ? "free (weekly cap)" : "free";
  const fare = leg.fare_usd == null ? "fare n/a" : leg.fare_usd === 0 ? free : money(leg.fare_usd);
  return `<div class="ride"><ul>${steps}<li class="total">${leg.duration_min} min, ${fare}</li></ul></div>`;
}

function stubHTML(facts) {
  const label = (k) => ({
    duration_min: "Travel time (min)", fare_usd: "Fare", name: "Name", address: "Address", hours: "Hours",
    cost_usd: "Cost per person", rating: "Rating", start: "Starts", venue: "Venue", tickets: "Tickets",
  })[k.split(".").pop()] || "Detail";
  const val = (f) => {
    const v = f.value;
    if (/(cost_usd|fare_usd)$/.test(f.key) && typeof v === "number") return v === 0 ? "Free" : money(v);
    if (Array.isArray(v)) return esc(v.join("; "));
    if (typeof v === "string" && v.startsWith("http")) return `<a href="${esc(v)}" target="_blank" rel="noopener">Open link</a>`;
    return esc(v);
  };
  return `<div class="stub"><ul>${facts.map((f) => `
    <li><span class="k">${label(f.key)}</span><span class="v">${val(f)}</span><span class="src">${esc(f.source)}</span></li>`).join("")}</ul></div>`;
}

function renderItinerary({ scroll = true } = {}) {
  const it = state.itinerary;
  $("#plan").hidden = false;
  $("#planTitle").textContent = it.title;
  $("#narrative").textContent = it.narrative;
  $("#advisories").innerHTML = it.warnings.map((w) => `<li>${esc(w)}</li>`).join("");

  const tabs = $("#dayTabs");
  tabs.innerHTML = it.days.map((d, i) => `
    <button role="tab" type="button" aria-selected="${i === state.day}" data-i="${i}">Day ${i + 1}<small>${esc(fmtDate(d.date))}, ${esc(d.neighborhood)}</small></button>`).join("");
  $$("button", tabs).forEach((b) => b.addEventListener("click", () => { state.day = Number(b.dataset.i); renderItinerary(); }));
  tabs.hidden = it.days.length < 2;

  renderDay(it.days[state.day]);
  renderReceipt(it);
  renderFit(it);
  if (scroll) $("#plan").scrollIntoView({ behavior: REDUCED ? "auto" : "smooth", block: "start" });
}

/* "Yeonji: 3 of 4", plus what's missing, so the group can see whether the plan is fair */
function renderFit(it) {
  $("#fitList").innerHTML = Object.keys(it.member_fit).map((name) => {
    const { got = [], missed = [] } = it.matches?.[name] || {};
    const total = got.length + missed.length;
    const note = !total ? "Open to anything" : missed.length ? `Got ${got.join(", ") || "none yet"}. Missing ${missed.join(", ")}.` : `Got ${got.join(", ")}.`;
    return `<li><span class="who">${esc(name)}</span><span class="bar"><span style="width:${total ? (got.length / total) * 100 : 100}%"></span></span>
      <span class="pct">${total ? `${got.length} of ${total}` : "Any"}</span><small>${esc(note)}</small></li>`;
  }).join("");
  const n = it.plans_compared || 1;
  $("#fitNote").textContent = n > 1 && Object.keys(it.member_fit).length > 1
    ? `We compared ${n} possible plans and picked the fairest one that keeps your meals and favorites.` : "";
}

/* Swap one stop for another that fits the time, budget and opening hours */
async function openSwap(btn, stop) {
  const box = document.getElementById(btn.getAttribute("aria-controls"));
  const open = btn.getAttribute("aria-expanded") === "true";
  btn.setAttribute("aria-expanded", String(!open));
  box.hidden = open;
  if (open) return;
  box.innerHTML = `<p>Finding places that fit…</p>`;
  const it = state.itinerary;
  const old = stop.candidate;
  try {
    const options = await api(`/trips/${state.tripId}/swap?stop=${encodeURIComponent(old.id)}`);
    if (!options.length) {
      box.innerHTML = `<p>Nothing else nearby fits this time and your budget.</p>`;
      return;
    }
    box.innerHTML = `<p>Swap ${esc(old.name)} for:</p>` + options.map(({ candidate: c, total_cost_per_person_usd: total }, i) => {
      const diff = total - it.total_cost_per_person_usd;
      const change = !c.price_known ? "check the price first" : Math.abs(diff) < 0.01 ? "same total" : `total ${money(Math.abs(diff))} ${diff > 0 ? "more" : "less"}`;
      const about = [c.rating && `${c.rating} stars`, c.cuisine || [...c.tags].join(", ")].filter(Boolean).join(", ");
      return `<button type="button" class="swap-option" data-i="${i}"><strong>${esc(c.name)}</strong><span>${costLabel(c)}</span><small>${esc(about)}</small><small>${change}</small></button>`;
    }).join("");
    $$(".swap-option", box).forEach((b) => b.addEventListener("click", async () => {
      const next = options[Number(b.dataset.i)].candidate;
      $$(".swap-option", box).forEach((x) => (x.disabled = true));
      $("p", box).textContent = `Swapping in ${next.name}…`;
      try {
        state.itinerary = await post(`/trips/${state.tripId}/swap`, { stop_id: old.id, new_id: next.id, built_at: it.built_at });
        renderItinerary({ scroll: false });
        setStatus($("#swapStatus"), `Swapped ${old.name} for ${next.name}. Your friends will see it too.`);
        $$("#line .swap-btn").find((x) => x.dataset.id === next.id)?.focus({ preventScroll: true });
      } catch (err) {
        box.innerHTML = `<p>${esc(err.message)}</p>`;
        if (err.status === 409) refreshTrip().catch(() => {});
      }
    }));
  } catch (err) {
    box.innerHTML = `<p>Couldn't find swaps: ${esc(err.message)}</p>`;
  }
}

function renderDay(day) {
  const firstLine = day.stops.flatMap((s) => s.leg_in?.steps || []).find((s) => s.line?.color);
  document.documentElement.style.setProperty("--line", firstLine?.line.color || "#0039a6");
  const start = state.trip.request.start_location;
  const parts = [`<li class="station endpoint"><div class="endpoint-label">${esc(start)}<small>Start, ${esc(fmtDate(day.date))}</small></div></li>`];
  if (!day.stops.length) parts.push(`<li class="station"><div class="endpoint-label">Nothing fit this day's limits.<small>Try a longer ride time (under More options) or a bigger budget.</small></div></li>`);
  const mins = (iso) => { const [h, m] = iso.slice(11, 16).split(":").map(Number); return h * 60 + m; };
  day.stops.forEach((s, i) => {
    const c = s.candidate;
    const id = `stub-${state.day}-${i}`;
    if (i > 0) {
      const gap = mins(s.start) - mins(day.stops[i - 1].end) - (s.leg_in?.duration_min || 0);
      if (gap >= 45) {
        const h = Math.floor(gap / 60), m = gap % 60;
        parts.push(`<li class="station free"><div class="endpoint-label">Free time, ${h ? `${h} h ` : ""}${m ? `${m} min` : ""}<small>Wander ${esc(day.neighborhood)} or rest up.</small></div></li>`);
      }
    }
    parts.push(`<li>${rideHTML(s.leg_in)}</li>`);
    parts.push(`
      <li class="station">
        ${DEMO ? "" : `<button class="swap-btn" type="button" data-i="${i}" data-id="${esc(c.id)}" aria-expanded="false" aria-controls="swap-${id}" aria-label="Swap ${esc(c.name)}" title="Swap this stop">Swap</button>`}
        <button class="station-btn" type="button" aria-expanded="false" aria-controls="${id}">
          <span class="st-time">${hhmm(s.start)}</span>
          <span class="st-name">${esc(c.name)}</span>
          <span class="st-cost">${costLabel(c)}</span>
          <span class="st-sub">Until ${hhmm(s.end)}${c.address ? `. ${esc(c.address.split(",").slice(0, 2).join(","))}` : ""}. Tap for details.</span>
        </button>
        <div id="${id}" hidden>${stubHTML([...(c.facts || []), ...(s.leg_in?.facts || []).slice(0, 2)])}</div>
        <div class="swap-box" id="swap-${id}" aria-live="polite" hidden></div>
      </li>`);
  });
  if (day.leg_home) {
    parts.push(`<li>${rideHTML(day.leg_home)}</li>`);
    parts.push(`<li class="station endpoint"><div class="endpoint-label">Back to ${esc(start)}</div></li>`);
  }
  const line = $("#line");
  line.innerHTML = parts.join("");
  setStatus($("#swapStatus"), "");
  $$(".swap-btn", line).forEach((btn) => btn.addEventListener("click", () => openSwap(btn, day.stops[Number(btn.dataset.i)])));
  $$(".station-btn", line).forEach((btn) => btn.addEventListener("click", () => {
    const open = btn.getAttribute("aria-expanded") === "true";
    btn.setAttribute("aria-expanded", String(!open));
    document.getElementById(btn.getAttribute("aria-controls")).hidden = open;
  }));
}

function renderReceipt(it) {
  const c = it.costs;
  const stops = it.days.flatMap((d) => d.stops).map((s) => s.candidate);
  const bucket = (k) => (k === "food" || k === "cafe" ? "food" : k === "event" ? "events" : "activities");
  const has = (b, test) => stops.some((s) => bucket(s.kind) === b && test(s));
  const note = (b) => [has(b, (s) => !s.price_known) && "some n/a", has(b, (s) => s.price_basis === "typical") && "incl. assumed"]
    .filter(Boolean).join(", ");
  const fareUnknown = it.days.flatMap((d) => [...d.stops.map((s) => s.leg_in), d.leg_home]).some((l) => l && l.fare_usd == null);
  $("#receiptMeta").textContent = `${it.days.length} day${it.days.length > 1 ? "s" : ""}`;
  $("#receiptItems").innerHTML = [
    ["Subway and bus", c.transit, fareUnknown ? "some n/a" : ""],
    ["Food and cafes", c.food, note("food")],
    ["Activities", c.activities, note("activities")],
    ["Events", c.events, note("events")],
  ].map(([label, v, n]) => `<li><span>${label}${n ? ` (${n})` : ""}</span><span>${money(v)}</span></li>`).join("");
  const unpriced = stops.filter((s) => !s.price_known).length;
  $("#receiptTotalLabel").textContent = unpriced ? "Known costs per person" : "Total per person";
  $("#receiptTotal").textContent = money(it.total_cost_per_person_usd) + (unpriced ? "+" : "");
  const cap = it.budget_per_person_usd;
  const assumed = stops.some((s) => s.price_known && s.price_basis === "typical");
  const assumedNote = assumed
    ? ". Includes assumed ticket prices, so not guaranteed: see notes" : "";
  $("#receiptCap").textContent = `${money(cap - it.total_cost_per_person_usd)} left of the $${cap} group budget${unpriced ? `, but ${unpriced} stop${unpriced > 1 ? "s have" : " has"} no price yet` : ""}${assumedNote}`;
  const over = it.total_cost_per_person_usd > cap;
  const stamp = $("#stamp");
  stamp.textContent = over ? "Over budget" : unpriced ? "Check prices" : assumed ? "Should fit" : "Fits budget";
  stamp.classList.toggle("unsure", !over && (unpriced > 0 || assumed));
  stamp.classList.toggle("over", over);
  stamp.classList.remove("show");
  const fill = $("#meterFill");
  fill.style.width = "0";
  const r = $("#receipt");
  r.classList.remove("printing");
  void r.offsetWidth;
  r.classList.add("printing");
  requestAnimationFrame(() => { fill.style.width = `${Math.min(100, (it.total_cost_per_person_usd / cap) * 100)}%`; stamp.classList.add("show"); });
}

/* ================================================================== */
/* Demo data (?demo=1): clearly labelled, never shown as live          */
/* ================================================================== */
const DEMO_SRC = "Demo data";
const L = {
  A: { name: "A", color: "#0039A6", text_color: "#FFFFFF", vehicle: "SUBWAY" },
  F: { name: "F", color: "#FF6319", text_color: "#FFFFFF", vehicle: "SUBWAY" },
  1: { name: "1", color: "#EE352E", text_color: "#FFFFFF", vehicle: "SUBWAY" },
  2: { name: "2", color: "#EE352E", text_color: "#FFFFFF", vehicle: "SUBWAY" },
  N: { name: "N", color: "#FCCC0A", text_color: "#000000", vehicle: "SUBWAY" },
  L: { name: "L", color: "#A7A9AC", text_color: "#FFFFFF", vehicle: "SUBWAY" },
};
const demo = { trip: null, swipes: [] };

function demoHoods() {
  const h = (id, name, borough, tags, blurb, mins, lines) => ({ id, name, borough, tags, blurb, travel_min: mins, lines, score: 0,
    facts: [{ key: `hood.${id}.travel_min`, value: mins, source: DEMO_SRC }] });
  return [
    h("dumbo", "DUMBO", "Brooklyn", ["nature", "cafes", "shopping"], "Waterfront parks under the Manhattan and Brooklyn Bridges.", 38, [L[2], L.A]),
    h("west-village", "West Village", "Manhattan", ["food", "cafes", "nightlife", "shopping"], "Tree-lined streets, small restaurants and late-night bars.", 24, [L[1]]),
    h("astoria", "Astoria", "Queens", ["food", "cafes", "museums"], "Greek tavernas, beer gardens and a film museum.", 41, [L.N]),
    h("williamsburg", "Williamsburg", "Brooklyn", ["food", "nightlife", "shopping", "cafes"], "Vintage shops, rooftop bars and a busy food scene.", 43, [L.A, L.L]),
    h("chinatown", "Chinatown", "Manhattan", ["food", "shopping"], "Dumplings, bakeries and busy market streets.", 29, [L[1]]),
    h("harlem", "Harlem", "Manhattan", ["food", "entertainment", "nightlife"], "Soul food, jazz clubs and historic theaters.", 12, [L[2]]),
  ];
}

function demoPlaces() {
  const p = (id, name, kind, tags, cost, rating, desc) => ({ id, name, kind, tags, cost_per_person_usd: cost, price_known: true, rating,
    description: desc, address: "Brooklyn, NY", score: 1,
    facts: [{ key: `place.${id}.rating`, value: `${rating} (demo)`, source: DEMO_SRC }, { key: `place.${id}.cost_usd`, value: cost, source: DEMO_SRC }] });
  return [
    p("bbp", "Brooklyn Bridge Park", "activity", ["nature"], 0, 4.8, "Piers, lawns and skyline views along the East River."),
    p("demo-pizza", "Demo pizzeria", "food", ["food"], 18, 4.5, "Sample listing for demo mode."),
    p("demo-cafe", "Demo cafe", "cafe", ["cafes"], 9, 4.4, "Sample listing for demo mode."),
    { id: "demo-show", name: "Demo jazz night", kind: "event", tags: ["entertainment"], price_known: false, cost_per_person_usd: 0, score: 1,
      fixed_start: `${demo.trip.request.start_date}T20:00:00`, description: "Sample event for demo mode.", facts: [] },
  ];
}

function demoItinerary() {
  const r = demo.trip.request;
  const d = r.start_date;
  const leg = (mins, steps, fare = null) => ({ from_name: "", to_name: "", duration_min: mins, fare_usd: fare, steps, facts: [{ key: "leg.duration_min", value: mins, source: DEMO_SRC }] });
  const walk = (m) => ({ mode: "WALK", minutes: m });
  const ride = (line, from, to, stops, m) => ({ mode: "SUBWAY", minutes: m, line, from_stop: from, to_stop: to, stops });
  const stop = (c, s, e, legIn) => ({ candidate: c, start: `${d}T${s}:00`, end: `${d}T${e}:00`, leg_in: legIn });
  const places = demoPlaces();
  const cap = Math.min(...r.members.map((m) => m.budget_cap_usd));
  return {
    title: "Demo: a DUMBO day by the water",
    narrative: "Ride the 2 down to Brooklyn, spend the morning on the piers, then pizza and coffee before a jazz night. This is sample data for the demo.",
    days: [{ date: d, neighborhood: "DUMBO", stops: [
      stop(places[0], "10:45", "12:15", leg(38, [walk(4), ride(L[1], "116 St-Columbia University", "96 St", 4, 6), ride(L[2], "96 St", "Clark St", 15, 24), walk(4)])),
      stop(places[1], "12:30", "13:45", leg(8, [walk(8)], 0)),
      stop(places[2], "14:00", "14:45", leg(5, [walk(5)], 0)),
      stop(places[3], "20:00", "22:00", leg(12, [walk(12)], 0)),
    ], leg_home: leg(41, [walk(6), ride(L.A, "High St", "59 St-Columbus Circle", 6, 22), ride(L[1], "59 St-Columbus Circle", "116 St-Columbia University", 7, 10), walk(3)]) }],
    costs: { transit: 0, food: 27, activities: 0, events: 0 },
    total_cost_per_person_usd: 27,
    budget_per_person_usd: cap,
    member_fit: Object.fromEntries(r.members.map((m, i) => [m.name, [0.75, 0.5, 1][i % 3]])),
    warnings: ["Subway fare not set: rides aren't in the total yet. Add it to app/data/fares.json.", "Price not available, not in the total: Demo jazz night."],
    facts: [],
  };
}

async function demoApi(path, opts = {}) {
  await new Promise((r) => setTimeout(r, 350));
  const method = opts.method || "GET";
  const body = opts.body && typeof opts.body === "string" ? JSON.parse(opts.body) : null;
  const tally = () => {
    const out = {};
    const latest = new Map(demo.swipes.map((s) => [`${s.item_id}|${s.member}`, s]));
    for (const s of latest.values()) {
      const v = (out[s.item_id] ||= { like: 0, dislike: 0, save: 0, name: s.name });
      v[s.action]++;
    }
    return out;
  };
  const tripView = () => ({ trip_id: "demo", request: demo.trip.request, budget_per_person_usd: Math.min(...demo.trip.request.members.map((m) => m.budget_cap_usd)), votes: tally(), saved: [], itinerary: null, submitted: demo.submitted || [] });

  if (method === "POST" && path === "/trips") {
    demo.trip = { request: body };
    return { trip_id: "demo", invite_path: "/join/demo" };
  }
  if (!demo.trip) {
    demo.trip = { request: { start_location: "Columbia University", start_date: new Date().toISOString().slice(0, 10), duration_days: 1, max_travel_min: 45,
      members: [{ name: "Riya", budget_cap_usd: 80, interests: ["food", "nature"], cuisines: [], veto: null }] } };
  }
  if (path.endsWith("/members")) { demo.trip.request.members.push(body); return { members: demo.trip.request.members.map((m) => m.name) }; }
  if (path.includes("/deck?")) {
    const q = new URLSearchParams(path.split("?")[1]);
    const voted = new Set(demo.swipes.filter((s) => s.member === q.get("member")).map((s) => s.item_id));
    const left = (q.get("kind") === "destination" ? demoHoods() : demoPlaces()).filter((x) => !voted.has(x.id));
    return { cards: left.slice(0, 5), more: left.length > 5 };
  }
  if (path.endsWith("/destinations")) return demoHoods();
  if (path.endsWith("/swipes")) { demo.swipes.push(body); const v = tally()[body.item_id]; return { item_id: body.item_id, votes: v }; }
  if (path.endsWith("/import")) return { results: [
    { verified: true, extracted: { name: "Brooklyn Bridge Park", evidence: "location tag on the post", source: "Screenshot" }, candidate: { name: "Brooklyn Bridge Park" } },
    { verified: false, extracted: { name: "Unnamed rooftop bar", evidence: "", source: "Screenshot" } },
  ], notices: ["Demo mode: nothing was actually read."] };
  if (path.endsWith("/itinerary")) return demoItinerary();
  if (path.endsWith("/submit")) { (demo.submitted ||= []).push(body.member); return { submitted: demo.submitted }; }
  return tripView();
}

/* ================================================================== */
/* Init                                                                */
/* ================================================================== */
(function init() {
  if (DEMO) $("#demoBanner").hidden = false;
  tickClock();
  setInterval(tickClock, 30_000);
  renderBoard(PLACEHOLDER_HOODS.map((name) => ({ name })));
  wireControls();

  $("#setupForm").addEventListener("submit", onSetup);
  $("#inviteBtn").addEventListener("click", copyInvite);
  $("#copyInvite").addEventListener("click", copyInvite);
  $("#btnYes").addEventListener("click", () => swipe("like"));
  $("#btnNo").addEventListener("click", () => swipe("dislike"));
  $("#btnSave").addEventListener("click", () => swipe("save"));
  $("#tabHoods").addEventListener("click", () => { selectTab("hoods"); loadDestinations(); });
  $("#tabPlaces").addEventListener("click", showPlaces);
  $("#hoodPick").addEventListener("change", showPlaces);
  $("#importForm").addEventListener("submit", onImport);
  $("#importText").addEventListener("input", updateImportBtn);
  $("#buildBtn").addEventListener("click", buildItinerary);
  $("#submitBtn").addEventListener("click", submitPreferences);
  const dz = $("#dropzone");
  ["dragenter", "dragover"].forEach((ev) => dz.addEventListener(ev, (e) => { e.preventDefault(); dz.classList.add("over"); }));
  ["dragleave", "drop"].forEach((ev) => dz.addEventListener(ev, (e) => { e.preventDefault(); dz.classList.remove("over"); }));
  dz.addEventListener("drop", (e) => addFiles(e.dataTransfer.files));
  $("#fileInput").addEventListener("change", (e) => addFiles(e.target.files));

  document.addEventListener("keydown", (e) => {
    if ($("#discover").hidden || e.target.closest("input, textarea, select")) return;
    const map = { ArrowRight: "like", ArrowLeft: "dislike", ArrowUp: "save" };
    if (map[e.key]) { e.preventDefault(); swipe(map[e.key]); }
  });

  // Friends' joins and votes show up without reloading
  setInterval(() => { if (state.tripId && !document.hidden && !DEMO) refreshTrip().catch(() => {}); }, 15_000);

  const m = location.pathname.match(/^\/join\/([\w-]+)/);
  if (m) openJoin(m[1]);
  markSteps();
})();