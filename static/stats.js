// Statistics, drawn from the same numbers as Anki's own statistics screen.
const stats = (() => {
  const $ = (id) => document.getElementById(id), make = (tag, props = {}, ...kids) => { const e = Object.assign(document.createElement(tag), props); e.append(...kids); return e; };
  const svg = (tag, attrs = {}, ...kids) => { const e = document.createElementNS("http://www.w3.org/2000/svg", tag); for (const [k, v] of Object.entries(attrs)) e.setAttribute(k, v); e.append(...kids); return e; };
  const n = (x) => Math.round(x).toLocaleString(), many = (x, one, more = `${one}s`) => `${n(x)} ${Math.round(x) === 1 ? one : more}`;
  const percent = (part, whole) => (!whole ? "–" : part && part / whole < 0.005 ? "<1%" : `${Math.round((part / whole) * 100)}%`);
  const span = (ms) => { const m = ms / 6e4; return m < 1 ? many(ms / 1000, "second") : m < 90 ? many(m, "minute") : `${(m / 60).toLocaleString(undefined, { maximumFractionDigits: 1 })} hours`; };
  const sum = (list) => list.reduce((a, b) => a + b, 0);
  // Each kind of card keeps its colour in every chart.
  const KINDS = [["mature", "Mature"], ["young", "Young"], ["learn", "Learning"], ["relearn", "Relearning"], ["filtered", "Study decks"]];
  const PERIODS = { month: [31, "one_month"], quarter: [90, "three_months"], year: [365, "one_year"], all: [0, "all_time"] };
  let data = null, period = "month", timed = false, redraw = [], width = 0;

  // Whole weeks or longer once there are too many days for one column each.
  const wide = (days) => [1, 7, 28, 91].find((w) => days / w <= 53) ?? 364;
  const day = (offset) => { const d = new Date(data.at - data.rollover * 36e5); return new Date(d.getFullYear(), d.getMonth(), d.getDate() + offset); };
  const date = (offset, year) => day(offset).toLocaleDateString(undefined, { day: "numeric", month: "short", ...(year ? { year: "numeric" } : {}) });

  // Days put together into columns. Past days are 0, -1, -2…, coming days 0, 1, 2….
  function byDay(rows, future) {
    const reach = rows.reduce((m, [d]) => Math.max(m, Math.abs(d)), 0) + 1, days = PERIODS[period][0] || Math.max(reach, 31), w = wide(days), count = Math.ceil(days / w), size = (rows[0]?.length ?? 2) - 1;
    const bins = Array.from({ length: count }, (_, i) => {
      const from = future ? i * w : -((count - i) * w) + 1, to = from + w - 1;
      return { name: w === 1 ? date(from, true) : `${date(from, true)} to ${date(to, true)}`, tick: date(from, days > 400), values: Array(size).fill(0) };
    });
    for (const [d, ...values] of rows) {
      const i = future ? Math.floor(Math.max(0, d) / w) : count - 1 - Math.floor(-d / w);
      if (i >= 0 && i < count) values.forEach((v, k) => { bins[i].values[k] += v; });
    }
    return { bins, days: Math.min(days, future ? days : reach) };
  }
  // Numbers such as intervals or percentages put into even columns.
  function byValue(rows, unit, most = Infinity) {
    if (!rows.length) return [];
    const all = sum(rows.map((r) => r[1])), sorted = [...rows].sort((a, b) => a[0] - b[0]), low = Math.min(sorted[0][0], most === Infinity ? Infinity : 0);
    // A few very long intervals would squash the rest, so they share the last column.
    let high = sorted.at(-1)[0], seen = 0;
    if (most === Infinity) for (const [v, c] of sorted) { seen += c; if (seen >= all * 0.97) { high = v; break; } } else high = most;
    const w = [1, 2, 5, 10, 20, 30, 50, 100, 200, 365, 730].find((x) => (high - low + 1) / x <= 30) ?? 1825, first = Math.floor(low / w) * w, count = Math.floor((high - first) / w) + 1, more = sorted.at(-1)[0] > first + count * w - 1;
    const bins = Array.from({ length: count }, (_, i) => { const a = first + i * w, b = a + w - 1, last = more && i === count - 1; return { name: last ? `${n(a)}${unit} or more` : w === 1 ? `${n(a)}${unit}` : `${n(a)} to ${n(b)}${unit}`, tick: `${n(a)}${last ? "+" : ""}`, values: [0] }; });
    for (const [v, c] of rows) bins[Math.min(count - 1, Math.max(0, Math.floor((v - first) / w)))].values[0] += c;
    return bins;
  }

  const nice = (max) => { const p = 10 ** Math.floor(Math.log10(max / 4 || 1)); return [1, 2, 5, 10].map((x) => x * p).find((x) => max / x <= 4) ?? 10 * p; };
  const whole = (max) => Math.max(1, nice(max)); // a count has no halves

  // One chart: a title, a line of facts, columns, and the same numbers as a table.
  // Pointing at a column, tapping it or using the arrow keys reads it out in place of the facts.
  function chart({ title, facts, bins, series = [["", "s1"]], read, show = n, extra = [], columns, unit = 1 }) {
    const box = make("section", { className: "chart" }, make("h2", { textContent: title }), ...extra), line = make("p", { className: "dim read", textContent: facts });
    line.setAttribute("role", "status");
    if (!bins.length || !bins.some((b) => sum(b.values) > 0)) {
      line.textContent = "Nothing to show for this yet.";
      box.append(line);
      return box;
    }
    const plot = make("div", { className: "plot", tabIndex: 0 }), max = Math.max(...bins.map((b) => sum(b.values))), step = (unit === 1 ? whole(max) : nice(max / unit)) * unit, top = Math.ceil(max / step) * step, H = 150;
    plot.setAttribute("role", "img");
    plot.setAttribute("aria-label", `${title}. ${facts} Use the arrow keys to read each column.`);
    let at = -1, slot = 0, left = 0;
    const words = read ?? ((b) => `${b.name}: ${show(b.values[0])}`);
    function pick(i) {
      at = i;
      plot.querySelectorAll(".slot").forEach((s, k) => s.classList.toggle("on", k === i));
      line.textContent = i < 0 ? facts : words(bins[i]);
    }
    function draw() {
      const W = plot.clientWidth;
      if (!W) return;
      const labels = []; for (let v = 0; v <= top + step / 2; v += step) labels.push([v, show(v)]);
      left = Math.max(...labels.map(([, t]) => t.length)) * 7 + 10;
      slot = (W - left) / bins.length;
      const thick = Math.max(1, Math.min(24, slot - 2)), y = (v) => H - (v / top) * (H - 8), art = svg("svg", { width: W, height: H + 22, "aria-hidden": "true" });
      for (const [v, t] of labels) art.append(svg("line", { x1: left, x2: W, y1: Math.round(y(v)) + 0.5, y2: Math.round(y(v)) + 0.5, class: "grid" }), svg("text", { x: left - 6, y: y(v) + 4, class: "tick end" }, t));
      const every = Math.max(1, Math.ceil(Math.max(...bins.map((b) => b.tick.length)) * 7.2 / slot));
      bins.forEach((b, i) => {
        const x = left + i * slot + (slot - thick) / 2, g = svg("g", { class: "slot" }), filled = b.values.map((v, k) => [v, k]).filter(([v]) => v > 0);
        let base = 0;
        filled.forEach(([v, k], j) => {
          const last = j === filled.length - 1, a = y(base) - (j ? 2 : 0), z = Math.min(y(base + v), a - 1), r = last ? Math.min(4, thick / 2, a - z) : 0;
          g.append(svg("path", { class: series[k][1], d: `M${x} ${a}V${z + r}q0 ${-r} ${r} ${-r}h${thick - 2 * r}q${r} 0 ${r} ${r}V${a}z` }));
          base += v;
        });
        art.append(g);
        if (i % every === 0 && left + i * slot + b.tick.length * 6.5 <= W + 4) art.append(svg("text", { x: left + i * slot + (every === 1 ? slot / 2 : (slot - thick) / 2), y: H + 17, class: every === 1 ? "tick mid" : "tick" }, b.tick));
      });
      plot.replaceChildren(art);
      if (at >= 0) pick(at);
    }
    const find = (e) => Math.max(0, Math.min(bins.length - 1, Math.floor((e.clientX - plot.getBoundingClientRect().left - left) / slot)));
    plot.addEventListener("pointermove", (e) => { if (e.pointerType === "mouse") pick(find(e)); });
    plot.addEventListener("pointerleave", (e) => { if (e.pointerType === "mouse") pick(-1); });
    plot.addEventListener("click", (e) => pick(find(e)));
    plot.addEventListener("blur", () => pick(-1));
    plot.addEventListener("keydown", (e) => {
      const to = { ArrowLeft: at < 0 ? bins.length - 1 : at - 1, ArrowRight: at + 1, Home: 0, End: bins.length - 1, Escape: -1 }[e.key];
      if (to === undefined) return;
      e.preventDefault();
      pick(Math.max(e.key === "Escape" ? -1 : 0, Math.min(bins.length - 1, to)));
    });
    redraw.push(draw);
    const used = series.map((s, k) => [...s, k]).filter(([, , k]) => bins.some((b) => b.values[k] > 0));
    box.append(line, plot);
    if (series.length > 1) box.append(make("p", { className: "legend" }, ...used.map(([name, cls]) => make("span", {}, make("i", { className: cls }), name))));
    box.append(table(["", ...(columns ?? (series.length > 1 ? used.map((u) => u[0]) : ["Number"]))], () => bins.filter((b) => sum(b.values) > 0).map((b) => [b.name, ...(columns ? b.cells : (series.length > 1 ? used.map((u) => u[2]) : [0]).map((k) => show(b.values[k])))])));
    return box;
  }
  function grid(head, rows) {
    const t = make("table", {}, make("thead", {}, make("tr", {}, ...head.map((h) => make("th", { textContent: h, scope: "col" })))), make("tbody", {}, ...rows.map(([name, ...cells]) => make("tr", {}, make("th", { textContent: name, scope: "row" }), ...cells.map((c) => make("td", { textContent: c }))))));
    return make("div", { className: "wide-table" }, t);
  }
  function table(head, rows) {
    const d = make("details", {}, make("summary", { textContent: "Show as a table" }));
    d.addEventListener("toggle", () => { if (d.open && d.children.length === 1) d.append(grid(head, rows())); });
    return d;
  }
  const panel = (title, ...rest) => make("section", { className: "chart" }, make("h2", { textContent: title }), ...rest);

  function today() {
    const t = data.today, tile = (name, value) => make("div", {}, make("dt", { textContent: name }), make("dd", { textContent: value }));
    if (!t.answers) return panel("Today", make("p", { className: "dim", textContent: "No cards studied yet today." }));
    return panel("Today", make("dl", { className: "tiles" }, tile("Reviews", n(t.answers)), tile("Time", span(t.ms)), tile("Correct", percent(t.correct, t.answers)), tile("Mature correct", percent(t.matureCorrect, t.mature))),
      make("p", { className: "dim", textContent: `${n(t.learn)} learning, ${n(t.review)} review, ${n(t.relearn)} relearning${t.early ? `, ${n(t.early)} in study decks` : ""}` }));
  }
  function due() {
    const { bins, days } = byDay(data.due.filter(([d]) => d >= 0), true), total = sum(bins.map((b) => b.values[0])), late = sum(data.due.filter(([d]) => d < 0).map((r) => r[1])), next = data.due.find(([d]) => d === 1)?.[1] ?? 0;
    return chart({ title: "Coming up", bins, facts: `${many(total, "review")} due, about ${n(total / days)} a day. ${n(next)} due tomorrow.${late ? ` ${n(late)} overdue from earlier days.` : ""}`, read: (b) => `${b.name}: ${many(b.values[0], "card")} due` });
  }
  function reviews() {
    const rows = timed ? data.times : data.reviews, { bins, days } = byDay(rows, false), show = timed ? (v) => (v ? span(v) : "0") : n, all = bins.map((b) => sum(b.values)), total = sum(all), [unit, sign] = Math.max(...all) >= 72e5 ? [36e5, " h"] : [6e4, " min"], low = 1 - (PERIODS[period][0] || Infinity), studied = rows.filter(([d, ...v]) => d >= low && sum(v) > 0).length;
    const pick = make("div", { className: "segments" }, ...[["Reviews", false], ["Time", true]].map(([name, on]) => { const b = make("button", { type: "button", textContent: name }); b.setAttribute("aria-pressed", String(on === timed)); b.addEventListener("click", () => { timed = on; const old = $("chart-reviews"), y = scrollY; old.replaceWith(reviews()); paint(); scrollTo(0, y); $("chart-reviews").querySelector(`.segments button:nth-child(${on ? 2 : 1})`).focus(); }); return b; }));
    const c = chart({ title: "Reviews", extra: [pick], bins, unit: timed ? unit : 1, show: timed ? (v) => (v ? `${(v / unit).toLocaleString(undefined, { maximumFractionDigits: 1 })}${sign}` : "0") : n, series: KINDS.map(([k, name]) => [name, `k-${k}`]),
      facts: `${timed ? span(total) : many(total, "review")} on ${many(studied, "day")} of ${n(days)}, about ${studied ? show(total / studied) : 0} on each day studied.`,
      read: (b) => `${b.name}: ${show(sum(b.values))}${sum(b.values) ? ` (${KINDS.map(([, name], k) => (b.values[k] ? `${show(b.values[k])} ${name.toLowerCase()}` : "")).filter(Boolean).join(", ")})` : ""}` });
    c.id = "chart-reviews";
    return c;
  }
  function cards() {
    const items = [["mature", "Mature"], ["young", "Young"], ["learn", "Learning"], ["relearn", "Relearning"], ["new", "New"], ["suspended", "Suspended"], ["buried", "Buried"]].map(([key, name]) => ({ key, name, count: data.cards[key] }));
    const all = sum(items.map((x) => x.count));
    if (!all) return panel("Cards", make("p", { className: "dim", textContent: "No cards here yet." }));
    const bar = make("div", { className: "bar" }, ...items.filter((x) => x.count).map((x) => { const i = make("i", { className: `k-${x.key}`, title: `${x.name}: ${n(x.count)}` }); i.style.flexGrow = x.count; return i; }));
    bar.setAttribute("aria-hidden", "true");
    return panel("Cards", make("p", { className: "dim read", textContent: `${many(all, "card")}. Mature cards have an interval of 21 days or more.` }), bar,
      make("ul", { className: "parts" }, ...items.filter((x) => x.count).map((x) => make("li", {}, make("i", { className: `k-${x.key}` }), make("span", { textContent: x.name }), make("b", { textContent: n(x.count) }), make("small", { className: "dim", textContent: percent(x.count, all) })))));
  }
  function retention() {
    const rows = [["today", "Today"], ["yesterday", "Yesterday"], ["week", "Last week"], ["month", "Last month"], ["year", "Last year"], ["all", "All time"]].map(([k, name]) => { const [yp, yf, mp, mf] = data.retention[k]; return [name, percent(yp, yp + yf), percent(mp, mp + mf), percent(yp + mp, yp + yf + mp + mf), n(yp + yf + mp + mf)]; });
    return panel("Retention", make("p", { className: "dim read", textContent: "How often you remembered a card on its first review of the day." }), grid(["", "Young", "Mature", "All", "Reviews"], rows));
  }
  function buttons() {
    const b = data.buttons[PERIODS[period][1]], names = ["Again", "Hard", "Good", "Easy"], groups = [["Learning", b.learning], ["Young", b.young], ["Mature", b.mature]];
    if (!sum(groups.flatMap((g) => g[1]))) return panel("Answer buttons", make("p", { className: "dim", textContent: "Nothing to show for this yet." }));
    return panel("Answer buttons", make("p", { className: "dim read", textContent: "How often you pressed each button. Anything but Again counts as correct." }),
      make("div", { className: "presses" }, ...groups.map(([name, list]) => {
        const total = sum(list), most = Math.max(...list, 1);
        return make("div", {}, make("h3", { textContent: name }), make("small", { className: "dim", textContent: total ? `${percent(total - list[0], total)} correct` : "None yet" }), ...(total ? names : []).map((x, i) => {
          const fill = make("i", { className: "s1" });
          fill.style.width = `${(list[i] / most) * 100}%`;
          return make("p", {}, make("span", { textContent: x }), make("span", { className: "track" }, fill), make("b", { textContent: n(list[i]) }));
        }));
      })));
  }
  function hours() {
    const list = data.hours[PERIODS[period][1]], clock = (h) => new Date(2000, 0, 1, h).toLocaleTimeString(undefined, { hour: "numeric" }), from = data.rollover;
    const bins = list.map((_, i) => { const h = (i + from) % 24, [total, right] = list[h] ?? [0, 0]; return { name: `${clock(h)} to ${clock((h + 1) % 24)}`, tick: clock(h), values: [total], right, cells: [n(total), percent(right, total)] }; });
    const often = bins.filter((b) => b.values[0] >= Math.max(20, sum(bins.map((x) => x.values[0])) * 0.02)).sort((a, b) => b.right / b.values[0] - a.right / a.values[0]), best = often[0], worst = often.at(-1);
    // Only worth saying when hours really differ.
    const enough = often.length > 2 && best.right / best.values[0] - worst.right / worst.values[0] >= 0.03 ? best : null, busy = [...bins].sort((a, b) => b.values[0] - a.values[0])[0];
    return chart({ title: "Time of day", bins, columns: ["Reviews", "Correct"], facts: `You review most from ${busy?.name}.${enough ? ` You remember best from ${enough.name}: ${percent(enough.right, enough.values[0])}.` : ""}`, read: (b) => `${b.name}: ${many(b.values[0], "review")}${b.values[0] ? `, ${percent(b.right, b.values[0])} correct` : ""}` });
  }
  function values(title, rows, unit, facts, most) {
    return chart({ title, bins: byValue(rows, unit, most), facts, read: (b) => `${b.name}: ${many(b.values[0], "card")}` });
  }
  function middle(rows) { const half = sum(rows.map((r) => r[1])) / 2; let seen = 0; for (const [v, c] of [...rows].sort((a, b) => a[0] - b[0])) { seen += c; if (seen >= half) return v; } return 0; }
  function added() {
    const { bins, days } = byDay(data.added, false), total = sum(bins.map((b) => b.values[0]));
    return chart({ title: "Added", bins, facts: `${many(total, "card")} added, about ${(total / days).toLocaleString(undefined, { maximumFractionDigits: 1 })} a day.`, read: (b) => `${b.name}: ${many(b.values[0], "card")} added` });
  }

  function paint() { for (const f of redraw) f(); }
  function draw() {
    redraw = [];
    for (const b of $("stats-period").children) b.setAttribute("aria-pressed", String(b.value === period));
    $("stats-charts").replaceChildren(today(), due(), reviews(), cards(), retention(), buttons(), hours(),
      values("Intervals", data.intervals, " days", `Half of your cards have an interval of ${many(middle(data.intervals), "day")} or less.`),
      ...(data.fsrs ? [
        values("Chance you'd remember", data.recall.rows, "%", `${Math.round(data.recall.average)}% on average. You likely know about ${many(data.recall.known, "card")} right now.`, 100),
        values("Difficulty", data.difficulty.rows, "%", `${Math.round(data.difficulty.average)}% on average. Higher means harder for you.`, 100),
      ] : [values("Ease", data.eases.rows, "%", `${Math.round(data.eases.average)}% on average. Higher means intervals grow faster.`)]),
      added());
    width = $("stats-charts").clientWidth;
    paint();
  }

  async function load(deck) {
    let found = null;
    if (!away) {
      try { found = await api("graphs", { deck }); } catch (err) {
        if (err.code !== "offline") throw err;
      }
    }
    if (found) offline.remember(`graphs-${deck}`, found);
    const old = !found;
    found ??= await offline.recall(`graphs-${deck}`);
    if (!found) throw new ApiError("That needs a connection. Statistics you've opened before still show offline.");
    data = found;
    $("stats-about").textContent = old ? `You're offline. These are from ${new Date(data.at).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" })}.` : "";
    $("stats-about").hidden = !old;
  }
  const open = async (deck = "") => {
    await load(deck);
    $("stats-deck").replaceChildren(new Option("All decks", ""), ...data.decks.map((d) => new Option(d.name.replaceAll("::", " › "), d.id)));
    $("stats-deck").value = deck;
    $("stats-deck").dataset.last = deck;
    view("stats");
    draw();
    scrollTo(0, 0);
  };

  function start() {
    $("stats-open").addEventListener("click", () => once(() => open()));
    $("stats-back").addEventListener("click", () => once(() => openDecks()));
    $("stats-deck").addEventListener("change", (e) => once(async () => {
      try { await load(e.target.value); e.target.dataset.last = e.target.value; draw(); } catch (err) { e.target.value = e.target.dataset.last; throw err; }
    }));
    for (const b of $("stats-period").children) b.addEventListener("click", () => { period = b.value; const y = scrollY; draw(); scrollTo(0, y); });
    new ResizeObserver(() => { const w = $("stats-charts").clientWidth; if (w && w !== width) { width = w; paint(); } }).observe($("stats-charts"));
  }
  return { open, start, refresh: () => open($("stats-deck").value) };
})();
