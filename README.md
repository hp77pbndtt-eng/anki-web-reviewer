# Anki web reviewer

Review cards in a browser, using a self-hosted Anki sync server. Works on phones and
computers, with or without a connection. Not affiliated with Anki or AnkiWeb.

It logs in with the person's sync username and password, downloads its own copy of their
collection and syncs like any other device. It never uploads a whole collection, never
writes to the sync server's files, and reads only pictures and sounds from them.

## Works

Decks and subdecks, all four answer buttons with their intervals, undo until the next
sync, FSRS, cloze, typed answers, maths, image occlusion, pictures, audio, video and
dark mode. Keyboard: Space shows the answer or presses Good, and 1 to 4 rate the card,
and Ctrl+Z or ⌘Z undoes. On a touch screen, tapping the card flips it; then the right half
is Good and the left half is Again.

Custom study (all six of Anki's options), rebuilding, emptying and deleting filtered decks,
and unburying: the ⋯ button beside a deck. While reviewing, Edit and More offer editing the
note's fields and tags, replaying audio, flags, marking, burying, suspending, setting a due
date, resetting and card info. Their keys match Anki's: E edit, R replay, Ctrl+1 to 7 flag,
`*` mark, `-` bury card, `=` bury note, `@` suspend card, `!` suspend note, I info, M More,
U undo. Undo covers everything except custom study and the deck options.

## Adding cards

**Add** on the deck list, or the A key there: choose a note type and deck, fill in the fields and
tags. **[…]** hides the selected words as a cloze (Ctrl+Shift+C or ⌘⇧C), and Ctrl+Enter or
⌘Enter adds the note. A note that isn't finished is kept
on the device. Image occlusion notes can't be made here.

It works without a connection once it has been opened with one. Notes wait on the device and are
added on the next visit online, never twice. If one is refused, for example because its deck was
deleted, it stays under **Add** with the reason.

## Browsing

**Browse** on the deck list, or the B key there, finds cards with Anki's own search language, such
as `deck:BIO230 tag:exam is:due`, and by deck and state. Tapping a card shows its front and back.
The ⋯ menu edits, flags, marks, suspends, buries, moves, reschedules, resets or deletes it, or
changes its tags. **Select** does the same to many cards at once. Undo works until the next sync.

## Formatting and pictures

Adding and editing share one editor: bold, italic, underline, subscript, superscript, lists,
clearing formatting, and **</>** to see and change a field's HTML. Pasting keeps simple formatting
and drops fonts and colours.

Pictures can be chosen, taken with a phone's camera, pasted or dropped in. Photos are made at most
1600 pixels wide or high, and the location and camera details are removed. GIFs are kept as they
are, up to 5 MB. Without a connection, pictures wait on the device with their note.

The server gives each picture to the sync server the way a syncing device does, so it reaches the
person's other devices. It still only reads the sync server's folder.

## Text-to-speech

Note types with `{{tts …}}` in their template are read aloud, using their language, voice and speed.
The browser does the speaking, and only with voices stored on the device, because the online ones
in some browsers send the card's text to a company. So it also works offline, and the voice can
differ between devices. If a device has no voice for a language, the page says so.

## Statistics

**Statistics** under the deck list, the T key there, or the ⋯ menu beside a deck. It shows today,
coming reviews, reviews and time by day, card counts, retention, answer buttons, time of day,
intervals, ease (or difficulty and recall with FSRS) and cards added, for a month, three months, a
year or everything. The numbers come from Anki's own statistics. Every column can be read by
pointing, tapping or with the arrow keys. Offline it shows what was last opened, with its date.

## Deck options

**Options…** in the ⋯ menu beside a deck: daily limits for the preset, one deck or just today,
learning and relearning steps, leeches, the order of cards, hiding related cards, intervals,
desired retention and sound. Presets can be chosen and added. Only what's changed is saved, so
settings that aren't shown here stay as they are, and saving never forces a one-way sync.

Turning FSRS on or off, optimizing it, easy days, timers, auto advance, and renaming or deleting
presets are left to the Anki app.

## Offline

Opening a deck saves everything due today in it on that device, with up to 200 MB of pictures
and sounds. The ten most recent decks are kept. **Offline copy…** under the deck list, or in the
⋯ menu beside one deck, keeps more: the next 3, 7 or 14 days, or every card, with or without
pictures and sounds. It shows the space each choice needs first. If the connection drops,
reviewing carries on with the saved cards, and the site opens without a connection too.

On later days the device works out what's due by itself, with each deck's daily limits. Offline
answers are sent the next time the site is open with a connection. The server replays them through
Anki's own scheduler as if on the day each was made, so the result is the same as reviewing on
that day in Anki, and they are never counted twice. An offline answer isn't used if the card was
reviewed later on another device, or was suspended, deleted or moved in or out of a filtered
deck; the person is told how many.

- Editing, flags, marking, burying and suspending work offline too, while reviewing and browsing,
  and are sent with the answers. If a field was also changed on another device, that version is
  kept and the offline text is shown under the deck list. After editing a cloze or a field with
  special formatting, the card shows the change once it's back online.
- Browsing offline looks for words in the saved cards, not Anki's search language.
- Changing decks, tags of many cards, due dates, resetting, deleting, card info, custom study
  and deck options need a connection.
- Until answers are sent, the device only estimates when cards come back. Estimated intervals
  start with `~`.
- Cards added or changed on other devices show up after the next visit with a connection.
- Safari may clear saved data after a week without a visit, unless the site was added to the
  home screen. Anything not sent yet would be lost with it.
- Logging out sends waiting answers, notes and changes, then deletes the saved cards from the device.
- It needs HTTPS (or localhost), because browsers require that for offline sites.

## Settings

Everything here starts off, so the site looks and works like Anki until someone changes it.
Choices are kept in the collection's own settings, so they sync to the person's other devices.

- **Review heatmap** and **Denkard leaderboard**, under the deck list.
- **Look:** a background colour or picture, a button colour, and the size of cards. The picture
  stays on the device it was chosen on and is never uploaded. It can be kept off the review page.
  Note types with a background of their own keep it.

## Heatmap

A year of reviews by day, cards due on coming days, streaks and averages.
Point at a day or tap it to read its numbers. It's shown without a connection too.

## Denkard leaderboard

[Denkard Games](https://denkard.ca/games) is a study competition at the University of Toronto.
People who turn it on connect by typing a code on denkard.ca. From then on the server sends:

- the time of each review, never anything from the cards
- how many cards are due
- once, the hours studied before connecting, with how many reviews and minutes each had

**Points while reviewing**, a second setting, adds a line to the review page with the time run,
today's points and the rank. The page estimates them from denkard.ca's published rules and the last
numbers it sent, without sending anything more, so it works offline too.

denkard.ca works out the points and ignores reviews it already has, so this can be used together
with the Denkard Games add-on. The connection's token is kept in the person's folder in `/data`.
Turning the leaderboard off, or logging out on the last device, disconnects it and deletes the
token. Set `DENKARD_URL=` (empty) to remove the leaderboard for everyone.

## Doesn't work yet

Adding sounds, text colours, making image occlusion notes, pictures loaded
from other websites, custom scheduling code and add-ons.

## Good to know

- Reviews and changes sync 20 seconds after the last one, after 20 of them, or when the person goes
  back to the deck list. If the sync server is down they wait on disk.
- If another device forces a one-way sync, reviews still waiting here are lost, and the
  person is told how many.
- While anyone is logged in, `/data` holds a readable copy of their collection and a sync
  key. Logging out on their last device deletes the copy. **Leave `/data` out of backups.**
- To delete someone's account, have them log out first, or delete their folder in
  `/data/collections` (its name is the SHA-256 of the username).
- Card code runs in a sealed frame. It can't read the login, call the site or reach other
  websites. The editor is sealed too, and card code doesn't run there at all.

## Install

You need Docker, a running Anki sync server, and an HTTPS address for the reviewer.

1. Build the image from this folder: `docker build -t anki-review:local .`
2. Create the data folder. It must be readable only by the user the container runs as:

       mkdir anki-review-data
       chown 1000:1000 anki-review-data
       chmod 700 anki-review-data

3. Add the block in `compose.example.yml` to your compose file, change the marked lines and
   run `docker compose up -d`.
4. Check it: `curl http://127.0.0.1:8090/health` should print `ok`.
5. Point your HTTPS proxy at port 8090. Logging in works only at `PUBLIC_URL`.

The proxy must set `X-Client-IP` itself (Caddy: `header_up X-Client-IP {remote_host}`).
Without it, everyone shares one limit of 20 wrong passwords. `X-Forwarded-For` doesn't work
as `IP_HEADER`, because waitress removes it.

After changing the code, or `ANKI_VERSION` in the `Dockerfile` when Anki updates, build
again and recreate the container (`docker compose up -d --force-recreate anki-review`).

## Test

    pip install anki flask waitress requests
    ANKI_WEB=/path/to/_aqt/data/web python tests/test_e2e.py

## License

GNU AGPL v3 or later, like Anki. If other people use your copy, they must be able to get
its source: put it in a public repository and set `SOURCE_URL`.
