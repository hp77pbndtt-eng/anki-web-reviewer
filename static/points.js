// Denkard points while reviewing: today's points, rank and time run, as they happen.
// It's an estimate, worked out here by denkard.ca's published rules from the last numbers it sent
// and the times of the reviews since. The next numbers from denkard.ca replace it.
const points = (() => {
  const $ = (id) => document.getElementById(id);
  const DAY = 864e5, MINUTE = 6e4, LAST_CALL = 30e3, AGAIN = 10 * MINUTE;
  // denkard.ca's rules, used until it has sent its own.
  const RULES = {
    review_brackets: [{ through: 100, pct: 200 }, { through: 500, pct: 100 }, { through: 1000, pct: 50 }, { through: null, pct: 0 }],
    run_cap: 10, run_grace_minutes: 1,
    time_brackets: [{ through: 10, multiplier: 2 }, { through: 30, multiplier: 1.5 }, { through: null, multiplier: 1 }],
  };
  let data = null, mine = [], waiting = [], asked = 0, timer = 0;

  function brackets(raw, key) {
    if (!Array.isArray(raw) || !raw.length) return false;
    let last = 0;
    return raw.every((b, i) => {
      const end = i === raw.length - 1;
      if (typeof b?.[key] !== "number" || end !== (b.through === null) || (!end && !(Number.isInteger(b.through) && b.through > last))) return false;
      last = b.through;
      return true;
    });
  }
  const rulesFrom = (raw) => (raw && brackets(raw.review_brackets, "pct") && brackets(raw.time_brackets, "multiplier") && Number.isInteger(raw.run_cap) && raw.run_cap > 0
    && Number.isInteger(raw.run_grace_minutes) && raw.run_grace_minutes >= 0 ? raw : RULES);
  const within = (list, n) => list.find((b) => b.through === null || n <= b.through);

  // One day's reviews, scored. A run lasts through up to run_grace_minutes empty minutes, and its
  // kth minute earns min(k, run_cap) times the rate for that minute's place in the day.
  function walk(times, rules, bonus) {
    const minutes = [];
    let last = null, sum = 0;
    [...new Set(times)].sort((a, b) => a - b).forEach((at, i) => {
      const clock = Math.floor(at / MINUTE);
      if (clock !== last?.clock) {
        const n = minutes.length + 1;
        last = { clock, run: last && clock - last.clock <= rules.run_grace_minutes + 1 ? last.run + 1 : 1 };
        minutes.push(last);
        sum += Math.min(last.run, rules.run_cap) * within(rules.time_brackets, n).multiplier * bonus(clock * MINUTE);
      }
      sum += (1 + within(rules.review_brackets, i + 1).pct / 100) * bonus(at);
    });
    return { sum, minutes, last };
  }
  const bonusFrom = (windows) => (at) => Math.max(1, ...(windows ?? []).filter((w) => w.starts_at <= at && at < w.ends_at).map((w) => Number(w.multiplier) || 1));
  // denkard.ca's last figure, and what the reviews after it add.
  function estimate(base, times, synced, rules, multiplier, bonus) {
    const score = (list) => Math.round(walk(list, rules, bonus).sum * multiplier);
    return Math.round(Number(base) || 0) + score(times) - score(times.filter((t) => t <= synced));
  }

  function work(d, times, event, now) {
    let end = d.daily?.resets_at ?? d.today?.resets_at;
    if (!Number.isInteger(end)) return null;
    let start = Number.isInteger(d.daily?.starts_at) ? d.daily.starts_at : end - DAY;
    const fresh = now < end;
    while (now >= end) { start = end; end += DAY; }
    const today = times.filter((t) => t >= start && t < end), rules = rulesFrom(d.scoring), bonus = bonusFrom(d.bonus), synced = fresh ? d.synced ?? 0 : 0;
    const board = event ? d.event : d.daily, me = event || fresh ? board?.me : null;
    const counted = event ? today.filter((t) => t >= (d.event.created ?? 0)) : today;
    const total = estimate(event ? me?.total_points : me?.points, counted, synced, rules, board?.multiplier || 1, bonus);
    const { minutes, last } = walk(today, rules, bonus), rate = within(rules.time_brackets, minutes.length + 1).multiplier * bonus(Math.floor(now / MINUTE) * MINUTE);
    const until = last ? (last.clock + rules.run_grace_minutes + 2) * MINUTE : 0, on = until > now;
    return { total, rank: me?.rank, ahead: me?.ahead, run: on ? last.run : 0, until: on ? until : 0, banked: on && last.clock === Math.floor(now / MINUTE), next: Math.min(on ? last.run + 1 : 1, rules.run_cap) * rate, bonus: bonus(now) };
  }

  const number = (n) => n.toLocaleString(undefined, { maximumFractionDigits: 1 });
  function draw() {
    const box = $("points"), on = settings.now.denkard && settings.now.points && data?.connected && !data.paused && !$("study").hidden && !$("controls").hidden;
    const event = on && games.event(), now = offline.clock(), w = on ? work(data, [...(data.times ?? []), ...mine.map((m) => m.at), ...waiting], event, now) : null;
    box.hidden = !w;
    if (!w) { clearInterval(timer); timer = 0; return; }
    timer ||= setInterval(draw, 1000);
    const left = w.until - now, ending = w.run > 0 && !w.banked && left <= LAST_CALL, muted = data.moderation?.status === "muted";
    box.dataset.run = ending ? "ending" : w.banked ? "banked" : w.run ? "open" : "none";
    $("points-run").textContent = ending ? `${w.run}-minute run ends in ${Math.ceil(left / 1000)}s` : w.run ? `${w.run}-minute run` : "No run yet";
    $("points-next").textContent = `+${number(w.next)} next minute${w.bonus > 1 ? `, ×${number(w.bonus)} points now` : ""}`;
    const gap = w.ahead && Math.round(Number(w.ahead.points) || 0) - w.total;
    $("points-now").textContent = muted ? "Muted: no points" : [`≈${number(w.total)} points${event ? "" : " today"}`, w.rank && `#${w.rank}`].filter(Boolean).join(" · ");
    $("points-gap").textContent = muted || !w.rank || !w.ahead ? "" : gap > 0 ? `${number(gap)} to #${w.ahead.rank}` : `passing #${w.ahead.rank}`;
  }

  // Reviews made without a connection wait in the offline store, and are read from there.
  async function show() {
    if (!settings.now.points || !data) return draw();
    waiting = (await offline.waiting()).map((a) => a.at);
    draw();
  }
  // New numbers from the server cover every review up to when it read them.
  function use(value, fresh) {
    data = value;
    if (!value) mine = [];
    else if (fresh) { asked = Date.now(); mine = mine.filter((m) => m.at > value.read); }
    show();
  }
  function answered(card, at) {
    mine.push({ id: card.id, reps: card.reps, at });
    if (settings.now.points && data?.connected && !data.paused && Date.now() - asked > AGAIN) { asked = Date.now(); games.show(true); }
  }
  // An undone review brings back its card as it was before. Other things can be undone too.
  function undone(card) {
    const last = mine.at(-1);
    if (card && last?.id === card.id && last.reps === card.reps) mine.pop();
  }
  return { use, show, answered, undone, work };
})();
