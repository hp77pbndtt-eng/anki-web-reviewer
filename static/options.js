// Deck options. Only what the person changes here is sent, so everything else in a preset,
// including settings this page doesn't show, stays as Anki has it.
const options = (() => {
  const $ = (id) => document.getElementById(id), make = (tag, props = {}, ...kids) => { const e = Object.assign(document.createElement(tag), props); e.append(...kids); return e; };
  let deck = null, data = null, values = {}, own = {}, whole = {};

  const ORDER = (fsrs) => [["DAY", "Due date, then random"], ["DAY_THEN_DECK", "Due date, then deck"], ["DECK_THEN_DAY", "Deck, then due date"], ["INTERVALS_ASCENDING", "Shortest interval first"], ["INTERVALS_DESCENDING", "Longest interval first"],
    ["EASE_ASCENDING", fsrs ? "Hardest first" : "Lowest ease first"], ["EASE_DESCENDING", fsrs ? "Easiest first" : "Highest ease first"],
    ...(fsrs ? [["RETRIEVABILITY_ASCENDING", "Least likely to be remembered first"], ["RETRIEVABILITY_DESCENDING", "Most likely to be remembered first"]] : []),
    ["RELATIVE_OVERDUENESS", "Most overdue first"], ["RANDOM", "Random"], ["ADDED", "Oldest cards first"], ["REVERSE_ADDED", "Newest cards first"]];
  const MIX = [["MIX_WITH_REVIEWS", "Mixed with reviews"], ["AFTER_REVIEWS", "After reviews"], ["BEFORE_REVIEWS", "Before reviews"]];
  // [key, kind, label, help, choices]. `sm2` and `fsrs` show a setting only with that scheduler.
  const SECTIONS = () => [
    ["New cards", [
      ["learnSteps", "steps", "Learning steps", "Waits between showings while a card is new, such as 1m 10m 1d."],
      ["graduating", "number", "Days after the last step", "", { sm2: true }], ["easyInterval", "number", "Days after pressing Easy", "", { sm2: true }],
      ["gather", "choice", "Which new cards come first", "", { list: [["DECK", "By deck, in order"], ["DECK_THEN_RANDOM_NOTES", "By deck, then random notes"], ["LOWEST_POSITION", "Oldest first"], ["HIGHEST_POSITION", "Newest first"], ["RANDOM_NOTES", "Random notes"], ["RANDOM_CARDS", "Random cards"]] }],
      ["sort", "choice", "Then sort them by", "", { list: [["TEMPLATE", "Card type, then order chosen"], ["NO_SORT", "Order chosen"], ["TEMPLATE_THEN_RANDOM", "Card type, then random"], ["RANDOM_NOTE_THEN_TEMPLATE", "Random note, then card type"], ["RANDOM_CARD", "Random"]] }],
    ]],
    ["Forgotten cards", [
      ["relearnSteps", "steps", "Relearning steps", "Waits after pressing Again on a review card. Leave empty to skip relearning."],
      ["minInterval", "number", "Shortest interval afterwards, in days", "", { sm2: true }], ["newInterval", "decimal", "New interval, as a part of the old one", "0 starts over, 1 keeps it.", { sm2: true }],
      ["leeches", "number", "Times forgotten before it's a leech"], ["leechAction", "choice", "What happens to a leech", "", { list: [["TAG_ONLY", "Only tag it"], ["SUSPEND", "Tag and suspend it"]] }],
    ]],
    ["Order of reviews", [
      ["reviewOrder", "choice", "Review order", "", { list: ORDER(data.fsrs) }], ["newMix", "choice", "New cards", "", { list: MIX }], ["learnMix", "choice", "Learning cards with steps of a day or more", "", { list: MIX }],
    ]],
    ["Related cards", [
      ["buryNew", "tick", "Hide new cards of the same note until the next day"], ["buryReviews", "tick", "Hide reviews of the same note until the next day"], ["buryLearning", "tick", "Hide learning cards of the same note until the next day"],
    ]],
    ["Scheduling", [
      ["retention", "percent", "Desired retention, in %", "How often you want to remember a card. Higher means many more reviews. It applies as cards are next reviewed.", { fsrs: true }],
      ["maxInterval", "number", "Longest interval, in days"],
      ["ease", "decimal", "Starting ease", "", { sm2: true }], ["easyBonus", "decimal", "Easy bonus", "", { sm2: true }], ["modifier", "decimal", "Interval modifier", "", { sm2: true }], ["hardInterval", "decimal", "Hard interval", "", { sm2: true }],
    ]],
    ["Sound", [["noAutoplay", "tick", "Don't play sound automatically"]]],
  ];

  const preset = () => data.presets.find((p) => p.id === ($("opt-preset").value === "new" ? data.preset : $("opt-preset").value));
  const now = (key) => (key in values ? values[key] : preset().values[key]);
  const show = (kind, v) => (kind === "percent" ? String(Math.round(v * 1000) / 10) : kind === "decimal" ? String(Math.round(v * 1000) / 1000) : String(v));

  // The server checks too. Checking here can name the box and show it.
  const mustBe = (input, label, [low, high], whole = true) => {
    input.wrong = () => {
      const v = input.value === "" ? NaN : Number(input.value);
      return v >= low && v <= high && (!whole || Number.isInteger(v)) ? "" : `${label}: enter a ${whole ? "whole " : ""}number from ${low} to ${high}.`;
    };
  };

  function field([key, kind, label, help, extra = {}]) {
    if ((extra.sm2 && data.fsrs) || (extra.fsrs && !data.fsrs)) return [];
    const id = `opt-${key}`, about = help ? [make("p", { className: "dim", textContent: help, id: `${id}-help` })] : [];
    if (kind === "tick") {
      const box = make("input", { type: "checkbox", id, checked: now(key) });
      box.addEventListener("change", () => { values[key] = box.checked; });
      return [make("label", { className: "tick" }, box, make("span", { textContent: label }))];
    }
    let input;
    if (kind === "choice") {
      input = make("select", { id }, ...extra.list.map(([v, name]) => new Option(name, v)));
      if (![...input.options].some((o) => o.value === now(key))) input.append(new Option("Set in the Anki app", now(key)));
      input.value = now(key);
      input.addEventListener("change", () => { values[key] = input.value; });
    } else {
      input = make("input", { id, value: show(kind, now(key)), autocomplete: "off", spellcheck: false, ...(kind === "steps" ? { autocapitalize: "none" } : { type: "number", step: kind === "number" ? "1" : "any", inputMode: kind === "number" ? "numeric" : "decimal" }) });
      input.addEventListener("input", () => { values[key] = kind === "steps" ? input.value : input.value === "" ? null : kind === "percent" ? Math.round(input.value * 10) / 1000 : Number(input.value); });
    }
    if (data.ranges[key]) mustBe(input, label, data.ranges[key].map((v) => (kind === "percent" ? v * 100 : v)), kind === "number");
    if (help) input.setAttribute("aria-describedby", `${id}-help`);
    return [make("label", { htmlFor: id, textContent: label }), input, ...about];
  }

  // A daily limit can come from the preset, from this deck alone, or from today alone.
  const LIMITS = [["new", "New cards a day", "newPerDay"], ["review", "Reviews a day", "reviewsPerDay"]];
  const level = (k) => (own[`${k}Today`] != null ? "today" : own[k] != null ? "deck" : "preset");
  const limit = (k, key) => own[`${k}Today`] ?? own[k] ?? now(key);
  function limitRow([k, label, key]) {
    const input = make("input", { id: `opt-${k}`, type: "number", inputMode: "numeric", step: "1", value: limit(k, key) ?? "" });
    const where = make("select", { id: `opt-${k}-where` }, new Option("In the preset", "preset"), new Option("This deck only", "deck"), new Option("Just today", "today"));
    where.setAttribute("aria-label", `Where the limit for ${label.toLowerCase()} applies`);
    where.value = level(k);
    input.addEventListener("input", () => {
      const v = input.value === "" ? null : Number(input.value), at = where.value;
      if (at === "preset") values[key] = v; else own[at === "deck" ? k : `${k}Today`] = v ?? "";
    });
    mustBe(input, label, [0, 9999]);
    where.addEventListener("change", () => {
      const v = limit(k, key), at = where.value;
      if (at !== "today") own[`${k}Today`] = null;
      if (at === "preset") own[k] = null;
      if (at === "today") own[`${k}Today`] = v;
      if (at === "deck") own[k] ??= v;
      input.value = limit(k, key) ?? "";
    });
    return [make("label", { htmlFor: input.id, textContent: label }), make("div", { className: "limit" }, input, where)];
  }

  function draw() {
    const p = preset(), fresh = $("opt-preset").value === "new", others = p.uses - (p.id === data.preset ? 1 : 0), open = new Set([...$("opt-more").querySelectorAll("details[open]")].map((d) => d.dataset.name));
    $("opt-name-line").hidden = !fresh;
    $("opt-shared").textContent = fresh ? `Starts as a copy of ${p.name}, for this deck only.` : others > 0 ? `${others === 1 ? "1 other deck uses" : `${others.toLocaleString()} other decks use`} this preset too, so changes to it apply there as well.` : "Only this deck uses this preset.";
    $("opt-limits").replaceChildren(...LIMITS.flatMap(limitRow));
    $("opt-more").replaceChildren(...SECTIONS().map(([name, fields]) => {
      const d = make("details", {}, make("summary", { textContent: name }), ...fields.flatMap(field));
      d.dataset.name = name;
      d.open = open.has(name);
      return d;
    }));
  }

  const openFor = (d) => once(async () => {
    data = await api("options", { deck: d.id });
    deck = d;
    values = {};
    own = { ...data.limits };
    whole = {};
    $("opt-title").textContent = `Options for ${d.name}`;
    $("opt-preset").replaceChildren(...data.presets.map((p) => new Option(p.name, p.id)), new Option("New preset…", "new"));
    $("opt-preset").value = data.preset;
    $("opt-name").value = "";
    $("opt-children").checked = false;
    $("opt-children-line").hidden = !data.children;
    for (const k of ["ignoreReview", "fromTop"]) $(`opt-${k}`).checked = data.all[k];
    $("opt-fsrs").textContent = `FSRS is ${data.fsrs ? "on" : "off"}. Turn it ${data.fsrs ? "off" : "on"}${data.fsrs ? " or optimize it" : ""} in the Anki app.`;
    $("opt-more").replaceChildren();
    draw();
    openBox("options-box");
    $("options-box").scrollTop = 0;
  });

  function start() {
    $("opt-preset").addEventListener("change", () => { values = {}; draw(); if ($("opt-preset").value === "new") $("opt-name").focus(); });
    for (const k of ["ignoreReview", "fromTop"]) $(`opt-${k}`).addEventListener("change", (e) => { whole[k] = e.target.checked; });
    submit("options-box", async () => {
      const chosen = $("opt-preset").value, fresh = chosen === "new";
      if (fresh && !$("opt-name").value.trim()) throw new ApiError("Give the new preset a name.");
      for (const input of $("options-box").querySelectorAll("input")) {
        const problem = input.wrong?.();
        if (!problem) continue;
        const section = input.closest("details");
        if (section) section.open = true;
        input.focus();
        input.scrollIntoView({ block: "center" });
        throw new ApiError(problem);
      }
      const limits = Object.fromEntries(Object.entries(own).filter(([k, v]) => v !== data.limits[k]));
      if (!fresh && chosen === data.preset && !$("opt-children").checked && ![values, limits, whole].some((x) => Object.keys(x).length)) return;
      const reply = await api("save-options", { deck: deck.id, preset: preset().id, name: fresh ? $("opt-name").value.trim() : null, values, limits, all: whole, children: $("opt-children").checked });
      for (const d of await offline.list()) offline.stale(d.id); // a preset can reach any deck
      showDecks(reply);
      offline.refresh(reply.media, reply.decks);
      toast("Options saved");
    });
  }
  return { open: openFor, start };
})();
