// Text-to-speech, for note types with {{tts …}} in their template. Cards ask from inside their
// sealed frame and this page speaks, because browsers let the page do so and not the frame.
// Only voices stored on this device are used: the others send the card's text to a company.
const speech = (() => {
  const GAP = 200; // ms of quiet after a cancel
  const talk = globalThis.speechSynthesis, told = new Set();
  let current = null, expected = false, unlocked = false, turn = 0, cut = 0;

  // macOS lists its joke voices with the real ones, and they'd often come first.
  const ODD = /^(albert|bad news|bahh|bells|boing|bubbles|cellos|fred|good news|jester|junior|kathy|organ|ralph|superstar|trinoids|whisper|wobble|zarvox|eddy|flo|grandma|grandpa|reed|rocko|sandy|shelley)\b/i;
  const code = (lang) => lang.replaceAll("_", "-").toLowerCase();
  const name = (voice) => voice.replaceAll("_", " ").toLowerCase().replace(/^(apple|microsoft|google) /, "").trim();

  // Some browsers list their voices only a moment after the page opens.
  async function voices() {
    const found = () => talk.getVoices().filter((v) => v.localService);
    for (let i = 0; i < 20 && !talk.getVoices().length; i++) await new Promise((r) => setTimeout(r, 100));
    return found();
  }
  // The template's own choice first, then the best voice for the exact language, then for its relatives.
  function choose(list, { lang, voices: wanted }) {
    const want = code(lang), family = want.split("-")[0], related = list.filter((v) => code(v.lang).split("-")[0] === family);
    for (const w of wanted) {
      const v = related.find((x) => name(x.name) === name(w)) ?? related.find((x) => name(x.name).startsWith(name(w)));
      if (v) return v;
    }
    const score = (v) => (code(v.lang) === want ? 8 : 0) + (ODD.test(name(v.name)) ? 0 : 4) + (/premium|enhanced|natural/i.test(v.name) ? 2 : 0) + (v.default ? 1 : 0);
    return related.sort((a, b) => score(b) - score(a))[0];
  }
  function language(lang) {
    try { return new Intl.DisplayNames(undefined, { type: "language" }).of(lang.replaceAll("_", "-")); } catch { return lang; }
  }
  const missing = (lang) => {
    if (told.has(lang)) return;
    told.add(lang);
    toast(`This device has no voice for ${language(lang)}, so that part is silent.`);
  };

  function stop() {
    turn++;
    // The silent one from unlock() is left alone, as Safari drops whatever closely follows a cancel.
    if (current) { talk.cancel(); cut = performance.now(); }
    current = null;
  }
  // Resolves when it has finished, or at once if it can't be spoken.
  async function say({ text, lang, voices: wanted, speed }) {
    stop();
    const mine = turn;
    if (!talk) { missing(lang); return; }
    const voice = choose(await voices(), { lang, voices: wanted }), rest = cut + GAP - performance.now();
    if (cut && rest > 0) await new Promise((r) => setTimeout(r, rest));
    if (mine !== turn) return;
    if (!voice) { missing(lang); return; }
    await new Promise((resolve) => {
      const u = new SpeechSynthesisUtterance(text);
      const done = () => { if (current === u) current = null; resolve(); };
      Object.assign(u, { voice, lang: voice.lang, rate: Math.min(4, Math.max(0.25, speed)), onend: done, onerror: done });
      current = u; // browsers can forget one that nothing holds on to
      talk.speak(u);
    });
  }

  // From a card frame. Cards can hold anyone's code, so nothing about the message is trusted.
  function heard(e) {
    const m = e.data ?? {};
    if (m.type === "hush") { stop(); return true; }
    if (m.type !== "say") return false;
    const x = m.say ?? {}, list = Array.isArray(x.voices) ? x.voices : [];
    say({ text: String(x.text ?? "").slice(0, 20000), lang: String(x.lang ?? "").slice(0, 40), voices: list.slice(0, 20).map(String), speed: Number(x.speed) || 1 })
      .then(() => e.source?.postMessage({ type: "said", id: m.id }, "*"));
    return true;
  }

  // iPhones speak only after something is spoken during a tap, so a silent one goes first. It's
  // done only for people whose cards talk, as it can interrupt music.
  function expect(card) {
    if (expected || !card || ![...card.soundsQuestion, ...card.soundsAnswer].some((s) => s.text)) return;
    expected = true;
    offline.remember("speaks", true);
  }
  function unlock() {
    if (unlocked || !expected || !talk) return;
    unlocked = true;
    if (talk.speaking || talk.pending) return;
    talk.speak(Object.assign(new SpeechSynthesisUtterance(" "), { volume: 0 }));
  }
  function start() {
    addEventListener("click", unlock, true);
    addEventListener("keydown", unlock, true);
    addEventListener("pagehide", stop);
    talk?.getVoices();
    offline.recall("speaks").then((v) => { expected ||= !!v; }, () => {});
  }
  return { start, heard, expect };
})();
