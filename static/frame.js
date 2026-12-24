// Runs inside the sealed card frame, next to whatever code the card contains.
(() => {
  const up = (msg) => parent.postMessage(msg, "*");
  const dark = matchMedia("(prefers-color-scheme: dark)");
  let audio = null, saying = 0, after = null;

  // Anki's scripts call this to talk to the desktop app.
  globalThis.pycmd = globalThis.bridgeCommand = (cmd) => { if (cmd === "ans") up({ type: "key", key: "Enter" }); };

  function theme() {
    document.documentElement.classList.toggle("night-mode", dark.matches);
    document.documentElement.dataset.bsTheme = dark.matches ? "dark" : "light";
  }
  const classes = (cls) => `${cls} isWeb${dark.matches ? " nightMode night_mode" : ""}`;

  function stop() {
    audio?.pause();
    audio = null;
    if (after) up({ type: "hush" });
    after = null;
  }
  // File names, and text for the page outside to speak (see speech.js).
  function play(list) {
    stop();
    const [first, ...rest] = list;
    if (!first) return;
    if (first.text) {
      after = () => play(rest);
      up({ type: "say", id: ++saying, say: first });
      return;
    }
    audio = new Audio(new URL(first, document.baseURI).href);
    audio.onended = () => play(rest);
    // Phones may refuse sound until the first tap; the play button still works.
    audio.play().catch(() => {});
  }

  // Anki's reviewer.js loads the maths scripts from here (see build_frame in server.py).
  globalThis.inlineScript = (id) => URL.createObjectURL(new Blob([document.getElementById(id).textContent], { type: "text/javascript" }));

  // Without a connection, a card's files arrive with it. Point the card at them.
  let urls = {};
  function setFiles(files = {}) {
    for (const url of Object.values(urls)) URL.revokeObjectURL(url);
    urls = Object.fromEntries(Object.entries(files).map(([name, blob]) => [name, URL.createObjectURL(blob)]));
  }
  function saved(ref) {
    if (ref.text) return ref; // to be spoken
    const box = document.createElement("textarea");
    box.innerHTML = ref;
    try { return urls[decodeURIComponent(box.value).trim()] ?? ref; } catch { return ref; }
  }
  // The same pattern as FILES in server.py.
  const FILES = /(\b(?:src|data-play|poster)\s*=\s*)(?:"([^"]*)"|'([^']*)')|url\(\s*["']?([^"')]+)["']?\s*\)/gi;
  const local = (html) => (Object.keys(urls).length
    ? html.replace(FILES, (all, attr, a, b, c) => {
      const ref = a ?? b ?? c, url = saved(ref);
      return url === ref ? all : attr ? `${attr}"${url}"` : `url(${url})`;
    })
    : html);

  function setBase(media) {
    let base = document.querySelector("base");
    if (!base) document.head.prepend((base = document.createElement("base")));
    base.href = `${location.origin === "null" ? new URL(location.href).origin : location.origin}/m/${media}/`;
  }

  // The person's card size and background. A background shows through only where the card has
  // Anki's usual one, so note types that choose their own colours stay readable.
  const USUAL = ["rgba(0, 0, 0, 0)", "rgb(255, 255, 255)", "rgb(245, 245, 245)", "rgb(44, 44, 44)", "rgb(47, 47, 49)"];
  let look = { size: 100, clear: false };
  function dress() {
    const { documentElement: root, body } = document;
    root.classList.remove("clear");
    const own = getComputedStyle(body);
    if (look.clear && own.backgroundImage === "none" && USUAL.includes(own.backgroundColor)) root.classList.add("clear");
    document.getElementById("qa").style.zoom = look.size === 100 ? "" : look.size / 100;
  }

  addEventListener("message", (e) => {
    if (e.source !== parent) return;
    const m = e.data;
    if (m.look) { look = m.look; dress(); }
    if (m.type === "question") {
      setBase(m.media);
      touch = m.touch;
      document.documentElement.classList.toggle("touch", touch);
      theme();
      setFiles(m.files);
      _showQuestion(local(m.question), local(m.answer), classes(m.cls));
      play(m.sounds.map(saved));
    } else if (m.type === "answer") {
      _showAnswer(local(m.answer), classes(m.cls));
      play(m.sounds.map(saved));
    } else if (m.type === "replay") {
      play(m.sounds.map(saved));
    } else if (m.type === "said") {
      if (m.id !== saying) return;
      const next = after;
      after = null;
      next?.();
    } else if (m.type === "get-typed") {
      up({ type: "typed", text: document.getElementById("typeans")?.value ?? "" });
    } else if (m.type === "clear") {
      stop();
      document.getElementById("qa").replaceChildren();
    }
  });

  // On touch screens, a tap that isn't on something with its own job flips or rates the card.
  let touch = false;
  const OWN_JOB = "a,button,input,textarea,select,option,label,summary,audio,video,iframe,[onclick],[ontouchstart],[ontouchend],[role=button],[contenteditable],[data-play],[data-say]";
  let start = null, blocked = false;
  addEventListener("touchstart", (e) => {
    const t = e.touches[0];
    start = touch && e.touches.length === 1 && !String(getSelection()) ? { x: t.clientX, y: t.clientY, at: e.timeStamp } : null;
    blocked = false;
  }, { passive: true });
  addEventListener("touchend", (e) => {
    const t = e.changedTouches[0], from = start;
    start = null;
    if (!from || e.touches.length || e.defaultPrevented || e.timeStamp - from.at > 500) return;
    if (Math.hypot(t.clientX - from.x, t.clientY - from.y) > 10 || e.target.closest?.(OWN_JOB)) return;
    // Give the card's own click code a moment to say it handled this.
    setTimeout(() => {
      if (!blocked && !String(getSelection())) up({ type: "tap", side: t.clientX < innerWidth / 2 ? "left" : "right" });
    }, 60);
  }, { passive: true });
  addEventListener("touchcancel", () => { start = null; }, { passive: true });

  addEventListener("click", (e) => {
    blocked = e.defaultPrevented;
    const button = e.target.closest?.("[data-play],[data-say]");
    const link = e.target.closest?.("a[href]");
    if (button) {
      e.preventDefault();
      play([button.dataset.say ? JSON.parse(button.dataset.say) : button.dataset.play]);
    } else if (link && /^https?:/.test(link.href) && !link.getAttribute("href").startsWith("#")) {
      e.preventDefault();
      open(link.href, "_blank", "noopener");
    }
  });

  addEventListener("keydown", (e) => {
    const typing = e.target.matches?.("input, textarea, [contenteditable]");
    // In a text box, Ctrl+Z or Cmd+Z keeps its usual job of undoing typing.
    if ((e.metaKey || e.ctrlKey) && !e.shiftKey && !e.altKey && !e.repeat && !typing && e.key.toLowerCase() === "z") {
      e.preventDefault();
      up({ type: "key", key: "undo" });
      return;
    }
    if (e.ctrlKey && !e.metaKey && !e.altKey && !typing && "1234567".includes(e.key)) {
      e.preventDefault();
      up({ type: "key", key: `flag${e.key}` });
      return;
    }
    if (e.metaKey || e.ctrlKey || e.altKey || e.repeat) return;
    if (typing ? e.key !== "Enter" : ![" ", "Enter", ..."1234eimru@!-=*"].includes(e.key)) return;
    e.preventDefault();
    up({ type: "key", key: e.key });
  });

  globalThis.frameStart = () => {
    theme();
    const watch = new MutationObserver(dress);
    watch.observe(document.getElementById("qa"), { childList: true });
    watch.observe(document.body, { attributeFilter: ["class"] });
    up({ type: "ready" });
  };
})();
