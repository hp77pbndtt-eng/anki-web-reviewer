// Adding notes. What's typed is plain text: it shows on the card exactly as written.
//
// Each note gets its id here, before it's sent, so sending it twice adds it once. Without a
// connection it waits on this device, next to the reviews: see offline.js.
const adding = (() => {
  const $ = (id) => document.getElementById(id), make = (tag, props) => Object.assign(document.createElement(tag), props);
  const CLOZE = /\{\{c\d+::/, LONGEST = 200_000;
  let options = null, added = 0, timer, checking = 0;

  const type = () => options.types.find((t) => t.id === $("add-type").value);
  const boxes = () => [...$("add-fields").querySelectorAll("textarea")];
  const html = (text) => text.replace(/\r\n?/g, "\n").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/\n/g, "<br>");
  const written = () => boxes().some((b) => b.value.trim());
  const newId = () => `web${Array.from(crypto.getRandomValues(new Uint8Array(12)), (b) => b.toString(16).padStart(2, "0")).join("")}`;
  const say = (text = "", error = "") => { $("add-said").textContent = text; $("add-box").querySelector(".error").textContent = error; };

  function showFields(values = []) {
    const t = type();
    $("add-fields").replaceChildren(...t.fields.flatMap((name, i) => [
      make("label", { htmlFor: `add-${i}`, textContent: name }), make("textarea", { id: `add-${i}`, rows: 2, value: values[i] ?? "" }),
    ]));
    $("add-cloze").hidden = !t.cloze;
    $("add-same").hidden = true;
  }

  // What's being written is kept, so closing the box or losing the page doesn't lose it.
  const keep = () => offline.remember("draft", { type: $("add-type").value, deck: $("add-deck").value, tags: $("add-tags").value, fields: boxes().map((b) => b.value) });

  function fill(draft, deck) {
    const pick = (box, list, ...ids) => {
      box.replaceChildren(...list.map((x) => new Option(x.name.replaceAll("::", " › "), x.id)));
      box.value = ids.find((id) => list.some((x) => x.id === id)) ?? list[0].id;
    };
    pick($("add-type"), options.types, draft?.type, options.type);
    pick($("add-deck"), options.decks, deck, draft?.deck, options.deck);
    $("add-tags").value = draft?.tags ?? "";
    showFields(draft?.fields);
    suggest();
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
    fill(await offline.recall("draft"), deck);
    say();
    $("add-box").showModal();
    showWaiting();
    if (!touch.matches) boxes()[0].focus();
    alike();
  }

  // Notes that haven't reached the server yet, with the reason if it refused one.
  async function showWaiting() {
    const notes = await offline.notes();
    $("add-waiting").hidden = !notes.length;
    $("add-list").replaceChildren(...notes.map((n) => {
      const li = make("li", {}), text = make("div", {}), title = make("span", { textContent: n.typed.find((v) => v.trim())?.trim().slice(0, 80) ?? "" });
      const again = make("button", { type: "button", className: "quiet", textContent: "Edit" }), drop = make("button", { type: "button", className: "quiet", textContent: "Delete" });
      text.append(title, make("small", { className: n.problem ? "error" : "dim", textContent: n.problem || "Waiting for a connection" }));
      again.addEventListener("click", async () => {
        if (written()) return say("", "Add or clear the note you're writing first.");
        await offline.dropNote(n.id);
        fill({ ...n, fields: n.typed });
        await keep();
        say();
        showWaiting();
        boxes()[0].focus();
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

  function wrong(t, values) {
    if (values.join("").length > LONGEST) return "That's too long for one note.";
    if (!values[0].trim()) return `Fill in "${t.fields[0]}" first.`;
    if (t.cloze && !values.some((v) => CLOZE.test(v))) return "Hide at least one part. Select a word, then press Make cloze.";
    if (!t.cloze && values.some((v) => CLOZE.test(v))) return "Cloze deletions need the Cloze note type. Choose it above.";
    return "";
  }

  async function add() {
    const t = type(), typed = boxes().map((b) => b.value), problem = wrong(t, typed);
    if (problem) return say("", problem);
    const note = { id: newId(), type: t.id, deck: $("add-deck").value, tags: $("add-tags").value, fields: typed.map(html) };
    let cards = 0;
    if (!away) {
      try { ({ cards } = await api("add", note)); } catch (err) {
        if (err.code === "login") { $("add-box").close(); throw err; }
        if (err.code !== "offline") return say("", err.message);
        away = true;
      }
    }
    if (away) {
      try { await offline.addNote({ ...note, typed }); } catch { return say("", "This device can't store the note right now, so it wasn't added. Try again when you're back online."); }
    }
    added++;
    for (const b of boxes()) b.value = "";
    $("add-same").hidden = true;
    await keep();
    say(cards ? `Added ${cards === 1 ? "1 card" : `${cards} cards`}.` : "Saved on this device. It will be added when you're back online.");
    showWaiting();
    boxes()[0].focus();
  }

  // Says so if another note already starts with the same words, as Anki does. It can still be added.
  async function alike() {
    const mine = ++checking, text = boxes()[0].value.trim();
    let same = false;
    if (text && !away) {
      try { ({ same } = await api("add-check", { type: $("add-type").value, text: html(boxes()[0].value).slice(0, LONGEST) })); } catch { /* only a hint */ }
    }
    if (mine === checking) $("add-same").hidden = !same;
  }

  // Wraps the selected words, or leaves room to type them. A new number makes a separate card.
  function cloze(same) {
    const list = boxes(), box = list.includes(last) ? last : list[0], numbers = list.flatMap((b) => [...b.value.matchAll(/\{\{c(\d+)::/g)].map((m) => Number(m[1])));
    const highest = Math.max(0, ...numbers), n = same ? Math.max(1, highest) : highest + 1;
    const { selectionStart: from, selectionEnd: to } = box, words = box.value.slice(from, to), start = `{{c${n}::`;
    box.setRangeText(`${start}${words}}}`, from, to, "end");
    const at = from + start.length + words.length;
    say();
    box.focus();
    if (!words) box.setSelectionRange(at, at);
    keep();
  }
  let last = null;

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

  $("add-box").addEventListener("input", (e) => {
    say();
    clearTimeout(timer);
    const first = e.target === boxes()[0];
    if (e.target === $("add-tags")) suggest();
    timer = setTimeout(() => { keep(); if (first) alike(); }, 500);
  });
  $("add-type").addEventListener("change", () => { showFields(boxes().map((b) => b.value)); keep(); alike(); });
  $("add-deck").addEventListener("change", keep);
  $("add-fields").addEventListener("focusin", (e) => { last = e.target; });
  for (const b of [$("add-cloze")]) {
    b.addEventListener("pointerdown", (e) => e.preventDefault()); // keeps the selection, and the keyboard open
    b.addEventListener("click", (e) => cloze(e.altKey));
  }
  $("add-box").addEventListener("keydown", (e) => {
    if (!(e.metaKey || e.ctrlKey)) return;
    if (e.key === "Enter") { e.preventDefault(); if (!e.repeat) once(add); }
    else if (e.shiftKey && e.code === "KeyC" && type().cloze) { e.preventDefault(); cloze(e.altKey); }
  });
  $("add-box").querySelector("form").addEventListener("submit", (e) => { e.preventDefault(); once(add); });
  $("add-box").addEventListener("close", () => {
    clearTimeout(timer);
    keep();
    if (added && !$("decks").hidden) once(() => openDecks());
  });

  return { open, showWaiting: () => { if ($("add-box").open) showWaiting(); } };
})();
