// Adding notes, with the editor in editor.html.
//
// Each note gets its id here, before it's sent, so sending it twice adds it once. Without a
// connection it waits on this device, next to the reviews: see offline.js.
const adding = (() => {
  const $ = (id) => document.getElementById(id), make = (tag, props) => Object.assign(document.createElement(tag), props);
  const CLOZE = /\{\{c\d+::/, LONGEST = 200_000;
  let options = null, added = 0, timer, checking = 0, values = [];
  const box = makeEditor("add-editor", {
    change(now, first) { values = now; typed(first); },
    submit: () => once(add),
    failed: (text) => say("", text),
  });

  const type = () => options.types.find((t) => t.id === $("add-type").value);
  const html = (text) => text.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/\n/g, "<br>");
  const written = () => values.some((v) => !blank(v));
  const newId = () => `web${Array.from(crypto.getRandomValues(new Uint8Array(12)), (b) => b.toString(16).padStart(2, "0")).join("")}`;
  const say = (text = "", error = "") => { $("add-said").textContent = text; $("add-box").querySelector(".error").textContent = error; };

  async function showFields(list = []) {
    const t = type();
    values = t.fields.map((_, i) => list[i] ?? "");
    $("add-same").hidden = true;
    await box.set(t.fields.map((name, i) => ({ name, html: values[i] })), t.cloze);
  }

  // What's being written is kept, so closing the box or losing the page doesn't lose it.
  const keep = () => offline.remember("draft", { type: $("add-type").value, deck: $("add-deck").value, tags: $("add-tags").value, html: values });

  async function fill(draft, deck) {
    const pick = (box, list, ...ids) => {
      box.replaceChildren(...list.map((x) => new Option(x.name.replaceAll("::", " › "), x.id)));
      box.value = ids.find((id) => list.some((x) => x.id === id)) ?? list[0].id;
    };
    pick($("add-type"), options.types, draft?.type, options.type);
    pick($("add-deck"), options.decks, deck, draft?.deck, options.deck);
    $("add-tags").value = draft?.tags ?? "";
    suggest();
    // Drafts from before there was formatting hold plain text.
    await showFields(draft?.html ?? draft?.fields?.map(html));
  }

  async function open(deck) {
    let fresh = null;
    if (!away) {
      try { fresh = await api("adding"); } catch (err) { if (err.code !== "offline") throw err; }
    }
    if (fresh) offline.remember("adding", fresh);
    options = fresh ?? await offline.recall("adding");
    if (!options) throw new ApiError("Open this once with a connection first. After that, it works offline too.");
    added = 0;
    say();
    $("add-box").showModal();
    await fill(await offline.recall("draft"), deck);
    showWaiting();
    if (!touch.matches) box.focus();
    alike();
  }

  // Notes that haven't reached the server yet, with the reason if it refused one.
  async function showWaiting() {
    const notes = await offline.notes();
    $("add-waiting").hidden = !notes.length;
    $("add-list").replaceChildren(...notes.map((n) => {
      const li = make("li", {}), text = make("div", {}), title = make("span", { textContent: offline.plainText(n.fields.find((v) => !blank(v)) ?? "").slice(0, 80) || "(picture)" });
      const again = make("button", { type: "button", className: "quiet", textContent: "Edit" }), drop = make("button", { type: "button", className: "quiet", textContent: "Delete" });
      text.append(title, make("small", { className: n.problem ? "error" : "dim", textContent: n.problem || "Waiting for a connection" }));
      again.addEventListener("click", async () => {
        if (written()) return say("", "Add or clear the note you're writing first.");
        await offline.dropNote(n.id);
        await fill({ ...n, html: n.fields });
        await keep();
        say();
        showWaiting();
        box.focus();
      });
      drop.addEventListener("click", async () => {
        if (drop.textContent === "Delete") { drop.textContent = "Really delete?"; return; }
        await offline.dropNote(n.id);
        showWaiting();
      });
      li.append(text, again, drop);
      return li;
    }));
  }

  function wrong(t) {
    if (values.join("").length > LONGEST) return "That's too long for one note.";
    if (blank(values[0])) return `Fill in "${t.fields[0]}" first.`;
    if (t.cloze && !values.some((v) => CLOZE.test(v))) return "Hide at least one part. Select a word, then press […].";
    if (!t.cloze && values.some((v) => CLOZE.test(v))) return "Cloze deletions need the Cloze note type. Choose it above.";
    return "";
  }

  async function add() {
    const t = type();
    values = await box.get();
    const problem = wrong(t);
    if (problem) return say("", problem);
    const note = { id: newId(), type: t.id, deck: $("add-deck").value, tags: $("add-tags").value, fields: values };
    let cards = 0;
    if (!away) {
      try { await offline.sendPictures(values.join(" ")); ({ cards } = await api("add", note)); } catch (err) {
        if (err.code === "login") { $("add-box").close(); throw err; }
        if (err.code !== "offline") return say("", err.message);
        away = true;
      }
    }
    if (away) {
      try { await offline.addNote(note); } catch { return say("", "This device can't store the note right now, so it wasn't added. Try again when you're back online."); }
    }
    added++;
    await showFields();
    await keep();
    say(cards ? `Added ${cards === 1 ? "1 card" : `${cards} cards`}.` : "Saved on this device. It will be added when you're back online.");
    showWaiting();
    box.focus();
  }

  // Says so if another note already starts with the same words, as Anki does. It can still be added.
  async function alike() {
    const mine = ++checking, text = blank(values[0]) ? "" : values[0];
    let same = false;
    if (text && !away) {
      try { ({ same } = await api("add-check", { type: $("add-type").value, text: text.slice(0, LONGEST) })); } catch { /* only a hint */ }
    }
    if (mine === checking) $("add-same").hidden = !same;
  }

  // Tags already in the collection that start like the one being typed.
  function suggest() {
    const words = $("add-tags").value.split(/\s+/), word = words.at(-1).toLowerCase(), used = new Set(words.slice(0, -1).map((w) => w.toLowerCase()));
    const found = word ? options.tags.filter((t) => t.toLowerCase().includes(word) && t.toLowerCase() !== word && !used.has(t.toLowerCase())) : [];
    found.sort((a, b) => b.toLowerCase().startsWith(word) - a.toLowerCase().startsWith(word));
    $("add-found").replaceChildren(...found.slice(0, 5).map((t) => {
      const b = make("button", { type: "button", className: "quiet", textContent: t });
      b.addEventListener("click", () => {
        $("add-tags").value = `${[...words.slice(0, -1), t].join(" ")} `;
        $("add-tags").focus();
        suggest();
        keep();
      });
      return b;
    }));
  }

  function typed(first) {
    say();
    clearTimeout(timer);
    timer = setTimeout(() => { keep(); if (first) alike(); }, 500);
  }
  $("add-tags").addEventListener("input", () => { suggest(); typed(false); });
  $("add-type").addEventListener("change", async () => { await showFields(await box.get()); keep(); alike(); });
  $("add-deck").addEventListener("change", keep);
  $("add-box").addEventListener("keydown", (e) => { if ((e.metaKey || e.ctrlKey) && e.key === "Enter" && !e.repeat) { e.preventDefault(); once(add); } });
  $("add-box").querySelector("form").addEventListener("submit", (e) => { e.preventDefault(); once(add); });
  $("add-box").addEventListener("close", () => {
    clearTimeout(timer);
    keep();
    if (added && !$("decks").hidden) once(() => openDecks());
  });

  return { open, showWaiting: () => { if ($("add-box").open) showWaiting(); } };
})();
