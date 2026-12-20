#!/usr/bin/env python3
"""Sync Reminders (Light Phone tool) with Apple Reminders via remindctl.

Why this exists: the Light Phone tool is an Android app and Apple Reminders
only lives behind EventKit on macOS/iOS, so the phone can never talk to Apple
Reminders directly. Hermes solves the same problem on a Mac with the
`remindctl` CLI (https://github.com/steipete/remindctl), whose changes reach
every Apple device through iCloud. This bridge runs on that Mac and reuses
the sync channel the app already has: the shared Firestore database behind
phone <-> reminders-web sync. Flow per pass:

    phone/web <-> Firestore <-> this bridge <-> remindctl <-> Apple Reminders <-> iCloud

One pass (the default) reads both sides, plans the differences, applies them,
and saves a small state file recording which phone task/list is paired with
which Apple reminder/list. Run it by hand, from cron/launchd, or with
--interval to loop.

Conflicts inside a linked pair are last-write-wins on timestamps (phone
`updatedAt` vs Apple `lastModifiedDate`), the same rule SyncLogic.kt uses for
phone <-> web. Ties go to the phone side. See README.md in this folder for
the full mapping and the things that deliberately do not sync (notes text,
priority, subtasks as real subtasks, list deletions).

Python 3.9+, standard library only. No dependencies to install.
"""

import argparse
import copy
import getpass
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

# Same public project identifiers the Android app commits in
# tool/src/main/kotlin/com/zacksimpson/reminders/data/FirebaseConfig.kt.
# A Firebase API key identifies the project; Firestore rules and Auth guard
# the data. The bundled key is Android-restricted, so requests made with it
# also send the package/cert headers AuthClient.kt sends. Override with
# --firebase-api-key / REMINDERS_FIREBASE_API_KEY (e.g. a web key) to opt out.
FIREBASE_PROJECT_ID = "reminders-web-zs2026"
FIREBASE_API_KEY = "AIzaSyCBdNrZWgQ4LjaekiqxxRlNM9JYojEXq0o"
ANDROID_PACKAGE = "com.zacksimpson.reminders"
ANDROID_CERT_SHA1 = "B822D481499EE5C3CC7DB90AEEC2945D8F230715"
FIREBASE_APP_ID = "1:1055613872869:web:5d1911c7d04e6819e5020c"

MARKER_PREFIX = "reminders-tool-task-id: "
STATE_VERSION = 1


class BridgeError(Exception):
    """A user-actionable failure (bad credentials, remindctl missing, ...)."""


# ── Firestore typed-Value codec (port of data/FirestoreValue.kt) ────────────

def encode_value(value):
    if value is None:
        return {"nullValue": None}
    if isinstance(value, bool):  # before int: bool is an int subclass
        return {"booleanValue": value}
    if isinstance(value, int):
        return {"integerValue": str(value)}
    if isinstance(value, float):
        return {"doubleValue": value}
    if isinstance(value, str):
        return {"stringValue": value}
    if isinstance(value, list):
        return {"arrayValue": {"values": [encode_value(v) for v in value]}}
    if isinstance(value, dict):
        return {"mapValue": {"fields": encode_fields(value)}}
    raise BridgeError("unsupported value for Firestore: %r" % (value,))


def encode_fields(fields):
    return {k: encode_value(v) for k, v in fields.items()}


def decode_value(value):
    if "stringValue" in value:
        return value["stringValue"]
    if "booleanValue" in value:
        return bool(value["booleanValue"])
    if "integerValue" in value:
        return int(value["integerValue"])
    if "doubleValue" in value:
        return float(value["doubleValue"])
    if "arrayValue" in value:
        items = (value["arrayValue"] or {}).get("values") or []
        return [decode_value(v) for v in items]
    if "mapValue" in value:
        return decode_fields((value["mapValue"] or {}).get("fields") or {})
    return None  # nullValue or an unknown variant


def decode_fields(fields):
    return {k: decode_value(v) for k, v in fields.items()}


# ── dates ────────────────────────────────────────────────────────────────────

def parse_iso_ms(raw):
    """ISO-8601 string (or epoch number) -> epoch milliseconds, or None."""
    if raw is None:
        return None
    if isinstance(raw, (int, float)):
        return int(raw * 1000) if raw < 10_000_000_000 else int(raw)
    text = str(raw).strip()
    if not text:
        return None
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return int(dt.timestamp() * 1000)


def _parse_iso_dt(raw):
    if not isinstance(raw, str):
        return None
    try:
        dt = datetime.fromisoformat(raw.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone()


def split_due(item):
    """Apple due fields -> (date 'YYYY-MM-DD'|None, time 'HH:MM'|None) in local time."""
    raw = item.get("_due_raw")
    if raw is None:
        return None, None
    if isinstance(raw, (int, float)):
        dt = datetime.fromtimestamp(
            raw / 1000 if raw >= 10_000_000_000 else raw, tz=timezone.utc
        ).astimezone()
    else:
        dt = _parse_iso_dt(raw)
        if dt is None:
            return None, None
    all_day = item.get("due_all_day")
    if all_day is None:
        # Older remindctl output has no all-day flag; a midnight due is how an
        # all-day reminder shows up there.
        all_day = (dt.hour, dt.minute, dt.second) == (0, 0, 0)
    return dt.date().isoformat(), (None if all_day else dt.strftime("%H:%M"))


def remindctl_due_value(task):
    """Phone task date/time -> the --due string remindctl accepts."""
    if not task.get("date"):
        return None
    if task.get("time"):
        return "%s %s" % (task["date"], task["time"])
    return task["date"]


# ── notes marker and subtask checklist ──────────────────────────────────────
# Phone tasks have no notes field, so Apple notes carry two managed lines at
# the end: one checklist line per subtask, then the marker line naming the
# phone task id. That marker is a second way to re-link a pair if the local
# state file or the synced appleReminderId field is lost. Any notes text the
# user typed in Apple Reminders sits above the managed block and is preserved
# across bridge edits; it cannot be shown on the phone (no notes field).

_CHECKLIST_RE = re.compile(r"^- \[( |x|X)\] (.*)$")


def parse_marker(notes):
    if not notes:
        return None
    for line in str(notes).splitlines():
        line = line.strip()
        if line.startswith(MARKER_PREFIX):
            return line[len(MARKER_PREFIX):].strip() or None
    return None


def _managed_block(notes):
    """Split notes into (user text, managed checklist [(done, title)], marker id).

    The managed block is the marker line plus the checklist lines directly
    above it. Checklist-looking lines elsewhere are the user's own text.
    """
    if not notes:
        return "", [], None
    lines = str(notes).splitlines()
    marker_idx = None
    marker_id = None
    for i, line in enumerate(lines):
        stripped = line.strip()
        if stripped.startswith(MARKER_PREFIX):
            marker_idx = i
            marker_id = stripped[len(MARKER_PREFIX):].strip() or None
    if marker_idx is None:
        return str(notes).strip(), [], None
    start = marker_idx
    checklist = []
    while start > 0:
        m = _CHECKLIST_RE.match(lines[start - 1].strip())
        if not m:
            break
        checklist.append((m.group(1).lower() == "x", m.group(2)))
        start -= 1
    checklist.reverse()
    user = "\n".join(lines[:start]).strip()
    return user, checklist, marker_id


def build_notes(task, existing_notes=None):
    user, _, _ = _managed_block(existing_notes or "")
    lines = []
    if user:
        lines.append(user)
    for sub in task.get("subtasks") or []:
        if sub.get("deleted"):
            continue
        lines.append("- [%s] %s" % ("x" if sub.get("completed") else " ", sub.get("title", "")))
    lines.append(MARKER_PREFIX + task["id"])
    return "\n".join(lines)


# ── recurrence ───────────────────────────────────────────────────────────────

_UNIT_SINGULAR = {"day": "day", "days": "day", "week": "week", "weeks": "week",
                  "month": "month", "months": "month", "year": "year", "years": "year"}
_FREQ_UNIT = {"daily": "day", "weekly": "week", "monthly": "month", "yearly": "year", "biweekly": "week"}
_REPEAT_RE = re.compile(r"every\s+(\d+)\s+(days?|weeks?|months?|years?)", re.IGNORECASE)


def recurrence_from_phone(rec):
    if not rec:
        return None
    return (int(rec.get("interval", 1)), _UNIT_SINGULAR.get(str(rec.get("unit", "")).lower()))


def recurrence_from_apple(raw):
    """recurrenceRule dict or display string -> (interval, singular unit)|None."""
    if not raw:
        return None
    if isinstance(raw, str):
        text = raw.strip().lower()
        if text in _FREQ_UNIT:
            return (2, "week") if text == "biweekly" else (1, _FREQ_UNIT[text])
        m = _REPEAT_RE.search(text)
        if m:
            return (int(m.group(1)), _UNIT_SINGULAR[m.group(2).lower()])
        return None
    if isinstance(raw, dict):
        freq = str(raw.get("frequency") or raw.get("freq") or "").lower()
        interval = int(raw.get("interval") or 1)
        if freq == "biweekly":
            return (2, "week")
        unit = _FREQ_UNIT.get(freq) or _UNIT_SINGULAR.get(freq)
        return (interval, unit) if unit else None
    return None


def remindctl_repeat_value(task):
    rec = recurrence_from_phone(task.get("recurrence"))
    if not rec or not rec[1]:
        return None
    interval, unit = rec
    return "every %d %s" % (interval, unit if interval == 1 else unit + "s")


# ── remindctl JSON parsing (tolerant across remindctl versions) ─────────────

def _first(d, *keys):
    for k in keys:
        if k in d and d[k] is not None:
            return d[k]
    return None


def _as_list(raw, *dict_keys):
    if isinstance(raw, list):
        return raw
    if isinstance(raw, dict):
        for k in dict_keys:
            if isinstance(raw.get(k), list):
                return raw[k]
        return [raw] if _first(raw, "id", "identifier", "title") is not None else []
    return []


def normalize_item(raw):
    if not isinstance(raw, dict):
        return None
    item_id = _first(raw, "id", "identifier", "reminderId")
    if item_id is None:
        return None
    completed = _first(raw, "isCompleted", "completed", "done")
    if completed is None and str(raw.get("status", "")).lower() == "completed":
        completed = True
    due_raw = _first(raw, "dueDate", "due", "dueDateTime")
    item = {
        "id": str(item_id),
        "title": str(_first(raw, "title", "name") or ""),
        "notes": _first(raw, "notes", "note"),
        "url": _first(raw, "url", "URL"),
        "completed": bool(completed),
        "completion_ms": parse_iso_ms(_first(raw, "completionDate", "completedAt")),
        "creation_ms": parse_iso_ms(_first(raw, "creationDate", "createdAt", "created")),
        "modified_ms": parse_iso_ms(_first(raw, "lastModifiedDate", "modifiedAt", "modified", "lastModified")),
        "priority": str(_first(raw, "priority") or "none").lower(),
        "due_all_day": _first(raw, "dueDateIsAllDay", "isAllDay", "allDay"),
        "recurrence": recurrence_from_apple(_first(raw, "recurrenceRule", "recurrence", "repeat")),
        "list_id": _first(raw, "listID", "listId", "list_id", "calendarID"),
        "list_name": _first(raw, "listName", "list", "listTitle", "calendar", "calendarName"),
        "_due_raw": due_raw,
    }
    date, time_ = split_due(item)
    item["due_date"], item["due_time"] = date, time_
    if item["list_id"] is not None:
        item["list_id"] = str(item["list_id"])
    if item["list_name"] is not None:
        item["list_name"] = str(item["list_name"])
    return item


def parse_remindctl_items(raw):
    items = []
    for entry in _as_list(raw, "reminders", "items", "results", "data"):
        item = normalize_item(entry)
        if item is not None:
            items.append(item)
    return items


def parse_remindctl_lists(raw):
    lists = []
    for entry in _as_list(raw, "lists", "items", "results", "data"):
        if isinstance(entry, str):
            lists.append({"id": None, "title": entry})
            continue
        if not isinstance(entry, dict):
            continue
        title = _first(entry, "title", "name")
        if title is None:
            continue
        lid = _first(entry, "id", "listID", "listId")
        lists.append({"id": str(lid) if lid is not None else None, "title": str(title)})
    return lists


# ── comparable content (is the pair already in sync?) ───────────────────────

def _checklist_of_task(task):
    return tuple(
        (bool(s.get("completed")), s.get("title", ""))
        for s in (task.get("subtasks") or [])
        if not s.get("deleted")
    )


def _phone_content(task, apple_list_title):
    return (
        task.get("title", ""),
        apple_list_title,
        task.get("date"),
        task.get("time"),
        recurrence_from_phone(task.get("recurrence")),
        bool(task.get("completed")),
        _checklist_of_task(task),
    )


def _apple_content(item):
    _, checklist, _ = _managed_block(item.get("notes") or "")
    return (
        item.get("title", ""),
        item.get("list_name"),
        item.get("due_date"),
        item.get("due_time"),
        item.get("recurrence"),
        bool(item.get("completed")),
        tuple(checklist),
    )


def _apple_wins_doc(base, item, phone_list_id, order, now_ms):
    """Phone task doc rewritten from Apple content (Apple side won the pair)."""
    doc = dict(base) if base else {}
    doc.update({
        "id": base["id"] if base else item["id"],  # caller replaces id for imports
        "title": item["title"],
        "listId": phone_list_id,
        "date": item["due_date"],
        "time": item["due_time"],
        "recurrence": ({"interval": item["recurrence"][0], "unit": item["recurrence"][1]}
                       if item["recurrence"] else None),
        "completed": item["completed"],
        "completedAt": item["completion_ms"],
        "order": order,
        "deleted": False,
        "appleReminderId": item["id"],
    })
    if not base:
        doc["subtasks"] = []
        doc["createdAt"] = item["creation_ms"] or now_ms
    else:
        doc.setdefault("subtasks", [])
        doc.setdefault("createdAt", now_ms)
    doc["updatedAt"] = item["modified_ms"] if item["modified_ms"] is not None else now_ms
    return doc


# ── planning ─────────────────────────────────────────────────────────────────

def build_plan(phone_lists, phone_tasks, apple_lists, apple_items, state, *,
               now_ms, new_id, direction="both", default_list_id=None):
    """Pure diff of both sides -> (actions, links).

    links: {"lists": {phoneListId: appleListId}, "tasks": {phoneTaskId: appleId}}
    holding every pairing the planner believes in after this pass, used to
    rebuild the state file once the actions have been applied. Direction
    "pull" never writes to Apple, "push" never writes content to the phone
    (writing the appleReminderId bookkeeping field is allowed in both).
    """
    if direction not in ("both", "push", "pull"):
        raise BridgeError("unknown direction: %r" % (direction,))
    push = direction in ("both", "push")   # phone -> Apple writes allowed
    pull = direction in ("both", "pull")   # Apple -> phone writes allowed

    actions = []
    state_lists = (state or {}).get("lists") or {}
    state_tasks = (state or {}).get("tasks") or {}

    phone_lists_by_id = {l["id"]: l for l in phone_lists}
    apple_lists_by_id = {l["id"]: l for l in apple_lists if l.get("id") is not None}
    phone_lists_by_title = {}
    for l in phone_lists:
        phone_lists_by_title.setdefault(str(l.get("title", "")).lower(), l)
    apple_lists_by_title = {}
    for l in apple_lists:
        apple_lists_by_title.setdefault(str(l.get("title", "")).lower(), l)

    # Resolve fallback list for tasks pointing at a missing/deleted list
    # (the phone reassigns tasks when a list is deleted, so this is just a
    # safety net for data that arrived from reminders-web mid-flight).
    fallback_list_id = None
    if default_list_id and default_list_id in phone_lists_by_id \
            and not phone_lists_by_id[default_list_id].get("deleted"):
        fallback_list_id = default_list_id
    for l in phone_lists:
        if not l.get("deleted"):
            fallback_list_id = fallback_list_id or l["id"]

    def effective_list_id(task):
        lid = task.get("listId")
        if lid in phone_lists_by_id and not phone_lists_by_id[lid].get("deleted"):
            return lid
        return fallback_list_id or lid

    # ── lists ──
    list_link = {}          # phoneListId -> appleListId
    apple_list_link = {}    # appleListId -> phoneListId
    pending_phone_lists = {}  # phoneListId -> doc created by this plan

    def claim_list(phone_id, apple_id):
        list_link[phone_id] = apple_id
        if apple_id is not None:
            apple_list_link[apple_id] = phone_id

    live_phone_lists = [l for l in phone_lists if not l.get("deleted")]
    for phone_list in live_phone_lists:
        pid = phone_list["id"]
        paired = state_lists.get(pid) or {}
        apple = None
        if paired.get("appleListId") in apple_lists_by_id:
            apple = apple_lists_by_id[paired["appleListId"]]
        if apple is None:
            apple = apple_lists_by_title.get(str(phone_list.get("title", "")).lower())
        if apple is not None and apple.get("id") in apple_list_link:
            apple = None  # already claimed by another phone list
        if apple is None:
            if push:
                actions.append({"kind": "create_apple_list", "phone_list_id": pid,
                                "title": phone_list.get("title", "")})
            continue
        claim_list(pid, apple.get("id"))
        if apple.get("title") != phone_list.get("title"):
            st = paired  # titles recorded at last sync, if any
            phone_changed = bool(st) and st.get("phoneTitle") != phone_list.get("title")
            apple_changed = bool(st) and st.get("appleTitle") != apple.get("title")
            apple_wins = (direction == "pull") or (apple_changed and not phone_changed)
            if apple_wins and pull:
                doc = dict(phone_list)
                doc["title"] = apple.get("title")
                doc["updatedAt"] = now_ms
                actions.append({"kind": "upsert_phone_list", "list": doc})
            elif push:
                actions.append({"kind": "rename_apple_list", "apple_list_id": apple.get("id"),
                                "from_title": apple.get("title"), "to_title": phone_list.get("title")})

    max_order = max([l.get("order", 0) for l in live_phone_lists], default=-1)
    # Apple lists paired (in state) with a phone list that has since been
    # deleted stay deleted: list deletions do not propagate to Apple, but
    # they must not resurrect the list on the phone either.
    state_paired_apple_list_ids = {
        (paired or {}).get("appleListId") for paired in state_lists.values()}
    deleted_phone_titles = {
        str(l.get("title", "")).lower() for l in phone_lists if l.get("deleted")}
    for apple_list in apple_lists:
        aid = apple_list.get("id")
        if aid is not None and aid in apple_list_link:
            continue
        if aid is not None and aid in state_paired_apple_list_ids:
            continue
        if str(apple_list.get("title", "")).lower() in deleted_phone_titles:
            continue
        by_title = phone_lists_by_title.get(str(apple_list.get("title", "")).lower())
        if by_title is not None and not by_title.get("deleted"):
            continue  # matched above by title, or claimed under a different id form
        if not pull:
            continue
        max_order += 1
        doc = {
            "id": new_id(), "title": apple_list.get("title", ""),
            "createdAt": now_ms, "order": max_order, "updatedAt": now_ms,
            "deleted": False, "taskOrder": None,
        }
        pending_phone_lists[doc["id"]] = doc
        claim_list(doc["id"], aid)
        actions.append({"kind": "upsert_phone_list", "list": doc})

    def phone_list_title(phone_list_id):
        doc = pending_phone_lists.get(phone_list_id) or phone_lists_by_id.get(phone_list_id)
        return doc.get("title") if doc else None

    def phone_list_id_for_apple(item):
        aid = item.get("list_id")
        if aid is not None and aid in apple_list_link:
            return apple_list_link[aid]
        name = str(item.get("list_name") or "").lower()
        if name in apple_lists_by_title:
            matched = apple_lists_by_title[name]
            if matched.get("id") in apple_list_link:
                return apple_list_link[matched["id"]]
        if name in phone_lists_by_title:
            return phone_lists_by_title[name]["id"]
        return fallback_list_id

    # ── task linking: synced field, then state file, then notes marker ──
    apple_by_id = {i["id"]: i for i in apple_items}
    phone_by_id = {t["id"]: t for t in phone_tasks}
    task_link = {}
    apple_task_link = {}

    def claim_task(phone_id, apple_id):
        task_link[phone_id] = apple_id
        apple_task_link[apple_id] = phone_id

    for task in phone_tasks:  # 1. appleReminderId field written by the bridge
        aid = task.get("appleReminderId")
        if aid and aid in apple_by_id and aid not in apple_task_link and task["id"] not in task_link:
            claim_task(task["id"], aid)
    for phone_id, paired in state_tasks.items():  # 2. bridge state file
        aid = (paired or {}).get("appleId")
        if phone_id in phone_by_id and aid in apple_by_id \
                and phone_id not in task_link and aid not in apple_task_link:
            claim_task(phone_id, aid)
    for item in apple_items:  # 3. notes marker (rebuild after state loss)
        pid = parse_marker(item.get("notes") or "")
        if pid in phone_by_id and pid not in task_link and item["id"] not in apple_task_link:
            claim_task(pid, item["id"])

    # Links remembered from the synced field or the state file even when the
    # Apple item itself is absent from this export. That absence, from a
    # complete export (completed items included), means the item was deleted
    # in Apple Reminders; the per-task loop below tombstones or recreates
    # accordingly instead of treating the phone task as never-linked.
    known_apple_id = {}
    for task in phone_tasks:
        if task.get("appleReminderId"):
            known_apple_id[task["id"]] = task["appleReminderId"]
    for phone_id, paired in state_tasks.items():
        if phone_id in phone_by_id and (paired or {}).get("appleId"):
            known_apple_id.setdefault(phone_id, paired["appleId"])

    # Order slots for tasks imported from Apple: append after the phone max.
    list_max_order = {}
    for t in phone_tasks:
        if not t.get("deleted"):
            key = effective_list_id(t)
            list_max_order[key] = max(list_max_order.get(key, -1), t.get("order", 0))

    def next_order(list_id):
        list_max_order[list_id] = list_max_order.get(list_id, -1) + 1
        return list_max_order[list_id]

    # ── phone tasks ──
    for task in phone_tasks:
        pid = task["id"]
        aid = task_link.get(pid)
        apple = apple_by_id.get(aid) if aid else None

        if task.get("deleted"):
            if apple is not None and push:
                actions.append({"kind": "delete_apple_task", "apple_id": aid, "phone_task_id": pid})
            continue

        list_id = effective_list_id(task)
        title_for_apple = phone_list_title(list_id)

        if apple is None:
            known_aid = known_apple_id.get(pid)
            if known_aid is not None:
                # The link is remembered but the Apple item is gone from a
                # full export: it was deleted in Apple Reminders.
                if pull:
                    doc = dict(task)
                    doc["deleted"] = True
                    doc["updatedAt"] = now_ms
                    actions.append({"kind": "upsert_phone_task", "task": doc})
                    task_link[pid] = known_aid  # keep the pairing for state rebuild
                elif push:
                    actions.append({"kind": "create_apple_task", "task": task,
                                    "list_title": title_for_apple})
            elif push:
                actions.append({"kind": "create_apple_task", "task": task,
                                "list_title": title_for_apple})
            continue

        # Linked pair: nothing to do if the content already matches.
        if _phone_content(task, title_for_apple) == _apple_content(apple):
            if task.get("appleReminderId") != aid:
                doc = dict(task)
                doc["appleReminderId"] = aid  # bookkeeping only, no updatedAt bump
                actions.append({"kind": "upsert_phone_task", "task": doc})
            continue

        apple_modified = apple["modified_ms"] or 0
        phone_newer = (task.get("updatedAt") or 0) >= apple_modified
        if direction == "pull":
            phone_newer = False
        elif direction == "push":
            phone_newer = True

        if phone_newer and push:
            actions.append({"kind": "edit_apple_task", "apple_id": aid, "task": task,
                            "list_title": title_for_apple,
                            "existing_notes": apple.get("notes")})
        elif not phone_newer and pull:
            doc = _apple_wins_doc(task, apple, list_id, task.get("order", 0), now_ms)
            actions.append({"kind": "upsert_phone_task", "task": doc})
        elif push and not pull:
            actions.append({"kind": "edit_apple_task", "apple_id": aid, "task": task,
                            "list_title": title_for_apple,
                            "existing_notes": apple.get("notes")})
        # else: direction forbids the winning write (pull + phone newer, or
        # push + apple newer). The pair stays divergent on purpose until a
        # both-direction pass; state rebuild below keeps the link either way.

    # ── Apple items with no phone counterpart: import ──
    for item in apple_items:
        if item["id"] in apple_task_link or not pull:
            continue
        list_id = phone_list_id_for_apple(item)
        if list_id is None:
            continue
        doc = _apple_wins_doc(None, item, list_id, next_order(list_id), now_ms)
        doc["id"] = new_id()
        actions.append({"kind": "upsert_phone_task", "task": doc})
        claim_task(doc["id"], item["id"])

    return actions, {"lists": dict(list_link), "tasks": dict(task_link)}


def describe_action(action):
    kind = action["kind"]
    if kind == "create_apple_list":
        return "apple: create list %r" % action["title"]
    if kind == "rename_apple_list":
        return "apple: rename list %r to %r" % (action["from_title"], action["to_title"])
    if kind == "upsert_phone_list":
        return "phone: upsert list %r" % action["list"].get("title", "")
    if kind == "create_apple_task":
        return "apple: create task %r" % action["task"].get("title", "")
    if kind == "edit_apple_task":
        return "apple: edit task %r (%s)" % (action["task"].get("title", ""), action["apple_id"])
    if kind == "delete_apple_task":
        return "apple: delete task %s" % action["apple_id"]
    if kind == "upsert_phone_task":
        t = action["task"]
        verb = "delete" if t.get("deleted") else "upsert"
        return "phone: %s task %r" % (verb, t.get("title", ""))
    return kind


# ── remindctl argv builders (pure, unit-tested) ─────────────────────────────

def build_add_argv(task, list_title):
    argv = ["add", "--title", task.get("title", "")]
    if list_title:
        argv += ["--list", list_title]
    due = remindctl_due_value(task)
    if due:
        argv += ["--due", due]
    repeat = remindctl_repeat_value(task)
    if repeat:
        argv += ["--repeat", repeat]
    notes = build_notes(task)
    if notes:
        argv += ["--notes", notes]
    return argv


def build_edit_argv(apple_id, task, list_title, existing_notes=None):
    argv = ["edit", str(apple_id), "--title", task.get("title", "")]
    if list_title:
        argv += ["--list", list_title]
    due = remindctl_due_value(task)
    if due:
        argv += ["--due", due]
    else:
        argv += ["--clear-due"]
    repeat = remindctl_repeat_value(task)
    argv += ["--repeat", repeat] if repeat else ["--no-repeat"]
    argv += ["--notes", build_notes(task, existing_notes)]
    argv += ["--complete" if task.get("completed") else "--incomplete"]
    return argv


# ── remindctl client ─────────────────────────────────────────────────────────

class RemindctlClient:
    """Thin subprocess wrapper. `runner(argv) -> stdout` is injectable for tests."""

    def __init__(self, binary="remindctl", runner=None):
        self.binary = binary
        self._runner = runner

    def _run(self, args):
        argv = [self.binary] + list(args)
        if self._runner is not None:
            return self._runner(argv)
        try:
            proc = subprocess.run(argv, capture_output=True, text=True, timeout=120)
        except FileNotFoundError:
            raise BridgeError(
                "remindctl not found. Install it with: brew install steipete/tap/remindctl")
        if proc.returncode != 0:
            raise BridgeError("remindctl %s failed: %s" % (args[0], (proc.stderr or proc.stdout).strip()))
        return proc.stdout

    def _run_json(self, args):
        out = self._run(args)
        try:
            return json.loads(out)
        except (TypeError, ValueError):
            raise BridgeError("expected JSON from remindctl %s, got: %s" % (args[0], out[:200]))

    def check_status(self):
        raw = self._run_json(["status", "--json"])
        if isinstance(raw, dict) and raw.get("authorized") is False:
            raise BridgeError(
                "Reminders access is not authorized for this terminal. Run "
                "`remindctl authorize`, or allow it in System Settings > "
                "Privacy & Security > Reminders, then retry.")
        try:
            self._run(["status"])
        except BridgeError:
            pass  # the JSON check above is the authoritative one

    def list_lists(self):
        return parse_remindctl_lists(self._run_json(["list", "--json"]))

    def export_items(self):
        try:
            raw = self._run_json(["export", "--json"])
        except BridgeError:
            # Older remindctl without `export`: merge open + completed views.
            by_id = {}
            for args in (["all", "--json"], ["show", "completed", "--json"], ["completed", "--json"]):
                try:
                    for item in parse_remindctl_items(self._run_json(args)):
                        by_id[item["id"]] = item
                except BridgeError:
                    continue
            if not by_id:
                raise
            return list(by_id.values())
        return parse_remindctl_items(raw)

    def create_list(self, title):
        self._run(["list", title, "--create"])

    def rename_list(self, apple_list_id, from_title, to_title):
        if apple_list_id:
            self._run(["list", "--list-id", str(apple_list_id), "--rename", to_title])
        else:
            self._run(["list", from_title, "--rename", to_title])

    def add_task(self, task, list_title):
        out = self._run(build_add_argv(task, list_title) + ["--json"])
        try:
            raw = json.loads(out)
        except (TypeError, ValueError):
            return None
        items = parse_remindctl_items(raw)
        return items[0]["id"] if items else None

    def edit_task(self, apple_id, task, list_title, existing_notes=None):
        self._run(build_edit_argv(apple_id, task, list_title, existing_notes))

    def set_completed(self, apple_id, completed):
        self._run(["edit", str(apple_id), "--complete" if completed else "--incomplete"])

    def delete_task(self, apple_id):
        self._run(["delete", str(apple_id), "--force"])


# ── Firestore client (REST, same endpoints as the Android app) ───────────────

class FirestoreClient:
    """`transport(method, url, headers, body_text) -> (status, body_text)`."""

    def __init__(self, email, password, api_key=None, use_android_headers=True, transport=None):
        self.email = email
        self.password = password
        self.api_key = api_key or FIREBASE_API_KEY
        self._key_overridden = api_key is not None
        self.use_android_headers = use_android_headers and not self._key_overridden
        self._transport = transport
        self._id_token = None
        self._refresh_token = None
        self.uid = None
        self._base = ("https://firestore.googleapis.com/v1/projects/%s"
                      "/databases/(default)/documents" % FIREBASE_PROJECT_ID)

    def _headers(self, extra=None):
        headers = {"Content-Type": "application/json"}
        if self.use_android_headers:
            headers["X-Android-Package"] = ANDROID_PACKAGE
            headers["X-Android-Cert"] = ANDROID_CERT_SHA1
            headers["X-Firebase-gmpid"] = FIREBASE_APP_ID
        if extra:
            headers.update(extra)
        return headers

    def _request(self, method, url, body=None, headers=None):
        payload = json.dumps(body) if body is not None else None
        if self._transport is not None:
            return self._transport(method, url, headers or {}, payload)
        req = urllib.request.Request(url, data=payload.encode() if payload else None,
                                     method=method, headers=headers or {})
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                return resp.status, resp.read().decode()
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode()

    @staticmethod
    def _error(body_text, status):
        try:
            msg = json.loads(body_text)["error"]["message"]
        except Exception:
            msg = "request failed (%s)" % status
        return BridgeError(msg)

    def sign_in(self):
        url = ("https://identitytoolkit.googleapis.com/v1/accounts:signInWithPassword?key="
               + urllib.parse.quote(self.api_key))
        status, text = self._request("POST", url, {
            "email": self.email, "password": self.password, "returnSecureToken": True,
        }, self._headers())
        if status >= 400:
            raise self._error(text, status)
        data = json.loads(text)
        self._id_token = data["idToken"]
        self._refresh_token = data.get("refreshToken")
        self.uid = data["localId"]
        return self.uid

    def _refresh(self):
        url = "https://securetoken.googleapis.com/v1/token?key=" + urllib.parse.quote(self.api_key)
        body = urllib.parse.urlencode({
            "grant_type": "refresh_token", "refresh_token": self._refresh_token or "",
        })
        status, text = self._transport_refresh(url, body)
        if status >= 400:
            raise self._error(text, status)
        data = json.loads(text)
        self._id_token = data["idToken"]
        self._refresh_token = data.get("refreshToken", self._refresh_token)
        self.uid = data.get("userId", self.uid)

    def _transport_refresh(self, url, form_body):
        if self._transport is not None:
            return self._transport("POST", url, self._headers({
                "Content-Type": "application/x-www-form-urlencoded"}), form_body)
        req = urllib.request.Request(url, data=form_body.encode(), method="POST",
                                     headers=self._headers({
                                         "Content-Type": "application/x-www-form-urlencoded"}))
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                return resp.status, resp.read().decode()
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode()

    def _authed(self, method, url, body=None):
        if not self._id_token:
            self.sign_in()
        headers = self._headers({"Authorization": "Bearer " + self._id_token})
        status, text = self._request(method, url, body, headers)
        if status == 401 and self._refresh_token:
            self._refresh()
            headers = self._headers({"Authorization": "Bearer " + self._id_token})
            status, text = self._request(method, url, body, headers)
        if status >= 400:
            raise self._error(text, status)
        return text

    @staticmethod
    def _to_doc(document):
        name = document.get("name", "")
        fields = decode_fields(document.get("fields") or {})
        fields.setdefault("id", name.rsplit("/", 1)[-1])
        return fields

    def list_collection(self, collection):
        docs = []
        page_token = None
        while True:
            url = "%s/users/%s/%s?pageSize=100" % (self._base, self.uid, collection)
            if page_token:
                url += "&pageToken=" + urllib.parse.quote(page_token)
            data = json.loads(self._authed("GET", url) or "{}")
            docs += [self._to_doc(d) for d in data.get("documents") or []]
            page_token = data.get("nextPageToken")
            if not page_token:
                return docs

    def get_default_list_id(self):
        try:
            text = self._authed("GET", "%s/users/%s/settings/singleton" % (self._base, self.uid))
        except BridgeError:
            return None
        try:
            fields = decode_fields(json.loads(text).get("fields") or {})
        except Exception:
            return None
        return fields.get("defaultListId")

    def set_document(self, collection, doc_id, plain_fields):
        url = "%s/users/%s/%s/%s" % (self._base, self.uid, collection, doc_id)
        self._authed("PATCH", url, {"fields": encode_fields(plain_fields)})


class FirestoreStore:
    """Adapts FirestoreClient to the read/upsert surface run_sync drives."""

    def __init__(self, client):
        self.client = client

    def list_lists(self):
        return self.client.list_collection("lists")

    def list_tasks(self):
        return self.client.list_collection("tasks")

    def get_default_list_id(self):
        return self.client.get_default_list_id()

    def upsert_list(self, doc):
        self.client.set_document("lists", doc["id"], doc)

    def upsert_task(self, doc):
        self.client.set_document("tasks", doc["id"], doc)


# ── state file ───────────────────────────────────────────────────────────────

def empty_state():
    return {"version": STATE_VERSION, "lists": {}, "tasks": {}}


def load_state(path):
    if not path or not os.path.exists(path):
        return empty_state()
    try:
        with open(path, "r", encoding="utf-8") as fh:
            state = json.load(fh)
    except (OSError, ValueError) as e:
        raise BridgeError(
            "state file %s is unreadable (%s); refusing to overwrite it. "
            "Fix or remove it, then rerun (pairs can be rebuilt from the "
            "notes marker and the appleReminderId field)." % (path, e))
    state.setdefault("version", STATE_VERSION)
    state.setdefault("lists", {})
    state.setdefault("tasks", {})
    return state


def save_state(path, state):
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(state, fh, indent=2, sort_keys=True)
        fh.write("\n")
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def default_state_path():
    base = os.environ.get("XDG_STATE_HOME") or os.path.join(
        os.path.expanduser("~"), ".local", "state")
    return os.path.join(base, "reminders-tool-apple-bridge", "state.json")


# ── one sync pass ────────────────────────────────────────────────────────────

def _filter_allowed(phone_lists, phone_tasks, apple_lists, apple_items, allowed_titles):
    if not allowed_titles:
        return phone_lists, phone_tasks, apple_lists, apple_items
    allowed = {t.lower() for t in allowed_titles}
    keep_list_ids = {l["id"] for l in phone_lists if str(l.get("title", "")).lower() in allowed}
    keep_apple_ids = {l.get("id") for l in apple_lists
                      if str(l.get("title", "")).lower() in allowed}
    return (
        [l for l in phone_lists if l["id"] in keep_list_ids],
        [t for t in phone_tasks if t.get("listId") in keep_list_ids],
        [l for l in apple_lists if l.get("id") in keep_apple_ids],
        [i for i in apple_items if i.get("list_id") in keep_apple_ids
         or str(i.get("list_name") or "").lower() in allowed],
    )


def run_sync(*, store, apple, state, direction="both", dry_run=False,
             now_ms=None, new_id=None, allowed_apple_list_titles=None, log=print):
    """One pass. Returns (summary dict, planned actions, new state)."""
    import uuid
    now_ms = now_ms if now_ms is not None else int(time.time() * 1000)
    new_id = new_id or (lambda: str(uuid.uuid4()))
    phone_lists = store.list_lists()
    phone_tasks = store.list_tasks()
    apple_lists = apple.list_lists()
    apple_items = apple.export_items()
    phone_lists, phone_tasks, apple_lists, apple_items = _filter_allowed(
        phone_lists, phone_tasks, apple_lists, apple_items, allowed_apple_list_titles)

    try:
        default_list_id = store.get_default_list_id()
    except Exception:
        default_list_id = None

    actions, links = build_plan(
        phone_lists, phone_tasks, apple_lists, apple_items, state,
        now_ms=now_ms, new_id=new_id, direction=direction,
        default_list_id=default_list_id)

    summary = {}
    for action in actions:
        summary[action["kind"]] = summary.get(action["kind"], 0) + 1
        log(describe_action(action))

    if dry_run:
        return summary, actions, copy.deepcopy(state or empty_state())

    created_ids = {}  # phone task id -> apple id, filled in as creates land
    for action in actions:
        kind = action["kind"]
        if kind == "create_apple_list":
            apple.create_list(action["title"])
        elif kind == "rename_apple_list":
            apple.rename_list(action["apple_list_id"], action["from_title"], action["to_title"])
        elif kind == "upsert_phone_list":
            store.upsert_list(action["list"])
        elif kind == "create_apple_task":
            task = action["task"]
            apple_id = apple.add_task(task, action["list_title"])
            if apple_id:
                created_ids[task["id"]] = apple_id
        elif kind == "edit_apple_task":
            apple.edit_task(action["apple_id"], action["task"], action["list_title"],
                            action.get("existing_notes"))
        elif kind == "delete_apple_task":
            apple.delete_task(action["apple_id"])
        elif kind == "upsert_phone_task":
            store.upsert_task(action["task"])

    # Resolve ids for creates whose add output carried none, and complete any
    # newly created task the phone already has completed.
    if any(a["kind"] == "create_apple_task" for a in actions):
        fresh = {i["id"]: i for i in apple.export_items()}
        by_marker = {}
        for item in fresh.values():
            pid = parse_marker(item.get("notes") or "")
            if pid:
                by_marker[pid] = item["id"]
        for action in actions:
            if action["kind"] != "create_apple_task":
                continue
            task = action["task"]
            apple_id = created_ids.get(task["id"]) or by_marker.get(task["id"])
            if not apple_id:
                continue
            if task.get("completed"):
                item = fresh.get(apple_id)
                if item is not None and not item["completed"]:
                    apple.set_completed(apple_id, True)
            if task.get("appleReminderId") != apple_id:
                # Record the pairing on the phone doc now (no updatedAt bump,
                # so this cannot look like a phone edit next pass).
                doc = dict(task)
                doc["appleReminderId"] = apple_id
                store.upsert_task(doc)

    # Rebuild state from a fresh read so it records what is actually paired
    # now, including links recovered from the notes marker.
    new_apple_lists = apple.list_lists()
    new_apple_items = apple.export_items()
    new_state = rebuild_state(store.list_lists(), store.list_tasks(),
                              new_apple_lists, new_apple_items, links)
    return summary, actions, new_state


def rebuild_state(phone_lists, phone_tasks, apple_lists, apple_items, links):
    apple_list_ids = {l["id"] for l in apple_lists if l.get("id") is not None}
    apple_list_by_id = {l["id"]: l for l in apple_lists if l.get("id") is not None}
    apple_list_by_title = {}
    for l in apple_lists:
        apple_list_by_title.setdefault(str(l.get("title", "")).lower(), l)
    apple_by_id = {i["id"]: i for i in apple_items}
    phone_lists_by_id = {l["id"]: l for l in phone_lists}

    state = empty_state()
    claimed_apple_lists = set()
    for phone_id, apple_id in (links.get("lists") or {}).items():
        phone_list = phone_lists_by_id.get(phone_id)
        if phone_list is None or phone_list.get("deleted"):
            continue
        apple_list = apple_list_by_id.get(apple_id) or apple_list_by_title.get(
            str(phone_list.get("title", "")).lower())
        if apple_list is None or apple_list.get("id") in claimed_apple_lists:
            continue
        claimed_apple_lists.add(apple_list.get("id"))
        state["lists"][phone_id] = {
            "appleListId": apple_list.get("id"), "appleTitle": apple_list.get("title"),
            "phoneTitle": phone_list.get("title"),
        }

    claimed_apple_tasks = set()
    candidates = []
    for task in phone_tasks:
        if task.get("deleted"):
            continue
        candidates.append((0, task, task.get("appleReminderId")))
    for phone_id, apple_id in (links.get("tasks") or {}).items():
        task = next((t for t in phone_tasks if t["id"] == phone_id), None)
        if task is not None and not task.get("deleted"):
            candidates.append((1, task, apple_id))
    for item in apple_items:
        pid = parse_marker(item.get("notes") or "")
        task = next((t for t in phone_tasks if t["id"] == pid), None)
        if task is not None and not task.get("deleted"):
            candidates.append((2, task, item["id"]))
    linked_task_ids = set()
    for _, task, apple_id in sorted(candidates, key=lambda c: c[0]):
        if not apple_id or apple_id not in apple_by_id:
            continue
        if task["id"] in linked_task_ids or apple_id in claimed_apple_tasks:
            continue
        linked_task_ids.add(task["id"])
        claimed_apple_tasks.add(apple_id)
        state["tasks"][task["id"]] = {
            "appleId": apple_id,
            "appleLastModified": apple_by_id[apple_id].get("modified_ms"),
            "syncedUpdatedAt": task.get("updatedAt"),
        }
    _ = apple_list_ids  # (kept for readability of the claim logic above)
    return state


# ── CLI ──────────────────────────────────────────────────────────────────────

def build_arg_parser():
    p = argparse.ArgumentParser(
        prog="apple_reminders_bridge",
        description="Sync the Reminders account (Firestore) with Apple Reminders "
                    "via remindctl on this Mac. See apple-reminders-bridge/README.md.")
    p.add_argument("--dry-run", action="store_true",
                   help="print the planned changes and write nothing anywhere")
    p.add_argument("--direction", choices=["both", "push", "pull"], default="both",
                   help="both: sync both ways (default); push: phone to Apple only; "
                        "pull: Apple to phone only")
    p.add_argument("--state", default=default_state_path(),
                   help="state file path (default: %(default)s)")
    p.add_argument("--remindctl", default="remindctl", help="remindctl binary path")
    p.add_argument("--email", default=os.environ.get("REMINDERS_EMAIL", ""),
                   help="sync account email (default: $REMINDERS_EMAIL)")
    p.add_argument("--password-env", default="REMINDERS_PASSWORD",
                   help="name of the env var holding the account password "
                        "(default: %(default)s; never pass passwords as arguments)")
    p.add_argument("--firebase-api-key", default=os.environ.get("REMINDERS_FIREBASE_API_KEY", ""),
                   help="Firebase API key override (default: the key committed in "
                        "the Android app, sent with its Android package headers)")
    p.add_argument("--apple-list", action="append", default=[], metavar="TITLE",
                   help="only sync this Apple/phone list title; repeatable. "
                        "Default: sync every list")
    p.add_argument("--interval", type=int, default=0, metavar="SECONDS",
                   help="loop forever, one pass every SECONDS (0 = pass once and exit)")
    p.add_argument("--verbose", action="store_true", help="print every planned action")
    return p


def _password_from_env(name):
    value = os.environ.get(name, "")
    if value:
        return value
    if sys.stdin.isatty():
        return getpass.getpass("Sync account password: ")
    raise BridgeError(
        "no password found in environment variable %s. Set it before running, "
        "e.g. export %s='...' (do not pass passwords on the command line)." % (name, name))


def main(argv=None):
    args = build_arg_parser().parse_args(argv)
    email = args.email.strip()
    if not email:
        print("error: --email or $REMINDERS_EMAIL is required", file=sys.stderr)
        return 2
    try:
        password = _password_from_env(args.password_env)
        apple = RemindctlClient(args.remindctl)
        apple.check_status()
        key = args.firebase_api_key.strip() or None
        client = FirestoreClient(email, password, api_key=key)
        client.sign_in()
        store = FirestoreStore(client)
        log = print if (args.verbose or args.dry_run) else (
            lambda line: print(line) if line.startswith(("apple:", "phone:")) else None)
        while True:
            state = load_state(args.state)
            summary, actions, new_state = run_sync(
                store=store, apple=apple, state=state, direction=args.direction,
                dry_run=args.dry_run,
                allowed_apple_list_titles=args.apple_list or None, log=log)
            if args.dry_run:
                print("dry run: %d change(s) planned, nothing written" % len(actions))
                return 0
            save_state(args.state, new_state)
            print("sync complete: %s" % (", ".join(
                "%s=%d" % kv for kv in sorted(summary.items())) or "already in sync"))
            if args.interval <= 0:
                return 0
            time.sleep(args.interval)
    except BridgeError as e:
        print("error: %s" % e, file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
