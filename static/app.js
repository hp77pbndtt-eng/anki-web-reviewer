const $ = (id) => document.getElementById(id);
const VERSION = new URL(document.currentScript.src).search;
const frame = $("card");
let now = null; // the card on screen, as the server sent it
let side = "none"; // "question", "answer" or "none"
let busy = false;
let deck = null; // the deck being studied
const touch = matchMedia("(hover: none) and (pointer: coarse)"); // the same test as in app.css
let shownAt = 0;
let changedAt = 0; // when the screen last changed
let media = "";
let frameReady = null;

class ApiError extends Error {
  constructor(message, code) { super(message); this.code = code; }
}

const NO_CONNECTION = "Can't connect right now. Check your connection and try again.";
const QUICK = ["study", "answer", "compare", "undo", "act", "adding", "add", "add-check", "browse", "change", "note", "edit", "graphs"]; // give up on these soon, to go on offline

async function api(path, data = {}) {
  let res, reply;
  try {
    res = await fetch(`/api/${path}`, {
      method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(data),
      signal: AbortSignal.timeout(QUICK.includes(path) ? 10e3 : 120e3),
    });
    reply = await res.json();
  } catch {
    // No reply, or one that isn't from this server, such as an error page or a Wi-Fi login page.
    throw new ApiError(NO_CONNECTION, "offline");
  }
  if (!res.ok) throw new ApiError(reply.error || "Something went wrong. Try again.", reply.code);
  offline.setClock(reply.time);
  return reply;
}

// Without a connection, saved decks are used and answers wait on this device.
let away = false;
let held = ""; // a message to show at the next chance
const app = { deck: () => deck };

async function reachable() {
  try {
    const res = await fetch("/health", { cache: "no-store", signal: AbortSignal.timeout(5000) });
    return res.ok && (await res.text()) === "ok";
  } catch { return false; }
}

async function sendWaiting() {
  const { skipped, refused, stuck } = await offline.flush();
  adding.showWaiting();
  if (refused) held = `${refused === 1 ? "A note you added offline wasn't" : `${refused} notes you added offline weren't`} accepted. Press Add to see why.`;
  if (stuck) held = `${held ? `${held} ` : ""}${stuck === 1 ? "An offline edit wasn't" : `${stuck} offline edits weren't`} saved. Your text is under the deck list.`;
  if (skipped) {
    held = `${held ? `${held} ` : ""}${skipped} offline ${skipped === 1 ? "review wasn't" : "reviews weren't"} used, because ${skipped === 1 ? "that card was" : "those cards were"} reviewed later, suspended or removed on another device.`;
  }
}

let looking = false;
async function look() {
  if (!away || looking || document.hidden) return;
  looking = true;
  try {
    if (await reachable()) {
      await sendWaiting();
      if (!media) ({ media } = await api("decks")); // the page was opened offline
      away = false;
      if (settings.now.points && !$("study").hidden) games.show(settings.now.denkard);
      if (!$("browse").hidden) await browser.refresh();
      else if (!$("stats").hidden) await stats.refresh();
      else if (!$("decks").hidden || (!$("study").hidden && !now)) await once($("decks").hidden ? () => enter(deck.id) : () => openDecks());
      else {
        $("undo").disabled = true; // those answers have been sent
        notice("You're back online.");
      }
    }
  } catch (err) {
    if (err.code !== "offline") { away = false; failed(err); }
  }
  looking = false;
}
setInterval(look, 10e3);
addEventListener("online", look);
document.addEventListener("visibilitychange", look);

function notice(text) {
  text = [held, text].filter(Boolean).join(" ");
  held = "";
  $("notice").textContent = text || "";
  $("notice").hidden = !text;
}

function view(name) {
  for (const id of ["login", "decks", "browse", "stats", "study"]) $(id).hidden = id !== name;
  if (name !== "study") { $("toast").textContent = ""; side = "none"; now = null; send({ type: "clear" }); }
}

function failed(err) {
  if (err.code === "login") {
    view("login");
    notice("");
    $("login-error").textContent = err.message === "Please log in." ? "" : err.message;
  } else {
    console.error(err);
    notice(err.message);
  }
}

// Runs one action at a time, so a double tap can't answer two cards.
async function once(fn) {
  if (busy) return;
  busy = true;
  document.body.setAttribute("aria-busy", "true");
  try { await fn(); } catch (err) { failed(err); }
  busy = false;
  document.body.removeAttribute("aria-busy");
}

// Decks
async function openDecks(sync = false) {
  await offline.ready;
  const saved = await offline.list();
  try {
    if (saved.length && !(await reachable())) throw new ApiError(NO_CONNECTION, "offline");
    await sendWaiting();
    const data = await api("decks", { sync });
    away = false;
    await offline.setUser(data.user);
    showDecks(data);
    await offline.refresh(data.media, data.decks);
    showSaved();
    extras();
  } catch (err) {
    if (err.code !== "offline" || !saved.length) throw err;
    away = true;
    const n = (await offline.waiting()).length, m = (await offline.notes()).length;
    const k = (await offline.changes()).filter((c) => !c.problem).length;
    const waiting = [n && `${n} ${n === 1 ? "review" : "reviews"}`, m && `${m} new ${m === 1 ? "note" : "notes"}`, k && `${k} ${k === 1 ? "change" : "changes"}`].filter(Boolean).join(", ");
    showDecks({ decks: saved, today: "", local: true });
    extras();
    notice(`You're offline. These decks are saved on this device.${waiting ? ` ${waiting} will be sent when you're back online.` : ""}`);
  }
}

const AMOUNTS = new Map([["today", "Due today"], ["3", "Next 3 days"], ["7", "Next 7 days"], ["14", "Next 14 days"], ["all", "Every card"]]);
const bytes = (n) => (n < 1e6 ? `${Math.max(1, Math.round(n / 1e3))} KB` : n < 1e9 ? `${(n / 1e6).toFixed(n < 1e7 ? 1 : 0)} MB` : `${(n / 1e9).toFixed(1)} GB`);
let progress = "";

// Offline edits that clashed with one made elsewhere. The text stays until it's deleted here.
async function showStuck() {
  const list = (await offline.changes()).filter((c) => c.problem);
  $("stuck").hidden = !list.length;
  $("stuck-list").replaceChildren(...list.map((c) => {
    const li = document.createElement("li"), drop = Object.assign(document.createElement("button"), { type: "button", className: "quiet", textContent: "Delete my version" });
    li.append(Object.assign(document.createElement("p"), { className: "error", textContent: c.problem }));
    for (const [name, [, text]] of Object.entries(c.fields)) {
      li.append(Object.assign(document.createElement("label"), { textContent: `Your ${name}` }), Object.assign(document.createElement("textarea"), { readOnly: true, value: text.replace(/<br\s*\/?>/gi, "\n") }));
    }
    drop.addEventListener("click", async () => {
      if (drop.textContent !== "Really delete?") { drop.textContent = "Really delete?"; return; }
      await offline.dropChange(c.at);
      showStuck();
    });
    li.append(drop);
    return li;
  }));
}

async function showSaved() {
  showStuck();
  $("offline").hidden = away;
  if (away) return;
  const { choice, decks } = await offline.about(), what = (d) => AMOUNTS.get(String(d.amount)).toLowerCase();
  const names = decks.map((d) => `${d.name.replaceAll("::", " › ")} (${what(d)})`);
  $("saved").textContent = progress || (choice ? `Saved for offline: all decks, ${what(choice)}` : names.length ? `Saved for offline: ${names.join(", ")}` : "Decks you open are saved for offline.");
}

// The parts of the deck list that people can turn on in Settings.
function extras() {
  if ($("decks").hidden) return;
  games.show(settings.now.denkard);
  showHeat();
}

// The last numbers are shown again without a connection, with the reviews made since.
async function showHeat() {
  if (!settings.now.heatmap) return heatmap.show(null);
  let data = null;
  if (!away) {
    try { data = await api("stats"); offline.remember("stats", data); } catch (err) { if (err.code !== "offline") console.warn("heatmap:", err); }
  }
  data ??= await offline.recall("stats");
  if (!$("decks").hidden && settings.now.heatmap) heatmap.show(data, away ? await offline.waiting() : []);
}

let leaderboard = false; // the server can turn it off for everyone
function showDecks(data) {
  $("settings").hidden = !!data.local;
  if (!data.local) {
    media = data.media;
    $("who").textContent = data.user;
    settings.arrived(data.settings);
    leaderboard = data.denkard;
  }
  document.querySelector("#decks footer").hidden = !!data.local;
  $("decks").classList.toggle("local", !!data.local);
  showSaved();
  $("today").textContent = data.today;
  if (!data.local) $("source").hidden = !data.source;
  if (data.source) $("source").href = data.source;
  $("deck-list").replaceChildren(...data.decks.map((d) => {
    const li = Object.assign(document.createElement("li"), { deck: d }), b = document.createElement("button");
    b.className = "deck";
    b.style.setProperty("--level", d.level - 1);
    b.setAttribute("aria-label", `${d.name}: ${d.new} new, ${d.learn} learning, ${d.review} due`);
    for (const [text, cls] of [[d.name, ""], [d.new, "new"], [d.learn, "learn"], [d.review, "due"]]) {
      const s = document.createElement("span");
      s.textContent = text;
      s.className = text === 0 ? "zero" : cls;
      b.append(s);
    }
    b.addEventListener("click", () => once(() => openStudy(d.id)));
    const more = document.createElement("button");
    more.className = "deck-more";
    more.textContent = "⋯";
    more.setAttribute("aria-label", `Options for ${d.name}`);
    more.addEventListener("click", () => deckMenu(d));
    const row = document.createElement("div");
    row.className = "deck-row";
    row.append(b, ...(data.local ? [] : [more]));
    li.append(row);
    return li;
  }));
  $("no-decks").hidden = data.decks.length > 0;
  view("decks");
  const waiting = data.unsynced ? `${data.unsynced} ${data.unsynced === 1 ? "change is" : "changes are"} saved here and will sync later. ` : "";
  if (!data.local) notice(data.lost
    ? `A big change on another device replaced this copy, so your last ${data.lost} ${data.lost === 1 ? "review or change" : "reviews and changes"} here couldn't be kept.`
    : data.problem ? `${data.problem} ${waiting}` : "");
}

// Card frame
function loadFrame() {
  frameReady ??= new Promise((resolve) => {
    addEventListener("message", (e) => {
      if (e.source !== frame.contentWindow) return;
      const msg = e.data ?? {};
      if (msg.type === "ready") resolve();
      else if (speech.heard(e)) return;
      else if (msg.type === "typed") typedReply?.(String(msg.text ?? ""));
      else if (msg.type === "key") key(String(msg.key));
      else if (msg.type === "tap") tap(msg.side);
    });
    frame.src = `/frame${VERSION}`;
  });
  return frameReady;
}
let typedReply = null;
const send = (msg) => { if (frame.src) frame.contentWindow.postMessage(msg, "*"); };
const askTyped = () => new Promise((resolve) => {
  const timer = setTimeout(() => resolve(""), 1000);
  typedReply = (text) => { clearTimeout(timer); typedReply = null; resolve(text); };
  send({ type: "get-typed" });
});

// Study
async function openStudy(id) {
  offline.seal();
  await enter(id);
  if (!away) offline.save(id, media, { used: true });
}

// Opens a deck at its next card, from the server if possible.
async function enter(id) {
  let data;
  if (!away) {
    try {
      await sendWaiting();
      data = await api("study", { deck: id });
    } catch (err) {
      if (err.code !== "offline" || !(await offline.has(id))) throw err;
      away = true;
    }
  }
  data ??= await offline.next(id);
  view("study");
  await loadFrame();
  showCard(data);
}

// After a change that isn't an answer, the saved copy of the deck is out of date.
let resave;
function outdated() {
  if (away || !deck) return;
  const id = deck.id;
  offline.stale(id);
  clearTimeout(resave);
  resave = setTimeout(async () => { if (!away && (await offline.has(id))) offline.save(id, media); }, 3000);
}
const online = () => { if (away || now?.local) throw new ApiError(away ? "That needs a connection." : "You're back online. Answer this card first, then try again."); };
// Tries a change on the server, or makes it on this device if the connection is gone.
async function either(there, here, saved) {
  if (!away) {
    try { return await there(); } catch (err) {
      if (err.code !== "offline" || !(await saved())) throw err;
      away = true;
    }
  }
  return here();
}

function showCard(data) {
  deck = data.deck;
  now = data.card ? { ...data.card, nonce: Array.from(crypto.getRandomValues(new Uint8Array(12)), (b) => b.toString(16)).join("") } : null;
  $("undo").disabled = !data.undo;
  $("counts").replaceChildren(...[["new", data.counts.new, "new"], ["learn", data.counts.learn, "learn"], ["review", data.counts.review, "due"]].map(([queue, n, cls]) => {
    const s = document.createElement("span");
    s.textContent = n;
    s.className = `${cls}${now && data.queue === queue ? " now" : ""}`;
    s.title = { new: "New", learn: "Learning", due: "Due" }[cls];
    return s;
  }).flatMap((s, i) => (i ? [" + ", s] : [s])));
  $("controls").classList.remove("answering");
  frame.hidden = $("controls").hidden = !now;
  $("done").hidden = !!now;
  $("done-custom").hidden = deck.filtered || data.local;
  $("done-unbury").hidden = !data.buried;
  $("done-text").textContent = data.local ? "You've reviewed every card that's ready on this device." : "There are no more cards due in this deck right now.";
  $("done-note").textContent = data.local ? `${data.waits ? "Some will come back in a while. " : ""}Any others will load when you're back online.` : data.limited ? "More cards are waiting beyond today's limit. Custom study can raise it." : data.buried ? "Some cards were buried until tomorrow." : "";
  showMarks(now?.flag, now?.marked);
  if (now && !now.local) offline.adopt(data.card);
  $("ratings").hidden = true;
  $("show").hidden = false;
  notice(data.local ? (away ? "Offline. Reviews are saved on this device." : "") : data.problem ? `${data.problem} Your reviews are saved here and will sync later.` : data.changed ? "This card changed on another device, so here's the next one." : "");
  points.show();
  if (!now) { side = "none"; send({ type: "clear" }); return; }
  $("ratings").querySelectorAll("button").forEach((b, i) => { b.querySelector("small").textContent = now.buttons[i]; });
  side = "question";
  shownAt = changedAt = performance.now();
  speech.expect(now);
  send({ type: "question", look: settings.look(), touch: touch.matches, media, files: now.blobs, question: now.question, answer: now.answer, cls: now.class, sounds: now.autoplay ? now.soundsQuestion : [] });
}

const reveal = () => once(async () => {
  if (side !== "question") return;
  let answer = now.answer;
  if (now.typed) {
    const typed = await askTyped();
    let html = null;
    if (!away) {
      try { ({ html } = await api("compare", { card: now.id, typed })); } catch (err) { if (err.code !== "offline") throw err; }
    }
    html ??= offline.compare(typed, now);
    answer = answer.replace("<!--typed-answer-->", () => html);
  }
  side = "answer";
  send({ type: "answer", answer, cls: now.class, sounds: now.autoplay ? now.soundsAnswer : [] });
  $("show").hidden = true;
  $("ratings").hidden = false;
  $("controls").classList.add("answering");
  changedAt = performance.now();
});

const rate = (rating) => once(async () => {
  if (side !== "answer") return;
  const ms = Math.round(performance.now() - shownAt);
  const button = document.querySelector(`[data-rating="${rating}"]`);
  button.classList.add("hit");
  const card = now, at = offline.clock();
  try {
    if (!away && !card.local) {
      try {
        const data = await api("answer", { card: card.id, reps: card.reps, nonce: card.nonce, rating, ms, at });
        if (!data.changed) { offline.note(card.id, data, at); points.answered(card, at); }
        return showCard(data);
      } catch (err) {
        if (err.code !== "offline" || !(await offline.has(deck.id))) throw err;
        away = true; // the same answer is sent again later; the server knows it by its time
      }
    }
    await offline.answer(card, rating, ms, at);
    await enter(deck.id);
  } finally {
    button.classList.remove("hit");
  }
});

// A tap on the card itself, on a touch screen.
function tap(half) {
  if ($("study").hidden || !now || performance.now() - changedAt < 300) return; // the second half of a double tap
  if (side === "question") reveal();
  else if (side === "answer") rate(half === "left" ? 1 : 3);
}

const undo = () => once(async () => {
  if ($("study").hidden || $("undo").disabled) return;
  const card = await offline.undo();
  if (card) return showCard(await offline.next(deck.id, card));
  online();
  const data = await api("undo");
  points.undone(data.card);
  showCard(data);
  outdated();
});

const isUndo = (e) => (e.metaKey || e.ctrlKey) && !e.shiftKey && !e.altKey && !e.repeat && e.key.toLowerCase() === "z";

function key(k) {
  if (document.querySelector("dialog[open]")) return;
  if (k === "undo" || k === "u") return undo();
  if ($("study").hidden || !now) return;
  if (side === "question" && (k === " " || k === "Enter")) reveal();
  else if (side === "answer" && (k === " " || k === "Enter")) rate(3);
  else if (side === "answer" && "1234".includes(k)) rate(Number(k));
  else if (/^flag[1-7]$/.test(k)) flag(Number(k[4]));
  else if (k === "m") openMenu();
  else MENU.find((item) => item.key === k)?.run();
}

$("show").addEventListener("click", reveal);
for (const b of $("ratings").querySelectorAll("button")) b.addEventListener("click", () => rate(Number(b.dataset.rating)));
$("undo").addEventListener("click", undo);
for (const id of ["back", "done-back"]) $(id).addEventListener("click", () => once(() => openDecks()));
$("sync").addEventListener("click", () => once(() => openDecks(true)));
$("settings").addEventListener("click", () => settings.open(leaderboard));
$("add").addEventListener("click", () => once(() => adding.open()));
$("browse-open").addEventListener("click", () => once(() => browser.open()));
addEventListener("keydown", (e) => {
  if (isUndo(e) && !$("study").hidden && !document.querySelector("dialog[open]")) {
    e.preventDefault();
    undo();
    return;
  }
  if (document.querySelector("dialog[open]")) return;
  if (e.ctrlKey && !e.metaKey && !e.altKey && "1234567".includes(e.key) && !$("study").hidden) {
    e.preventDefault();
    key(`flag${e.key}`);
    return;
  }
  if (e.metaKey || e.ctrlKey || e.altKey || e.repeat) return;
  if (e.key === "a" && !$("decks").hidden) { e.preventDefault(); once(() => adding.open()); return; }
  if (e.key === "t" && !$("decks").hidden) { e.preventDefault(); once(() => stats.open()); return; }
  if (e.key === "b" && !$("decks").hidden) { e.preventDefault(); once(() => browser.open()); return; }
  if ($("study").hidden) return;
  // Let Space and Enter press a button that has keyboard focus.
  if ((e.key === " " || e.key === "Enter") && e.target.closest?.("button")) return;
  if (e.key === " ") e.preventDefault();
  key(e.key);
});

// Menus
let toastTimer;
function toast(text) {
  $("toast").textContent = text;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { $("toast").textContent = ""; }, 3500);
}

const FLAGS = ["No flag", "Red", "Orange", "Green", "Blue", "Pink", "Turquoise", "Purple"];
function showMarks(flagged = 0, marked = false) {
  if (now) Object.assign(now, { flag: flagged, marked });
  const make = (cls, text, label) => Object.assign(document.createElement("span"), { className: cls, textContent: text, title: label });
  $("status").replaceChildren(...(marked ? [make("star", "★", "Marked")] : []), ...(flagged ? [make(`f${flagged}`, "⚑", `${FLAGS[flagged]} flag`)] : []));
}

// Changes the card on screen. Everything here can be undone.
const act = (action, value, done) => once(async () => {
  if (!now) return;
  if (action === "mark" && now.marked) action = "unmark";
  let data = null;
  if (!offline.can(action)) online();
  if (!now.local) data = await either(() => api("act", { card: now.id, action, value }), () => null, () => offline.can(action) && offline.has(deck.id));
  if (!data) {
    await offline.change([now.id], action, value);
    if (action === "flag" || action.endsWith("mark")) {
      showMarks(action === "flag" ? value : now.flag, action === "flag" ? now.marked : action === "mark");
      $("undo").disabled = false;
    } else {
      showCard(await offline.next(deck.id));
      toast(`${done}. Undo brings it back.`);
    }
    return;
  }
  outdated();
  if ("card" in data) {
    showCard(data);
    if (!data.changed) toast(`${done}. Undo brings it back.`);
  } else {
    showMarks(data.flag, data.marked);
    $("undo").disabled = !data.undo;
  }
});
const flag = (n) => act("flag", now?.flag === n ? 0 : n);

const MENU = [
  { name: "Edit", key: "e", run: () => openEdit() },
  { name: "Replay audio", key: "r", run: () => now && send({ type: "replay", sounds: side === "answer" ? now.soundsAnswer : now.soundsQuestion }) },
  { name: "Mark note", key: "*", run: () => act("mark") },
  { name: "Bury card", key: "-", run: () => act("bury-card", null, "Card hidden until tomorrow") },
  { name: "Bury note", key: "=", run: () => act("bury-note", null, "Note hidden until tomorrow") },
  { name: "Suspend card", key: "@", run: () => act("suspend-card", null, "Card suspended") },
  { name: "Suspend note", key: "!", run: () => act("suspend-note", null, "Note suspended") },
  { name: "Set due date…", run: () => openDue(async (value) => {
    online();
    showCard(await api("act", { card: now.id, action: "due", value }));
    outdated();
    toast("Due date set. Undo brings it back.");
  }) },
  { name: "Reset card", run: () => act("reset", null, "Card reset to new") },
  { name: "Card info", key: "i", run: () => { online(); openInfo(now.id); } },
];

function item(name, hint, run, box) {
  const b = document.createElement("button");
  b.className = "item";
  b.append(name);
  if (hint && !touch.matches) b.append(Object.assign(document.createElement("kbd"), { textContent: hint.toUpperCase() }));
  b.addEventListener("click", () => { box.close(); run(); });
  return b;
}

function openMenu() {
  if (!now) return;
  $("menu").querySelector(".flags").replaceChildren(...FLAGS.map((name, n) => {
    const b = document.createElement("button");
    b.textContent = n ? "⚑" : "⚐";
    b.className = `f${n}`;
    b.title = n ? `${name} flag` : name;
    b.setAttribute("aria-label", b.title);
    b.setAttribute("aria-pressed", String(now.flag === n));
    b.addEventListener("click", () => { $("menu").close(); act("flag", n); });
    return b;
  }));
  $("menu-items").replaceChildren(...MENU
    .filter((m) => m.key !== "r" || (side === "answer" ? now.soundsAnswer : now.soundsQuestion).length)
    .map((m) => item(m.key === "*" && now.marked ? "Unmark note" : m.name, m.key, m.run, $("menu"))));
  $("menu").showModal();
}

function deckMenu(d) {
  const box = $("deck-menu"), run = (action) => () => once(async () => { showDecks(await api("deck", { deck: d.id, action })); });
  $("deck-menu-name").textContent = d.name;
  $("deck-items").replaceChildren(...(d.filtered
    ? [item("Rebuild", "", run("rebuild"), box), item("Empty", "", run("empty"), box), item("Delete (cards go back to their decks)", "", run("delete"), box)]
    : [item("Browse cards", "", () => once(() => browser.open(d.id)), box), item("Add cards…", "", () => once(() => adding.open(d.id)), box), item("Custom study", "", () => openCustom(d.id), box), item("Unbury cards", "", run("unbury"), box), item("Options…", "", () => options.open(d), box), item("Statistics", "", () => once(() => stats.open(d.id)), box)]));
  $("deck-items").append(item("Offline copy…", "", () => openOffline(d), box));
  box.showModal();
}

// Offline copies: how much of one deck, or of all of them, to keep on this device.
let keeping = null;
const openOffline = (d) => once(async () => {
  const { choice, decks } = await offline.about(), saved = d ? decks.find((x) => x.id === d.id) : choice;
  const tops = [...$("deck-list").querySelectorAll("li")].map((li) => li.deck).filter((x) => x.level === 1);
  keeping = { deck: d, list: d ? [d] : tops, amount: saved?.amount ?? "today" };
  $("offline-name").textContent = d ? `Offline copy of ${d.name}` : "Offline copy of all decks";
  $("offline-about").textContent = d?.filtered ? "A study deck is saved as it is now." : "Reviews need no connection for as long as you choose here. The copy updates whenever you open this page.";
  $("offline-media").checked = saved?.media ?? true;
  $("offline-remove").hidden = d ? !saved : !decks.length;
  $("offline-remove").textContent = d ? "Remove" : "Remove all";
  $("offline-space").textContent = "";
  const amounts = [...AMOUNTS].filter(([a]) => !d?.filtered || a === "today");
  const label = ([amount, name], size) => {
    const row = document.createElement("label"), pick = Object.assign(document.createElement("input"), { type: "radio", name: "amount", value: amount, checked: amount === String(keeping.amount) });
    row.append(pick, Object.assign(document.createElement("span"), { textContent: d?.filtered ? "All its cards" : name }), Object.assign(document.createElement("small"), { className: "dim", textContent: size }));
    return row;
  };
  const show = (sizes) => {
    keeping.amount = document.querySelector("[name=amount]:checked")?.value ?? keeping.amount;
    const media = $("offline-media").checked;
    $("offline-amounts").replaceChildren(...amounts.map((a) => {
      const s = sizes?.find((x) => String(x.amount) === a[0]);
      return label(a, s ? `${s.cards.toLocaleString()} ${s.cards === 1 ? "card" : "cards"}, ${bytes(s.text + (media ? s.media : 0))}` : sizes ? "" : "…");
    }));
  };
  show();
  openBox("offline-box");
  const mine = keeping;
  const [reply, space] = await Promise.all([api("sizes", d ? { deck: d.id } : {}), navigator.storage?.estimate?.().catch(() => null)]);
  if (keeping !== mine) return;
  mine.sizes = reply.sizes;
  mine.show = () => show(reply.sizes);
  mine.show();
  if (space?.quota) $("offline-space").textContent = `About ${bytes(space.quota - space.usage)} free for this site on this device.`;
});
$("offline-media").addEventListener("change", () => keeping?.show?.());
$("offline").addEventListener("click", () => openOffline(null));
$("offline-remove").addEventListener("click", () => {
  const { deck: d } = keeping;
  $("offline-box").close();
  once(async () => {
    await (d ? offline.remove(d.id) : offline.removeAll());
    if (d && (await offline.about()).choice) await offline.keepAll(null); // otherwise it would come back
    showSaved();
    toast("Removed from this device");
  });
});
$("offline-box").querySelector("form").addEventListener("submit", (e) => {
  e.preventDefault();
  const value = document.querySelector("[name=amount]:checked").value, amount = Number(value) || value, files = $("offline-media").checked, { deck: d, list } = keeping;
  $("offline-box").close();
  keepOffline(d, list, amount, files);
});

// Runs in the background, so reviewing can go on meanwhile.
async function keepOffline(d, list, amount, files) {
  const say = (text) => { progress = text; showSaved(); };
  try {
    if (!d) await offline.keepAll({ amount, media: files });
    let left = 0;
    for (const [i, x] of list.entries()) {
      const name = `${x.name}${list.length > 1 ? ` (deck ${i + 1} of ${list.length})` : ""}`;
      say(`Saving ${name}…`);
      await offline.keep(x.id, media, { amount, files, progress: (kind, n, all) => say(`Saving ${name}: ${n.toLocaleString()} of ${all.toLocaleString()} ${kind === "cards" ? "cards" : "pictures and sounds"}`) });
      const now = (await offline.about()).decks.find((y) => y.id === x.id);
      if (!now?.done) throw new ApiError("Some reviews are still waiting to be sent. Try again in a moment.");
      left += now.left;
    }
    say("");
    toast(left ? `Saved, except ${left} ${left === 1 ? "file" : "files"} that couldn't be downloaded` : "Saved for offline");
  } catch (err) {
    say("");
    if (err.code === "login") failed(err);
    else notice(`The offline copy isn't finished. ${err.message} It carries on the next time you open the deck list.`);
  }
}

// Boxes with a form stay open, showing the reason, if saving fails.
function openBox(id) {
  const box = $(id), error = box.querySelector(".error");
  if (error) error.textContent = "";
  box.showModal();
}
const submit = (id, fn) => $(id).querySelector("form").addEventListener("submit", (e) => {
  e.preventDefault();
  once(async () => {
    const error = $(id).querySelector(".error");
    error.textContent = "";
    try {
      await fn();
      $(id).close();
    } catch (err) {
      if (err.code === "login") { $(id).close(); throw err; }
      error.textContent = err.message;
    }
  });
});
for (const b of document.querySelectorAll("dialog .close")) b.addEventListener("click", () => b.closest("dialog").close());
for (const id of ["menu", "deck-menu"]) $(id).addEventListener("click", (e) => { if (e.target === $(id)) $(id).close(); });

let editing = null;
const openEdit = () => now && editCard(now.id, now.local ? now : null, async (result, shows) => {
  if (result) showCard(result);
  else showCard(await offline.next(deck.id, now.id));
  outdated();
  toast(shows ? "Saved" : "Saved. This card shows the change once you're back online.");
});
// Edits any card's note. `local` is its saved copy, if that's what is on screen.
const editCard = (id, local, done, browse = false) => once(async () => {
  let data = null;
  if (!local) data = await either(() => api("note", { card: id, browse }), () => null, () => offline.card(id));
  if (data?.changed) return showCard(data);
  if (!data) {
    const card = await offline.card(id);
    if (!card?.fields) throw new ApiError("That needs a connection.");
    data = { local: true, tags: card.tags.join(" "), fields: card.fields.map(([name, value]) => ({ name, value })) };
  }
  editing = { ...data, card: id, done, browse };
  $("edit-tags").value = data.tags;
  openBox("edit-box");
  await editBox.set(data.fields.map((f) => ({ name: f.name, html: f.value })), data.cloze ?? data.fields.some((f) => /\{\{c\d+::/.test(f.value)));
  if (!touch.matches) editBox.focus();
});
const editBox = makeEditor("edit-editor", {
  submit: () => $("edit-box").querySelector("form").requestSubmit(),
  failed: (text) => { $("edit-box").querySelector(".error").textContent = text; },
});
submit("edit-box", async () => {
  const fields = {}, values = await editBox.get();
  editing.fields.forEach((f, i) => { if (values[i] !== f.value) fields[f.name] = values[i]; });
  if (!Object.keys(fields).length && $("edit-tags").value === editing.tags) return;
  const { card, mod, browse, done } = editing, tags = $("edit-tags").value;
  if (JSON.stringify(fields).length > 200_000) throw new ApiError("That's too long for one note.");
  const first = editing.fields[0];
  if (blank(fields[first.name] ?? first.value)) throw new ApiError("The first field can't be empty.");
  let shows = true, result = null;
  if (!editing.local) result = await either(async () => { await offline.sendPictures(Object.values(fields).join(" ")); return api("edit", { card, mod, fields, tags, browse }); }, () => null, () => offline.card(card));
  if (!result) shows = await offline.edit(card, fields, [...new Set(tags.split(/\s+/).filter(Boolean))]);
  await done(result, shows);
});
let setDue = null;
const openDue = (fn) => { setDue = fn; openBox("due-box"); };
submit("due-box", () => setDue($("due-days").value.trim()));

const openInfo = (id, browse = false) => once(async () => {
  const x = await api("info", { card: id, browse });
  if (x.changed) return showCard(x);
  const date = (t) => new Date(t * 1000).toLocaleDateString(undefined, { dateStyle: "medium" });
  const span = (secs) => (secs >= 86400 ? `${+(secs / 86400).toFixed(1)} days` : secs >= 3600 ? `${+(secs / 3600).toFixed(1)} hours` : `${Math.round(secs / 60)} min`);
  const rows = [["Deck", x.deck], ["Note type", x.notetype], ["Card type", x.type], ["Preset", x.preset], ["Added", date(x.added)],
    ["First review", x.first && date(x.first)], ["Latest review", x.latest && date(x.latest)], ["Due", x.due && date(x.due)],
    ["Interval", x.interval > 0 && `${x.interval} days`], ["Reviews", x.reviews], ["Lapses", x.lapses],
    ...(x.fsrs ? [["Stability", `${x.fsrs.stability.toFixed(1)} days`], ["Difficulty", `${Math.round((x.fsrs.difficulty - 1) / 9 * 100)}%`], ["Chance you'd recall it", x.fsrs.recall != null && `${Math.round(x.fsrs.recall * 100)}%`]]
      : [["Ease", x.ease > 0 && `${x.ease / 10}%`]]),
    ["Average time", x.reviews > 0 && `${x.average.toFixed(1)} s`]];
  $("info-list").replaceChildren(...rows.filter(([, v]) => v !== null && v !== undefined && v !== false && v !== "").flatMap(([k, v]) => [
    Object.assign(document.createElement("dt"), { textContent: k }), Object.assign(document.createElement("dd"), { textContent: v })]));
  const line = (tag, cells) => { const tr = document.createElement("tr"); tr.append(...cells.map((c) => Object.assign(document.createElement(tag), { textContent: c }))); return tr; };
  $("info-log").replaceChildren(...(x.log.length ? [line("th", ["Date", "Rating", "Next interval", "Time"])] : []),
    ...x.log.map((e) => line("td", [date(e.time), ["Changed by hand", "Again", "Hard", "Good", "Easy"][e.button], span(e.interval), `${Math.round(e.secs)} s`])));
  openBox("info-box");
});

// Custom study
let custom = null;
const openCustom = (id) => once(async () => {
  custom = { ...(await api("custom-options", { deck: id })), deck: id };
  $("custom-tags").hidden = !custom.tags.length;
  $("custom-tags").open = false;
  $("tag-list").replaceChildren(...custom.tags.map((t) => {
    const row = Object.assign(document.createElement("label"), { className: "tag" }), pick = document.createElement("select");
    pick.append(new Option("—", ""), new Option("Include", "include"), new Option("Exclude", "exclude"));
    pick.value = t.include ? "include" : t.exclude ? "exclude" : "";
    pick.dataset.tag = t.name;
    row.append(Object.assign(document.createElement("span"), { textContent: t.name }), pick);
    return row;
  }));
  customKind();
  openBox("custom-box");
});
function customKind() {
  const kind = document.querySelector("[name=kind]:checked").value;
  const [about, label, amount, min, max] = {
    new: [`${custom.new} new cards available.`, "Extra new cards today", custom.extendNew || 10, -9999, 9999],
    review: [`${custom.review} reviews available.`, "Extra reviews today", custom.extendReview || 50, -9999, 9999],
    forgot: ["Practise cards you rated Again recently.", "Forgotten in the last how many days?", 1, 1, 30],
    ahead: ["Do reviews early, such as before a trip or an exam.", "Due in the next how many days?", 1, 1, 9999],
    preview: ["Look through new cards without starting to learn them.", "Added in the last how many days?", 1, 1, 9999],
    cram: ["Pick cards by state, and by tag if you like.", "How many cards at most?", 100, 1, 9999],
  }[kind];
  $("custom-about").textContent = about;
  $("custom-label").textContent = label;
  Object.assign($("custom-amount"), { value: amount, min, max });
  $("custom-cram").hidden = kind !== "cram";
  $("custom-box").querySelector(".error").textContent = "";
}
$("custom-kinds").addEventListener("change", customKind);
submit("custom-box", async () => {
  const kind = document.querySelector("[name=kind]:checked").value;
  const tags = (which) => [...$("tag-list").querySelectorAll("select")].filter((p) => p.value === which).map((p) => p.dataset.tag);
  const data = await api("custom-study", { deck: custom.deck, kind, amount: Number($("custom-amount").value), state: Number($("custom-state").value), include: tags("include"), exclude: tags("exclude") });
  view("study");
  await loadFrame();
  showCard(data);
});

$("edit").addEventListener("click", openEdit);
for (const id of ["more", "more-top"]) $(id).addEventListener("click", openMenu);
$("done-custom").addEventListener("click", () => openCustom(deck.id));
$("done-unbury").addEventListener("click", () => once(async () => {
  await api("deck", { deck: deck.id, action: "unbury" });
  showCard(await api("study", { deck: deck.id }));
}));

browser.start();
options.start();
stats.start();
speech.start();

// Log in and out
$("login-form").addEventListener("submit", (e) => {
  e.preventDefault();
  once(async () => {
    $("login-error").textContent = "";
    $("login-go").disabled = true;
    $("login-go").textContent = "Logging in…";
    try {
      await api("login", { username: $("username").value, password: $("password").value });
      await offline.setUser($("username").value.trim());
      await settings.load();
      $("password").value = "";
      $("login-go").textContent = "Getting your collection…";
      await openDecks();
    } catch (err) {
      $("login-error").textContent = err.message;
    }
    $("login-go").disabled = false;
    $("login-go").textContent = "Log in";
  });
});
$("logout").addEventListener("click", () => once(async () => {
  await sendWaiting(); // if this fails, stay logged in and keep the reviews
  if ((await offline.notes()).length) throw new ApiError("Some notes you added haven't reached the server. Press Add to fix or delete them, then log out.");
  if ((await offline.changes()).length) throw new ApiError("Some offline edits couldn't be saved. Copy or delete them under the deck list, then log out.");
  await api("logout");
  await offline.wipe();
  settings.reset();
  games.show(false);
  $("deck-list").replaceChildren();
  view("login");
  notice("");
}));

// iPhones only pass touches on to the card frame if this page listens for them too.
addEventListener("touchstart", () => {}, { passive: true });

navigator.serviceWorker?.register("/sw.js").catch((err) => console.warn("offline use:", err));
once(async () => {
  await offline.ready;
  await settings.load();
  await openDecks();
});
