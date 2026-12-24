// The review heatmap under the deck list: a year of days, darker for more reviews.
const heatmap = (() => {
  const DAY = 864e5, $ = (id) => document.getElementById(id);
  const make = (tag, props) => Object.assign(document.createElement(tag), props);
  const number = (n) => n.toLocaleString(), many = (n, one) => `${number(n)} ${one}${n === 1 ? "" : "s"}`;
  const weekStart = (() => { try { const l = new Intl.Locale(navigator.language); return (l.getWeekInfo?.() ?? l.weekInfo).firstDay % 7; } catch { return 0; } })();
  const key = (d) => d.getFullYear() * 10000 + d.getMonth() * 100 + d.getDate();
  const add = (d, n) => new Date(d.getFullYear(), d.getMonth(), d.getDate() + n);
  let days = null, year = 0, picked = 0;

  // Turns the server's "days ago" into dates. A day runs until Anki's cutoff, 4 a.m. unless changed.
  function read(data, waiting) {
    const today = midday(data.cutoff - 1, data.cutoff), now = add(today, Math.max(0, Math.floor((Date.now() - data.cutoff) / DAY) + 1));
    const past = new Map(), ahead = new Map(), count = (map, d, n, secs = 0) => { const x = map.get(key(d)) ?? { n: 0, secs: 0 }; map.set(key(d), { n: x.n + n, secs: x.secs + secs }); };
    for (const [ago, n, secs] of data.done) count(past, add(today, -ago), n, secs);
    for (const a of waiting) count(past, midday(a.at, data.cutoff), 1, a.ms / 1000);
    for (const [left, n] of data.due) { const d = add(today, left); count(ahead, d < now ? now : d, n); }
    const first = data.done.reduce((m, [ago]) => Math.max(m, ago), 0);
    return { past, ahead, today: now, first: add(today, -first) };
  }
  // The calendar date of the Anki day that holds a moment.
  function midday(at, cutoff) {
    const end = new Date(cutoff), hours = end.getHours() * 36e5 + end.getMinutes() * 6e4, d = new Date(at - hours);
    return new Date(d.getFullYear(), d.getMonth(), d.getDate());
  }

  function facts() {
    const { past, today, first } = days, has = (d) => past.has(key(d));
    let streak = 0, best = 0, run = 0, studied = 0, total = 0;
    for (let d = first; d <= today; d = add(d, 1)) {
      if (has(d)) { run++; studied++; total += past.get(key(d)).n; best = Math.max(best, run); } else if (d < today) run = 0;
    }
    streak = run; // today doesn't break a streak until it's over
    const length = Math.round((today - first) / DAY) + 1;
    return { streak, best, studied, total, average: studied ? total / studied : 0, share: studied / length };
  }

  function about(d) {
    const { past, ahead, today } = days, date = d.toLocaleDateString(undefined, { weekday: "short", day: "numeric", month: "short", year: "numeric" });
    const p = past.get(key(d)), due = ahead.get(key(d))?.n ?? 0, parts = [];
    if (d <= today) parts.push(p ? `${many(p.n, "review")} in ${p.secs < 90 ? many(Math.round(p.secs), "second") : many(Math.round(p.secs / 60), "minute")}` : "no reviews");
    if (d >= today && (due || d > today)) parts.push(due ? `${many(due, "card")} due` : "nothing due yet");
    return `${date}: ${parts.join(", ")}`;
  }

  function draw() {
    const { past, ahead, today, first } = days, f = facts(), average = f.average || 1;
    const level = (n) => (!n ? 0 : n < average * 0.5 ? 1 : n < average ? 2 : n < average * 1.75 ? 3 : 4);
    const start = new Date(year, 0, 1), end = new Date(year, 11, 31), lead = (start.getDay() - weekStart + 7) % 7, cells = [], months = [];
    for (let d = start, i = lead; d <= end; d = add(d, 1), i++) {
      const cell = make("i", {}), n = d <= today ? past.get(key(d))?.n : ahead.get(key(d))?.n;
      cell.className = `${d <= today ? "p" : "f"}${level(n)}${key(d) === key(today) ? " today" : ""}`;
      cell.style.gridArea = `${2 + (i % 7)} / ${1 + Math.floor(i / 7)}`;
      cell.day = d;
      cells.push(cell);
      if (d.getDate() === 1) {
        const m = make("b", { textContent: d.toLocaleDateString(undefined, { month: "short" }) });
        m.style.gridArea = `1 / ${1 + Math.ceil(i / 7)} / 2 / span 4`;
        months.push(m);
      }
    }
    $("heat-grid").replaceChildren(...months, ...cells);
    $("heat-grid").setAttribute("aria-label", `Reviews in ${year}. Use the arrow keys to read each day.`);
    $("heat-year").textContent = year;
    $("heat-back").disabled = year <= first.getFullYear();
    $("heat-on").disabled = year >= today.getFullYear() + 1;
    $("heat-facts").replaceChildren(...[["Current streak", many(f.streak, "day")], ["Longest streak", many(f.best, "day")], ["Average on days studied", many(Math.round(f.average), "review")], ["Days studied", `${Math.round(f.share * 100)}%`]]
      .map(([name, value]) => { const box = make("div", {}); box.append(make("dt", { textContent: name }), make("dd", { textContent: value })); return box; }));
    pick(year === today.getFullYear() ? today : year > today.getFullYear() ? start : end, year === today.getFullYear());
    const box = $("heat-scroll"), at = cells.find((c) => c.day.getTime() === picked.getTime());
    box.scrollLeft = at.offsetLeft - box.clientWidth * 0.75;
  }

  function pick(d) {
    if (d.getFullYear() !== year) return;
    picked = d;
    const cell = [...$("heat-grid").querySelectorAll("i")].find((c) => key(c.day) === key(d));
    $("heat-grid").querySelector(".picked")?.classList.remove("picked");
    cell.classList.add("picked");
    $("heat-day").textContent = about(d);
    return cell;
  }

  function show(data, waiting = []) {
    $("heat").hidden = !data || !(data.done.length + waiting.length);
    if ($("heat").hidden) return;
    days = read(data, waiting);
    year = days.today.getFullYear();
    draw();
  }

  const over = (e) => { if (e.target.day) pick(e.target.day); };
  $("heat-grid").addEventListener("pointerover", (e) => { if (e.pointerType === "mouse") over(e); });
  $("heat-grid").addEventListener("click", over);
  $("heat-grid").addEventListener("keydown", (e) => {
    const by = { ArrowLeft: -7, ArrowRight: 7, ArrowUp: -1, ArrowDown: 1 }[e.key];
    if (!by) return;
    e.preventDefault();
    pick(add(picked, by))?.scrollIntoView({ block: "nearest", inline: "nearest" });
  });
  $("heat-back").addEventListener("click", () => { year--; draw(); });
  $("heat-on").addEventListener("click", () => { year++; draw(); });
  return { show };
})();
