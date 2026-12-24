// The Denkard Games card under the deck list. The server talks to denkard.ca; this only shows the result.
const games = (() => {
  const $ = (id) => document.getElementById(id);
  const make = (tag, props = {}, ...inside) => { const e = Object.assign(document.createElement(tag), props); e.append(...inside); return e; };
  const number = (n) => Math.round(Number(n) || 0).toLocaleString(), many = (n, one) => `${number(n)} ${one}${Math.round(n) === 1 ? "" : "s"}`;
  const minutes = (m) => (typeof m !== "number" ? "–" : m < 60 ? `${m}m` : `${Math.floor(m / 60)}h ${m % 60}m`);
  const clock = (ms) => new Date(ms).toLocaleTimeString(undefined, { hour: "numeric", minute: "2-digit" });
  const when = (ms) => { const d = new Date(ms); return d.toDateString() === new Date().toDateString() ? clock(ms) : `${d.toLocaleDateString(undefined, { weekday: "short", day: "numeric", month: "short" })} ${clock(ms)}`; };
  let data = null, tab = "", pairing = null, turn = 0;

  function table(side, event) {
    const rows = [...side.players], me = side.me;
    if (me && !rows.some((p) => p.id === me.id)) rows.push(me);
    const head = make("tr", {}, ...["#", "Name", "Reviews", "Time", "Streak", "Points"].map((t) => make("th", { textContent: t, scope: "col" })));
    return make("table", {}, make("thead", {}, head), make("tbody", {}, ...rows.map((p) => {
      const name = make("td", {}, String(p.display_name ?? "Player"));
      if (event && p.team_name) {
        const dot = make("i", { className: "team", title: String(p.team_name) });
        if (/^#[0-9a-f]{6}$/i.test(p.team_color)) dot.style.background = p.team_color;
        name.prepend(dot);
      }
      const row = make("tr", { className: me && p.id === me.id ? "me" : "" }, make("td", { textContent: { 1: "🥇", 2: "🥈", 3: "🥉" }[p.rank] ?? p.rank ?? "–" }), name,
        ...[number(p.reviews), minutes(p.active_minutes), number(event ? p.current_streak : p.study_streak), number(event ? p.total_points : p.points)].map((t) => make("td", { textContent: t })));
      return row;
    })));
  }

  function lines(side, event) {
    const out = [], me = side?.me, d = data.today ?? {}, stale = d.resets_at && Date.now() > d.resets_at;
    const rank = event ? me?.rank && `#${me.rank}${side.total_players ? ` of ${side.total_players}` : ""}` : !stale && d.rank && `#${d.rank} of ${d.total_players}`;
    const streak = event ? data.eventStreak : data.streak;
    out.push(`You: ${[rank || "not on the board yet", `${many(streak ?? 0, "day")} in a row`, !event && data.freezes ? many(data.freezes, "streak freeze") : ""].filter(Boolean).join(" · ")}`);
    if (me?.ahead) out.push(`${many(Math.max(1, me.ahead.gap || 0), "point")} behind ${me.ahead.display_name} for #${me.ahead.rank}`);
    else if (me?.rank === 1) out.push("You're in the lead!");
    const g = data.goal;
    if (g && !event && (g.reviews || g.minutes)) {
      const have = stale ? {} : g.today ?? {};
      out.push(have.met ? "Daily goal reached!" : `Daily goal: ${[g.reviews && `${number(have.reviews)} of ${many(g.reviews, "review")}`, g.minutes && `${number(have.minutes)} of ${many(g.minutes, "minute")}`].filter(Boolean).join(", ")}`);
    }
    if (event) for (const t of side.teams) out.push(`${t.name}: ${many(t.total_points, "point")}${side.team_goal_reviews ? `, ${number(t.reviews)} of ${number(side.team_goal_reviews)} reviews` : ""}`);
    const bonus = data.bonus.filter((w) => w.ends_at > Date.now()).sort((a, b) => a.starts_at - b.starts_at)[0];
    if (bonus) out.push(`${bonus.multiplier === 2 ? "Double points" : `×${bonus.multiplier} points`} ${bonus.starts_at <= Date.now() ? `until ${when(bonus.ends_at)}` : `from ${when(bonus.starts_at)} to ${(new Date(bonus.starts_at).toDateString() === new Date(bonus.ends_at).toDateString() ? clock : when)(bonus.ends_at)}`}`);
    return out;
  }

  const onEvent = () => !!data?.event && (tab || (data.event.phase === "active" ? "event" : "daily")) === "event";
  function draw() {
    const box = $("games"), parts = [], button = (text, run, cls = "quiet") => { const b = make("button", { type: "button", textContent: text, className: cls }); b.addEventListener("click", run); return b; };
    box.hidden = !data;
    if (!data) return;
    const loaded = !!data.daily || !!data.event, event = onEvent(), side = event ? data.event : data.daily;
    const head = make("div", { id: "games-head" }, make("h2", { textContent: "Denkard Games" }));
    if (data.connected && loaded && data.event) {
      for (const [key, text] of [["daily", "Daily"], ["event", "Event"]]) {
        const b = button(text, () => { tab = key; draw(); }, "plain");
        b.setAttribute("aria-pressed", String(event === (key === "event")));
        head.append(b);
      }
    }
    parts.push(head);
    if (pairing) {
      const link = make("a", { href: pairing.url, target: "_blank", rel: "noopener", textContent: "Open denkard.ca" });
      parts.push(make("p", {}, "Type this code on denkard.ca, then come back here:"), make("p", { id: "games-code", textContent: pairing.code }),
        make("div", { className: "row" }, button("Cancel", () => { pairing = null; turn++; draw(); }), link));
    } else if (!data.connected) {
      parts.push(make("p", { textContent: data.note ?? "Connect your denkard.ca account to earn points for reviews. Your name and points show on its public leaderboards." }));
      if (!away) parts.push(make("div", { className: "row" }, button("Connect", connect, "")));
    } else {
      if (data.moderation?.status === "muted") parts.push(make("p", { className: "error", textContent: `You're muted${data.moderation.until ? ` until ${when(data.moderation.until)}` : ""}.${data.moderation.reason ? ` ${data.moderation.reason}` : ""}` }));
      for (const w of data.warnings ?? []) parts.push(make("p", { className: "error" }, `From Denkard Games: ${w.message} `, button("OK", () => seen(w.id), "plain")));
      if (data.problem) parts.push(make("p", { className: "error", textContent: data.problem }));
      if (data.paused && !away) parts.push(make("div", { className: "row" }, button("Connect again", connect, "")));
      else if (loaded) {
        if (event) parts.push(make("p", { className: "dim", textContent: `${side.name}: ${{ active: "live", upcoming: `starts ${side.start_date}`, ended: "final results" }[side.phase] ?? ""}` }));
        const old = !event && side?.resets_at && Date.now() > side.resets_at;
        if (old) parts.push(make("p", { className: "dim", textContent: "A new day has started. The board updates when you're online." }));
        else if (side && (side.players.length || side.me)) parts.push(make("div", { className: "scroll" }, table(side, event)));
        else if (!event || side.phase !== "upcoming") parts.push(make("p", { className: "dim", textContent: "Nobody has reviewed yet today." }));
        parts.push(make("ul", { id: "games-lines" }, ...lines(side, event).map((t) => make("li", { textContent: t }))));
      } else if (!data.problem) parts.push(make("p", { className: "dim", textContent: "Loading…" }));
      if (!away && data.site) parts.push(make("p", { id: "games-links" }, make("a", { href: `${data.site}/games`, target: "_blank", rel: "noopener", textContent: "Open denkard.ca" })));
    }
    box.replaceChildren(...parts);
  }

  const connect = () => once(async () => {
    const mine = ++turn, { code, url, wait } = await api("denkard", { action: "connect" });
    if (mine !== turn) return;
    pairing = { code, url };
    draw();
    ask(mine, wait * 1000, Date.now() + 15 * 60e3);
  });
  // Asks every few seconds whether the code has been typed in on denkard.ca.
  async function ask(mine, wait, until) {
    while (mine === turn && pairing) {
      await new Promise((resolve) => setTimeout(resolve, wait));
      if (mine !== turn) return;
      if (document.hidden && Date.now() < until) continue;
      let status = "pending";
      try { ({ status } = await api("denkard", { action: "poll" })); } catch (err) { if (!["offline", "denkard"].includes(err.code)) status = "expired"; }
      if (mine !== turn) return;
      if (status === "pending" && Date.now() < until) continue;
      pairing = null;
      if (status === "connected") { data = { connected: true }; draw(); return show(true); }
      data = { connected: false, note: status === "denied" ? "That was turned down on denkard.ca." : "The code ran out. Connect again to get a new one." };
      draw();
    }
  }
  async function seen(id) {
    try { data = await api("denkard", { action: "seen", id }); draw(); } catch (err) { failed(err); }
  }

  // The last boards are shown again without a connection.
  async function show(on) {
    if (!on) { data = pairing = null; turn++; points.use(null); return draw(); }
    if (pairing) return draw();
    if (!away) {
      try {
        data = await api("denkard");
        offline.remember("denkard", data);
        points.use(data, true);
        return draw();
      } catch (err) {
        if (err.code === "login") return failed(err);
        console.warn("denkard:", err);
        if (err.code === "off") { data = null; points.use(null); return draw(); }
      }
    }
    data = await offline.recall("denkard") ?? null;
    if (data) data.problem = away ? "" : "Can't reach denkard.ca right now.";
    points.use(data, false);
    draw();
  }
  return { show, event: onEvent };
})();
