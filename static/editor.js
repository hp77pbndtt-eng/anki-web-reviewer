// The page's side of the editor in editor.html, used for adding and for editing.
const makeEditor = (id, { change, submit, failed: said }) => {
  const frame = document.getElementById(id);
  let ready = null, asking = new Map(), n = 0;
  const say = (msg) => frame.contentWindow.postMessage(msg, "*");

  // Makes a photo small enough to sync quickly. Drawing it again also drops where it was taken.
  async function prepare(file) {
    if (file.type === "image/gif") {
      if (file.size > 5e6) throw new Error("That GIF is too large. The limit is 5 MB.");
      return [file, "gif"];
    }
    const image = await createImageBitmap(file).catch(() => { throw new Error("That file can't be used as a picture. Try a JPEG or PNG."); });
    const scale = Math.min(1, 1600 / Math.max(image.width, image.height)), canvas = document.createElement("canvas"), draw = canvas.getContext("2d");
    canvas.width = Math.max(1, Math.round(image.width * scale));
    canvas.height = Math.max(1, Math.round(image.height * scale));
    const make = (type, quality) => new Promise((resolve) => canvas.toBlob(resolve, type, quality));
    if (file.type === "image/png" || file.type === "image/webp") { // drawings and screenshots stay sharp, and see-through
      draw.drawImage(image, 0, 0, canvas.width, canvas.height);
      const png = await make("image/png");
      if (png && png.size < 1.2e6) return [png, "png"];
    }
    draw.fillStyle = "#fff";
    draw.fillRect(0, 0, canvas.width, canvas.height);
    draw.drawImage(image, 0, 0, canvas.width, canvas.height);
    const jpeg = await make("image/jpeg", 0.85);
    if (!jpeg) throw new Error("That picture couldn't be prepared. Try a smaller one.");
    return [jpeg, "jpg"];
  }
  async function pick(file) {
    try {
      const [blob, kind] = await prepare(file);
      say({ type: "picture", name: await offline.addPicture(blob, kind), blob });
    } catch (err) { said(err.message); }
  }

  const load = () => (ready ??= new Promise((resolve) => {
    addEventListener("message", (e) => {
      if (e.source !== frame.contentWindow) return;
      const m = e.data ?? {};
      if (m.type === "ready") resolve();
      else if (m.type === "size") frame.style.height = `${Math.min(5000, Math.max(60, Number(m.height) || 0))}px`;
      else if (m.type === "change") change?.(m.values.map(String), !!m.first);
      else if (m.type === "values") { asking.get(m.id)?.(m.values.map(String)); asking.delete(m.id); }
      else if (m.type === "pick") pick(new Blob(m.bytes instanceof ArrayBuffer ? [m.bytes] : [], { type: String(m.kind) }));
      else if (m.type === "submit") submit();
      else if (m.type === "close") frame.closest("dialog").close();
    });
    frame.src = `/editor${VERSION}`;
  }));

  return {
    async set(fields, cloze) {
      await load();
      say({ type: "set", fields, cloze, media, files: await offline.pictures(fields.map((f) => f.html).join(" ")) });
    },
    get: () => new Promise((resolve) => { asking.set(++n, resolve); say({ type: "get", id: n }); }),
    focus(index = 0) { frame.focus(); say({ type: "focus", index }); },
  };
};
// Whether a field has nothing to show.
const blank = (html) => !/<(img|audio|video|table|svg|hr|iframe|object)\b/i.test(html) && !html.replace(/<[^>]*>|&nbsp;/g, "").trim();
