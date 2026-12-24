// Saved cards and unsent answers, kept on this device.
//
// Anki's own scheduler still decides everything: answers made here are replayed on the server
// with the times they were made. This file only works out which card to show next until then.
const offline = (() => {
  const MAX_DECKS = 10, MAX_MEDIA = 200e6, REFRESH = 10 * 60e3;
  const MEDIA = "media";
  let user = "", offset = 0, last = 0;
  let undoable = []; // answers made here that haven't been sent, newest last
  const recent = new Map(); // answers given while a deck was being saved
  const stale = new Set();
  let saving = null;

  // Storage
  const opened = new Promise((resolve, reject) => {
    const req = indexedDB.open("reviews", 1);
    req.onupgradeneeded = () => {
      for (const [name, key] of [["decks", "id"], ["cards", "id"], ["answers", "at"], ["meta", "key"]]) req.result.createObjectStore(name, { keyPath: key });
    };
    req.onsuccess = () => resolve(req.result);
    req.onerror = () => reject(req.error);
  });
  opened.catch(() => {}); // private windows may refuse storage; the site then works online only

  // Runs fn on the stores in one all-or-nothing transaction and returns its request's result.
  async function tx(stores, mode, fn) {
    const db = await opened;
    return new Promise((resolve, reject) => {
      const t = db.transaction(stores, mode);
      const req = fn(...[stores].flat().map((s) => t.objectStore(s)));
      t.oncomplete = () => resolve(req?.result);
      t.onerror = t.onabort = () => reject(t.error);
    });
  }
  const all = (store) => tx(store, "readonly", (s) => s.getAll());
  const get = (store, key) => tx(store, "readonly", (s) => s.get(key));
  const put = (store, value) => tx(store, "readwrite", (s) => s.put(value));
  const quiet = (fn) => async (...args) => { try { return await fn(...args); } catch (err) { console.warn("offline copy:", err); } };

  const ready = (async () => {
    const meta = await get("meta", "me");
    user = meta?.user ?? "";
    offset = meta?.offset ?? 0;
  })().catch(() => {});

  // The server's time, never the same twice: it becomes the review's id in Anki.
  function clock() {
    last = Math.max(last + 1, Date.now() + offset);
    return last;
  }
  function setClock(time) {
    if (time) offset = time - Date.now();
  }

  // Files
  const place = ([name, size, time]) => `/saved/${encodeURIComponent(name)}?v=${time}-${size}`;

  async function saveFiles(media, cards) {
    const cache = await caches.open(MEDIA), wanted = new Map();
    let size = 0, left = 0;
    for (const card of cards) for (const file of card.files) {
      const key = place(file);
      if (wanted.has(key)) continue;
      if (size + file[1] > MAX_MEDIA) { left++; continue; }
      size += file[1];
      wanted.set(key, file);
    }
    const have = new Set((await cache.keys()).map((r) => new URL(r.url).pathname + new URL(r.url).search));
    const todo = [...wanted].filter(([key]) => !have.has(key));
    await Promise.all(Array.from({ length: 4 }, async () => {
      for (let next; (next = todo.pop()); ) {
        const res = await fetch(`/m/${media}/${encodeURIComponent(next[1][0])}`);
        if (res.ok) await cache.put(next[0], res); else left++;
      }
    }));
    return { size, left };
  }

  async function files(card) {
    const found = {};
    try {
      const cache = await caches.open(MEDIA);
      for (const file of card.files) {
        const res = await cache.match(place(file));
        if (res) found[file[0]] = await res.blob();
      }
    } catch (err) { console.warn("offline copy:", err); }
    return found;
  }

  // Deletes cards and files that no saved deck uses any more.
  async function tidy() {
    const decks = (await all("decks")).sort((a, b) => b.used - a.used);
    for (const d of decks.splice(MAX_DECKS)) await tx("decks", "readwrite", (s) => s.delete(d.id));
    const ids = new Set(decks.flatMap((d) => d.ids)), cards = await all("cards");
    await tx("cards", "readwrite", (s) => { for (const c of cards) if (!ids.has(c.id)) s.delete(c.id); });
    const used = new Set(cards.filter((c) => ids.has(c.id)).flatMap((c) => c.files.map(place)));
    const cache = await caches.open(MEDIA);
    for (const r of await cache.keys()) { const u = new URL(r.url); if (!used.has(u.pathname + u.search)) await cache.delete(r); }
  }

  // Saving decks
  async function saveNow(id, media, used) {
    if ((await waiting()).length) return;
    recent.clear();
    const pack = await api("save", { deck: id });
    setClock(pack.time);
    const cards = new Map(pack.cards.map((c) => [c.id, c]));
    // Answers given while the list was on its way are newer than the list.
    for (const [card, r] of recent) if (r.at > pack.time) { cards.delete(card); if (r.back) cards.set(card, r.back); }
    const count = (q) => pack.cards.filter((c) => c.queue === q).length, before = await get("decks", id);
    const deck = {
      id, name: pack.deck.name, filtered: pack.deck.filtered, ids: [...cards.keys()], ahead: pack.ahead, saved: Date.now(),
      used: used ? Date.now() : before?.used ?? Date.now(), size: before?.size ?? 0, left: before?.left ?? 0,
      more: { new: pack.counts.new - count("new"), learn: pack.counts.learn - count("learn"), review: pack.counts.review - count("review") },
    };
    await tx(["decks", "cards", "meta"], "readwrite", (d, c, m) => {
      d.put(deck);
      for (const card of cards.values()) c.put(card);
      m.put({ key: "me", user, offset });
    });
    stale.delete(id);
    navigator.storage?.persist?.();
    Object.assign(deck, await saveFiles(media, [...cards.values()]));
    const newest = await get("decks", id);
    if (newest) await put("decks", { ...newest, size: deck.size, left: deck.left });
    await tidy();
  }

  // One at a time, in the background.
  function save(id, media, { used = false, force = false } = {}) {
    saving = (saving ?? Promise.resolve()).then(quiet(async () => {
      const deck = await get("decks", id);
      if (deck && used) await put("decks", { ...deck, used: Date.now() });
      if (!force && deck && !stale.has(id) && Date.now() - deck.saved < REFRESH) return;
      await saveNow(id, media, used);
    }));
    return saving;
  }

  const refresh = quiet(async (media, ids) => {
    for (const deck of await all("decks")) {
      if (ids.has(deck.id)) save(deck.id, media);
      else await remove(deck.id);
    }
  });
  const remove = async (id) => { await tx("decks", "readwrite", (s) => s.delete(id)); await tidy(); };

  // Answers online: keep the saved copy in step.
  const note = quiet(async (card, back, at) => {
    recent.set(card, { at, back });
    if (back) await adopt(back);
    else await tx("cards", "readwrite", (s) => s.delete(card));
  });
  const adopt = quiet(async (card) => {
    const saved = await all("decks"), decks = saved.filter((d) => d.id === app.deck()?.id && !d.ids.includes(card.id));
    if (!decks.length && !saved.some((d) => d.ids.includes(card.id))) return;
    await tx(["cards", "decks"], "readwrite", (c, d) => { c.put(card); for (const deck of decks) d.put({ ...deck, ids: [...deck.ids, card.id] }); });
  });

  // Reviewing without a connection
  const DAY = 86400;
  const label = (secs) => (secs < 3600 ? `<${Math.max(1, Math.round(secs / 60))}m` : `<${+(secs / 3600).toFixed(1)}h`);

  // What each answer would do to a card that was already answered here. The server has the last word.
  function later(card, now) {
    if (card.preview) return { next: card.next, buttons: card.buttons };
    const steps = (now.lapse ? card.steps.lapse : card.steps.learn).map((m) => m * 60), n = steps.length;
    const at = Math.min(Math.max(n - now.left, 0), n - 1);
    const go = (secs, left) => (secs < DAY ? { secs, left, lapse: now.lapse } : null);
    const next = n ? [
      go(steps[0], n),
      go(at > 0 ? steps[at] : n > 1 ? (steps[0] + steps[1]) / 2 : steps[0] * 1.5, now.left),
      now.left > 1 && steps[at + 1] ? go(steps[at + 1], now.left - 1) : null,
      null,
    ] : [go(now.secs, now.left), go(now.secs, now.left), null, null];
    return { next, buttons: next.map((s) => (s ? label(s.secs) : "")) };
  }

  async function answer({ blobs, local, nonce, ...card }, rating, ms, at) {
    const now = card.next[rating - 1], cards = await all("cards");
    const buried = cards.filter((c) => c.note === card.note && c.id !== card.id && !card.filtered && ((c.queue === "new" && card.bury.new) || (c.queue === "review" && card.bury.review)));
    await tx(["cards", "answers"], "readwrite", (c, a) => {
      a.put({ at, card: card.id, rating, ms: Math.round(ms), filtered: card.filtered, user });
      if (now) c.put({ ...card, ...later(card, now), queue: "learn", due: at + now.secs * 1000, reps: card.reps + 1 });
      else c.delete(card.id);
      for (const b of buried) c.delete(b.id);
    });
    undoable.push({ at, cards: [card, ...buried] });
  }

  async function undo() {
    await sending?.catch(() => {}); // an answer on its way can't be taken back
    const step = undoable.pop();
    if (!step) return null;
    await tx(["cards", "answers"], "readwrite", (c, a) => { a.delete(step.at); for (const card of step.cards) c.put(card); });
    return step.cards[0];
  }

  // The same shape as the server's reply, for showCard(). `first` is a card to show again after undo.
  async function next(id, first) {
    const deck = await get("decks", id), byId = new Map((await all("cards")).map((c) => [c.id, c]));
    const cards = deck.ids.map((i) => byId.get(i)).filter(Boolean), now = Date.now() + offset;
    const learning = cards.filter((c) => c.queue === "learn" && c.due).sort((a, b) => a.due - b.due), main = cards.filter((c) => !(c.queue === "learn" && c.due));
    const card = (first && byId.get(first.id)) ?? (learning[0]?.due <= now ? learning[0] : main[0] ?? (learning[0]?.due <= now + deck.ahead ? learning[0] : null));
    const count = (q) => cards.filter((c) => c.queue === q).length + Math.max(0, deck.more[q]);
    return {
      deck: { id: deck.id, name: deck.name, filtered: deck.filtered }, counts: { new: count("new"), learn: count("learn"), review: count("review") },
      undo: undoable.length > 0, queue: card?.queue, card: card ? { ...card, local: true, blobs: await files(card) } : null,
      local: true, waits: learning.length,
    };
  }

  async function list() {
    const byId = new Map((await all("cards")).map((c) => [c.id, c]));
    return (await all("decks")).sort((a, b) => a.name.localeCompare(b.name)).map((d) => {
      const count = (q) => d.ids.filter((i) => byId.get(i)?.queue === q).length;
      return { id: d.id, name: d.name.replaceAll("::", " › "), level: 1, filtered: d.filtered, new: count("new"), learn: count("learn"), review: count("review") };
    });
  }

  function compare(typed, card) {
    const text = (s) => s.replace(/[&<>"]/g, (c) => `&#${c.charCodeAt(0)};`), same = (s) => (card.ignoreCase ? s.toLowerCase() : s).normalize("NFC").trim();
    const right = same(typed) === same(card.expected), good = `<span class="typeGood">${text(card.expected)}</span>`;
    return `<code id="typeans">${right ? good : `${typed ? `<span class="typeBad">${text(typed)}</span>` : ""}${typed ? '<br><span id="typearrow">&darr;</span><br>' : ""}<span class="typeMissed">${text(card.expected)}</span>`}</code>`;
  }

  // Sending answers
  const waiting = async () => (await all("answers").catch(() => [])).filter((a) => a.user === user);
  let sending = null;
  function flush() {
    sending ??= (async () => {
      let skipped = 0, kept = 0;
      for (let batch; (batch = (await waiting()).slice(0, 200)).length; ) {
        const reply = await api("late", { answers: batch.map(({ at, card, rating, ms, filtered }) => ({ at, card, rating, ms, filtered })) });
        await tx("answers", "readwrite", (s) => { for (const a of batch) s.delete(a.at); });
        const sent = new Set(batch.map((a) => a.at));
        undoable = undoable.filter((u) => !sent.has(u.at));
        skipped += reply.skipped;
        kept += reply.kept;
      }
      if (kept || skipped) for (const d of await all("decks")) stale.add(d.id);
      return { kept, skipped };
    })().finally(() => { sending = null; });
    return sending;
  }

  // Someone else's cards never stay on the device. Their unsent answers do: only card numbers and ratings.
  async function setUser(name) {
    await ready;
    if (name === user) return;
    if (user) await wipe();
    user = name;
    await put("meta", { key: "me", user, offset });
  }
  async function wipe() {
    undoable = [];
    user = "";
    await tx(["decks", "cards", "meta"], "readwrite", (...stores) => { for (const s of stores) s.clear(); });
    await caches.delete(MEDIA);
  }

  return {
    ready, clock, setClock, save, refresh, note, adopt, answer, undo, next, compare, flush, waiting, has, list: async () => list().catch(() => []), deck: (id) => get("decks", id).catch(() => undefined),
    remove: quiet(remove), stale: (id) => stale.add(id), setUser: quiet(setUser), wipe: quiet(wipe),
  };
  async function has(id) { return Boolean(id && (await get("decks", id).catch(() => undefined))); }
})();
