# Apple Reminders bridge

Optional sync between the Reminders account and Apple Reminders, so tasks
also appear in Reminders on iPhone, iPad and Mac.

The Light Phone tool itself cannot do this part. It is an Android app, and
Apple Reminders is only reachable through EventKit on macOS and iOS. This
bridge follows the same shape as the Hermes Agent Apple Reminders skill: a
small program runs on a Mac, drives Apple Reminders through the
[`remindctl`](https://github.com/steipete/remindctl) CLI, and iCloud carries
the changes to your other Apple devices. Instead of talking to the phone
directly, the bridge reuses the sync channel the app already has, the shared
Firestore database behind phone and reminders-web sync:

```
phone / web  <->  Firestore  <->  this bridge  <->  remindctl  <->  Apple Reminders  <->  iCloud
```

Nothing syncs to Apple unless you run this bridge on a Mac signed in to both
the same Reminders account and iCloud. The phone tool keeps working fully
offline without it.

## Requirements

* A Mac with macOS 14 or later, signed in to iCloud with Reminders enabled.
* `remindctl`: `brew install steipete/tap/remindctl`
* Reminders permission for your terminal: run `remindctl authorize`, or
  allow the terminal app under System Settings > Privacy & Security >
  Reminders, then check with `remindctl status`.
* The same account you sign in with on the phone (Settings > Account) or at
  reminders-web. The bridge signs in to Firebase Auth as that account, the
  same way the phone does.

## Quick start

```sh
export REMINDERS_EMAIL="you@example.com"
export REMINDERS_PASSWORD="..."        # never pass passwords as command arguments

# First pass: read-only. Prints every change it would make.
python3 apple_reminders_bridge.py --dry-run

# Real sync (one pass, then exit).
python3 apple_reminders_bridge.py

# Keep syncing in the foreground, one pass every 5 minutes.
python3 apple_reminders_bridge.py --interval 300
```

Python 3.9 or newer is enough. The script uses only the standard library.

Read the dry-run output before the first real pass. A first pass imports
every Apple list and reminder into the phone account and creates an Apple
list for every phone list. If you only want some lists in both places, pass
`--apple-list Work` (repeatable) to restrict the sync to those titles;
anything outside the filter is left completely alone on both sides.

For unattended passes, point cron or launchd at the script with the
environment variables set. With launchd, a minimal plist runs the script
every 15 minutes:

```xml
<key>StartInterval</key>
<integer>900</integer>
<key>ProgramArguments</key>
<array>
  <string>/usr/bin/python3</string>
  <string>/path/to/reminders-tool/apple-reminders-bridge/apple_reminders_bridge.py</string>
</array>
```

## Options

| Option | Meaning |
| --- | --- |
| `--dry-run` | Print planned changes, write nothing on either side. |
| `--direction both\|push\|pull` | `both` syncs each way (default). `push` only writes phone changes to Apple. `pull` only writes Apple changes to the phone. Deletions follow the same rule. |
| `--apple-list TITLE` | Only sync lists with this title, on both sides. Repeatable. |
| `--interval SECONDS` | Loop forever, one pass per interval. Default 0: pass once and exit. |
| `--state PATH` | State file location. Default: `~/.local/state/reminders-tool-apple-bridge/state.json` (or `$XDG_STATE_HOME`). |
| `--email`, `--password-env` | Account email (`$REMINDERS_EMAIL`) and the name of the env var holding the password (`$REMINDERS_PASSWORD`). With no env var set and an interactive terminal, the password is prompted for. |
| `--firebase-api-key` | Override the Firebase API key. Default is the Android-app key committed in the phone tool, sent with its package headers. A web key works too and needs no Android headers. |
| `--remindctl PATH` | Path to the remindctl binary if it is not on `PATH`. |

## How pairing and conflicts work

The bridge keeps a small state file recording which phone list/task is
paired with which Apple list/reminder. A pair can also be recovered three
other ways, in this order: the `appleReminderId` field the bridge writes
onto the synced phone task, the state file, then a marker line the bridge
appends to the Apple reminder notes (`reminders-tool-task-id: <id>`).
Losing the state file therefore does not duplicate tasks; the next pass
relies on the field and the marker instead.

Conflicts inside a pair are last write wins, matching the phone to web sync
in `SyncLogic.kt`: the phone `updatedAt` timestamp is compared with the
Apple `lastModifiedDate`, and the newer side wins. A tie goes to the phone.
If both sides already have the same title, list, due date/time, recurrence,
completion state and subtask checklist, the pair is left alone regardless
of timestamps, so a pass that changes nothing writes nothing.

Deletions propagate in the `both` direction. Deleting a task on the phone
deletes the Apple reminder on the next pass. Deleting an Apple reminder
tombstones the phone task, which then syncs to every other device as a
deletion. One safety note: the bridge reads a complete export (completed
reminders included) before planning, and if that export fails the pass
aborts without writing. Still, run `--dry-run` for the first pass against a
real account.

## Field mapping

| Phone task | Apple reminder |
| --- | --- |
| Title | Title |
| List | List with the same title (created on the Apple side when missing) |
| Date, plus time when set | Due date/time. Date only means an all-day reminder. Timed reminders get the usual EventKit alarm at the due time from remindctl. |
| Recurrence interval and unit (day, week, month, year) | `--repeat` rule such as `every 2 weeks`; `biweekly` shows up as every 2 weeks |
| Completed, completed-at | Completed state and completion date |
| Subtasks | Checklist lines at the end of the Apple notes (`- [ ] text`). They are display-only in Apple and are not imported back as subtasks; phone subtasks are kept as they are when Apple wins a conflict. |
| Created-at, updated-at | Creation and last-modified dates; updated-at also decides conflicts |
| Order | Not synced to Apple (EventKit has no ordering for this). Reminders imported from Apple are appended at the end of their phone list. |
| (no phone field) | Priority, URL, alarm nudges, location triggers and notes text stay Apple-only. Notes you type in Apple sit above the bridge checklist block and are preserved when the bridge edits that reminder, but the phone has no notes field to show them in. |

Lists follow the same pairing rules by state entry, then by exact title
match. Renaming a list on either side propagates: if only one side changed
since the last pass, that rename wins; if both sides changed, or there is
no recorded history, the phone list name wins (`--direction pull` reverses
that). List deletions deliberately do not propagate to Apple, since
deleting an Apple list would delete its reminders, and a list deleted on
the phone is not resurrected from its Apple counterpart either.

Recurring tasks completed on both sides can spawn a next occurrence on
each side (the phone spawns one itself, and EventKit may advance the Apple
recurrence). If you see a duplicate next occurrence after completing a
shared recurring reminder, delete the extra one in either app and the next
pass will tidy the pairing.

## Security notes

The password is read from the environment or a hidden prompt, never from
command arguments, and is only sent to Firebase Authentication over HTTPS.
ID tokens live in memory for the life of the process. The state file
contains pairings and timestamps only, no credentials, and is written with
owner-only permissions. The Firebase API key defaults to the one already
committed in the Android app; it identifies the project rather than
guarding the data, and Firestore rules plus Auth do the guarding.

## Tests

The planner, the remindctl argument building, the Firestore codec and full
sync passes against in-memory fakes are covered without a Mac or network:

```sh
python3 -m unittest discover -s apple-reminders-bridge -v
```

## Troubleshooting

`remindctl: command not found` means the Homebrew install is missing or not
on `PATH`; install it or pass `--remindctl`. A permission error from
`remindctl status` means the terminal running the bridge needs Reminders
access (see Requirements). If the CLI reports a corrupt state file it
refuses to overwrite it: fix or delete the file and rerun; pairings are
rebuilt from the synced link field and the notes markers. When in doubt,
`--dry-run` shows exactly what a pass would do on both sides.
