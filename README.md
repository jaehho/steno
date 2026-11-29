# steno

Listens to your calls, keeps the other side's words on screen when you drift,
and turns each meeting into notes and todos worth reading a week later.

It starts itself. When an app opens the microphone — Zoom, Discord, Slack, a
browser tab on Meet — it begins recording; when the mic is released it stops,
transcribes your side, writes a summary, and pulls out what you agreed to do.
You are not expected to press anything during a meeting, because you won't.
Its notification offers **Don't record**, which stops and deletes it. Where the law wants everyone on a call to agree first, it keeps a call only if you say so: see [Where everyone must agree](#where-everyone-must-agree).

Steno runs with **no window open** — it has to, since a meeting rarely begins
with you opening a meeting app. The window is a view onto a listener that is
already running. Closing it puts it away; quitting stops the listening, and says
so.

Built for Linux with pipewire-pulse. The window is GTK4 and libadwaita.

## Install

On Arch, from the AUR:

```sh
paru -S steno-git
```

Steno only notices a meeting while it is running, and it does not start itself
at login until you ask: turn on **Start at login** in the window's menu (or
`steno autostart on`). Hyprland, sway and niri don't run autostart entries
unless the session was started through systemd (uwsm); there, start
`steno gui --background` from the compositor's config instead.

From a checkout, which is how steno runs on the author's machine:

```sh
make install       # `steno` on PATH and a launcher entry, both in ~/.local; builds .venv if missing
make hypr          # start listening with the Hyprland session
make waybar        # recording indicator in the bar (backs up your config)
```

`make hypr` adds one `hl.exec_cmd` line to `hyprland.lua`, because Hyprland does
not read `~/.config/autostart`; on a desktop that does, `make autostart` (the
same as the menu toggle) is the portable equivalent. Both are idempotent, back up what they touch, and have an
`un` twin.

`make install` needs no sudo and installs no package: the launcher, `scripts/steno-live` with this checkout's path written in, runs the checkout's `.venv/bin/steno`, so `git pull` is the update (`make venv` again after a dependency change). `STENO_SRC` points it at another tree with a `.venv` of its own, a worktree say (`STENO_SRC=~/src/steno-wip steno`), and `scripts/steno-live` run where it is runs the checkout it sits in. The app says which tree it runs from: one `steno.src` line in `~/.local/state/steno/steno.log` at every start, and `live-src.json` beside it (tree, branch, commit, PID, start time), so a worktree left running after a try can be found before it records a meeting. `make uninstall` removes the launcher, the entry and the icon and leaves your config, sessions and notes. `make package` builds the Arch package locally without installing it.

Note that `uv tool install` does **not** work: it builds an isolated venv, and the window needs the system `python-gobject`, which such a venv can never see. `make venv` builds one that can — on `/usr/bin/python` explicitly, since `--system-site-packages` shares the site-packages of whichever interpreter uv picks and uv left alone picks its own. uv also deletes a venv whose `pyvenv.cfg` records another Python version than the one it runs, as happens when pacman takes Python from 3.14.8 to 3.14.9, and builds a new one on its own Python without the system packages: numpy, which `clean-echo` needs, is gone, and so are the files under a running steno. Short of `UV_NO_SYNC`, which stops syncing altogether, no uv setting prevents it (#41). But uv compares only as many parts of that version as `pyvenv.cfg` records, so `make venv` ends by cutting it to major.minor (`3.14`) with `scripts/steno-venv-check`. After that no `uv run`, from `make` or not, rebuilds the venv after a patch upgrade; a new minor version still does. Every `make` target that calls `uv run` runs the same check first. It cuts a full version that a venv built before this still records, and it refuses a venv on another minor version, one `make venv` did not build, or none at all, saying to run `make venv` and leaving the venv as it is. So `make test` in a fresh clone or worktree asks for `make venv` first, where uv used to build a venv without the system packages. Moving the checkout is `make venv && make install`; nothing else refers to it by path.

Then set it up once:

```sh
steno init         # writes ~/.config/steno/.env
```

Put a `DEEPGRAM_API_KEY` in that file. Summaries and questions go to Claude
Sonnet at high effort through headless Claude Code (`claude -p`), on your Claude
subscription: install Claude Code and log in. Steno asks for `sonnet`, Claude
Code's name for its newest Sonnet, so a new model arrives with a Claude Code
update and an old one's retirement breaks nothing; each summary records the
exact model that wrote it (`summary_model` in `meta.json`). An
`ANTHROPIC_API_KEY` in the environment is never passed on, so a call cannot be
billed to the API by accident. `STENO_PROVIDER=openrouter` sends one OpenAI-style chat-completions
request to OpenRouter instead, with its key in `~/.config/openrouter.env`
(`OPENROUTER_API_KEY`), and `STENO_PROVIDER=mimo` to MiMo with
`~/.config/mimo.env`; `STENO_MODEL`, `STENO_EFFORT`, `STENO_BASE_URL` and
`STENO_API_KEY` override the model, effort, endpoint and key (the template
`steno init` writes lists them). `STENO_ASK_MODEL` does the same for the Ask box alone and
wins over the model picked in the window (below); summaries keep
`STENO_MODEL`. `STENO_NO_ASST=1` (any non-empty value, `0` included)
stops Steno running `asst`, the task app your action items are filed in, so
a scratch run cannot touch your real lists. Optionally write
`~/.config/steno/brief.md` — a short, curated page about who you are and what
you work on, used to resolve names and jargon that speech recognition mangles.
`steno brief --new` drafts one with Claude Code.

## Use

Day to day there is nothing to run. Open the window from rofi, or click the bar.

```
steno                      the window (same as `steno gui`)
steno gui --background     listen with no window (what autostart runs)
steno listen --shadow      listen with no GTK at all; log what it would record, record nothing (#46)
steno listen --compare     each meeting as the window's listener and the shadow saw it (#46)
steno autostart [on|off]   start listening at login, for this user; --shadow: the shadow too
steno show [NAME]          raise the window or open a meeting, starting it if needed
steno toggle               start or stop recording (starts the listener if it is down)
steno pause 45m            stop detecting for a while; --off to resume
steno quit                 stop the listener
steno bar                  waybar JSON on stdout, one line per change
steno summarize [NAME]     (re)summarize a session; --all to catch up
steno summarize --uncited  redo the summaries that have no citations (lists, prices, --yes)
steno export [NAME] [-o F] print or save a meeting as markdown
steno realign [NAME]       re-time an old session against its audio (costs a pass)
steno debrief [FILE]       record yourself recounting a meeting you just left (Enter
                           stops), or import a voice memo; transcribed on this machine
steno delete [NAME]        move a meeting to the trash
steno erase NAME           remove a deleted meeting from every copy, its server's
                           trash bin included, for consent withdrawn (--dry-run
                           first; --restic for the backups)
steno archive NAME...      put meetings away: kept whole, left out of every --all,
                           their open to-dos closed
steno unarchive NAME...    bring them back, to-dos reopened
steno project-notes [NAME]  copy a meeting into its project's notes/meetings
steno project-notes --all   ... every meeting filed under a project (--dry-run first)
steno project-notes --remove NAME...  take a meeting's pages out again
steno todos                what you owe, across every meeting not put away
steno todos --all          ... and the ones you ticked
steno review [NAME]        a meeting's open to-dos; --mine N... files them,
                           --not-mine N... gives them away (a room's wait for it)
steno todos --waiting      what others promised you, and the day to ask
steno status               pause state, archived and unsummarized sessions
steno watch                print apps as they open the mic
steno brief [--new]        show or scaffold the standing context
```

In the window, the sidebar says what Steno is doing (listening, recording,
paused) and lists every meeting. A meeting in progress sits at the top under
**Now** and opens by itself: the far side's transcript, your notes, and a box to
ask Claude about what's being said. A past meeting is one page — its summary,
to-dos, your notes, a question box, and the full transcript, where **clicking
any line plays that moment back**. A meeting that never got its summary says so
and has a **Summarize now** button. A meeting's to-dos sit in two groups: **For
you**, which also holds any item nobody has claimed, and **Waiting on them**,
what someone else promised. Only the first is counted, in the page's "N to do"
and in the sidebar's "N to-dos open", which lists what you still owe across
every meeting; a row opens its meeting. Once asst has a list called
**Waiting** (`asst list new Waiting`, not linked to GitHub), what someone else
promised goes there too, never to the inbox or a project's list. Its title
there starts "Waiting on them: ", so in Today or on the phone it does not read
as yours; the row here keeps its own words. It is due at 9am on the day to
ask, so asst's reminder rings: two working days after the day they gave, or a
working week after the meeting when they gave none. Ticking it, here, in asst
or on the phone, marks it received. A re-summarize that gives a filed row to the other
side moves its task to match. `steno todos --waiting` lists those promises and
when to ask; `--file` puts the ones from meetings summarized before the list
existed into it, undated where the day to ask has passed, so they wait in the
list rather than pile into Overdue, and `--dry-run` prints the asst commands
that would run, and runs none. A summary that lands while asst does not answer
files none of theirs either, and says so: the app in
`~/.local/state/steno/steno.log`, a `steno` command such as `summarize` on
the terminal; `--file` files them later, and itself says when asst did not answer rather
than that there is no Waiting list. A task reaches asst with the date the meeting gave it, if it gave one, worked out
from the day of the meeting, and a note that says which meeting it came from. asst's **Open
meeting** opens it, and so does `steno show NAME`. A date you change in asst
stays changed; Steno sends it only once. The model's action
items are the weakest part, so each to-do row has a menu (right-click, or
the `Menu` key): **Edit** the wording, **Remove** a wrong one, and, when asst
holds the task, **Open in asst** (the list name beside the row does the same)
and **Move to list**. On the row that has the focus a letter does each, as in
LazyVim's file explorer: `r` edit, `d` remove, `o` open, `m` move, and `a` adds
a to-do. **Add a to-do** at the end of your group files one the model missed
under the meeting's project list. Edit and Remove reach
asst too (`asst edit`, `asst rm`); a row that never reached asst stays here.
A title changed in asst comes back to the row. A
re-summarize words every row as the model does, yours included, here and in
asst, and **Summarize again** warns first when you have reworded one. It can
also bring back a row you removed, since the model says it again. The ⋯ menu acts on
the meeting you are looking at: summarize it again, re-time it against its
audio, join it with the meeting before, drop the audio but keep the words,
copy or save the meeting as markdown, put it away (Archive, below), or
delete it. Right-clicking a meeting in the list (or `Menu` /
`Shift+F10` on it) opens that meeting and shows the same menu. Deleting goes
to your desktop trash, all of it together, recoverable from there.

If a crash mid-call (the meeting app dies, or you re-join from another
client) left one conversation as two meetings, open the later half and choose
**Join with the meeting before this…**. The earlier folder keeps its name and
holds both transcripts and both recordings on one timeline; the later folder
goes to the trash; the summary is written again so its citations match.

The Ask box answers with the model named under it, the summary's model until
you choose another. Click the name for the choices, a row for each model: the
summary's model, tagged *default*, then the provider's presets (on Claude Code
`opus`, `fable` and `haiku`, each the newest of its kind) and the models it
lists at its `/models` endpoint. The *default* row follows the summary's model:
choose it and the Ask box changes with it when `STENO_MODEL` or the provider's
default does. Any other row pins that model: it answers every question until
you choose again, whatever the default becomes. A model no row offers is set
with `STENO_ASK_MODEL`. The list is fetched once per run, the first time the
menu is opened and off the window's thread; if the provider will not give it,
the presets are all there is and nothing says why. Speech models (`tts`, `asr`)
are left out of it. The choice is kept in `gui.json` under
`$XDG_STATE_HOME/steno` (`~/.local/state/steno`) and applies from the next
question; summaries do not change. `STENO_ASK_MODEL` overrides it, and the menu
then says that instead of offering a choice that would be ignored. Each answer
says under it which model gave it (*answered by …*), so a surprising one can be
explained; a question already on its way keeps the model it was sent with. A
question that got no answer (an id the provider does not know, say) goes back
into the box and the message names the model, so you can pick another and press
Enter. An answer that stops partway keeps the text that came and says *Cut off*
under it, not *answered by …*.

A summary says where each point was said. The model ends every bullet with
the transcript lines that support it; Steno checks those against the
transcript and keeps them in `summary.md` as a hidden comment at the end of
the line, `<!--cite 201-221,460-->`. The numbers are seconds into the meeting,
the ones the transcript's time column shows, so `steno realign` does not
strand them. GitHub and Obsidian show nothing; `steno export`, Copy meeting and
Save meeting write it as `[03:21, 07:40]`, which matches the stamps in the
transcript section. A bullet nothing supports gets none. A meeting summarized
before this has none until it is summarized again: **Summarize again** in the
⋯ menu (or in the menu of its row in the list), which asks first and says
what it costs, about a cent; `steno summarize NAME --force` for one; or
`steno summarize --uncited`, which lists every summary without citations and
what redoing them costs, and does it when you add `--yes`. The old summary
stays on the page, with a note by its heading, until the new one replaces it,
and stays for good if the model fails. Summarizing again keeps what is yours:
your notes, the meeting's project, and your ticks. The model is shown the
meeting's action items as they stand and told to keep their wording where the
transcript still supports them, so the same promise stays the same row. A
to-do the new summary words differently anyway (say "Send usage figures to
Alice by Friday" for "Send the usage figures by Friday") stays the same row,
with its tick and its task in asst, when the two read alike and differ only
in small words ("the", "to") or in a name, day or number one of them adds.
Any other word swapped (the "final" draft for the "first", the team for the
client) makes it a new one, so a new promise never arrives already ticked.

In the window a point that has citations ends in a small underlined number,
the count of places it was said. Click it (or press `Enter` on it) and the
lines it came from are marked in the transcript, the page scrolls to the first
of them unless it is already in view, and a bar above the player lists the
places: when, who, the first words, and `+2 more lines` for a stretch. The
arrows in the bar step from one place to the next, and a row plays the
recording from there. With the audio gone, or while a meeting is being
recorded, it scrolls and says why it does not play. The words of a to-do that
cites work the same way (its box still ticks). `Esc`, the bar's close button,
or clicking the point again puts the marks out; so does opening another
meeting. Points with no number are plain text you can select, and a summary
with no citations says so beside its heading, with a link to summarize it
again.

A voice with a learned name (`speakers.json`, written when the meeting is
summarized) is called by it on the meeting page, in the bar of places, and in
what the Ask box sends the model; any other far-side voice is "Them". While a
meeting is being recorded there are no names yet. The search box reads the
title, project, speakers' names, summary, notes, to-dos, the spoken words and
the date, written any of the usual ways ("oct 12", "10/12", "10/12/26",
"2026-10-12", "weds", "tue oct 12th"), but not the time of a line or the
folder name. A date counts after the words, so "may" in a line still finds the
line.

A meeting in a room is recorded by pressing Record (`steno toggle`) with no
call app open. When nothing was said on the far side, steno treats it as a
room and keeps the recording on the laptop: the page says so and offers
Transcribe and summarize…, which first asks whether everyone who spoke agreed
to be recorded and to have it sent to Deepgram and the model. Then the
microphone's pass asks Deepgram for voices (free on a file) and the page tags
them "Voice 1", "Voice 2" rather than "You"; one voice alone is a voice memo,
whose lines and to-dos are yours as on a call. A voice is named by a
first-person introduction ("I'm Ana"; in a room "This is Ana" is usually
someone introducing Ana, so it names nobody), or by the summary, with a name
someone was expected by: the calendar event at that hour (`STENO_CALENDAR_DIR`,
folders of `.ics` files joined with `:`), names learned in earlier meetings of
the same project, and your own (`STENO_USER_NAME`), which makes that voice
"You". Every to-do of a room summary waits under "Whose are these?" with Mine
and Not mine (in the row's menu too, keys y and t), and none goes to asst until
you say it is yours: a voice taken for yours would put a colleague's promise in
your task list, and yours taken for someone else's would lose it. `"room":
true` or `false` in `meta.json` overrides the guess, for a hybrid meeting say,
followed by `steno realign` and `steno summarize --force`.
A hit in the title, date or project is highlighted in the meeting's row, which
spells its date out for a date hit; a hit anywhere else is named instead (`in
speaker`, `in transcript`, and so on).
Searching for a person opens their first line, and `n` steps through the rest.

A word written `key:value` filters the meetings instead of being searched for, and every filter must hold: `project:lab` (any part of the project's name), `speaker:priya` (anyone who said a line, by learned name, or `You` and `Them`), `after:10/1` and `before:oct`, `has:todo` (an open to-do of yours, as the row counts them), and `in:transcript`, which looks for the rest of the search only there (or in `title`, `project`, `speaker`, `summary`, `notes`, `to-dos` or `date`; two `in:` look in both). A `!` in front turns one filter around: `!project:lab`, `!has:todo`. A value runs to the next space, so a date goes in figures or as one word, read as a date search reads it. `after:` and `before:` include the day or the month they name, so `after:oct before:oct` is all of October. A date with no year is the one nearest today, except that `after:` never takes one in a month still to come: in November `after:11/1 before:11/30` is this month and `before:dec` this December, in January `after:12/1` means last December, and a `before:` more than half a year back needs its year (`before:2/1/26`). Each filter turns teal in the box, as a date does, unless nothing matched; a word with a colon that is not a filter (`foo:bar`, `after:soon`) is not teal and is searched as text. The rest is still one phrase: `budget project:lab after:10/1` lists the lab meetings since October 1 that say "budget" and opens the first at that line, and filters alone list the meetings that pass and open the first at the top.

A meeting that no longer matters can be put away instead of deleted.
**Archive** in the ⋯ menu (or in the menu of its row in the list) sets
`archived` in its `meta.json`, so the audio and the words stay as they
were, and closes its open to-dos (below). It asks nothing: the toast that
says so has an **Undo**. The meeting leaves the list and the search, and
the page moves to the next meeting, or to an empty page that says how many
are put away. While any meeting is, the last row of the list reads
**Archived (3)**; it shows them again, dimmed and in a section of their
own, and hides them on the next press. That is for this window only, a
window opens without them. With a search typed the number counts the
archived meetings that match it, so a search leaves nothing out, it only
asks. A meeting opened from there (or from the to-do list, or from a
notification) is a page like any other, with **Unarchive** in its menu
where Archive was. The meeting being recorded cannot be archived: its item
is greyed out.

`steno archive NAME...` does the same from a terminal, and an open window
follows when it is raised. Every command that goes through all meetings
then leaves it out (`steno summarize --all` and `--uncited`,
`steno realign --all`, `steno clean-echo --all`) and says how many it left;
a command given the meeting's name (`export`, `summarize NAME`, `delete`)
still reaches it. The meeting count and the cost under the list still
include it, and `STENO_KEEP_AUDIO_DAYS` treats it like any other.
`steno status` counts the archived ones, and `steno unarchive NAME...`
brings them back.

**Its open to-dos are closed.** A meeting put away is one you are done
with, so what it still held open is not counted in the page's "N to do" or
the list's "N to-dos open", is not in that list, and is not in
`steno todos`, which says how many meetings it left out. Archiving takes
the meeting's open tasks out of asst (`asst rm`; for a list tied to a
GitHub repo asst closes the issue as not planned) and marks those rows
`dropped` in `todos.json`, keeping their words and their asst source (a
row keeps its task id only until asst has let the task go). The
toast says what happened: "Archived “Sync”. Removed 3 open tasks from
asst." `steno archive` prints the same. A to-do you had ticked is left
alone, and so is its finished task. The asst calls run after the meeting
has left the list, so a slow asst never holds the page. The page of a
meeting put away still shows its to-dos, greyed, with a line saying they
were closed. **Unarchive**, `steno unarchive` and the toast's Undo open
them again and file yours in asst once more. That is by their source, so a
task asst still holds is found and not doubled; one it had removed comes
back as a new task (a new issue, on a list tied to a repo). If asst cannot
be reached or refuses a task, the archive still happens, the toast and
`steno archive` (which exits 1) say how many tasks are still open there,
and those rows stay open; `steno archive NAME` again retries them. So
does a removal cut short (the process killed, a Ctrl-C): a closed row that
still names its task is what is left to take out, and **Delete** takes
that task out too. Quitting the window waits for a removal in progress. A
to-do that never reached asst is closed here alone, so a meeting needs no
asst to be put away. Archiving does not rewrite the pages the meeting has
in a project (below).

**Retrying asst.** Unarchive reopens what archiving closed and files it;
it never takes a task out of asst, so it does not retry a removal asst
refused. Archiving again does, and in the window that is Unarchive and then
Archive (the toast and the meeting's page say so; the page also names the
`steno archive` command, which needs only the one step). The other way
round, when asst would not take a task Unarchive reopened (it is open here
only, and the toast and `steno unarchive` say so), unarchiving again does
nothing, since there is nothing left to reopen: archive it and unarchive it
once more.

A meeting put away before to-dos were closed with it keeps its open
to-dos, and their tasks in asst: nothing closes them on its own, since
that takes tasks out of asst. Its page says "Some are still open".
`steno archive NAME` closes them (it says "already archived" first), as
does Unarchive and then Archive in the window.

A meeting about one of your projects is also kept in that project, as
pages of its own; see Project notes, below.

The layout follows the window. A past meeting's transcript has its own panel, so
an item you click stays in view with the line it came from. On a wide window it
sits under the summary, with to-dos, notes and asking in a column to the right.
At half the screen the meeting list hides, opening on the meeting, and the
transcript sits beside the summary. When the window is narrow it opens on the
list, and the transcript sits under the rest of the meeting. With the list hidden,
`Ctrl+F` shows just the search box above the meeting, `Esc` puts it away, and the
back arrow brings the list back.

`Ctrl+G` ask · `/` or `Ctrl+F` search, `Enter` to go to the match, `n`/`N` next or
previous match in the transcript (`Ctrl+N`/`Ctrl+P` while still typing), `Esc`
clears · `Up`/`Down` in the search box next or previous meeting with a match ·
`Ctrl+R` record · `Ctrl+Space` play ·
`Space` pause or resume audio already playing, unless you are typing ·
`Ctrl+` `+`/`-`/`0` transcript size · `Ctrl+W` close (keeps listening) · `Ctrl+Q`
quit (asks first, then stops listening) · `Ctrl+?` all of these

## Project notes

A meeting that is about one of your projects is kept in it too, so that
whoever opens the project, you or an agent working in it, finds the meetings
it had. There is nothing to turn on: once a meeting has a project, Steno
writes this inside it.

```
<project>/notes/meetings/
    README.md                          the meetings, newest first
    2026-10-06-1612-rcnn-toolbox.md    summary, to-dos, your notes
    .gitignore                         `*`, made with the folder
```

The transcript is not there. It is other people's speech word for word, and a
project gets pushed, synced and read by agents, so it stays in Steno (#43):
`steno export NAME` prints a meeting with it, and each page says so. A
transcript page an earlier Steno wrote beside a summary is taken away the next
time its meeting is written: `steno project-notes --all` does that now, and
`steno project-notes NAME` does it for an archived meeting, which `--all`
leaves out.

The project is the one the summary picked from `~/projects` (or
`STENO_PROJECTS_DIR`); **Set project...** in the ⋯ menu changes it, and
**Rename...** there edits the title in place, which also renames the pages; a
name you gave stays when the meeting is summarized again. Each page
opens with a front matter block (title, date, time, length, project, the
session it came from) and a line saying Steno generated it. The summary page
is what `steno export` makes without the words: the summary with its
citations written as `[03:21, 07:40]`, your to-dos as a checklist in the
state they are in now, your notes, and a line saying where the transcript is
(`steno show` and `steno export` with the session's name). A
to-do closed because the meeting was put away is not on the checklist as an
empty box: it follows it under *Closed when the meeting was put away*, as it
does in `steno export`. `README.md` is the index, a
line per meeting (date, title, length, open to-dos) under a note on what the
folder is, for an agent that lands in it.

**When.** A page is written when the summary lands, when you set the project
(the old project's pages are taken out), and a minute after the last change
to a meeting that is already there: a tick, a saved note, a tick made on your
phone, a re-timing. The wait is so that typing a note does not rewrite a file
every few seconds; opening another meeting, or quitting, writes what is
waiting at once. A tick or an edit never puts a meeting into a project that
was not there already. `steno summarize` and `steno realign` do the same
from a terminal. A meeting you delete is taken out of its project first;
one you archive stays there. If the pages cannot be taken out (the folder is
not writable, say), the meeting is not deleted, because the summary would
stay behind with nothing to say where it is: the window shows why, `steno
delete` prints it and exits 1, and deleting again after the fix goes through.
**Show in project notes** in the ⋯ menu opens the folder, for a meeting that
has pages in one.

**What it keeps to.**

- It stays in the project, with one exception (the vault, below). The project
  has to be a plain directory directly
  under the projects directory, and Steno never makes one; it makes
  `notes/meetings/` (and `notes/`, if there is none). A `notes` or `meetings`
  that is a link leading out of the project is refused, not followed.
- It touches only its own files. A file in that folder without the
  generated-by line is yours: it is never overwritten or removed, only named
  (in the toast, in the command's output, in the log). Delete that line from a
  page to take it over; Steno leaves it alone from then on. A page that keeps
  the line is Steno's and is rewritten when the meeting changes, so edit
  nothing there, and an edit that comes back from another device is lost the
  same way.
- It writes only what changed. A page is compared byte for byte and written
  when it differs, whole: to a hidden temporary file in the same folder, then
  renamed over the old one. Writing the same meeting twice leaves every
  modification time alone, and nobody reads half a page.
- It runs no git, and sends nothing anywhere: no network, no model. The pages
  are made from files Steno already has.

**Git.** The summaries are drawn from other people's speech, and project
repositories get pushed. So the folder is made with a `.gitignore` of `*`, which ignores the
meetings and itself: git sees nothing in the folder, and `git status` stays
clean. Steno stages and commits nothing. To keep the meetings in the
repository, delete the `.gitignore`; Steno writes it once, with the folder,
and does not write it back. (An earlier Steno also wrote `!.gitignore`
there, which left the folder showing in `git status` as untracked, and a
later one gave the transcripts as the reason. Either file is rewritten,
once, the next time Steno writes in the folder; a `.gitignore` you have
changed is left as it is.)

If `notes/meetings` already holds files of yours when Steno first writes in
it, a `*` would hide them from git too, and `git add` would refuse the next one
you write there. So that folder gets no `.gitignore`: your files stay
visible, and the summary pages and the index show up as new files for you to
commit or ignore. (A `.gitignore` of `*.transcript.md` an earlier Steno left
there goes with the folder when it empties.)

**A synced folder.** The `.gitignore` is for git alone; a sync tool does not
read it. If the project's `notes/` is synced (an Obsidian vault with a sync
plugin, a Nextcloud or Syncthing folder), the summaries go with it to every
device and server it syncs to, and a vault lists and searches them with the
rest. The transcripts are not there to carry. Steno cannot tell, and does not look.
To keep them out, use the sync tool's own ignore setting for
`notes/meetings`, or turn project notes off. Steno does what it can to be a
quiet neighbour in such a folder: a sync sees one new page per meeting, and
an update only when a tick or a note really changes a page. A tool that
uploads hidden files may see the temporary file come and go.

**The vault.** The same pages are shown in an Obsidian vault at
`~/Obsidian/<project>/meetings` (set `STENO_OBSIDIAN_DIR` for another
vault). Where a symlink can make that path the folder the pages are already
in, one is written once and the two are one folder — the way
`~/Obsidian/lab` points at `lab/notes` and its `meetings` is the project's.
A vault that has a real folder of its own at that path keeps it: the pages
are written there as well, and a run names both destinations. A file or a
link of yours in the way is left as it is and named, as everywhere else. A
vault root that is not there is not one: nothing is made and nothing is
said. The pages follow `STENO_PROJECT_NOTES` like the project copy; the
`.gitignore` stays with the project, where git is.

**The switch.** `STENO_PROJECT_NOTES=0` in `~/.config/steno/.env` turns all
of it off: the window, `steno summarize` and `steno realign` write nothing,
and `steno project-notes` refuses unless given `--force`. Unset or empty is
on, and anything but a plain yes (`1`, `true`, `yes`, `on`) reads as off, so
a typo fails towards writing nothing. It does not take back what is already
written; `steno project-notes --remove` does, and works with the switch off.

**Meetings from before.** They are not copied until you ask. `steno
project-notes --all --dry-run` lists every file it would create, update or
take away, and writes none; read it, then run `steno project-notes --all`:

```
$ steno project-notes --all --dry-run
20261012-100000  Weekly sync  [rcnn]
  create  rcnn/notes/meetings/.gitignore
  create  rcnn/notes/meetings/2026-10-12-1000-weekly-sync.md
  create  rcnn/notes/meetings/README.md
20261006-161200  RCNN Toolbox  [rcnn]
  create  rcnn/notes/meetings/2026-10-06-1612-rcnn-toolbox.md
dry run, nothing written: 2 meetings looked at, 0 already up to date; 4 to create
```

`steno project-notes` alone does the newest meeting, `NAME` one, `--project P`
only those filed under P. `--all` leaves the archived meetings out, as the other
commands that go through everything do, and also takes pages away from a
meeting that has since left its project. A file Steno would not touch is
listed as `skip`, with why. `steno project-notes --remove NAME...` takes
meetings' pages back out (also with `--dry-run`), and the folder with them if
nothing else is in it. None of this needs the app running.

**For an agent.** Steno never edits a project's own files, so no project
needs a line about the folder. The pointer is global: one line in your own
agent instructions (`~/.claude/CLAUDE.md`, for Claude Code) covers every
project:

```
- Meetings steno recorded about a project are in its `notes/meetings/` (generated, read-only; start at `README.md` there).
```

The line is true of a project on the machine that recorded its meetings; a
clone elsewhere has none, since they were never committed. An agent that
reads the pages sends what it reads to its own provider; that is what they
are for. The model that writes a summary is not shown them (see What it
records, below), so a summary is not written from another meeting's pages,
nor sends them on.

## The bar

Steno puts an icon in the system tray (any StatusNotifierItem host: waybar's
`tray`, KDE, XFCE, GNOME with the AppIndicator extension). Click opens the
window, middle-click starts or stops recording, and the right-click menu has
the rest, pause included. The icon changes while recording.

On waybar the custom module below says more (it counts the recording up), so
`STENO_TRAY=0` in `~/.config/steno/.env` turns the tray icon off.

`make waybar` inserts a `custom/steno` module into `~/.config/waybar/`, backing
up both files first and styling it from your own palette. Left-click opens the
window, right-click starts or stops recording, middle-click pauses for an hour.
`make unwaybar` removes it again.

The indicator is not decoration: with the window usually closed, it is where you
find out that something is being recorded.

Other programs read the same line: `steno bar --once` prints it once and exits. `contract/bar.jsonl` holds that line for each state, and `contract/consumers.json` says who reads which fields: `class`, and `manual`, which is true only while recording a meeting you started yourself. `tests/test_contract.py` holds steno to both.

## What it records, and what leaves the machine

Both sides of every detected call are recorded to
`~/.local/share/steno/sessions/<timestamp>/`, as `you.wav` and `them.wav`.

The far side is transcribed live, because reading back what *they* just said is
the point. Your own microphone is **recorded but never streamed** — it is
transcribed in one pass when the meeting ends, which is cheaper and more
accurate than streaming it.

`STENO_ASR=local` does the batch passes on this machine instead: your side
after a call, and `steno realign`. A debrief is always done here, and so is
its `steno realign`, unless `STENO_ASR` says otherwise. It runs
faster-whisper `large-v3-turbo` (`STENO_LOCAL_MODEL`) from the Hugging Face
cache and never downloads it. On a laptop, four CPU threads do four to ten
minutes of audio a minute (a 3-minute debrief takes about 40 s, loading the
model included), and an RTX 4050 about sixty. `make venv` installs the CPU
version (the `local` extra); `make venv EXTRAS=local-gpu` adds CUDA 12's
cuBLAS and cuDNN for the GPU (a 1.4 GB download, 2.1 GB installed), beside a
system CUDA 13. `STENO_LOCAL_DEVICE` is `auto`
(the GPU when it can, else the CPU), `cpu` or `cuda`; `STENO_LOCAL_LANGUAGE`
is `en`, or empty to let Whisper guess. The far side of a call is still
streamed to Deepgram, since it is shown as it is said. `meta.json` records
which engine wrote a meeting's words (`asr`).

A debrief (`steno debrief`) is a session with only your voice in it: you
talk through a meeting held in a room, at the door, instead of recording the
room. Nobody else is recorded, so there is no one else's consent to get, and
the summary is told that the promises you report from others are theirs.
Enter, Ctrl+C or SIGTERM stops the recording, and so does the 15-minute
limit (`--max`). If the transcription fails, the recording is kept and
`steno realign NAME` retries it here. The summary goes to the model host
you configured, like any other.

Audio leaves the machine only to Deepgram, and transcript text only to the
model host you configured (Anthropic through Claude Code by default; see above) for the
summary and for questions you ask. Emails, phone numbers and the like are
scrubbed from the transcript on the way out. When a meeting is about one of the
projects in `~/projects` (`STENO_PROJECTS_DIR`), the summary may read that
directory, read-only, to get names and files right; so whatever it reads is
sent too. It can read nothing outside that directory, and nothing in a
project's `notes/meetings`, where Steno keeps its copies of earlier
meetings (the folder it leads to, if `notes` or `meetings` is a link to
another folder in the project). Nothing is uploaded or shared on the tool's
own initiative.

Every Deepgram request sends `mip_opt_out=true`, so Deepgram keeps the audio and transcript only while it processes them instead of keeping them to train its models (its default). It also sends `redact_usage=true`: Deepgram's usage log keeps each request's address for 90 days whatever the opt-out, and the keyterms in it are the names from your brief, so the log stores `[REDACTED]` in their place. `STENO_DEEPGRAM_HOST=api.eu.deepgram.com` in `~/.config/steno/.env` keeps the processing in the EU as well.

Project notes (above) add local files and nothing else: no upload, no
network, no model call, no git. The transcript is not among them; it stays
in Steno. The summary is, without the scrubbing above (that is for what is
sent to the model host, not for what is kept or exported). Whatever reads
that folder reads it: an editor, a backup, a sync client, an agent you run in
the project, which sends what it reads to its own provider. Steno keeps the
summaries out of git with a `.gitignore` in a folder it made; it cannot keep
them out of a sync (an Obsidian vault, say), which carries them to every
device it syncs to.
`STENO_PROJECT_NOTES=0` turns the copies off.

It records other people automatically. That is a deliberate choice, and getting
their consent is yours to handle — a notification with a Stop button appears
every time recording starts, and `steno pause`, the bar's middle click, and the
header's pause menu all exist to make stopping easy rather than an afterthought.
A room has no call app to tell anyone they are being recorded, so ask first;
steno then keeps a room's recording on the laptop until you say everyone
agreed. Kept means three things. The live view never streams the microphone
of a recording started by hand until its far side speaks, so a room shows
nothing live. Sync leaves it alone. And the empty `.steno-kept` file in its
folder keeps it out of a backup that honours it (restic:
`--exclude-if-present .steno-kept`); a backup that does not will carry it off
the laptop. A call is never kept, even one whose microphone pass failed.

### Where everyone must agree

In Portugal, recording another person's words that were not meant for the public is a crime without their consent, even when they were said to you, and so is using such a recording, however lawfully it was made (Código Penal art. 199(1); up to a year in prison or a fine). A detected call is recorded from its first second either way, so the start of a meeting is never lost to a question. `STENO_CONSENT=auto` in `~/.config/steno/.env` keeps it unless you press **Don't record**, as above. `STENO_CONSENT=ask` turns the notification into **Recording: keep it?**: **Keep** keeps the call when it ends, and if nobody presses it, the recording is deleted when the app lets go of the microphone. **Don't record** deletes it at once in both modes, outright rather than to the trash, and before anything is synced. The far side of a call is streamed to Deepgram live, and your side too while the window is open, so a deleted call has still been heard there (with the opt-out above, not kept).

Unset, Steno asks when the machine's time zone is in `Europe/` and keeps anywhere else. It reads the zone at each call, so `timedatectl set-timezone` changes it without a restart. `steno toggle` still starts a recording that only you end, and it is always kept. Under `ask` the first seconds are recorded before anyone has agreed; deleting them does not change that they were made, so where that matters, say you are recording as the call starts and press **Keep** only after everyone has agreed.

Meetings recorded before v0.7 place their lines in the audio by inference,
accurate to a second or two. `steno realign` re-times one against its own audio
and re-transcribes the far side in a single pass, which is both exact and
usually more accurate than the live stream was; it prints the cost first and
keeps the old transcript beside the new one. Newer recordings need none of this.

**A main store on a server.** Set `STENO_SYNC_REMOTE` in `~/.config/steno/.env` to an rclone remote and folder (`nextcloud:Steno/sessions`) and that folder becomes the main store for your meetings, audio and transcripts included and unencrypted. This device keeps a full copy and reads, records and edits only that, so Steno works the same with the server down or the laptop offline; `steno sync` brings the two in step, both ways, and the app runs it a minute after it starts and every ten minutes after. `steno sync --dry-run` lists what it would do and `steno status` shows how the last round ended. Unset, nothing is sent and nothing here applies.

A file changed on one side is copied to the other. A file changed on both sides takes the server's version, and yours is kept beside it as `summary.md.conflict-<host>-<time>` on this device only, listed by `steno status`; delete it when you have settled which to keep. A file missing on one side is restored from the other, never deleted. Audio is written once: audio you record goes up, audio from another device comes down for meetings in the last `STENO_SYNC_AUDIO_DAYS` days (30; 0 is text only), and `steno fetch NAME` downloads one meeting's audio whatever its age. Audio trimmed here (`STENO_KEEP_AUDIO_DAYS`, or deleting a meeting's audio) stays on the server and is not downloaded again.

Deleting a meeting here moves the server's copy to `.trash/` beside the sessions, and a meeting moved there from another device goes to this device's trash; nothing is removed outright. A round that would trash more than a few meetings at once, or that finds the server folder empty, is held back until you run `steno sync --allow-deletes`. A meeting being recorded, written to in the last five minutes, or a room kept on this laptop until you say everyone agreed, is left alone both ways, `meta.json` goes up last so a reader can take its presence to mean the meeting is complete, and a server meeting without it is not downloaded yet. Whoever can read that folder can read your meetings; the project-notes warning about synced folders applies to it too. A meeting that arrives from another device has no project-notes pages here until you run `steno project-notes` for it. (Decisions: issues #37 and #39.)

**Erasing.** Deleting keeps a way back on purpose. When someone who was recorded says no, or takes back a yes, choose **Erase everywhere…** in the meeting's menu (or delete it and run `steno erase NAME`). It removes the meeting for good from this device and its trash, from its project's notes, from the server's folder and `.trash/`, and from the server's own trash bin: a Nextcloud keeps every file removed over WebDAV there, with its old versions, and by default empties the bin only when space runs short, so steno removes the meeting's folders and project pages from it through Nextcloud's trash bin address, logged in as the rclone remote is. With the backups chosen (`--restic`), every restic snapshot is rewritten without the meeting and its project pages and the repository is pruned with `--max-unused 0`, because a default prune leaves a meeting's transcript behind in a partly used pack; that repacks every partly used pack, which on a large repository can move gigabytes, so run `steno erase NAME --dry-run --restic` first to see restic's own figure. restic's settings come from the shell, else from the systemd user unit that runs your backups (`STENO_RESTIC_UNIT`, `restic-backup.service` by default). Copies steno cannot see stay where they are: another device's replica until its next sync, a page synced by another tool (an Obsidian vault's sync) until that tool deletes it and you erase again, an export, older versions of the project's `meetings/README.md` index, which lists the title, and whatever Deepgram or the model host kept.

An hour of meeting is roughly 200 MB of audio. Set
`STENO_KEEP_AUDIO_DAYS=30` in your `.env` to drop the WAVs after a month and
keep the text; it is off by default, and it will never touch a session whose
transcript or summary is missing.

## The listener without the window (#46)

The window is going away (#45), and the listener that replaces it runs first as a shadow beside today's: `steno listen --shadow` detects meetings with the same engine code and makes the same decisions, but records nothing, publishes nothing to the bar, sends no notification and leaves every meeting alone. It writes down what it would have done, in `~/.local/state/steno/shadow.log` (each microphone stream as it opens and closes, each recording it would start, keep or delete, each notice it would send) and in `shadow.jsonl` beside it, which also holds each change in what the window's listener says it is doing. One shadow runs at a time. Plain `steno listen`, the listener that records, refuses to start until step 2 gives it a notification with Stop and Don't record.

`steno autostart on --shadow` starts it at login beside the window's listener (an entry in `~/.config/autostart`; on Hyprland, a `steno listen --shadow` line in the compositor's config instead, as for the window). `steno autostart off --shadow` stops only the shadow; `steno autostart off` stops both. Until this step is merged the installed steno has no `steno listen`, so run `steno autostart on --shadow` and `steno listen --compare` from the build under test (`STENO_SRC=<its tree> steno ...`): the entry, and the line it tells a Hyprland session to add, then carry `env STENO_SRC=<that tree>`. Once it is merged, turn it on again from the installed steno.

After a meeting, `steno listen --compare` lists each meeting either listener recorded, with both recordings side by side: start, end, length, and kept or deleted. **agree** means the same app, a start and an end within 10 s of each other, and the same end. **partial** means a part could not be compared: a recording started by hand, a meeting that began before the shadow started or while the window's listener was not running, or one the window ended before the shadow, or (under `STENO_CONSENT=ask`) kept where the shadow would delete it. The shadow hears no buttons, and the trace cannot tell a press from a window that decided otherwise, so for those last two the reason names the button that would explain it (Stop, Don't record or Keep) and says the two disagree if you pressed nothing. Press nothing on the meeting you compare them on: then such a partial is a disagreement. **differ** is a disagreement, with the reason; `--compare` then exits 1. The shadow takes the same detection flags as `steno gui` (`--allow`, `--start-hold`, ...); give it the ones the window's listener runs with, if any. Each step of #46 waits until the one before it is confirmed, and this one is done when the two agree on a real meeting.

## Tuning detection

If a meeting app isn't recognized, find out what it calls itself:

```sh
steno watch      # then start a call
steno --allow zoom,chromium,my-app
steno --any-app  # anything that opens the mic counts
```

`--start-hold` (default 20s) is how long the mic must stay open before it counts
as a meeting — it exists so push-to-talk and notification blips don't trigger
one. `--end-grace` (default 90s) keeps a single session across a mid-call
reconnect.

## Layout

- **engine** — `detect.py` (who's holding the mic), `audio.py`, `transcribe.py`
  (Deepgram, streaming and batch), `summarize.py`, `citations.py` (the
  markers above), `notes.py`, `projectnotes.py` (a meeting's pages in its
  project), `retention.py`, `playback.py`, `session.py` (the lifecycle that
  drives them). No GUI dependency, so `make test` runs headless.
- **`listener.py`** — `steno listen`: the engine on its own asyncio loop with
  no window, and its shadow mode (#46). `notices.py` is what either listener
  tells the person; `shadow.py` is the shadow's trace and its comparison with
  the window's listener (`--compare`).
- **`gui/`** — GTK4. `app.py` is the long-running listener and owns the engine;
  `window.py` is a view it can live without. `bridge.py` is the only place the
  engine's asyncio loop and GTK's main loop meet; everything crossing back goes
  through `GLib.idle_add`. `sidebar.py`, `meeting.py` and `live.py` are the three
  surfaces; `summary.py` is the summary's rows and the bar of places; `words.py`
  is what they say, testable headlessly; `rewrite.py` waits for a pause
  before it rewrites a meeting's project pages. `player.py` is GStreamer, for playback.
- **`events.py`** — what the engine says. The engine never touches a widget.
- **`state.py` / `control.py`** — what the bar reads, and how a click reaches
  the running app (its own D-Bus actions; no socket, no pidfile).
- **`zone.py`** — follows `timedatectl set-timezone` without a restart: on timedated's signal on the system bus it calls `time.tzset()`, so new folders and transcript lines take the new zone, and the window draws its days again.

`make help` lists everything. `PRODUCT.md` says what this is for and what it
refuses to be.
