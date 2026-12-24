// Each person's choices. They're kept with the collection, so every device has them, except for
// the background picture, which never leaves this device. app.css has the colours.
const settings = (() => {
  const $ = (id) => document.getElementById(id), root = document.documentElement;
  const PLAIN = { heatmap: false, denkard: false, points: false, background: "", accent: "", size: 100 };
  const NAMES = {
    background: { "": "Anki's grey", plain: "White or black", sand: "Sand", sage: "Sage", sky: "Sky", lavender: "Lavender", rose: "Rose" },
    accent: { "": "Black or white", blue: "Blue", teal: "Teal", green: "Green", orange: "Orange", pink: "Pink", purple: "Purple" },
  };
  let now = { ...PLAIN }, picture = null, url = "", before = null;

  // What the card frame needs to match.
  const look = () => ({ size: now.size, clear: Boolean(now.background || picture?.behind) });

  function paint() {
    root.dataset.background = now.background;
    root.dataset.accent = now.accent;
    root.classList.toggle("picture", !!picture);
    root.classList.toggle("decks-only", picture?.behind === false);
    $("backdrop").hidden = !picture;
    if (picture) $("backdrop").style.setProperty("--strength", picture.strength / 100);
    send({ type: "look", look: look() });
  }
  function setPicture(value) {
    if (value?.blob !== picture?.blob) {
      if (url) URL.revokeObjectURL(url);
      url = value ? URL.createObjectURL(value.blob) : "";
      $("backdrop").style.backgroundImage = url ? `url(${url})` : "";
    }
    picture = value;
    paint();
  }

  function use(value) {
    now = { ...PLAIN, ...value };
    paint();
  }
  // From the server, and kept for the next time there's no connection.
  function arrived(value) {
    offline.remember("settings", value);
    use(value);
  }
  async function load() {
    const [saved, kept] = await Promise.all([offline.recall("settings"), offline.recall("picture")]);
    use(saved);
    setPicture(kept ?? null);
  }
  function reset() {
    now = { ...PLAIN };
    setPicture(null);
  }

  // Large photos are made smaller, so they take little space and show at once.
  async function shrink(file) {
    const image = await createImageBitmap(file), scale = Math.min(1, 2400 / Math.max(image.width, image.height)), canvas = document.createElement("canvas");
    canvas.width = Math.round(image.width * scale);
    canvas.height = Math.round(image.height * scale);
    canvas.getContext("2d").drawImage(image, 0, 0, canvas.width, canvas.height);
    image.close();
    const blob = await new Promise((resolve) => canvas.toBlob(resolve, "image/jpeg", 0.85));
    if (!blob) throw new Error("no picture");
    return blob;
  }

  // The box. Choices show at once and are saved when it closes.
  function swatches(kind) {
    $(`set-${kind}`).replaceChildren(...Object.entries(NAMES[kind]).map(([value, name]) => {
      const label = Object.assign(document.createElement("label"), { className: "swatch", title: name });
      const pick = Object.assign(document.createElement("input"), { type: "radio", name: `set-${kind}`, value, checked: now[kind] === value });
      pick.setAttribute("aria-label", name);
      const dot = document.createElement("i");
      dot.dataset[kind === "background" ? "paper" : "ink"] = value;
      label.append(pick, dot);
      return label;
    }));
  }
  function fill() {
    $("set-heatmap").checked = now.heatmap;
    $("set-denkard").checked = now.denkard;
    $("set-points").checked = now.points;
    $("points-line").hidden = !now.denkard || $("denkard-line").hidden;
    $("set-size").value = String(now.size);
    swatches("background");
    swatches("accent");
    names();
  }
  function names() {
    $("set-background-name").textContent = NAMES.background[now.background];
    $("set-accent-name").textContent = NAMES.accent[now.accent];
    $("picture-pick").textContent = picture ? "Change picture…" : "Choose a picture…";
    $("picture-remove").hidden = $("picture-more").hidden = $("behind-line").hidden = !picture;
    $("set-behind").checked = picture?.behind ?? true;
    $("picture-strength").value = picture?.strength ?? 40;
  }
  function open(available) {
    $("denkard-line").hidden = !available;
    before = { ...now };
    $("settings-error").textContent = "";
    fill();
    $("settings-box").showModal();
  }

  $("settings-box").addEventListener("change", async (e) => {
    const { id, name, value, checked } = e.target;
    if (id === "set-heatmap") now.heatmap = checked;
    else if (id === "set-denkard") { now.denkard = checked; $("points-line").hidden = !checked; }
    else if (id === "set-points") now.points = checked;
    else if (id === "set-size") now.size = Number(value);
    else if (name === "set-background") now.background = value;
    else if (name === "set-accent") now.accent = value;
    else if (id === "picture-file") {
      const file = e.target.files[0];
      e.target.value = "";
      if (!file) return;
      $("settings-error").textContent = "";
      try {
        const blob = await shrink(file);
        setPicture({ strength: 40, behind: true, ...picture, blob });
      } catch {
        $("settings-error").textContent = "That file can't be shown as a picture. Try a JPEG or PNG.";
        return;
      }
    } else if (id === "set-behind") setPicture({ ...picture, behind: checked });
    else if (id !== "picture-strength") return;
    if (picture) offline.remember("picture", picture);
    paint();
    names();
  });
  $("picture-strength").addEventListener("input", (e) => setPicture({ ...picture, strength: Number(e.target.value) }));
  $("picture-pick").addEventListener("click", () => $("picture-file").click());
  $("picture-remove").addEventListener("click", () => { setPicture(null); offline.forget("picture"); names(); });
  $("settings-box").addEventListener("close", async () => {
    const was = before, wanted = Object.fromEntries(Object.entries(now).filter(([k, v]) => v !== was[k]));
    if (!Object.keys(wanted).length) return;
    try {
      arrived((await api("settings", { settings: wanted })).settings);
    } catch (err) {
      use(was);
      failed(err);
    }
    extras();
  });

  return { load, arrived, reset, open, look, get now() { return now; } };
})();
