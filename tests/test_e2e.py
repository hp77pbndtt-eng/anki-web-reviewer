"""Runs the real Anki sync server, a desktop client and the reviewer together.

Needs the `anki`, `flask`, `waitress` and `requests` packages, and aqt's web files.

    ANKI_WEB=/path/to/_aqt/data/web python tests/test_e2e.py [--serve]

SYNC_PYTHON can name another Python, to test an older sync server.
--serve leaves everything running with sample cards, for looking at in a browser.
"""
import json
import os
import signal
import socket
import subprocess
import sys
import tempfile
import time
import wave
from pathlib import Path

import requests
from anki import sync_pb2
from anki.collection import Collection
from anki.consts import MODEL_CLOZE

from fake_denkard import Fake

HERE = Path(__file__).resolve().parent.parent
WORK = Path(tempfile.mkdtemp(prefix="anki-review-test-"))
PORT = int(os.environ.get("TEST_PORT", "27711"))  # and the two after it
SYNC, WEB = f"http://127.0.0.1:{PORT}/", f"http://localhost:{PORT + 1}"
USERS = {"sam": "sam-test-only", "alex": "alex-test-only", "empty": "empty-test-only"}
FULL = (2, 3, 4)
passed = 0


def check(name, ok, detail=""):
    global passed
    if not ok:
        raise SystemExit(f"FAILED: {name} {detail}")
    passed += 1
    print("ok  ", name)


def wait(url):
    for _ in range(100):
        try:
            if requests.get(url, timeout=1).ok:
                return
        except requests.RequestException:
            pass
        time.sleep(0.1)
    raise SystemExit(f"{url} did not start")


def start_sync():
    env = {**os.environ, "SYNC_BASE": str(WORK / "srv"), "SYNC_HOST": "127.0.0.1", "SYNC_PORT": str(PORT)}
    for i, (user, pw) in enumerate(USERS.items(), 1):
        env[f"SYNC_USER{i}"] = f"{user}:{pw}"
    p = subprocess.Popen([os.environ.get("SYNC_PYTHON", sys.executable), "-m", "anki.syncserver"], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    wait(SYNC + "health")
    return p


def start_web():
    env = {**os.environ, "SYNC_URL": SYNC, "PUBLIC_URL": WEB, "DATA_DIR": str(WORK / "web"), "MEDIA_ROOT": str(WORK / "srv"),
           "HOST": "127.0.0.1", "PORT": str(PORT + 1), "SYNC_AFTER_IDLE": os.environ.get("SYNC_AFTER_IDLE", "3600"), "DENKARD_URL": f"http://127.0.0.1:{PORT + 2}"}
    p = subprocess.Popen([sys.executable, str(HERE / "server.py")], env=env, stdout=open(WORK / "web.log", "a"), stderr=subprocess.STDOUT)
    wait(WEB + "/health")
    return p


class Desktop:
    def __init__(self, name, user):
        self.col = Collection(str(WORK / f"{name}.anki2"))
        self.auth = self.col.sync_login(user, USERS[user], SYNC)
        self.auth.endpoint = SYNC

    def sync(self, upload=None):
        out = self.col.sync_collection(self.auth, False)
        if out.required in FULL:
            assert upload is not None, "unexpected full sync"
            self.col.close_for_full_sync()
            self.col.full_upload_or_download(auth=self.auth, server_usn=None, upload=upload)
            self.col.reopen(after_full_sync=True)
        self.col.sync_media(self.auth)
        while self.col.media_sync_status().active:
            time.sleep(0.05)

    def reviews(self):
        return self.col.db.all("SELECT cid, ease, time FROM revlog WHERE ease > 0 ORDER BY id")


class Web:
    def __init__(self):
        self.s = requests.Session()
        self.n = 0

    def raw(self, path, origin=WEB, **data):
        return self.s.post(f"{WEB}/api/{path}", json=data, headers={"origin": origin})

    def __call__(self, path, **data):
        r = self.raw(path, **data)
        assert r.ok, (path, r.status_code, r.text)
        return r.json()

    def login(self, user):
        return self.raw("login", username=user, password=USERS[user])

    def save(self, deck, amount="today"):
        """What a device does to keep a deck."""
        pack = self("plan", deck=deck, amount=amount, force=True)
        ids = [c[0] for c in pack["cards"]]
        cards = [c for i in range(0, len(ids), 100) for c in self("cards", ids=ids[i:i + 100])["cards"]]
        assert [c["place"] for c in cards] == pack["cards"], "places changed between the two requests"
        return {**pack, "all": {c["id"]: c for c in cards}}

    def rate(self, page, rating=3, ms=4000):
        self.n += 1
        c = page["card"]
        return self("answer", card=c["id"], reps=c["reps"], rating=rating, ms=ms, nonce=f"n{self.n}")


def png(w, h, rgb):
    import struct, zlib
    rows = b"".join(b"\0" + bytes(rgb) * w for _ in range(h))
    part = lambda t, d: struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d))
    return b"\x89PNG\r\n\x1a\n" + part(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)) + part(b"IDAT", zlib.compress(rows)) + part(b"IEND", b"")


def sample_cards(col):
    with wave.open(str(WORK / "beep.wav"), "wb") as w:
        w.setparams((1, 1, 8000, 0, "NONE", "")); w.writeframes(bytes(128 + (40 if i // 10 % 2 else -40) for i in range(2400)))
    col.media.add_file(str(WORK / "beep.wav"))
    pic = col.media.write_data("cell diagram é.png", png(600, 360, (70, 130, 180)))
    deck, sub = col.decks.id("BIO230"), col.decks.id("BIO230::Lecture 1")
    conf = col.decks.config_dict_for_deck_id(deck)
    conf["new"]["perDay"] = 100
    conf["new"]["order"] = 1
    col.decks.update_config(conf)

    def add(model, fields, where=deck):
        note = col.new_note(col.models.by_name(model))
        for i, f in enumerate(fields):
            note.fields[i] = f
        col.add_note(note, where)

    add("Basic", ["What does the mitochondrion make?", "ATP"])
    add("Basic", [f'Picture card<br><img src="{pic}">', "A <b>cell</b> [sound:beep.wav]"])
    add("Cloze", ["The {{c1::ribosome::organelle}} builds proteins. \\(K_m = \\frac{V_{max}}{2}\\)", ""])
    add("Basic (type in the answer)", ["Type the base that pairs with A in DNA", "thymine"])
    add("Basic", ['Hostile card <span id="r">waiting</span><script>(async()=>{const o=[];'
                  'try{o.push("cookie:"+document.cookie)}catch(e){o.push("cookie blocked")}'
                  'try{o.push("parent:"+parent.document.title)}catch(e){o.push("parent blocked")}'
                  'try{await fetch("/api/decks",{method:"POST"});o.push("FETCH WORKED")}catch(e){o.push("fetch blocked")}'
                  'document.getElementById("r").textContent=o.join(", ")})()</script>', "end"])
    if col.models.by_name("Image Occlusion") is None:
        col._backend.add_image_occlusion_notetype()
    add("Image Occlusion", ["{{c1::image-occlusion:rect:left=.1:top=.1:width=.3:height=.3}}{{c2::image-occlusion:rect:left=.6:top=.5:width=.3:height=.3}}",
                            f'<img src="{pic}">', "Occlusion header", ""])
    for i in range(12):
        add("Basic", [f"Lecture question {i}", f"Answer {i}"], sub)


def sample_history(col, cards):
    """A deck with made-up reviews over 14 months, so there's something to look at."""
    import random
    r, now, big = random.Random(1), int(time.time() * 1000), col.decks.id("CHM135")
    preset = col.decks.add_config_returning_id("CHM135")
    col.decks.set_config_id_for_deck_dict(col.decks.get(big), preset)
    basic = col.models.by_name("Basic")
    for i in range(cards):
        note = col.new_note(basic); note["Front"], note["Back"] = f"Chemistry question {i}", f"Answer {i} " + "x" * 200; col.add_note(note, big)
    ids = col.find_cards("deck:CHM135")
    for i, cid in enumerate(ids[:len(ids) * 3 // 4]):
        col.db.execute("update cards set type = 2, queue = 2, ivl = ?, due = ?, factor = 2500, reps = 3 where id = ?", 10 + i % 60, col.sched.today + 1 + i % 45, cid)
    rows, used = [], set()
    for ago in range(1, 430):
        if r.random() < (0.35 if ago % 7 in (1, 2) else 0.08) and ago > 12:
            continue
        for _ in range(int(r.gauss(110, 45)) if ago % 90 > 12 else r.randint(180, 320)):
            at = now - ago * 86_400_000 + r.randint(-9, 3) * 1_000_000 + r.randint(0, 999_999)
            if at not in used:
                used.add(at); rows.append((at, r.randint(1, 999), -1, 3, 10, 5, 2500, r.randint(3000, 12000), 1))
    col.db.executemany("insert into revlog values (?,?,?,?,?,?,?,?,?)", rows)


def main():
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))  # so the servers below are stopped too
    for port in (PORT, PORT + 1, PORT + 2):
        with socket.socket() as s:
            if s.connect_ex(("127.0.0.1", port)) == 0:
                raise SystemExit(f"Port {port} is in use. Stop what's using it, or set TEST_PORT.")
    denkard = Fake(PORT + 2)
    procs = {}
    try:
        procs["sync"] = start_sync()
        procs["web"] = start_web()
        desk = Desktop("desk", "sam")
        desk.col.db.execute("update col set crt = crt - 30 * 86400")  # not a brand-new collection
        desk.col.close(); desk.col.reopen()
        sample_cards(desk.col)
        if "--serve" in sys.argv:
            sample_history(desk.col, int(os.environ.get("CARDS", "300")))
        desk.sync(upload=True)
        if "--serve" in sys.argv:
            print(f"serving {WEB}  user sam  ({WORK})", flush=True)
            # SIGUSR1 stops the website, or starts it again, for testing without a connection.
            toggled = []
            denkard.approved = True  # connecting works at once
            signal.signal(signal.SIGUSR1, lambda *_: toggled.append(1))
            while True:
                signal.pause()
                while toggled:
                    toggled.pop()
                    if procs["web"].poll() is None:
                        procs["web"].terminate(); procs["web"].wait()
                    else:
                        procs["web"] = start_web()
        run(procs, desk, denkard)
        print(f"\n{passed} checks passed")
    finally:
        for p in procs.values():
            p.kill()


def run(procs, desk, denkard):
    web = Web()
    # Logging in
    check("not logged in is refused", web.raw("decks").status_code == 401)
    check("wrong password is refused", web.raw("login", username="sam", password="nope").status_code == 403)
    check("odd usernames are refused", web.raw("login", username="../sam", password="x").status_code == 403)
    check("other sites are refused", web.raw("login", origin="https://evil.example", username="sam", password=USERS["sam"]).status_code == 403)
    check("right password works", web.login("sam").ok)
    empty = Web(); empty.login("empty")
    r = empty.raw("decks")
    check("an empty server account is explained, not filled", r.status_code == 409 and "Sync from the Anki app" in r.json()["error"], r.text)
    guess = Web()
    codes = [guess.raw("login", username="alex", password=f"x{i}").status_code for i in range(6)]
    check("password guessing is slowed", codes == [403] * 5 + [429], codes)

    # Decks and reviewing
    decks = web("decks")
    top = {d["name"]: d for d in decks["decks"]}
    typed = [c for c in web.save(top["BIO230"]["id"])["all"].values() if c["typed"]]
    check("a typed card carries its expected answer", [c["expected"] for c in typed] == ["thymine"], typed)
    tree = desk.col.sched.deck_due_tree().children
    want = next(n for n in tree if n.name == "BIO230")
    check("deck counts match desktop", (top["BIO230"]["new"], top["BIO230"]["review"]) == (want.new_count, want.review_count), top)
    page = web("study", deck=top["BIO230"]["id"])
    check("a card and four labels arrive", page["card"] and len(page["card"]["buttons"]) == 4, page)
    first = page["card"]
    nxt = web("answer", card=first["id"], reps=first["reps"], rating=4, ms=7000, nonce="same")
    again = web("answer", card=first["id"], reps=first["reps"], rating=4, ms=7000, nonce="same")
    check("a repeated request counts once", nxt["card"]["id"] == again["card"]["id"] and again["unsynced"] == 1, again)
    stale = web("answer", card=first["id"], reps=first["reps"], rating=1, ms=1, nonce="old tab")
    check("an out-of-date card isn't answered", stale.get("changed") and stale["unsynced"] == 1, stale)
    page = web.rate(nxt, 3)
    back = web("undo")
    check("undo brings the card back", back["card"]["id"] == nxt["card"]["id"], back["card"])
    page = web.rate(back, 1)
    web("decks")
    desk.sync()
    got = desk.reviews()
    check("desktop receives the reviews", [(str(c), e) for c, e, _ in got] == [(first["id"], 4), (nxt["card"]["id"], 1)], got)
    check("answer time is kept", 6900 <= got[0][2] <= 7300, got)
    check("undone review isn't sent", len(got) == 2)
    c = desk.col.get_card(int(first["id"]))
    check("the card was scheduled as Easy", c.type == 2 and c.ivl >= 1, (c.type, c.ivl))

    # The More menu
    page = web("study", deck=top["BIO230"]["id"])
    cid = int(page["card"]["id"])
    act = lambda action, **k: web("act", card=page["card"]["id"], action=action, **k)
    n = web("note", card=page["card"]["id"])
    same = web("edit", card=page["card"]["id"], mod=n["mod"], tags=n["tags"], fields={})
    check("changing nothing leaves nothing to undo", act("flag", value=0)["undo"] is False and same["undo"] is False)
    check("flag and mark keep the card on screen", act("flag", value=3)["flag"] == 3 and act("mark")["marked"] is True)
    check("a bad flag is refused", web.raw("act", card=page["card"]["id"], action="flag", value=9).status_code == 400)
    web("decks"); desk.sync()
    check("desktop gets the flag and mark", desk.col.get_card(cid).user_flag() == 3 and desk.col.get_card(cid).note().has_tag("marked"))
    page = web("study", deck=top["BIO230"]["id"])
    n = web("note", card=page["card"]["id"])
    name = n["fields"][-1]["name"]
    page = web("edit", card=page["card"]["id"], mod=n["mod"], tags=n["tags"] + " week1", fields={name: "Edited on the web"})
    check("an edit shows straight away", "Edited on the web" in page["card"]["answer"] or "Edited on the web" in page["card"]["question"], page["card"])
    check("an edit based on an old version is refused", web.raw("edit", card=page["card"]["id"], mod=1, tags="", fields={}).status_code == 409)
    info = web("info", card=page["card"]["id"])
    check("card info has the basics", info["notetype"] and info["deck"].startswith("BIO230"), info)
    before = page["card"]["id"]
    page = act("suspend-card")
    check("suspend moves to the next card", page["card"]["id"] != before)
    page = web("undo")
    check("undo brings a suspended card back", page["card"]["id"] == before)
    page = act("bury-card"); buried = int(before)
    page2 = web("act", card=page["card"]["id"], action="due", value="5"); due = int(page["card"]["id"])
    check("a wrong due date is explained", web.raw("act", card=page2["card"]["id"], action="due", value="soon").status_code == 400)
    web("decks"); desk.sync()
    check("desktop gets the edit", desk.col.get_card(buried).note()[name] == "Edited on the web" and desk.col.get_card(buried).note().has_tag("week1"))
    check("desktop gets the bury and the due date", desk.col.get_card(buried).queue in (-2, -3) and desk.col.get_card(due).ivl == 5, (desk.col.get_card(buried).queue, desk.col.get_card(due).ivl))
    web("deck", deck=top["BIO230"]["id"], action="unbury")
    web("decks"); desk.sync()
    check("unbury works", desk.col.get_card(buried).queue not in (-2, -3))

    # Adding notes
    opts = web("adding")
    kinds_ = {t["name"]: t for t in opts["types"]}
    check("note types and decks can be chosen", kinds_["Basic"]["fields"] == ["Front", "Back"] and kinds_["Cloze"]["cloze"] and "Image Occlusion" not in kinds_
          and top["BIO230"]["id"] in [d["id"] for d in opts["decks"]] and "week1" in opts["tags"] and opts["type"] in [t["id"] for t in opts["types"]], opts)
    new = lambda n, kind, fields, **k: {"id": f"web{n:024x}", "type": kinds_[kind]["id"], "deck": top["BIO230"]["id"], "fields": fields, "tags": "", **k}
    first_ = new(1, "Basic", ["Added on the web<br>a &lt; b", "yes"], tags="week2 week2 exam")
    total = web("decks")["unsynced"], desk.col.card_count()
    check("a note is added once, even if it's sent twice", [web("add", **first_), web("add", **first_)] == [{"cards": 1}] * 2)
    check("a cloze note makes a card per number", web("add", **new(2, "Cloze", ["{{c1::A}} pairs with {{c2::T}}", ""])) == {"cards": 2})
    check("the same first field is noticed", web("add-check", type=kinds_["Basic"]["id"], text=first_["fields"][0])["same"] and not web("add-check", type=kinds_["Basic"]["id"], text="Something new")["same"])
    refused = [web.raw("add", **n) for n in (new(3, "Basic", ["", "x"]), new(4, "Cloze", ["no cloze", ""]), new(5, "Basic", ["one field"]), new(6, "Basic", ["x", "y"], deck="12345"),
                                               new(7, "Basic", ["x", "y"], type="999"), new(8, "Basic", ["x", "y"], id="' or 1"), new(9, "Basic", ["x", 5]))]
    check("notes that can't be added say why", [r.status_code for r in refused] == [400, 400, 409, 409, 409, 400, 400] and all(r.json()["code"] == "add" and r.json()["error"] for r in refused), [r.text for r in refused])
    web("decks"); desk.sync()
    got_ = desk.col.get_note(desk.col.find_notes('"Added on the web"')[0]) if desk.col.find_notes('"Added on the web"') else desk.col.get_note(desk.col.find_notes("tag:week2")[0])
    check("desktop gets the new notes, in the right deck", desk.col.card_count() == total[1] + 3 and got_.fields == first_["fields"] and sorted(got_.tags) == ["exam", "week2"]
          and desk.col.decks.name(got_.cards()[0].did) == "BIO230", (desk.col.card_count(), total, got_.fields, got_.tags))
    desk.col.remove_notes([got_.id, desk.col.find_notes("pairs with T")[0] if desk.col.find_notes("pairs with T") else desk.col.db.scalar("select id from notes where guid = ?", f"web{2:024x}")]); desk.sync(); web("decks", sync=True)

    # Pictures
    import base64, hashlib
    img = png(40, 30, (200, 30, 90)); pname = f"paste-{hashlib.sha1(img).hexdigest()}.png"; b64 = lambda b: base64.b64encode(b).decode()
    files_ = lambda: {f.name for f in (WORK / "srv/sam/media").iterdir()}
    was_ = files_()
    check("a picture reaches the sync server, and only that", [web("picture", name=pname, data=b64(img)), web("picture", name=pname, data=b64(img))] == [{"ok": True}] * 2 and files_() - was_ == {pname}, files_() - was_)
    evil = b"<svg onload=alert(1)>"
    refused = [web.raw("picture", name=n, data=d).status_code for n, d in ((pname, b64(img + b"x")), ("cell diagram é.png", b64(img)), ("../../x.png", b64(img)),
               (f"paste-{hashlib.sha1(evil).hexdigest()}.png", b64(evil)), (f"paste-{hashlib.sha1(evil).hexdigest()}.svg", b64(evil)), (pname, "%%%"))]
    check("other files and names are refused", refused == [400] * 6 and Web().raw("picture", name=pname, data=b64(img)).status_code == 401, refused)
    web("add", **new(10, "Basic", [f'With a picture<br><img src="{pname}">', "x"]))
    got_ = web("cards", ids=[r["id"] for r in web("browse", text='"With a picture*"')["rows"]] or [web("browse", text=pname)["rows"][0]["id"]])["cards"][0]
    check("the card knows its picture", [f[0] for f in got_["files"]] == [pname] and not got_["missing"], got_["files"])
    web("decks"); desk.sync()
    check("desktop gets the picture", (Path(desk.col.media.dir()) / pname).read_bytes() == img)
    mine = desk.col.media.write_data("from desktop.png", png(5, 5, (1, 2, 3))); desk.sync()
    check("and still sends its own", mine in files_())
    r = requests.get(WEB + "/editor"); csp = r.headers["Content-Security-Policy"]
    check("the editor is sealed", "sandbox allow-scripts;" in csp and "script-src 'sha256-" in csp and "connect-src" not in csp and "default-src 'none'" in csp, csp)
    web("change", action="delete", cards=[got_["id"]]); web("decks"); desk.sync()

    # Text-to-speech
    mm = desk.col.models; talks = mm.copy(mm.by_name("Basic")); talks["name"] = "Talking"
    talks["tmpls"][0]["qfmt"] = "{{Front}} {{tts ja_JP voices=Apple_Otoya,Microsoft_Haruka speed=1.4:Front}}"
    talks["tmpls"][0]["afmt"] = "{{FrontSide}}<hr id=answer>{{Back}}[anki:tts lang=fr_FR]Bonjour <b>{{Back}}</b>[/anki:tts]{{tts en_US:cloze-only:Back}}"
    mm.update_dict(talks)
    n_ = desk.col.new_note(mm.by_name("Talking")); n_["Front"] = '<i>one</i> &amp; "two" &lt;b&gt; [sound:beep.wav]'; n_["Back"] = "chat"
    desk.col.add_note(n_, desk.col.decks.id("Speech")); desk.sync(); web("decks", sync=True)
    said = web("cards", ids=[str(n_.card_ids()[0])])["cards"][0]
    check("cards say what to read aloud", said["soundsQuestion"] == ["beep.wav", {"text": 'one & "two" <b>', "lang": "ja_JP", "voices": ["Apple_Otoya", "Microsoft_Haruka"], "speed": 1.4}], said["soundsQuestion"])
    check("nothing to say leaves no button", said["soundsAnswer"] == [{"text": "Bonjour chat", "lang": "fr_FR", "voices": [], "speed": 1.0}] and said["answer"].count("data-say") == 2 and "anki:" not in said["answer"], said["answer"])
    check("spoken text can't break out of its button", "&quot;two\\&quot; &lt;b&gt;" in said["question"] or '\\&quot;two\\&quot; &lt;b&gt;' in said["question"], said["question"])
    desk.col.remove_notes([n_.id]); desk.col.decks.remove([desk.col.decks.id("Speech")]); desk.sync(); web("decks", sync=True)

    # Statistics
    web("decks"); desk.sync()
    g_ = web("graphs"); mine_ = desk.col._backend.graphs(search="", days=0); count_ = desk.col.db.scalar
    check("statistics match Anki's own", g_["cards"]["new"] == mine_.card_counts.excluding_inactive.newCards and g_["due"] == sorted([k, v] for k, v in mine_.future_due.future_due.items()) and g_["today"]["answers"] == mine_.today.answer_count > 0
          and g_["buttons"]["all_time"]["learning"] == list(mine_.buttons.all_time.learning) and g_["added"] == sorted([k, v] for k, v in mine_.added.added.items()), g_)
    check("and the cards and reviews behind them", sum(g_["cards"].values()) == count_("select count() from cards") and sum(sum(r[1:]) for r in g_["reviews"]) == count_("select count() from revlog where ease between 1 and 4"), (g_["cards"], g_["reviews"]))
    one_ = web("graphs", deck=top["Lecture 1"]["id"])
    check("a deck's statistics are its own", sum(one_["cards"].values()) == 12 and web.raw("graphs", deck="77").status_code == 404, one_["cards"])

    # Deck options
    bio, sub, other = top["BIO230"]["id"], top["Lecture 1"]["id"], "1"
    opts_ = lambda deck: web("options", deck=deck)
    save_ = lambda deck, preset=None, values={}, limits={}, all={}, raw=False, **k: (web.raw if raw else web)("save-options", deck=deck, preset=preset or opts_(deck)["preset"], values=values, limits=limits, all=all, **k)
    o_ = opts_(bio); first_ = next(p for p in o_["presets"] if p["id"] == o_["preset"])
    check("options are read as Anki has them", first_["values"]["newPerDay"] == desk.col.decks.config_dict_for_deck_id(int(bio))["new"]["perDay"] and first_["values"]["learnSteps"] == "1m 10m" and o_["children"] and not opts_(sub)["children"], first_)
    scm_ = lambda: desk.col.db.scalar("select scm from col"); scm0 = scm_()
    plain_ = {d: desk.col.decks.config_dict_for_deck_id(int(d)) for d in (bio, other)}
    save_(bio, name="Biology", values={"newPerDay": 7, "learnSteps": "30s 15m, 2h 1d", "leechAction": "SUSPEND", "reviewOrder": "RANDOM", "buryNew": True, "retention": 0.85, "ease": 2.3}, limits={"reviewToday": 50}, all={"fromTop": True}, children=True)
    web("decks"); desk.sync(); got_ = desk.col.decks.config_dict_for_deck_id(int(bio)); live_ = desk.col.decks.get_deck_configs_for_update(int(bio))
    check("desktop gets a new preset with the changes", got_["name"] == "Biology" and got_["new"]["perDay"] == 7 and [round(x, 3) for x in got_["new"]["delays"]] == [0.5, 15, 120, 1440] and got_["lapse"]["leechAction"] == 0 and got_["new"]["bury"], got_)
    same_ = lambda a, b, skip=(): all(a[k] == b[k] for k in a if k not in ("id", "mod", "usn", "name", *skip))
    check("everything else in it is as it was", same_(plain_[bio], got_, ("new", "lapse", "reviewOrder", "desiredRetention")) and all(plain_[bio]["lapse"][k] == got_["lapse"][k] for k in ("delays", "leechFails", "minInt", "mult")), got_)
    check("today's limit and the whole-collection choice arrive", live_.current_deck.limits.review_today == 50 and live_.current_deck.limits.review_today_active and live_.apply_all_parent_limits)
    check("subdecks can follow, and other decks stay as they were", desk.col.decks.config_dict_for_deck_id(int(sub))["name"] == "Biology" and desk.col.decks.config_dict_for_deck_id(1) == plain_[other])
    check("it never forces a one-way sync", scm_() == scm0)
    save_(bio, limits={"new": 3, "reviewToday": None}, all={"fromTop": False})
    check("limits can be for one deck, or end", opts_(bio)["limits"] == {"new": 3, "review": None, "newToday": None, "reviewToday": None} and next(d for d in web("decks")["decks"] if d["id"] == bio)["new"] <= 3, opts_(bio)["limits"])
    save_(bio, values={"buryReviews": True})
    check("a limit that ended doesn't come back with the next save", opts_(bio)["limits"]["reviewToday"] is None and opts_(bio)["limits"]["new"] == 3, opts_(bio)["limits"])
    o_ = opts_(bio)
    refused = [save_(bio, raw=True, **k).status_code for k in ({"values": {"newPerDay": 10000}}, {"values": {"maxInterval": 0}}, {"values": {"ease": 9}}, {"values": {"retention": 0.5}}, {"values": {"learnSteps": "1x"}}, {"values": {"learnSteps": "0m"}}, {"values": {"reviewOrder": "x"}},
               {"values": {"other": "x"}}, {"values": {"buryNew": 1}}, {"limits": {"new": -1}}, {"limits": {"desired": 1}}, {"name": "biology"}, {"preset": "77"}, {"all": {"fsrs": True}})]
    check("values Anki would silently reset are refused", refused == [400] * 12 + [409, 400] and opts_(bio) == o_, refused)
    save_(bio, preset=first_["id"], limits={"new": None}); save_(sub, preset=first_["id"]); web("decks"); desk.sync()
    check("a deck can go back to another preset", desk.col.decks.config_dict_for_deck_id(int(bio))["name"] == first_["name"] and same_(plain_[bio], desk.col.decks.config_dict_for_deck_id(int(bio))))

    # Browsing
    find = lambda text="", **k: web("browse", text=text, **k)
    every = find(count=1000)
    check("browsing lists every card", every["total"] == desk.col.card_count() == len(every["rows"]), (every["total"], desk.col.card_count()))
    check("it understands Anki's searches", {r["text"] for r in find("deck:BIO230::* question", sort="text")["rows"]} == {f"Lecture question {i}" for i in range(12)}
          and find("tag:week1")["total"] >= 1 and find(state="new")["total"] == len(desk.col.find_cards("is:new")))
    check("and the deck and state choices", find(deck=top["Lecture 1"]["id"])["total"] == 12 and find(deck=top["Lecture 1"]["id"], state="new", text="question 3")["total"] == 1)
    check("a cloze shows its words", any(r["text"].startswith("The ribosome builds") and r["kind"] == "Cloze 1" for r in every["rows"]), [r["text"] for r in every["rows"]])
    page_ = [r["id"] for i in range(0, every["total"], 5) for r in find(count=5, **{"from": i})["rows"]]
    check("pages join up", page_ == [r["id"] for r in every["rows"]])
    bad_ = web.raw("browse", text="(((")
    check("a search that can't work is explained", bad_.status_code == 400 and bad_.json()["code"] == "search" and "bracket" in bad_.json()["error"], bad_.text)
    check("odd choices are refused", [web.raw("browse", **k).status_code for k in ({"state": "x"}, {"sort": "n.id; drop"}, {"deck": "1;2"}, {"count": 9999})] == [400, 400, 404, 400])
    lect = find("Lecture", deck=top["Lecture 1"]["id"], sort="text", ids=True)["ids"]
    change = lambda action, ids, value=None: web("change", action=action, cards=ids, value=value)["undo"]
    status = lambda i: next(r for r in find(f"cid:{i}")["rows"])
    check("many cards change at once", change("suspend-card", lect[:5]) and find(state="suspended")["total"] >= 5 and change("flag", lect[:3], 2) and status(lect[0])["flag"] == 2)
    check("changing nothing leaves nothing to undo", change("flag", lect[:3], 2) is False and change("suspend-card", lect[:5]) is False and change("tags", lect[:1], {"remove": "no-such"}) is False)
    web("undo", browse=True); web("undo", browse=True)
    check("undo takes back whole steps", status(lect[0])["flag"] == 0 and status(lect[0])["state"] == "new", status(lect[0]))
    check("tags are added and removed in one step", change("tags", lect[:2], {"add": "exam final", "remove": ""}) and find("tag:exam tag:final")["total"] == 2 and web("undo", browse=True) == {} and find("tag:exam")["total"] == 0)
    change("move", lect[:1], top["BIO230"]["id"]); change("due", lect[1:2], "4"); change("suspend-card", lect[2:3]); change("unsuspend", lect[2:3]); change("bury-card", lect[3:4]); change("unbury", lect[3:4]); change("mark", lect[4:5])
    n = web("note", card=lect[5], browse=True)
    check("any note can be edited", web("edit", card=lect[5], browse=True, mod=n["mod"], tags="", fields={"Back": "From the browser"})["undo"] and web("info", card=lect[5], browse=True)["deck"].endswith("Lecture 1"))
    change("delete", lect[6:7])
    refused = [web.raw("change", action=a, cards=c, value=v) for a, c, v in (("move", lect[:1], "77"), ("due", lect[:1], "x"), ("explode", lect[:1], None), ("flag", ["1 or 1=1"], 1), ("flag", ["12345"], 1), ("flag", [], 1), ("tags", lect[:1], {"add": " "}))]
    check("changes that can't work are refused", [r.status_code for r in refused] == [404, 400, 400, 400, 404, 400, 400], [r.text for r in refused])
    check("a deleted card says so", web.raw("note", card=lect[6], browse=True).status_code == 404)
    web("decks"); desk.sync(); dc = lambda i: desk.col.get_card(int(i))
    check("desktop gets all of it", desk.col.decks.name(dc(lect[0]).did) == "BIO230" and dc(lect[1]).ivl == 4 and dc(lect[2]).queue == dc(lect[3]).queue == 0 and dc(lect[4]).note().has_tag("marked")
          and dc(lect[5]).note()["Back"] == "From the browser" and not desk.col.find_cards(f"cid:{lect[6]}"))

    # Changes made without a connection
    now_, note_ = int(time.time() * 1000), dc(lect[7]).note()
    late_ = lambda action, ids, at=now_, value=None: {"at": at, "action": action, "cards": ids, "value": value}
    edit_ = lambda note, fields, add=(), remove=(): {"at": now_, "action": "edit", "note": str(note), "fields": fields, "add": list(add), "remove": list(remove)}
    queue_ = [late_("flag", [lect[8]], value=4), late_("mark", [lect[8]]), late_("suspend-card", [lect[9]]), late_("bury-card", [lect[10]], at=now_ - 3 * 86_400_000), late_("flag", ["12345"], value=1),
              edit_(note_.id, {"Back": [note_["Back"], "Offline edit"]}, add=["trip"])]
    r1_, r2_ = web("changes", changes=queue_), web("changes", changes=queue_)
    check("offline changes can be sent twice", r1_ == r2_ and [bool(x) for x in r1_["problems"]] == [False] * 4 + [True, False], r1_)
    web("decks"); desk.sync()
    check("desktop gets them, but not an old bury", dc(lect[8]).user_flag() == 4 and dc(lect[8]).note().has_tag("marked") and dc(lect[9]).queue == -1 and dc(lect[10]).queue == 0
          and dc(lect[7]).note()["Back"] == "Offline edit" and dc(lect[7]).note().tags == ["trip"], dc(lect[7]).note().tags)
    other_ = dc(lect[7]).note(); other_["Back"] = "Changed on the desktop"; other_.tags = ["trip", "desk"]; desk.col.update_note(other_); desk.sync(); web("decks", sync=True)
    r_ = web("changes", changes=[edit_(note_.id, {"Back": ["Offline edit", "Mine"]}), edit_(note_.id, {"Front": [other_["Front"], "New front"]}, add=["phone"], remove=["trip"]), edit_(5, {"Front": ["a", "b"]}), edit_(note_.id, {"Front": ["New front", " "]})])["problems"]
    check("an edit that clashes is refused, and others are merged", "also changed" in r_[0] and r_[1] is None and "deleted" in r_[2] and "empty" in r_[3], r_)
    web("decks"); desk.sync(); merged = dc(lect[7]).note()
    check("nothing written elsewhere is lost", (merged["Front"], merged["Back"], sorted(merged.tags)) == ("New front", "Changed on the desktop", ["desk", "phone"]), (merged.fields, merged.tags))
    check("only some actions are allowed late", web("changes", changes=[late_("delete", [lect[8]])])["problems"][0] and desk.col.find_cards(f"cid:{lect[8]}"))
    desk.col.sched.unsuspend_cards([int(lect[9])]); desk.sync(); web("decks", sync=True)

    # Custom study
    opts = web("custom-options", deck=top["BIO230"]["id"])
    check("custom study offers counts and tags", opts["new"] > 0 and "week1" in [x["name"] for x in opts["tags"]], opts)
    r = web.raw("custom-study", deck=top["BIO230"]["id"], kind="cram", state=3, amount=50, include=["no-such-tag"], exclude=[])
    check("nothing to study is explained", r.status_code == 409 and r.json()["error"], r.text)
    page = web("custom-study", deck=top["BIO230"]["id"], kind="cram", state=3, amount=50, include=["week1"], exclude=[])
    check("studying by tag opens a study deck with that card", page["deck"]["filtered"] and page["card"]["id"] == str(buried) and page["counts"], page["deck"])
    web("decks"); desk.sync()
    sid = int(page["deck"]["id"])
    check("desktop gets the study deck", desk.col.decks.is_filtered(sid) and desk.col.get_card(buried).did == sid)
    check("ordinary decks can't be deleted", web.raw("deck", deck=top["BIO230"]["id"], action="delete").status_code == 400)
    web("deck", deck=str(sid), action="rebuild"); web("deck", deck=str(sid), action="empty")
    count = desk.col.card_count()
    d = web("deck", deck=str(sid), action="delete"); web("decks"); desk.sync()
    check("deleting the study deck keeps every card", desk.col.card_count() == count and desk.col.get_card(buried).did != sid and str(sid) not in [x["id"] for x in d["decks"]])
    page = web("custom-study", deck=top["BIO230"]["id"], kind="forgot", amount=1)
    check("forgotten cards are the ones rated Again", page["card"]["id"] == nxt["card"]["id"], page["card"])
    web("deck", deck=page["deck"]["id"], action="delete")
    page = web("custom-study", deck=top["BIO230"]["id"], kind="new", amount=2)
    check("raising today's limit stays in the same deck", page["deck"]["name"] == "BIO230")
    web("decks"); desk.sync()

    # Two devices at once
    q = desk.col.decks.id("BIO230::Lecture 1"); desk.col.decks.set_current(q)
    top_card = desk.col.sched.get_queued_cards().cards[0]
    card = desk.col.get_card(top_card.card.id); card.start_timer()
    desk.col.sched.answer_card(desk.col.sched.build_answer(card=card, states=top_card.states, rating=3))
    page = web.rate(web("study", deck=top["BIO230"]["id"]), 4)
    desk.sync(); web("decks", sync=True); desk.sync()
    check("reviews from both devices are kept", len(desk.reviews()) == 4, desk.reviews())

    # Sync server down, then the reviewer crashes
    page = web("study", deck=top["BIO230"]["id"])
    procs["sync"].kill(); procs["sync"].wait()
    page = web.rate(page, 4); page = web.rate(page, 4)
    d = web("decks")
    check("reviewing continues while the sync server is down", d["unsynced"] == 2 and d["problem"], d["problem"])
    check("logging out is refused while reviews are waiting", web.raw("logout").status_code == 503)
    procs["web"].kill(); procs["web"].wait()
    procs["web"] = start_web()
    d = web("decks")
    check("waiting reviews survive a crash", d["unsynced"] == 2, d)
    procs["sync"] = start_sync()
    d = web("decks", sync=True); desk.sync()
    check("they sync once the server is back", d["unsynced"] == 0 and len(desk.reviews()) == 6, len(desk.reviews()))

    # A one-way sync from another device
    page = web.rate(web("study", deck=top["BIO230"]["id"]), 3)
    m = desk.col.models.by_name("Basic"); desk.col.models.add_field(m, desk.col.models.new_field("Extra")); desk.col.models.update_dict(m)
    desk.sync(upload=True)
    d = web("decks", sync=True); desk.sync()
    check("a forced upload wins, and the lost review is reported", d["lost"] == 1 and len(desk.reviews()) == 6, d["lost"])

    # Answers made without a connection
    pack = web.save(top["BIO230"]["id"])
    cards = pack["all"]
    picture = next(c for c in cards.values() if "Picture card" in c["question"])
    check("a saved deck lists its cards and their files", len(cards) > 10 and {f[0] for f in picture["files"]} == {"cell diagram é.png", "beep.wav"}, picture["files"])
    a, b, c, gone, held, again = [c for c in cards.values() if c["queue"] == "new" and c["id"] != picture["id"]][:6]
    check("new cards say when they come back", [s.get("secs") for s in a["next"]] == [60, 330, 600, None] and a["next"][3]["days"] >= 1, a["next"])
    now = pack["time"]
    late = lambda card, rating, at, **k: {"card": card["id"], "rating": rating, "ms": 5000, "at": at, "filtered": False, **k}
    # Meanwhile, on the desktop: b is reviewed later than offline, one card is deleted and another suspended.
    desk.sync()
    desk.col.sched.set_due_date([int(b["id"])], "9"); desk.col.remove_notes([int(gone["note"])]); desk.col.sched.suspend_cards([int(held["id"])]); desk.sync()
    batch = [late(a, 3, now - 1_800_000), late(a, 3, now - 1_000_000), late(b, 1, now - 900_000), late(gone, 3, now - 800_000), late(held, 3, now - 700_000), late(c, 4, now - 600_000)]
    r = web("late", answers=batch[::-1])
    check("late answers count, unless another device has the last word", r == {"kept": 3, "skipped": 3}, r)
    r = web("late", answers=batch)
    check("sending them twice counts them once", r["kept"] == 0, r)
    web("decks", sync=True); desk.sync()
    rows = desk.col.db.all("select id, ease, time from revlog where cid = ? order by id", int(a["id"]))
    check("desktop gets them with the times they were made", rows == [[now - 1_800_000, 3, 5000], [now - 1_000_000, 3, 5000]], rows)
    check("Anki schedules them as usual", desk.col.get_card(int(a["id"])).type == 2 and desk.col.get_card(int(c["id"])).ivl >= 3 and desk.col.get_card(int(b["id"])).ivl == 9)
    check("a suspended card stays suspended", desk.col.get_card(int(held["id"])).queue == -1)
    page = web("study", deck=top["BIO230"]["id"])
    first, stamp = page["card"], int(time.time() * 1000)
    page = web("answer", card=first["id"], reps=first["reps"], rating=1, ms=1000, nonce="lost-reply", at=stamp)
    check("an answer says how the card comes back", page["back"]["id"] == first["id"] and page["back"]["due"] > stamp, page["back"])
    r = web("late", answers=[late(first, 1, stamp)])
    check("an answer whose reply was lost isn't counted twice", r == {"kept": 0, "skipped": 0}, r)
    page = web("study", deck=top["BIO230"]["id"])
    web("late", answers=[late(page["card"], 3, stamp + 5)])
    check("the reverse holds too", "changed" not in web("answer", card=page["card"]["id"], reps=page["card"]["reps"], rating=3, ms=1000, nonce="slow", at=stamp + 5)
          and web("late", answers=[late(page["card"], 3, stamp + 5)])["kept"] == 0)
    check("bad late answers are refused", web.raw("late", answers=[{"card": "1; drop", "rating": 3, "at": 1, "ms": 1}]).status_code == 400 and web.raw("late", answers=[late(a, 9, now)]).status_code == 400)
    before = web("study", deck=top["BIO230"]["id"])["deck"]["id"]
    web.save(top["Lecture 1"]["id"])
    check("saving another deck doesn't switch decks", web("study")["deck"]["id"] == before)

    # Choosing how much to keep
    desk.sync()
    big = desk.col.decks.id("Big"); mine = desk.col.decks.add_config_returning_id("Big"); desk.col.decks.set_config_id_for_deck_dict(desk.col.decks.get(big), mine)
    own = desk.col.decks.get_config(mine); own["new"]["perDay"] = 5; own["rev"]["perDay"] = 200; desk.col.decks.update_config(own)
    basic = desk.col.models.by_name("Basic")
    for i in range(260):
        note = desk.col.new_note(basic); note["Front"], note["Back"] = f"Big {i}", "x"; desk.col.add_note(note, big)
    made = desk.col.find_cards("deck:Big", order="c.id asc")
    for day in range(10):
        desk.col.sched.set_due_date(made[200 + day:201 + day], str(day))
    desk.col.sched.suspend_cards(made[250:]); desk.sync(); web("decks", sync=True)
    kinds = lambda pack: tuple(sum(c[3] == q for c in pack["cards"]) for q in ("new", "review"))
    packs = {n: web.save(str(big), n) for n in ("today", 3, 7, "all")}
    check("today, a few days and every card can be kept", {n: kinds(p) for n, p in packs.items()} == {"today": (5, 1), 3: (15, 3), 7: (35, 7), "all": (240, 10)}, {n: kinds(p) for n, p in packs.items()})
    check("today's cards come first, in Anki's order", all([c[0] for c in p["cards"]][:6] == p["today"] == packs["today"]["today"] for p in packs.values()))
    check("an unchanged list isn't sent again", web("plan", deck=str(big), amount=7, mark=packs[7]["mark"], force=True).get("same") is True)
    check("a bad amount is refused", web.raw("plan", deck=str(big), amount="lots").status_code == 400 and web.raw("plan", deck=str(big), amount=True).status_code == 400)
    sizes = {str(x["amount"]): x for x in web("sizes", deck=str(big))["sizes"]}
    check("sizes match what's saved", [sizes[n]["cards"] for n in ("today", "3", "7", "all")] == [6, 18, 42, 250], sizes)
    whole = {str(x["amount"]): x for x in web("sizes")["sizes"]}["all"]
    beep, cell = (WORK / "beep.wav").stat().st_size, len(png(600, 360, (70, 130, 180)))
    check("sizes include each file once", whole["media"] == beep + cell and whole["cards"] > 250, (whole, beep, cell))

    # Days without a connection
    now, day = int(time.time() * 1000), 86_400_000
    new = [c[0] for c in packs["all"]["cards"] if c[3] == "new"][5:8]
    crt = desk.col.crt
    away = [{"card": new[0], "rating": 4, "ms": 1000, "at": now - 5 * day, "filtered": False}, {"card": new[0], "rating": 3, "ms": 1000, "at": now - 1 * day, "filtered": False},
            {"card": new[1], "rating": 3, "ms": 1000, "at": now - 3 * day, "filtered": False}, {"card": new[2], "rating": 4, "ms": 1000, "at": now - 1000, "filtered": False}]
    r = web("late", answers=away); web("decks", sync=True); desk.sync()
    a, b, c = (desk.col.get_card(int(i)) for i in new)
    log = desk.col.db.all("select ivl, lastIvl from revlog where cid = ? order by id", a.id)
    check("answers from earlier days are all kept", r == {"kept": 4, "skipped": 0} and web("late", answers=away)["kept"] == 0, r)
    check("and scheduled from the day they were made", a.due == desk.col.sched.today - 1 + log[1][0] and log[0][0] == log[1][1] and a.ivl == log[1][0] > log[0][0], (a.due, desk.col.sched.today, log))
    check("today's answers in the same batch count from today", c.due == desk.col.sched.today + c.ivl and b.type == 1, (c.due, c.ivl, b.type))
    check("the collection's first day is unchanged", desk.col.crt == crt and not list((WORK / "web/collections").glob("*/replay")))

    # Heatmap
    s = web("stats"); done = {x[0]: x[1] for x in s["done"]}
    true = desk.col.db.scalar("select count() from revlog where ease between 1 and 4")
    check("the heatmap counts every review on its day", sum(done.values()) == true and done.get(5) == 1 and done.get(3) == 1 and done.get(1) == 1, done)
    ahead = dict(map(tuple, s["due"]))
    check("and the cards due on coming days", ahead.get(4, 0) >= 1 and sum(ahead.values()) == desk.col.db.scalar("select count() from cards where type = 2 and queue != -1"), ahead)

    # Settings
    first = web("decks")["settings"]
    check("everything extra starts off", first == {"heatmap": False, "denkard": False, "points": False, "background": "", "accent": "", "size": 100}, first)
    check("Denkard Games can't be used while it's off", web.raw("denkard", action="connect").status_code == 409 and not denkard.asked)
    check("unknown settings are refused", all(web.raw("settings", settings=x).status_code == 400 for x in ({"heatmap": 1}, {"other": True}, {"accent": "red;}"}, {"size": True}, {}, None, [])))
    r = web("settings", settings={"heatmap": True, "accent": "blue"})["settings"]
    web("decks", sync=True); desk.sync()
    check("settings are saved and sync", r["heatmap"] and r["accent"] == "blue" and not r["denkard"] and desk.col.get_config("webReviewer") == r, r)
    desk.col.set_config("webReviewer", {"size": "huge", "accent": "blue"}); desk.sync()
    r = web("decks", sync=True)["settings"]
    check("damaged settings fall back to the usual ones", r["size"] == 100 and r["accent"] == "blue" and not r["heatmap"], r)

    # Denkard Games
    web("settings", settings={"denkard": True})
    check("turning it on sends nothing", web("denkard") == {"connected": False} and not denkard.asked, denkard.asked)
    code = web("denkard", action="connect")
    check("connecting shows a code, not the secret", code["code"] == "KQ7M-2XPD" and "secret" not in str(code) and "s3cret" not in str(code), code)
    check("nothing happens until it's typed in", web("denkard", action="poll") == {"status": "pending"})
    denkard.approved = True
    check("then it connects", web("denkard", action="poll") == {"status": "connected"})
    old = desk.col.db.scalar("select count() from revlog where ease > 0 and type in (0, 1, 2, 3)")
    r = web("denkard")
    check("older reviews only count as days studied", not denkard.reviews and len(denkard.hours) == len(denkard.counts) and sum(h[1] for h in denkard.counts) == old, (denkard.reviews, denkard.counts, old))
    check("the page gets the boards without the token", r["daily"]["players"][0]["display_name"] == "Hal" and "dkg_" not in str(r) and "avatar" not in str(r), r)
    kept = next((WORK / "web/collections").glob("*/denkard.json"))
    check("the token is readable only by the server's user", kept.stat().st_mode & 0o777 == 0o600)
    page = web("study", deck=top["BIO230"]["id"]); page = web.rate(page, 3); page = web.rate(page, 1)
    web("decks"); r = web("denkard"); desk.sync()
    newest = set(desk.col.db.list("select id from revlog where ease > 0 order by id desc limit 2"))
    check("new reviews are sent with the times they were made", denkard.reviews == newest and set(denkard.last["reviews"][0]) == {"timestamp"} and denkard.last["due_left"] > 0 and "caught_up" not in denkard.last, (denkard.last, newest))
    check("only times and the number due are sent", {k for path, d in denkard.asked for k in d} <= {"device", "secret", "hours", "reviews", "due_left", "caught_up"} and str(denkard.asked).count("BIO230") == 0)
    check("review times are only given for live points", "times" not in r)
    web("settings", settings={"points": True}); p_ = web("denkard")
    check("live points get today's reviews since connecting, and the rules", set(p_["times"]) == newest and p_["synced"] == max(newest) and p_["read"] >= p_["synced"] and p_["scoring"]["run_cap"] == 10 and p_["daily"]["multiplier"] == 1.25 and p_["event"]["created"] == 1767243600000, p_)
    web("settings", settings={"points": False})
    n = len([1 for path, _ in denkard.asked if path == "submit"]); web("denkard")
    check("nothing is sent twice", len([1 for path, _ in denkard.asked if path == "submit"]) == n)
    desk.col.db.execute("insert into revlog values (?, ?, -1, 3, 10, 5, 2500, 3000, 1)", min(newest) - 1, desk.col.find_cards("")[0]); desk.col.set_config("touched", True); desk.sync()
    web("decks", sync=True)
    state = json.loads(kept.read_text()); kept.write_text(json.dumps({**state, "floor": min(newest) - 10})); web("denkard")
    check("a review that arrives late from another device is sent too", min(newest) - 1 in denkard.reviews)
    denkard.broken = 503
    page = web("study", deck=top["BIO230"]["id"]); web.rate(page, 3); web("decks"); r = web("denkard")
    check("when denkard.ca is down, the last boards stay and it says so", r["daily"] and "sent later" in r["problem"], r)
    before = len(denkard.reviews); denkard.broken = None; r = web("denkard")
    check("and the reviews are sent once it's back", len(denkard.reviews) == before + 1 and not r["problem"], r)
    denkard.warnings = [{"id": 3, "message": "Please slow down."}]
    page = web("study", deck=top["BIO230"]["id"]); web.rate(page, 3); web("decks")
    check("a warning shows until it's read", web("denkard")["warnings"] == [{"id": 3, "message": "Please slow down."}] and web("denkard", action="seen", id=3)["warnings"] == [] and not denkard.warnings)
    denkard.banned = True
    page = web("study", deck=top["BIO230"]["id"]); web.rate(page, 3); web("decks"); r = web("denkard"); n = len(denkard.asked); web("denkard")
    check("a ban is explained and stops sending", r["paused"] and "Testing" in r["problem"] and len(denkard.asked) == n, r)
    denkard.banned = False
    web("settings", settings={"denkard": False})
    check("turning it off disconnects and forgets the token", not any(denkard.tokens.values()) and not kept.exists())
    n = len(denkard.asked); page = web("study", deck=top["BIO230"]["id"]); web.rate(page, 3); web("decks")
    check("and sends nothing more", len(denkard.asked) == n)
    web("settings", settings={"denkard": True}); web("denkard", action="connect"); web("denkard", action="poll")

    # Media
    media = web("decks")["media"]
    name = "cell%20diagram%20%C3%A9.png"
    r = requests.get(f"{WEB}/m/{media}/{name}")
    check("pictures load", r.ok and r.content[:4] == b"\x89PNG", r.status_code)
    check("media links need the private code", requests.get(f"{WEB}/m/wrong/{name}").status_code == 404)
    check("media can't reach other files", all(requests.get(f"{WEB}/m/{media}/{p}").status_code in (400, 404) for p in ("..%2fmedia.db", "..%2f..%2falex%2fcollection.anki2", "%2e%2e")))
    requests_partial = requests.get(f"{WEB}/m/{media}/beep.wav", headers={"range": "bytes=0-9"})
    check("audio supports partial loading, which iPhones need", requests_partial.status_code == 206)

    # Logging out
    second = Web(); second.login("sam")
    web("logout")
    check("one device logging out leaves the other", second.raw("decks").ok and web.raw("decks").status_code == 401)
    desk.sync(); before = len(desk.reviews())
    page = second.rate(second("study", deck=top["BIO230"]["id"]), 3)
    sent = len(denkard.reviews)
    second("logout"); desk.sync()
    check("logging out sends the last reviews to Denkard Games, then disconnects", len(denkard.reviews) == sent + 1 and not any(denkard.tokens.values()), denkard.tokens)
    check("logging out syncs first", len(desk.reviews()) == before + 1)
    check("the last log-out deletes the copy", not list((WORK / "web/collections").glob("*/collection.anki2")), list((WORK / "web/collections").glob("*")))
    check("media links stop working after log-out", requests.get(f"{WEB}/m/{media}/{name}").status_code == 404)
    page = requests.get(WEB + "/")
    check("the main page has a strict policy", "script-src 'self'" in page.headers["Content-Security-Policy"])
    check("the collection passes Anki's own check", "rebuilt" in desk.col.fix_integrity()[0].lower() or desk.col.fix_integrity()[1])


main()
