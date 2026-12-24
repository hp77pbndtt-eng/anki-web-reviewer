// Saved cards and unsent answers, kept on this device.
//
// Anki's own scheduler still decides everything: answers made here are replayed on the server
// with the times they were made. This file only works out which card to show next until then.
//
// Each saved card has two parts. "cards" holds what it looks like, exactly as the server sent it.
// "places" holds where it stands: new, learning or review, and when it's due. Answering a card
// here changes only its place.
const offline = (() => {
  const MAX_DECKS = 10, MAX_MEDIA = 200e6, REFRESH = 10 * 60e3, PAGE = 100, DAY = 864e5;
  const MEDIA = "media";
  const FULL = "This device is out of space for saved cards. Choose fewer days, or leave out pictures and sounds.";
  let user = "", offset = 0, last = 0;
  let undoable = []; // answers made here that haven't been sent, newest last
  const recent = new Map(); // answers given while a deck was being saved
  const stale = new Set();
  let saving = null;

  // Storage
  const opened = new Promise((resolve, reject) => {
    const req = indexedDB.open("reviews", 5);
    req.onupgradeneeded = (e) => {
      const db = req.result;
      if (e.oldVersion === 1) { db.deleteObjectStore("decks"); db.deleteObjectStore("cards"); } // unsent answers stay
      if (e.oldVersion < 1) for (const [name, key] of [["answers", "at"], ["meta", "key"]]) db.createObjectStore(name, { keyPath: key });
      if (e.oldVersion < 2) for (const name of ["decks", "cards", "places", "files"]) db.createObjectStore(name, { keyPath: "id" });
      if (e.oldVersion < 3) db.createObjectStore("notes", { keyPath: "id" }); // added here, not sent yet
      if (e.oldVersion < 4) db.createObjectStore("changes", { keyPath: "at" }); // edits, flags and so on, not sent yet
      db.createObjectStore("pictures", { keyPath: "name" }); // added here, for notes that may not be sent yet
    };
    req.onsuccess = () => { req.result.onversionchange = () => req.result.close(); resolve(req.result); };
    req.onblocked = () => reject(new Error("an older version of this site is open in another tab"));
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
  const quiet = (fn) => async (...args) => { try { return await fn(...args); } catch (err) { if (err.code !== "later") console.warn("offline copy:", err); } };

  // Decks, places and file lists are small, so they're also kept in memory. Cards aren't.
  let memory = null;
  const others = globalThis.BroadcastChannel ? new BroadcastChannel("saved") : null;
  let index = null; // the saved cards' words, for searching them
  if (others) others.onmessage = () => { memory = index = null; };
  const load = () => {
    if (!memory) {
      const loading = Promise.all(["decks", "places", "files"].map(all)).then((lists) => lists.map((l) => new Map(l.map((x) => [x.id, x]))));
      memory = loading;
      loading.catch(() => { if (memory === loading) memory = null; });
    }
    return memory;
  };
  // Writes { store: { put: [...], delete: [...] } } at once, here and in memory.
  async function write(changes) {
    const kept = await load(), names = Object.keys(changes);
    if (changes.cards) index = null;
    await tx(names, "readwrite", (...stores) => {
      stores.forEach((s, i) => {
        const c = changes[names[i]];
        for (const x of c.put ?? []) s.put(x);
        for (const k of c.delete ?? []) s.delete(k);
      });
    });
    ["decks", "places", "files"].forEach((name, i) => {
      for (const x of changes[name]?.put ?? []) kept[i].set(x.id, x);
      for (const k of changes[name]?.delete ?? []) kept[i].delete(k);
    });
    others?.postMessage("changed");
  }

  let choice = null; // { amount, media } if every deck is kept
  const ready = (async () => {
    const meta = await get("meta", "me");
    user = meta?.user ?? "";
    offset = meta?.offset ?? 0;
    choice = (await get("meta", "choice"))?.value ?? null;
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
  const path = (r) => { const u = new URL(r.url); return u.pathname + u.search; };

  async function saveFiles(media, ids, most, progress) {
    const [, , files] = await load(), cache = await caches.open(MEDIA), wanted = new Map();
    let size = 0, left = 0;
    for (const id of ids) for (const file of files.get(id)?.files ?? []) {
      const key = place(file);
      if (wanted.has(key)) continue;
      if (size + file[1] > most) { left++; continue; }
      size += file[1];
      wanted.set(key, file);
    }
    const have = new Set((await cache.keys()).map(path));
    const todo = [...wanted].filter(([key]) => !have.has(key)).reverse(), total = todo.length;
    let full = null;
    await Promise.all(Array.from({ length: 4 }, async () => {
      for (let next; !full && (next = todo.pop()); ) {
        const res = await fetch(`/m/${media}/${encodeURIComponent(next[1][0])}`);
        if (!res.ok) { left++; size -= next[1][1]; continue; }
        try { await cache.put(next[0], res); } catch (err) { full = err; }
        progress?.("files", total - todo.length, total);
      }
    }));
    if (full) throw full;
    return { size, left };
  }

  async function blobs(card) {
    const found = {};
    try {
      const cache = await caches.open(MEDIA);
      for (const file of card.files) {
        const res = await cache.match(place(file));
        if (res) found[file[0]] = await res.blob();
      }
    } catch (err) { console.warn("offline copy:", err); }
    return { ...(await pictures(`${card.question} ${card.answer}`)), ...found };
  }

  // Pictures added on this device. A name comes from the picture itself, so the same one is only
  // sent and stored once. They stay a day after they're last needed, then go.
  const PICTURE = /paste-[0-9a-f]{40}\.(?:jpg|png|gif)/g;
  const named = async (html) => (await Promise.all([...new Set(html.match(PICTURE) ?? [])].map((name) => get("pictures", name).catch(() => null)))).filter(Boolean);
  const pictures = async (html) => Object.fromEntries((await named(html)).map((p) => [p.name, p.blob]));
  async function addPicture(blob, kind) {
    const hash = [...new Uint8Array(await crypto.subtle.digest("SHA-1", await blob.arrayBuffer()))].map((b) => b.toString(16).padStart(2, "0")).join(""), name = `paste-${hash}.${kind}`;
    try { await put("pictures", { name, blob, user, at: Date.now(), sent: false }); } catch { throw new Error("This device can't store the picture. It may be out of space."); }
    return name;
  }
  async function sendPictures(html) {
    for (const p of await named(html)) {
      if (p.sent) continue;
      const data = await new Promise((resolve, reject) => { const r = new FileReader(); r.onload = () => resolve(r.result.split(",")[1]); r.onerror = () => reject(r.error); r.readAsDataURL(p.blob); });
      await api("picture", { name: p.name, data });
      await put("pictures", { ...p, sent: true });
    }
  }
  async function tidyPictures(all) {
    const [drafts, notes, changes] = await Promise.all([all ? null : get("meta", "kept-draft"), ...["notes", "changes"].map((s) => tx(s, "readonly", (x) => x.getAll()))]);
    const used = new Set(JSON.stringify([drafts, notes, changes]).match(PICTURE) ?? []);
    await tx("pictures", "readwrite", (s) => { s.openCursor().onsuccess = (e) => { const c = e.target.result; if (!c) return; if (!used.has(c.value.name) && (all || c.value.at < Date.now() - DAY)) c.delete(); c.continue(); }; });
  }

  // Deletes cards and files that no saved deck uses any more.
  async function tidy() {
    const [decks, places, files] = await load();
    const old = [...decks.values()].filter((d) => !d.chosen).sort((a, b) => b.used - a.used).slice(MAX_DECKS).map((d) => d.id);
    if (old.length) await write({ decks: { delete: old } });
    const ids = new Set(), used = new Set();
    for (const d of decks.values()) for (const id of d.cards) {
      ids.add(id);
      if (d.media) for (const f of files.get(id)?.files ?? []) used.add(place(f));
    }
    const gone = [...new Set([...places.keys(), ...files.keys()])].filter((id) => !ids.has(id));
    if (gone.length) await write({ cards: { delete: gone }, places: { delete: gone }, files: { delete: gone } });
    const cache = await caches.open(MEDIA);
    for (const r of await cache.keys()) if (!used.has(path(r))) await cache.delete(r);
  }

  const toPlace = ([id, note, deck, queue, due, day, ivl, v, buried], today) => ({ id, note, deck, queue, due, day, ivl, v, hidden: buried ? today : -1 });

  // Saving decks. A half-finished copy can already be used, and the next save carries on from there.
  async function saveNow(id, media, { used, amount, files: withMedia, chosen, force, progress } = {}) {
    if ((await waiting()).length || (await changes()).some((c) => !c.problem)) return;
    recent.clear();
    const [decks, places, files] = await load(), before = decks.get(id);
    const moved = before?.cards.some((c) => { const p = places.get(c); return !p || p.moved || p.hidden >= 0; });
    const deck = { size: 0, left: 0, ...before, amount: amount ?? before?.amount ?? "today", media: withMedia ?? before?.media ?? true, chosen: chosen ?? before?.chosen ?? false };
    const pack = await api("plan", { deck: id, amount: deck.amount, mark: before && !moved ? before.mark : "", force });
    setClock(pack.time);
    if (!pack.same) {
      Object.assign(deck, {
        id, name: pack.deck.name, filtered: pack.deck.filtered, decks: pack.decks, today: pack.today, cards: pack.cards.map((c) => c[0]),
        day: pack.day, cutoff: pack.cutoff, ahead: pack.ahead, ignore: pack.ignore, mark: pack.mark,
      });
      const fresh = new Map(pack.cards.map((c) => [c[0], toPlace(c, pack.day)]));
      // Answers given while the list was on its way are newer than the list.
      for (const [card, r] of recent) if (r.at > pack.time) { if (r.place) fresh.set(card, r.place); else fresh.delete(card); }
      await write({ places: { put: [...fresh.values()] } });
    }
    deck.saved = Date.now();
    deck.done = false;
    deck.used = used ? Date.now() : before?.used ?? Date.now();
    await write({ decks: { put: [deck] } });
    await put("meta", { key: "me", user, offset });
    stale.delete(id);
    navigator.storage?.persist?.();
    const versions = new Map(pack.same ? [] : pack.cards.map((c) => [c[0], c[7]]));
    const need = deck.cards.filter((c) => { const f = files.get(c); return !f || f.missing || (versions.has(c) && f.v !== versions.get(c)); });
    for (let i = 0; i < need.length; i += PAGE) {
      const { cards } = await api("cards", { ids: need.slice(i, i + PAGE) });
      await write({ cards: { put: cards }, files: { put: cards.map((c) => ({ id: c.id, v: c.place[7], files: c.files, missing: c.missing })) } });
      progress?.("cards", Math.min(i + PAGE, need.length), need.length);
    }
    const result = deck.media ? await saveFiles(media, deck.cards, deck.chosen ? Infinity : MAX_MEDIA, progress) : { size: 0, left: 0 };
    const newest = decks.get(id);
    if (newest) await write({ decks: { put: [{ ...newest, ...result, done: true }] } });
    await tidy();
    await tidyPictures();
  }

  // One at a time, in the background.
  function queued(fn) {
    const run = (saving ?? Promise.resolve()).then(fn);
    saving = run.catch(() => {});
    return run;
  }
  const save = (id, media, { used = false } = {}) => queued(quiet(async () => {
    const deck = (await load())[0].get(id);
    if (deck && used) await write({ decks: { put: [{ ...deck, used: Date.now() }] } });
    if (deck?.done && !stale.has(id) && Date.now() - deck.saved < REFRESH) return;
    await saveNow(id, media, { used });
  }));
  // Chosen by the person: shows how far it is, and says so if it fails.
  const keep = (id, media, options) => queued(async () => {
    try {
      await saveNow(id, media, { ...options, chosen: true, used: true, force: true });
    } catch (err) {
      throw err.name === "QuotaExceededError" ? new Error(FULL) : err;
    }
  });

  async function keepAll(value) {
    choice = value;
    await put("meta", { key: "choice", value });
  }

  // Keeps every saved deck up to date after the list of decks arrives.
  const refresh = quiet(async (media, list) => {
    await ready;
    const now = new Set(list.map((d) => d.id)), [decks] = await load();
    for (const deck of [...decks.values()]) if (!now.has(deck.id)) await remove(deck.id);
    if (choice) {
      for (const d of list) if (d.level === 1 && !decks.get(d.id)?.chosen) queued(quiet(() => saveNow(d.id, media, { amount: choice.amount, files: choice.media, chosen: true })));
    }
    for (const id of decks.keys()) if (now.has(id)) save(id, media);
  });
  const remove = async (id) => { await write({ decks: { delete: [id] } }); await tidy(); };
  const removeAll = async () => { await keepAll(null); await write({ decks: { delete: [...(await load())[0].keys()] } }); await tidy(); };

  // Answers online: keep the saved copy in step.
  const note = quiet(async (card, reply, at) => {
    const [, places, files] = await load(), was = places.get(card);
    const deck = cover(await load(), app.deck()?.id), day = deck ? dayOf(deck) : 0;
    const now = reply.place && { ...toPlace(reply.place, day), moved: true };
    recent.set(card, { at, place: now });
    if (reply.back) return adopt(reply.back);
    if (!was) return;
    if (now) await write({ places: { put: [now] } });
    else await write({ places: { delete: [card] } });
    if (deck && files.has(card)) {
      const saved = await get("cards", card);
      if (saved) await write({ places: { put: siblings(places, saved, was, day).map((p) => ({ ...p, hidden: day })) } });
    }
  });
  // A card the server just sent, as it is now.
  const adopt = quiet(async (card) => {
    const [decks, places] = await load(), deck = decks.get(app.deck()?.id);
    if (!places.has(card.id) && !deck) return;
    const placed = toPlace(card.place, deck ? dayOf(deck) : 0);
    if (recent.has(card.id)) recent.get(card.id).place = placed;
    await write({
      places: { put: [placed] }, cards: { put: [card] }, files: { put: [{ id: card.id, v: card.place[7], files: card.files, missing: card.missing }] },
      decks: { put: deck && !deck.cards.includes(card.id) ? [{ ...deck, cards: [...deck.cards, card.id], today: [...deck.today, card.id] }] : [] },
    });
  });

  // Reviewing without a connection
  const time = () => Date.now() + offset;
  const dayOf = (deck, now = time()) => deck.day + Math.max(0, Math.floor((now - deck.cutoff) / DAY) + 1);
  const within = (deck, root) => deck.name === root.name || deck.name.startsWith(`${root.name}::`);

  // The saved deck that a deck's cards come from: its own copy, or that of a deck above it.
  function cover([decks], id) {
    const own = decks.get(id);
    if (own && dayOf(own) === own.day) return own;
    const above = [...decks.values()].filter((d) => d.decks.some((x) => x.id === id)).sort((a, b) => b.cards.length - a.cards.length)[0];
    return above ?? own;
  }

  let done = { day: -1, decks: {} }; // cards started here today, which count towards the limits
  const doneReady = ready.then(() => get("meta", "done")).then((d) => { done = d?.value ?? done; }).catch(() => {});

  // Today's cards in a deck, in order: { learning, main }.
  function line([, places, files], saved, id) {
    const root = saved.decks.find((d) => d.id === id), under = new Map(saved.decks.filter((d) => within(d, root)).map((d) => [d.id, d]));
    const today = dayOf(saved), learning = [], fresh = [], reviews = [];
    const same = today === saved.day, ids = same ? new Set([...saved.today, ...saved.cards]) : saved.cards, listed = new Set(saved.today);
    for (const cid of ids) {
      const p = places.get(cid);
      if (!p || !under.has(p.deck) || p.hidden === today || !files.has(cid)) continue;
      if (p.queue === "learn" && p.due) learning.push(p);
      else if (same) { if (listed.has(cid) && !p.moved) fresh.push(p); } // the server's own list for today
      else if (p.queue === "new") fresh.push(p);
      else if (p.day <= today) reviews.push(p);
    }
    learning.sort((a, b) => a.due - b.due);
    if (same || saved.filtered) return { learning, main: [...fresh, ...reviews] };
    // A later day: apply each deck's daily limits, as Anki would.
    const above = new Map([...under.values()].map((d) => [d.id, [...under.values()].filter((p) => within(d, p))]));
    const left = new Map([...under.values()].map((d) => [d.id, { new: d.new, review: d.review }]));
    if (done.day === today) {
      for (const [deck, n] of Object.entries(done.decks)) for (const d of above.get(deck) ?? []) {
        left.get(d.id).new -= n.new;
        left.get(d.id).review -= n.review + (saved.ignore ? 0 : n.new);
      }
    }
    const take = (list, kinds) => list.filter((p) => {
      const limits = above.get(p.deck).map((d) => left.get(d.id));
      if (!limits.every((l) => kinds.every((k) => l[k] > 0))) return false;
      for (const l of limits) for (const k of kinds) l[k]--;
      return true;
    });
    reviews.sort((a, b) => a.day - b.day);
    const old = take(reviews, ["review"]), start = take(fresh, saved.ignore ? ["new"] : ["new", "review"]);
    if (root.mix === 1) return { learning, main: [...old, ...start] };
    if (root.mix === 2) return { learning, main: [...start, ...old] };
    const main = [], every = (old.length + start.length) / (start.length || 1);
    for (let i = 0, o = 0, n = 0; i < old.length + start.length; i++) main.push(n < start.length && (o >= old.length || i >= (n + 0.5) * every - 0.5) ? start[n++] : old[o++]);
    return { learning, main };
  }

  const days = (n) => (n < 31 ? `${n}d` : n < 365 ? `${+(n / 30.4).toFixed(1)}mo` : `${+(n / 365).toFixed(1)}y`);
  const label = (s) => (!s ? "" : s.days ? `~${days(s.days)}` : s.secs < 3600 ? `<${Math.max(1, Math.round(s.secs / 60))}m` : `<${+(s.secs / 3600).toFixed(1)}h`);

  // What each answer would do to a card that has moved since it was saved. The server has the last word.
  function later(card, p) {
    if (card.preview) return { next: card.next, buttons: card.buttons };
    let next;
    if (p.queue === "review" || !p.now) {
      const ivl = Math.max(1, p.ivl), hard = Math.max(1, Math.round(ivl * 1.2)), good = Math.max(hard + 1, Math.round(ivl * 2.5));
      const steps = card.steps.lapse;
      next = [steps.length ? { secs: steps[0] * 60, left: steps.length, lapse: true, ivl: 1 } : { days: 1 }, { days: hard }, { days: good }, { days: Math.max(good + 1, Math.round(ivl * 3.25)) }];
    } else {
      const now = p.now, steps = (now.lapse ? card.steps.lapse : card.steps.learn).map((m) => m * 60), n = steps.length;
      const at = Math.min(Math.max(n - now.left, 0), n - 1), ivl = Math.max(1, now.ivl || 1);
      const go = (secs, left) => (secs < DAY / 1000 ? { ...now, secs, left } : { days: Math.round(secs * 1000 / DAY) });
      const out = now.lapse ? { days: ivl } : { days: card.ints[0] }, easy = now.lapse ? { days: ivl + 1 } : { days: card.ints[1] };
      next = n ? [
        go(steps[0], n),
        go(at > 0 ? steps[at] : n > 1 ? (steps[0] + steps[1]) / 2 : steps[0] * 1.5, now.left),
        now.left > 1 && steps[at + 1] ? go(steps[at + 1], now.left - 1) : out,
        easy,
      ] : [go(now.secs, now.left), go(now.secs, now.left), out, easy];
    }
    return { next, buttons: next.map(label) };
  }

  // Other cards of the same note that Anki would hide until tomorrow.
  const siblings = (places, card, was, today) => (card.filtered ? [] : [...places.values()].filter((p) => p.note === was.note && p.id !== was.id && p.hidden !== today
    && ((p.queue === "new" && card.bury.new) || (p.queue === "review" && card.bury.review && p.day <= today))));

  async function answer(card, rating, ms, at) {
    await doneReady;
    const kept = await load(), places = kept[1], saved = cover(kept, app.deck().id), today = dayOf(saved);
    const was = places.get(card.id) ?? toPlace(card.place, today), next = card.next[rating - 1], hidden = siblings(places, card, was, today);
    const now = !next ? null : next.days ? { ...was, queue: "review", due: 0, day: today + next.days, ivl: next.days, now: null, moved: true }
      : { ...was, queue: "learn", due: at + next.secs * 1000, now: next, moved: true };
    const before = done, kind = was.queue === "new" ? "new" : was.due ? "" : "review";
    if (kind) {
      const counts = done.day === today ? { ...done.decks } : {};
      counts[was.deck] = { new: 0, review: 0, ...counts[was.deck] };
      counts[was.deck][kind]++;
      done = { day: today, decks: counts };
    }
    await write({
      answers: { put: [{ at, card: card.id, rating, ms: Math.round(ms), filtered: card.filtered, user }] }, meta: { put: [{ key: "done", value: done }] },
      places: { put: [...(now ? [now] : []), ...hidden.map((p) => ({ ...p, hidden: today }))], delete: now ? [] : [card.id] },
    });
    undoable.push({ at, id: card.id, places: [was, ...hidden], done: before });
  }

  async function undo() {
    await sending?.catch(() => {}); // an answer on its way can't be taken back
    const step = undoable.pop();
    if (!step) return null;
    done = step.done;
    await write({ answers: { delete: [step.at] }, changes: { delete: [step.at] }, places: { put: step.places }, cards: { put: step.cards ?? [] }, meta: { put: [{ key: "done", value: done }] } });
    return step.id;
  }

  // Changes to cards without a connection. They show here at once and are sent later.
  const CHANGES = ["flag", "mark", "unmark", "bury-card", "bury-note", "suspend-card", "suspend-note"];
  const can = (action) => CHANGES.includes(action);
  const dayFor = (decks, p) => { const d = cover([decks], p.deck); return d ? dayOf(d) : 0; };
  const cardsOf = async (ids) => (await Promise.all(ids.map((id) => get("cards", id)))).filter(Boolean);

  async function change(ids, action, value) {
    await doneReady;
    const [decks, places] = await load(), at = clock(), named = new Set(ids);
    const chosen = ids.map((id) => places.get(id)).filter(Boolean), notes = new Set(chosen.map((p) => p.note));
    const were = action === "mark" || action === "unmark" || action.endsWith("-note") ? [...places.values()].filter((p) => notes.has(p.note) || named.has(p.id)) : chosen;
    const changed = { changes: { put: [{ at, action, cards: ids, value, user }] } }, step = { at, id: ids[0], places: [], cards: [], done };
    if (action === "flag" || action.endsWith("mark")) {
      step.cards = await cardsOf([...new Set([...ids, ...were.map((p) => p.id)])]);
      changed.cards = { put: step.cards.map((c) => (action === "flag" ? { ...c, flag: value } : { ...c, marked: action === "mark" })) };
    } else {
      step.places = were;
      changed.places = action.startsWith("bury") ? { put: were.map((p) => ({ ...p, hidden: dayFor(decks, p) })) } : { delete: were.map((p) => p.id) };
    }
    await write(changed);
    undoable.push(step);
  }

  // Only what was changed is sent, with what was there before, so an edit made elsewhere is noticed.
  async function edit(id, fields, tags) {
    await doneReady;
    const card = await get("cards", id), [, places] = await load(), at = clock();
    const was = Object.fromEntries(card.fields), lower = (list) => new Set(list.map((t) => t.toLowerCase()));
    const add = tags.filter((t) => !lower(card.tags).has(t.toLowerCase())), remove = card.tags.filter((t) => !lower(tags).has(t.toLowerCase()));
    const sent = Object.fromEntries(Object.entries(fields).filter(([name, v]) => v !== was[name]).map(([name, v]) => [name, [was[name], v]]));
    if (!Object.keys(sent).length && !add.length && !remove.length) return true;
    const cards = await cardsOf([...new Set([id, ...[...places.values()].filter((p) => p.note === card.note).map((p) => p.id)])]);
    // Puts the new text in place of the old where a field stands on its own in the card. Elsewhere,
    // such as in a cloze, only Anki can draw the card again.
    const redraw = (html) => Object.values(sent).reduce((text, [old, now]) => (old.trim().length < 2 ? text
      : text.split(old).reduce((a, b) => a + (/(^|>|\n)\s*$/.test(a) && /^\s*(<|\n|$)/.test(b) ? now : old) + b)), html);
    const now = cards.map((c) => ({ ...c, fields: c.fields.map(([name, v]) => [name, sent[name]?.[1] ?? v]), tags, marked: lower(tags).has("marked"), question: redraw(c.question), answer: redraw(c.answer) }));
    await write({ changes: { put: [{ at, action: "edit", note: card.note, fields: sent, add, remove, user }] }, cards: { put: now } });
    undoable.push({ at, id, places: [], cards, done });
    return !Object.keys(sent).length || now.some((c, i) => c.question !== cards[i].question || c.answer !== cards[i].answer);
  }
  // Undo stops at the deck or list that's being used.
  const seal = () => { undoable = []; };

  // The same shape as the server's reply, for showCard(). `first` is a card to show again after undo.
  async function next(id, first) {
    await doneReady;
    const kept = await load(), saved = cover(kept, id), { learning, main } = line(kept, saved, id), now = time(), today = dayOf(saved);
    const found = saved.decks.find((d) => d.id === id);
    const p = (first && kept[1].get(first)) ?? (learning[0]?.due <= now ? learning[0] : main[0] ?? (learning[0]?.due <= now + saved.ahead ? learning[0] : null));
    const count = (q) => main.filter((c) => c.queue === q).length;
    const card = p && await get("cards", p.id);
    if (card && p.moved) Object.assign(card, later(card, p));
    // Longer intervals were worked out for the day the card was saved.
    else if (card && today !== saved.day) card.buttons = card.buttons.map((b) => (/^[<~]/.test(b) || !b ? b : `~${b}`));
    return {
      deck: { id, name: found.name, filtered: found.filtered }, counts: { new: count("new"), learn: count("learn") + learning.length, review: count("review") },
      undo: undoable.length > 0, queue: p?.queue, card: card ? { ...card, local: true, blobs: await blobs(card) } : null,
      local: true, waits: learning.length,
    };
  }

  // Every deck with a saved copy, as in the server's list.
  async function list() {
    await doneReady;
    const kept = await load(), found = new Map();
    for (const saved of kept[0].values()) for (const d of saved.decks) if (!found.has(d.id)) found.set(d.id, d);
    const order = (d) => d.name.split("::"), names = new Set([...found.values()].map((d) => d.name));
    return [...found.values()].sort((a, b) => {
      const x = order(a), y = order(b), i = x.findIndex((part, n) => part !== y[n]);
      return i < 0 ? x.length - y.length : y[i] === undefined ? 1 : x[i].localeCompare(y[i], undefined, { sensitivity: "base" });
    }).map((d) => {
      const { learning, main } = line(kept, cover(kept, d.id), d.id), count = (q) => main.filter((c) => c.queue === q).length;
      const parts = order(d), above = parts.map((_, i) => parts.slice(0, i).join("::")).filter((n) => names.has(n));
      const nearest = above.at(-1);
      return { id: d.id, name: (nearest ? d.name.slice(nearest.length + 2) : d.name).replaceAll("::", " › "), level: 1 + above.length, filtered: d.filtered,
        new: count("new"), learn: count("learn") + learning.length, review: count("review") };
    });
  }

  function compare(typed, card) {
    const text = (s) => s.replace(/[&<>"]/g, (c) => `&#${c.charCodeAt(0)};`), same = (s) => (card.ignoreCase ? s.toLowerCase() : s).normalize("NFC").trim();
    const right = same(typed) === same(card.expected), good = `<span class="typeGood">${text(card.expected)}</span>`;
    return `<code id="typeans">${right ? good : `${typed ? `<span class="typeBad">${text(typed)}</span>` : ""}${typed ? '<br><span id="typearrow">&darr;</span><br>' : ""}<span class="typeMissed">${text(card.expected)}</span>`}</code>`;
  }

  // Sending answers
  const waiting = async () => (await all("answers").catch(() => [])).filter((a) => a.user === user);
  // Notes added here that aren't on the server yet, oldest first.
  const notes = async () => (await all("notes").catch(() => [])).filter((n) => n.user === user).sort((a, b) => a.at - b.at);
  const addNote = (note) => put("notes", { ...note, user, at: clock() });
  const dropNote = (id) => tx("notes", "readwrite", (s) => s.delete(id));

  // A note the server refuses stays here with the reason, so nothing that was typed is lost.
  async function sendNotes() {
    let refused = 0;
    for (const note of await notes()) {
      if (note.problem) continue;
      const { id, type, deck, tags, fields } = note;
      try {
        await sendPictures(fields.join(" "));
        await api("add", { id, type, deck, tags, fields });
        await dropNote(id);
      } catch (err) {
        if (err.code === "offline" || err.code === "login") throw err;
        if (err.code === "sync") break; // the sync server is down; try again later
        await put("notes", { ...note, problem: err.message });
        refused++;
      }
    }
    return refused;
  }

  const changes = async () => (await all("changes").catch(() => [])).filter((c) => c.user === user);
  const dropChange = (at) => tx("changes", "readwrite", (s) => s.delete(at));

  // An edit the server refuses stays here with the reason. Other actions have nothing to lose.
  async function sendChanges() {
    let refused = 0, sent = 0;
    for (let batch; (batch = (await changes()).filter((c) => !c.problem).slice(0, 10)).length; ) {
      const lost = new Map(); // edits whose pictures the server refuses
      for (const c of batch) {
        try { if (c.action === "edit") await sendPictures(Object.values(c.fields).map((f) => f[1]).join(" ")); } catch (err) {
          if (["offline", "login", "sync"].includes(err.code)) throw err;
          lost.set(c.at, err.message);
        }
      }
      if (lost.size) {
        await tx("changes", "readwrite", (s) => { for (const c of batch) if (lost.has(c.at)) s.put({ ...c, problem: lost.get(c.at) }); });
        refused += lost.size;
        continue;
      }
      const { problems } = await api("changes", { changes: batch.map(({ user, ...c }) => c) });
      const stuck = batch.flatMap((c, i) => (problems[i] && c.action === "edit" ? [{ ...c, problem: problems[i] }] : []));
      await tx("changes", "readwrite", (s) => { for (const c of batch) s.delete(c.at); for (const c of stuck) s.put(c); });
      const times = new Set(batch.map((c) => c.at));
      undoable = undoable.filter((u) => !times.has(u.at));
      refused += stuck.length;
      sent += batch.length;
    }
    return { refused, sent };
  }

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
      const changed = await sendChanges();
      if (kept || skipped || changed.sent) for (const id of (await load())[0].keys()) stale.add(id);
      return { kept, skipped, refused: await sendNotes(), stuck: changed.refused };
    })().finally(() => { sending = null; });
    return sending;
  }

  // Someone else's saved cards never stay on the device. Their unsent answers and notes do, and
  // show again only when they log back in.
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
    choice = null;
    done = { day: -1, decks: {} };
    await tx(["decks", "cards", "places", "files", "meta"], "readwrite", (...stores) => { for (const s of stores) s.clear(); });
    memory = index = null;
    others?.postMessage("changed");
    await tidyPictures(true);
    await caches.delete(MEDIA);
  }

  // Looking through the saved cards without a connection.
  const plainText = (html) => {
    const files = [...html.matchAll(/<img[^>]*src="([^"]*)"/gi)].map((m) => m[1]);
    const text = html.replace(/\{\{c\d+::(.*?)(?:::.*?)?\}\}/gs, "$1").replace(/<style.*?<\/style>|<[^>]*>|\[sound:[^\]]*\]/gis, " ");
    return (/&/.test(text) ? new DOMParser().parseFromString(text.replace(/</g, "&lt;"), "text/html").body.textContent : text).replace(/\s+/g, " ").trim() || files.join(" ");
  };
  async function words() {
    if (index) return index;
    const db = await opened, found = new Map();
    await new Promise((resolve, reject) => {
      const req = db.transaction("cards").objectStore("cards").openCursor();
      req.onerror = () => reject(req.error);
      req.onsuccess = () => {
        const at = req.result;
        if (!at) return resolve();
        const c = at.value, fields = (c.fields ?? []).map((f) => plainText(f[1]));
        found.set(c.id, { text: fields[0] ?? "", all: `${fields.join(" ")} ${(c.tags ?? []).join(" ")}`.toLowerCase(), flag: c.flag, marked: c.marked });
        at.continue();
      };
    });
    return (index = found);
  }
  async function search({ text, deck, state, sort }) {
    const [decks, places] = await load(), cards = await words(), wanted = text.toLowerCase().split(/\s+/).filter(Boolean), names = new Map();
    for (const saved of decks.values()) for (const d of saved.decks) names.set(d.id, d.name);
    const inside = deck && names.get(deck), rows = [];
    for (const p of places.values()) {
      const c = cards.get(p.id), name = names.get(p.deck) ?? "", today = dayFor(decks, p);
      if (!c || (inside && name !== inside && !name.startsWith(`${inside}::`)) || !wanted.every((w) => c.all.includes(w))) continue;
      const row = { id: p.id, note: p.note, text: c.text.slice(0, 200), deck: name, kind: "", state: p.hidden === today ? "buried" : p.queue, days: p.queue === "review" ? p.day - today : null, flag: c.flag, marked: c.marked };
      if (!state || state === row.state || (state === "due" && row.state === "review" && row.days <= 0) || (state === "flagged" && row.flag) || (state === "marked" && row.marked)) rows.push(row);
    }
    const day = (r) => r.days ?? (r.state === "learn" ? -1e6 : 1e6);
    const by = { new: (a, b) => b.note - a.note, old: (a, b) => a.note - b.note, text: (a, b) => a.text.localeCompare(b.text), due: (a, b) => day(a) - day(b) }[sort];
    return { total: rows.length, rows: rows.sort((a, b) => by(a, b) || a.id - b.id), decks: [...names].map(([id, name]) => ({ id, name })).sort((a, b) => a.name.localeCompare(b.name)) };
  }
  const card = async (id) => { const c = await get("cards", id); return c ? { ...c, local: true, blobs: await blobs(c) } : null; };

  // What's saved, for the page to describe.
  const about = async () => {
    const [decks] = await load().catch(() => [new Map()]);
    return { choice, decks: [...decks.values()].map((d) => ({ id: d.id, name: d.name, amount: d.amount, media: d.media, chosen: d.chosen, done: !!d.done, cards: d.cards.length, size: d.size, left: d.left })) };
  };
  const has = async (id) => Boolean(id && cover(await load().catch(() => [new Map()]), id));
  // Small things worth showing again without a connection, such as the heatmap.
  const remember = quiet((key, value) => put("meta", { key: `kept-${key}`, value }));
  const recall = async (key) => (await get("meta", `kept-${key}`).catch(() => null))?.value;

  const forget = quiet((key) => tx("meta", "readwrite", (s) => s.delete(`kept-${key}`)));

  return {
    ready, clock, setClock, save, keep, keepAll, refresh, note, adopt, answer, undo, next, compare, flush, waiting, notes, addNote, dropNote, changes, dropChange, can, change, edit, seal, search, card, plainText, addPicture, sendPictures, pictures, has, about, remember, recall, forget,
    list: async () => list().catch(() => []), remove: quiet(remove), removeAll: quiet(removeAll), stale: (id) => stale.add(id), setUser: quiet(setUser), wipe: quiet(wipe),
  };
})();
