// Browsing: finds cards, shows them, and changes one or many. The server searches with Anki's own
// search language. Without a connection, the cards saved on this device are searched for words.
const browser = (() => {
  const $ = (id) => document.getElementById(id), make = (tag, props = {}) => Object.assign(document.createElement(tag), props);
  const PAGE = 50, LOCAL_STATES = ["", "due", "new", "learn", "review", "buried", "flagged", "marked"];
  const OFFLINE = "You're offline. You can still edit, flag, mark, bury and suspend saved cards.";
  let rows = [], total = 0, asked = 0, undos = 0, timer, looking = null;
  let picked = null; // the chosen cards' ids, while choosing several

  const query = () => ({ text: $("browse-text").value, deck: $("browse-deck").value, state: $("browse-state").value, sort: $("browse-sort").value });
  const count = (n, one = "card", many = "cards") => `${n.toLocaleString()} ${n === 1 ? one : many}`;
  const shortDeck = (name) => name.replaceAll("::", " › ");
  function when(r) {
    if (r.state === "suspended") return "Suspended";
    if (r.state === "buried") return "Hidden until tomorrow";
    if (r.state === "new") return "New";
    if (r.state === "learn") return "Learning";
    return r.days < 0 ? `${count(-r.days, "day", "days")} overdue` : r.days === 0 ? "Due today" : r.days === 1 ? "Due tomorrow" : `Due in ${r.days.toLocaleString()} days`;
  }

  // Searches again and shows at least as many cards as before.
  async function find(least = PAGE) {
    const mine = ++asked, before = away;
    const q = query();
    $("browse-count").classList.remove("error");
    try {
      const found = await either(() => api("browse", { ...q, count: Math.min(Math.max(PAGE, least), 1000) }), () => null, async () => (await offline.about()).decks.length > 0)
        ?? await offline.search(q);
      if (mine !== asked) return;
      if (away && !before && !$("browse").hidden) { // the connection has just gone
        await fillDecks(q.deck);
        notice(OFFLINE);
        return find(least);
      }
      ({ rows, total } = found);
      if (away) rows = rows.slice(0, Math.max(PAGE, least));
      draw();
    } catch (err) {
      if (mine !== asked) return;
      if (err.code !== "search") throw err;
      rows = [];
      total = 0;
      draw();
      $("browse-count").textContent = err.message;
      $("browse-count").classList.add("error");
    }
  }

  function line(r) {
    const li = make("li"), b = make("button", { className: `found ${r.state}` });
    const title = make("span", { textContent: r.text || "(no text)" });
    if (r.marked) title.prepend(make("b", { className: "star", textContent: "★ ", title: "Marked" }));
    if (r.flag) title.prepend(make("b", { className: `f${r.flag}`, textContent: "⚑ ", title: `${FLAGS[r.flag]} flag` }));
    b.append(title, make("small", { textContent: [when(r), shortDeck(r.deck), r.kind].filter(Boolean).join(" · ") }));
    if (r.flag || r.marked) b.setAttribute("aria-label", `${r.text}. ${[r.flag && `${FLAGS[r.flag]} flag`, r.marked && "Marked", when(r)].filter(Boolean).join(", ")}`);
    if (picked) {
      const box = make("input", { type: "checkbox", checked: picked.has(r.id) });
      box.setAttribute("aria-label", `Choose ${r.text}`);
      box.addEventListener("change", () => choose(r.id, box.checked));
      b.addEventListener("click", () => { box.checked = !box.checked; choose(r.id, box.checked); });
      li.append(box, b);
    } else {
      const more = make("button", { className: "deck-more", textContent: "⋯" });
      more.setAttribute("aria-label", `Options for ${r.text}`);
      more.addEventListener("click", () => menu([r.id], r));
      b.addEventListener("click", () => preview(r));
      li.append(b, more);
    }
    return li;
  }
  function draw() {
    $("browse-list").replaceChildren(...rows.map(line));
    $("browse-count").textContent = away ? `${count(total)} found among those saved on this device` : `${count(total)} found`;
    $("browse-more").hidden = rows.length >= total;
    $("browse-undo").disabled = !undos;
    bar();
  }
  function choose(id, on) {
    if (on) picked.add(id); else picked.delete(id);
    bar();
  }
  function bar() {
    $("browse-bar").hidden = !picked;
    $("browse-select").textContent = picked ? "Cancel" : "Select";
    $("browse-select").setAttribute("aria-pressed", String(!!picked));
    if (!picked) return;
    $("browse-picked").textContent = `${picked.size.toLocaleString()} selected`;
    $("browse-act").disabled = !picked.size;
    $("browse-all").textContent = picked.size && picked.size >= total ? "Select none" : "Select all";
  }

  // Actions
  const change = (ids, action, value, done) => once(() => run(ids, action, value, done));
  async function run(ids, action, value, done) {
    const data = await either(() => api("change", { cards: ids, action, value }), () => null, () => offline.can(action) && saved(ids));
    if (!data) {
      if (!offline.can(action)) throw new ApiError("That needs a connection.");
      await offline.change(ids, action, value);
    }
    if (!data || data.undo) undos++;
    picked = null;
    await find(rows.length);
    toast(data && !data.undo ? "Nothing needed changing" : done);
  }
  const saved = async (ids) => (await Promise.all(ids.map((id) => offline.card(id)))).every(Boolean);

  function menu(ids, r) {
    const box = $("menu"), many = ids.length > 1, n = count(ids.length), add = (name, fn) => item(name, "", fn, box);
    const cards = many ? "Cards" : "Card";
    box.querySelector(".flags").replaceChildren(...FLAGS.map((name, i) => {
      const b = make("button", { textContent: i ? "⚑" : "⚐", className: `f${i}`, title: i ? `${name} flag` : name });
      b.setAttribute("aria-label", b.title);
      b.setAttribute("aria-pressed", String(!many && r?.flag === i));
      b.addEventListener("click", () => { box.close(); change(ids, "flag", i, i ? `${name} flag added to ${n}` : `Flag removed from ${n}`); });
      return b;
    }));
    const here = !away, state = many ? "" : r?.state;
    $("menu-items").replaceChildren(...[
      !many && add("Preview", () => preview(r)),
      !many && add("Edit", () => editRow(r)),
      (many || !r?.marked) && add(many ? "Mark notes" : "Mark note", () => change(ids, "mark", null, "Marked")),
      (many || r?.marked) && add(many ? "Unmark notes" : "Unmark note", () => change(ids, "unmark", null, "Unmarked")),
      state !== "suspended" && add(many ? "Suspend" : "Suspend card", () => change(ids, "suspend-card", null, `${cards} suspended`)),
      here && (many || state === "suspended") && add("Unsuspend", () => change(ids, "unsuspend", null, `${cards} back in review`)),
      state !== "suspended" && state !== "buried" && add("Bury until tomorrow", () => change(ids, "bury-card", null, `${cards} hidden until tomorrow`)),
      here && (many || state === "buried") && add("Unbury", () => change(ids, "unbury", null, `${cards} back in review`)),
      here && add("Change deck…", () => openMove(ids)),
      here && add("Change tags…", () => openTags(ids)),
      here && add("Set due date…", () => openDue((value) => run(ids, "due", value, "Due date set"))),
      here && add("Reset", () => change(ids, "reset", null, `${cards} reset to new`)),
      here && !many && add("Card info", () => openInfo(r.id, true)),
      here && add(many ? "Delete notes…" : "Delete note…", () => openDelete(ids)),
    ].filter(Boolean));
    box.showModal();
  }

  let target = [];
  function openMove(ids) {
    target = ids;
    $("move-deck").replaceChildren(...[...$("browse-deck").options].slice(1).filter((o) => !o.dataset.filtered).map((o) => new Option(o.text, o.value)));
    openBox("move-box");
  }
  function openTags(ids) {
    target = ids;
    $("tags-add").value = $("tags-remove").value = "";
    openBox("tags-box");
  }
  function openDelete(ids) {
    target = ids;
    $("delete-about").textContent = ids.length === 1
      ? "This deletes the note this card was made from, and every other card made from it, on all your devices."
      : `This deletes the notes behind these ${count(ids.length)}, and every other card made from them, on all your devices.`;
    openBox("delete-box");
  }

  const editRow = (r) => editCard(r.id, null, async (result, shows) => {
    if (!result || result.undo) undos++;
    await find(rows.length);
    toast(shows ? "Saved" : "Saved. The card shows the change once you're back online.");
  }, true);

  // A card's front and back, in a sealed frame of its own.
  const frame = $("look-card");
  let ready = null;
  const load = () => (ready ??= new Promise((resolve) => {
    addEventListener("message", (e) => { if (e.source !== frame.contentWindow) return; if (e.data?.type === "ready") resolve(); else speech.heard(e); });
    frame.src = `/frame${VERSION}`;
  }));
  const preview = (r) => once(async () => {
    const card = await either(async () => (await api("cards", { ids: [r.id] })).cards[0], () => null, () => offline.card(r.id)) ?? await offline.card(r.id);
    if (!card) throw new ApiError(away ? "That card isn't saved on this device." : "That card was deleted on another device.");
    looking = r;
    $("look-about").textContent = [when(r), shortDeck(r.deck), r.kind, card.tags.join(" ")].filter(Boolean).join(" · ");
    $("look-box").showModal();
    await load();
    const typed = make("p", { textContent: card.expected }).innerHTML, answer = card.answer.replace("<!--typed-answer-->", () => typed);
    // The back normally includes the front. Sent as a question, it opens at the top, not at the answer.
    frame.contentWindow.postMessage({ type: "question", look: { ...settings.look(), clear: false }, touch: false, media, files: card.blobs, question: answer, answer, cls: card.class, sounds: [] }, "*");
  });
  $("look-box").addEventListener("close", () => { if (ready) frame.contentWindow.postMessage({ type: "clear" }, "*"); });
  $("look-edit").addEventListener("click", () => { $("look-box").close(); editRow(looking); });
  $("look-more").addEventListener("click", () => { $("look-box").close(); menu([looking.id], looking); });

  async function fillDecks(keep) {
    const list = await either(async () => (await api("adding")).all, () => null, async () => (await offline.about()).decks.length > 0) ?? (await offline.search({ text: "", sort: "new" })).decks;
    $("browse-deck").replaceChildren(new Option("All decks", ""), ...list.map((d) => new Option(shortDeck(d.name), d.id)));
    list.forEach((d, i) => { if (d.filtered) $("browse-deck").options[i + 1].dataset.filtered = "1"; });
    $("browse-deck").value = list.some((d) => d.id === keep) ? keep : "";
    for (const o of $("browse-state").options) o.disabled = away && !LOCAL_STATES.includes(o.value);
    if ($("browse-state").selectedOptions[0]?.disabled) $("browse-state").value = "";
    $("browse-text").placeholder = away ? "Search saved cards" : "Search cards";
  }
  async function open(deck = "") {
    offline.seal();
    undos = 0;
    picked = null;
    $("browse-text").value = $("browse-state").value = "";
    await fillDecks(deck);
    await find();
    view("browse");
    notice(away ? OFFLINE : "");
    scrollTo(0, 0);
    if (!touch.matches) $("browse-text").focus();
  }
  // Back online: the same search, now on the server.
  async function refresh() {
    undos = 0;
    await fillDecks($("browse-deck").value);
    await find(rows.length);
    notice("You're back online.");
  }

  const search = () => { clearTimeout(timer); find().catch(failed); };
  $("browse-text").addEventListener("input", () => { clearTimeout(timer); timer = setTimeout(search, 250); });
  $("browse-form").addEventListener("submit", (e) => { e.preventDefault(); search(); if (touch.matches) $("browse-text").blur(); });
  for (const id of ["browse-deck", "browse-state", "browse-sort"]) $(id).addEventListener("change", () => { if (picked) picked.clear(); search(); });
  $("browse-more").addEventListener("click", () => once(() => find(rows.length + PAGE)));
  $("browse-back").addEventListener("click", () => once(() => openDecks()));
  $("browse-select").addEventListener("click", () => { picked = picked ? null : new Set(); draw(); });
  $("browse-act").addEventListener("click", () => { const ids = [...picked]; menu(ids, rows.find((r) => r.id === ids[0])); });
  $("browse-all").addEventListener("click", () => once(async () => {
    if (picked.size && picked.size >= total) picked.clear();
    else picked = new Set((await either(async () => (await api("browse", { ...query(), ids: true })).ids, () => null, () => true)) ?? (await offline.search(query())).rows.map((r) => r.id));
    draw();
  }));
  $("browse-undo").addEventListener("click", () => once(async () => {
    if (!(await offline.undo())) {
      try { await api("undo", { browse: true }); } catch (err) { if (err.code !== "undo") throw err; undos = 0; draw(); throw err; }
    }
    undos--;
    await find(rows.length);
    toast("Undone");
  }));

  function start() {
    submit("move-box", () => run(target, "move", $("move-deck").value, "Moved"));
    submit("tags-box", () => run(target, "tags", { add: $("tags-add").value, remove: $("tags-remove").value }, "Tags changed"));
    submit("delete-box", () => run(target, "delete", null, "Deleted. Undo works until the next sync"));
  }

  return { open, refresh, start };
})();
