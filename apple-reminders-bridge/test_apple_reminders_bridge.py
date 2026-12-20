"""Unit tests for apple_reminders_bridge.

Everything external is faked: an in-memory Apple store stands in for
remindctl/EventKit and an in-memory dict store stands in for Firestore, so
planner and apply logic run end to end with no Mac and no network.
Run: python3 -m unittest discover -s apple-reminders-bridge -v
"""

import copy
import itertools
import json
import os
import tempfile
import unittest

import apple_reminders_bridge as b

NOW = b.parse_iso_ms("2026-01-04T18:00:00Z")
WEEK_MS = 7 * 24 * 60 * 60 * 1000


def phone_list(pid="inbox", title="Inbox", updated=1000, deleted=False, order=0):
    return {"id": pid, "title": title, "createdAt": 500, "order": order,
            "updatedAt": updated, "deleted": deleted, "taskOrder": None}


def phone_task(tid="t1", title="Buy milk", list_id="inbox", date="2026-01-05",
               time="09:30", recurrence=None, subtasks=None, completed=False,
               created=1000, updated=2000, deleted=False, apple_id=None, order=0):
    return {"id": tid, "title": title, "listId": list_id, "date": date, "time": time,
            "recurrence": recurrence, "subtasks": subtasks or [],
            "completed": completed, "completedAt": NOW if completed else None,
            "createdAt": created, "order": order, "updatedAt": updated,
            "deleted": deleted, "appleReminderId": apple_id}


def apple_item(raw):
    return b.normalize_item(raw)


def raw_item(**over):
    raw = {"id": "APPLE1", "title": "Buy milk", "notes": None, "url": None,
           "isCompleted": False, "completionDate": None,
           "creationDate": "2026-01-01T10:00:00Z",
           "lastModifiedDate": "2026-01-02T10:00:00Z",
           "priority": "none", "dueDate": "2026-01-05T09:30:00Z",
           "dueDateIsAllDay": False, "alarmDate": None,
           "recurrenceRule": None, "locationTrigger": None,
           "listID": "ALIST1", "listName": "Inbox"}
    raw.update(over)
    return raw


class FakeStore:
    def __init__(self, lists, tasks, default_list_id="inbox"):
        self.lists = {l["id"]: copy.deepcopy(l) for l in lists}
        self.tasks = {t["id"]: copy.deepcopy(t) for t in tasks}
        self.default_list_id = default_list_id
        self.writes = []

    def list_lists(self):
        return [copy.deepcopy(x) for x in self.lists.values()]

    def list_tasks(self):
        return [copy.deepcopy(x) for x in self.tasks.values()]

    def get_default_list_id(self):
        return self.default_list_id

    def upsert_list(self, doc):
        self.writes.append(("list", doc["id"]))
        self.lists[doc["id"]] = copy.deepcopy(doc)

    def upsert_task(self, doc):
        self.writes.append(("task", doc["id"]))
        self.tasks[doc["id"]] = copy.deepcopy(doc)


class FakeApple:
    """In-memory stand-in for RemindctlClient, same method surface run_sync uses."""

    def __init__(self, lists, items, clock_ms=NOW):
        self.lists = [dict(x) for x in lists]
        self.items = [copy.deepcopy(x) for x in items]
        self.clock_ms = clock_ms
        self.counter = itertools.count(100)
        self.calls = []

    def _tick(self):
        self.clock_ms += 1000
        return self.clock_ms

    def _list_by_title(self, title):
        for l in self.lists:
            if l["title"] == title:
                return l
        return None

    def list_lists(self):
        return [dict(x) for x in self.lists]

    def export_items(self):
        return [copy.deepcopy(x) for x in self.items]

    def create_list(self, title):
        self.calls.append(("create_list", title))
        if not self._list_by_title(title):
            self.lists.append({"id": "ALIST%d" % next(self.counter), "title": title})

    def rename_list(self, apple_list_id, from_title, to_title):
        self.calls.append(("rename_list", from_title, to_title))
        for l in self.lists:
            if l.get("id") == apple_list_id or l["title"] == from_title:
                l["title"] = to_title

    def add_task(self, task, list_title):
        self.calls.append(("add_task", task["title"]))
        lst = self._list_by_title(list_title)
        if lst is None:
            self.create_list(list_title)
            lst = self._list_by_title(list_title)
        item = {
            "id": "APPLE%d" % next(self.counter), "title": task["title"],
            "notes": b.build_notes(task), "url": None, "completed": bool(task.get("completed")),
            "completion_ms": NOW if task.get("completed") else None,
            "creation_ms": self._tick(), "modified_ms": self.clock_ms,
            "priority": "none", "due_date": task.get("date"), "due_time": task.get("time"),
            "due_all_day": task.get("time") is None, "recurrence": b.recurrence_from_phone(task.get("recurrence")),
            "list_id": lst.get("id"), "list_name": list_title, "_due_raw": None,
        }
        self.items.append(item)
        return item["id"]

    def edit_task(self, apple_id, task, list_title, existing_notes=None):
        self.calls.append(("edit_task", apple_id, task["title"]))
        for item in self.items:
            if item["id"] == apple_id:
                item.update({
                    "title": task["title"], "due_date": task.get("date"),
                    "due_time": task.get("time"),
                    "recurrence": b.recurrence_from_phone(task.get("recurrence")),
                    "completed": bool(task.get("completed")),
                    "list_name": list_title,
                    "notes": b.build_notes(task, existing_notes),
                    "modified_ms": self._tick(),
                })

    def set_completed(self, apple_id, completed):
        self.calls.append(("set_completed", apple_id, completed))
        for item in self.items:
            if item["id"] == apple_id:
                item["completed"] = completed
                item["modified_ms"] = self._tick()

    def delete_task(self, apple_id):
        self.calls.append(("delete_task", apple_id))
        self.items = [i for i in self.items if i["id"] != apple_id]


def id_counter():
    counter = itertools.count(1)
    return lambda: "new-%d" % next(counter)


def run(store, apple, state=None, **kw):
    kw.setdefault("direction", "both")
    return b.run_sync(store=store, apple=apple, state=state or b.empty_state(),
                      now_ms=NOW, new_id=id_counter(), log=lambda line: None, **kw)


class FirestoreCodecTest(unittest.TestCase):
    def test_roundtrip_matches_kotlin_wire_format(self):
        fields = {"title": "Milk", "order": 3, "rating": 4.5, "completed": False,
                  "note": None, "appleReminderId": None,
                  "subtasks": [{"id": "s1", "completed": True}]}
        encoded = b.encode_fields(fields)
        self.assertEqual({"stringValue": "Milk"}, encoded["title"])
        self.assertEqual({"integerValue": "3"}, encoded["order"])
        self.assertEqual({"booleanValue": False}, encoded["completed"])
        self.assertEqual({"nullValue": None}, encoded["note"])
        self.assertEqual(fields, b.decode_fields(encoded))

    def test_bool_is_not_encoded_as_integer(self):
        self.assertEqual({"booleanValue": True}, b.encode_value(True))


class RemindctlParsingTest(unittest.TestCase):
    def test_current_json_shape(self):
        items = b.parse_remindctl_items([raw_item(
            recurrenceRule={"frequency": "weekly", "interval": 2})])
        self.assertEqual(1, len(items))
        item = items[0]
        self.assertEqual("APPLE1", item["id"])
        self.assertFalse(item["completed"])
        self.assertEqual(("2026-01-05", "09:30"), (item["due_date"], item["due_time"]))
        self.assertEqual((2, "week"), item["recurrence"])
        self.assertEqual("Inbox", item["list_name"])
        self.assertEqual(b.parse_iso_ms("2026-01-02T10:00:00Z"), item["modified_ms"])

    def test_older_json_shape_without_all_day_or_completed_flag_names(self):
        items = b.parse_remindctl_items([{
            "id": "OLD1", "title": "Call mom", "list": "Personal",
            "completed": True, "dueDate": "2026-01-04T00:00:00Z",
            "creationDate": "2026-01-01T00:00:00Z",
        }])
        item = items[0]
        self.assertTrue(item["completed"])
        self.assertEqual(("2026-01-04", None), (item["due_date"], item["due_time"]))
        self.assertEqual("Personal", item["list_name"])

    def test_all_day_flag_keeps_midnight_as_date_only(self):
        items = b.parse_remindctl_items([raw_item(dueDateIsAllDay=True,
                                                  dueDate="2026-01-05T00:00:00Z")])
        self.assertEqual(("2026-01-05", None),
                         (items[0]["due_date"], items[0]["due_time"]))

    def test_parse_lists_wrapped_and_plain(self):
        self.assertEqual([{"id": "L1", "title": "Work"}],
                         b.parse_remindctl_lists({"lists": [{"id": "L1", "title": "Work"}]}))
        self.assertEqual([{"id": None, "title": "Work"}],
                         b.parse_remindctl_lists(["Work"]))

    def test_recurrence_string_forms(self):
        self.assertEqual((3, "week"), b.recurrence_from_apple("every 3 weeks"))
        self.assertEqual((1, "day"), b.recurrence_from_apple("daily"))
        self.assertEqual((2, "week"), b.recurrence_from_apple({"frequency": "biweekly", "interval": 1}))


class ArgvTest(unittest.TestCase):
    def test_add_argv_timed_with_repeat_and_subtasks(self):
        task = phone_task(recurrence={"interval": 2, "unit": "week"},
                          subtasks=[{"id": "s1", "title": "2%", "completed": True, "createdAt": 1},
                                    {"id": "s2", "title": "oat", "completed": False, "createdAt": 2}])
        argv = b.build_add_argv(task, "Inbox")
        self.assertIn("--due", argv)
        self.assertIn("2026-01-05 09:30", argv)
        self.assertIn("--repeat", argv)
        self.assertIn("every 2 weeks", argv)
        notes = argv[argv.index("--notes") + 1]
        self.assertIn("- [x] 2%", notes)
        self.assertIn("- [ ] oat", notes)
        self.assertIn("reminders-tool-task-id: t1", notes)

    def test_add_argv_date_only_and_no_repeat(self):
        argv = b.build_add_argv(phone_task(time=None), "Inbox")
        self.assertIn("2026-01-05", argv)
        self.assertNotIn("--repeat", argv)

    def test_edit_argv_clears_due_and_repeat_and_marks_incomplete(self):
        argv = b.build_edit_argv("APPLE1", phone_task(date=None, time=None), "Inbox")
        self.assertIn("--clear-due", argv)
        self.assertIn("--no-repeat", argv)
        self.assertIn("--incomplete", argv)

    def test_user_notes_survive_a_bridge_edit(self):
        existing = "Ask about oat milk\n- [ ] 2%\nreminders-tool-task-id: t1"
        task = phone_task(subtasks=[{"id": "s1", "title": "oat", "completed": False, "createdAt": 1}])
        notes = b.build_notes(task, existing)
        self.assertTrue(notes.startswith("Ask about oat milk"))
        self.assertIn("- [ ] oat", notes)
        self.assertNotIn("- [ ] 2%", notes)  # managed block was replaced, not kept
        self.assertEqual("t1", b.parse_marker(notes))

    def test_user_checklist_outside_managed_block_is_preserved(self):
        existing = "- [ ] my own list\n\n- [ ] 2%\nreminders-tool-task-id: t1"
        notes = b.build_notes(phone_task(), existing)
        self.assertIn("- [ ] my own list", notes)
        self.assertNotIn("- [ ] 2%", notes)


class RemindctlClientTest(unittest.TestCase):
    def test_add_task_parses_returned_id(self):
        seen = []

        def runner(argv):
            seen.append(argv)
            return json.dumps({"id": "APPLE99", "title": "Buy milk"})

        client = b.RemindctlClient(runner=runner)
        self.assertEqual("APPLE99", client.add_task(phone_task(), "Inbox"))
        self.assertEqual("remindctl", seen[0][0])
        self.assertIn("--json", seen[0])

    def test_export_falls_back_to_all_plus_completed_on_old_remindctl(self):
        def runner(argv):
            if "export" in argv:
                raise b.BridgeError("unknown command")
            if "completed" in argv:
                return json.dumps([raw_item(id="DONE1", isCompleted=True)])
            return json.dumps([raw_item(id="OPEN1")])

        client = b.RemindctlClient(runner=runner)
        ids = sorted(i["id"] for i in client.export_items())
        self.assertEqual(["DONE1", "OPEN1"], ids)

    def test_status_unauthorized_raises_actionable_error(self):
        client = b.RemindctlClient(runner=lambda argv: json.dumps(
            {"status": "denied", "authorized": False}))
        with self.assertRaises(b.BridgeError):
            client.check_status()


class FirestoreClientTest(unittest.TestCase):
    def test_sign_in_list_and_set_with_fake_transport(self):
        calls = []

        def transport(method, url, headers, body):
            calls.append((method, url, headers, body))
            if "signInWithPassword" in url:
                return 200, json.dumps({"idToken": "tok", "refreshToken": "ref",
                                        "localId": "uid1", "expiresIn": "3600"})
            if method == "GET" and "pageToken" not in url:
                return 200, json.dumps({
                    "documents": [{"name": "projects/x/databases/(default)/documents/users/uid1/tasks/t1",
                                   "fields": {"title": {"stringValue": "Milk"},
                                              "completed": {"booleanValue": False}}}],
                    "nextPageToken": "p2"})
            if method == "GET":
                return 200, json.dumps({"documents": []})
            return 200, "{}"

        client = b.FirestoreClient("a@b.c", "pw", transport=transport)
        self.assertEqual("uid1", client.sign_in())
        # Android-restricted bundled key: package/cert headers are sent.
        self.assertEqual("com.zacksimpson.reminders",
                         calls[0][2]["X-Android-Package"])
        store = b.FirestoreStore(client)
        tasks = store.list_tasks()
        self.assertEqual("Milk", tasks[0]["title"])
        self.assertEqual("t1", tasks[0]["id"])  # id recovered from the doc name
        store.upsert_task(phone_task(apple_id="APPLE1"))
        patch = [c for c in calls if c[0] == "PATCH"][0]
        sent = json.loads(patch[3])
        self.assertEqual({"stringValue": "APPLE1"},
                         sent["fields"]["appleReminderId"])
        self.assertIn("Bearer tok", patch[2]["Authorization"])

    def test_key_override_drops_android_headers(self):
        client = b.FirestoreClient("a@b.c", "pw", api_key="webkey",
                                   transport=lambda *a: (200, "{}"))
        self.assertNotIn("X-Android-Package", client._headers())
        self.assertEqual("webkey", client.api_key)


class SyncEndToEndTest(unittest.TestCase):
    def test_push_creates_apple_list_and_task_then_is_idempotent(self):
        store = FakeStore([phone_list()], [phone_task(
            recurrence={"interval": 1, "unit": "week"},
            subtasks=[{"id": "s1", "title": "2%", "completed": False, "createdAt": 1}])])
        apple = FakeApple([], [])
        _, actions, state = run(store, apple)
        kinds = [a["kind"] for a in actions]
        self.assertIn("create_apple_list", kinds)
        self.assertIn("create_apple_task", kinds)
        self.assertEqual(1, len(apple.items))
        self.assertEqual("Buy milk", apple.items[0]["title"])
        self.assertEqual("Inbox", apple.items[0]["list_name"])
        self.assertIn("t1", state["tasks"])
        # The pairing is also written back onto the phone doc as the
        # appleReminderId link field, without bumping updatedAt.
        self.assertEqual(apple.items[0]["id"], store.tasks["t1"]["appleReminderId"])
        self.assertEqual(2000, store.tasks["t1"]["updatedAt"])

        # Second pass with the saved state: already in sync, nothing changes.
        apple.calls.clear()
        _, actions2, _ = run(store, apple, state)
        self.assertEqual([], actions2)
        self.assertEqual([], apple.calls)

    def test_pull_imports_new_apple_reminder(self):
        store = FakeStore([phone_list()], [])
        apple = FakeApple([{"id": "ALIST1", "title": "Inbox"}],
                          [apple_item(raw_item(
                              notes="2% please\nreminders-tool-task-id: gone"))])
        _, actions, state = run(store, apple)
        self.assertEqual(1, len(actions))
        self.assertEqual("upsert_phone_task", actions[0]["kind"])
        imported = list(store.tasks.values())[0]
        self.assertEqual("Buy milk", imported["title"])
        self.assertEqual("inbox", imported["listId"])
        self.assertEqual(("2026-01-05", "09:30"), (imported["date"], imported["time"]))
        self.assertEqual("APPLE1", imported["appleReminderId"])
        self.assertNotEqual("gone", imported["id"])  # fresh id, purged id not reused
        _, actions2, _ = run(store, apple, state)
        self.assertEqual([], actions2)

    def test_apple_newer_wins_and_keeps_phone_subtasks(self):
        subs = [{"id": "s1", "title": "2%", "completed": False, "createdAt": 1}]
        store = FakeStore([phone_list()],
                          [phone_task(updated=1000, subtasks=subs, apple_id="APPLE1")])
        item = apple_item(raw_item(title="Buy oat milk",
                                   lastModifiedDate="2026-01-03T10:00:00Z",
                                   notes="- [ ] 2%\nreminders-tool-task-id: t1"))
        apple = FakeApple([{"id": "ALIST1", "title": "Inbox"}], [item])
        _, actions, _ = run(store, apple)
        self.assertEqual(["upsert_phone_task"], [a["kind"] for a in actions])
        self.assertEqual("Buy oat milk", store.tasks["t1"]["title"])
        self.assertEqual(subs, store.tasks["t1"]["subtasks"])
        self.assertEqual([], [c for c in apple.calls if c[0] == "edit_task"])

    def test_phone_newer_wins_and_preserves_apple_user_notes(self):
        store = FakeStore([phone_list()],
                          [phone_task(title="Buy oat milk", updated=NOW + WEEK_MS,
                                      apple_id="APPLE1")])
        item = apple_item(raw_item(notes="Ask first\nreminders-tool-task-id: t1"))
        apple = FakeApple([{"id": "ALIST1", "title": "Inbox"}], [item])
        _, actions, _ = run(store, apple)
        self.assertEqual(["edit_apple_task"], [a["kind"] for a in actions])
        self.assertEqual("Buy oat milk", apple.items[0]["title"])
        self.assertTrue(apple.items[0]["notes"].startswith("Ask first"))

    def test_equal_content_is_noop_even_when_timestamps_differ(self):
        store = FakeStore([phone_list()], [phone_task(updated=NOW + WEEK_MS, apple_id="APPLE1")])
        item = apple_item(raw_item(notes="reminders-tool-task-id: t1"))
        apple = FakeApple([{"id": "ALIST1", "title": "Inbox"}], [item])
        _, actions, _ = run(store, apple)
        self.assertEqual([], actions)

    def test_phone_tombstone_deletes_apple_item(self):
        store = FakeStore([phone_list()],
                          [phone_task(deleted=True, apple_id="APPLE1")])
        apple = FakeApple([{"id": "ALIST1", "title": "Inbox"}],
                          [apple_item(raw_item(notes="reminders-tool-task-id: t1"))])
        _, actions, state = run(store, apple)
        self.assertEqual(["delete_apple_task"], [a["kind"] for a in actions])
        self.assertEqual([], apple.items)
        self.assertNotIn("t1", state["tasks"])

    def test_apple_deletion_tombstones_phone_task(self):
        # Link remembered only in state; the item vanished from the export.
        store = FakeStore([phone_list()], [phone_task(apple_id=None)])
        apple = FakeApple([{"id": "ALIST1", "title": "Inbox"}], [])
        state = b.empty_state()
        state["tasks"]["t1"] = {"appleId": "APPLE1", "appleLastModified": 1,
                                "syncedUpdatedAt": 1}
        _, actions, _ = run(store, apple, state)
        self.assertEqual(["upsert_phone_task"], [a["kind"] for a in actions])
        self.assertTrue(store.tasks["t1"]["deleted"])

    def test_marker_relinks_without_state_and_without_duplicate(self):
        store = FakeStore([phone_list()], [phone_task(updated=1000)])
        item = apple_item(raw_item(title="Renamed in Apple",
                                   lastModifiedDate="2026-01-03T10:00:00Z",
                                   notes="reminders-tool-task-id: t1"))
        apple = FakeApple([{"id": "ALIST1", "title": "Inbox"}], [item])
        _, actions, state = run(store, apple)  # empty state, no field link
        self.assertNotIn("create_apple_task", [a["kind"] for a in actions])
        self.assertEqual("Renamed in Apple", store.tasks["t1"]["title"])
        self.assertEqual("APPLE1", store.tasks["t1"]["appleReminderId"])
        self.assertIn("t1", state["tasks"])

    def test_completed_phone_task_is_created_completed_in_apple(self):
        store = FakeStore([phone_list()], [phone_task(completed=True)])
        apple = FakeApple([{"id": "ALIST1", "title": "Inbox"}], [])
        run(store, apple)
        self.assertTrue(apple.items[0]["completed"])

    def test_apple_completion_flows_back_to_phone(self):
        store = FakeStore([phone_list()], [phone_task(updated=1000, apple_id="APPLE1")])
        item = apple_item(raw_item(isCompleted=True,
                                   completionDate="2026-01-03T10:00:00Z",
                                   lastModifiedDate="2026-01-03T10:00:00Z",
                                   notes="reminders-tool-task-id: t1"))
        apple = FakeApple([{"id": "ALIST1", "title": "Inbox"}], [item])
        run(store, apple)
        self.assertTrue(store.tasks["t1"]["completed"])
        self.assertEqual(b.parse_iso_ms("2026-01-03T10:00:00Z"),
                         store.tasks["t1"]["completedAt"])

    def test_dry_run_writes_nothing(self):
        store = FakeStore([phone_list()], [phone_task()])
        apple = FakeApple([{"id": "ALIST1", "title": "Inbox"}], [])
        _, actions, state = run(store, apple, dry_run=True)
        self.assertEqual(["create_apple_task"], [a["kind"] for a in actions])
        self.assertEqual([], apple.items)
        self.assertEqual([], apple.calls)
        self.assertEqual([], store.writes)
        self.assertEqual(b.empty_state(), state)

    def test_pull_direction_never_creates_apple_tasks(self):
        store = FakeStore([phone_list()], [phone_task()])
        apple = FakeApple([{"id": "ALIST1", "title": "Inbox"}], [])
        _, actions, _ = run(store, apple, direction="pull")
        self.assertEqual([], actions)
        self.assertEqual([], apple.items)

    def test_push_direction_never_imports_apple_reminders(self):
        store = FakeStore([phone_list()], [])
        apple = FakeApple([{"id": "ALIST1", "title": "Inbox"}], [apple_item(raw_item())])
        _, actions, _ = run(store, apple, direction="push")
        self.assertEqual([], actions)
        self.assertEqual({}, store.tasks)

    def test_new_apple_list_imports_as_phone_list(self):
        store = FakeStore([phone_list()], [])
        apple = FakeApple([{"id": "AL1", "title": "Inbox"},
                           {"id": "AL2", "title": "Work"}], [])
        _, actions, state = run(store, apple)
        kinds = [a["kind"] for a in actions]
        self.assertEqual(["upsert_phone_list"], kinds)
        titles = sorted(l["title"] for l in store.lists.values())
        self.assertEqual(["Inbox", "Work"], titles)
        # Both lists are paired after the pass (Inbox matched by title,
        # Work imported), so the state records both pairings.
        self.assertEqual(2, len(state["lists"]))
        _, actions2, _ = run(store, apple, state)
        self.assertEqual([], actions2)

    def test_phone_list_rename_propagates_to_apple(self):
        store = FakeStore([phone_list(title="Groceries")], [])
        apple = FakeApple([{"id": "ALIST1", "title": "Inbox"}], [])
        state = b.empty_state()
        state["lists"]["inbox"] = {"appleListId": "ALIST1", "appleTitle": "Inbox",
                                   "phoneTitle": "Inbox"}
        _, actions, _ = run(store, apple, state)
        self.assertEqual(["rename_apple_list"], [a["kind"] for a in actions])
        self.assertEqual("Groceries", apple.lists[0]["title"])

    def test_deleted_phone_list_does_not_resurrect_from_apple(self):
        store = FakeStore([phone_list(deleted=True),
                           phone_list(pid="work", title="Work", order=1)], [])
        apple = FakeApple([{"id": "AL1", "title": "Inbox"},
                           {"id": "AL2", "title": "Work"}], [])
        _, actions, _ = run(store, apple)
        self.assertEqual([], actions)
        self.assertNotIn("Inbox", [l["title"] for l in store.lists.values()
                                   if not l.get("deleted")])

    def test_allowed_lists_filter_restricts_both_sides(self):
        store = FakeStore([phone_list()], [phone_task()])
        apple = FakeApple([{"id": "ALIST1", "title": "Inbox"}], [apple_item(raw_item())])
        _, actions, _ = run(store, apple, allowed_apple_list_titles=["Work"])
        self.assertEqual([], actions)


class StateFileTest(unittest.TestCase):
    def test_roundtrip_and_missing_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "nested", "state.json")
            self.assertEqual(b.empty_state(), b.load_state(path))
            state = b.empty_state()
            state["tasks"]["t1"] = {"appleId": "A1", "appleLastModified": 5,
                                    "syncedUpdatedAt": 6}
            b.save_state(path, state)
            self.assertEqual(state, b.load_state(path))
            self.assertEqual(0o600, os.stat(path).st_mode & 0o777)

    def test_corrupt_state_is_refused_not_overwritten(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "state.json")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write("{not json")
            with self.assertRaises(b.BridgeError):
                b.load_state(path)
            with open(path, "r", encoding="utf-8") as fh:
                self.assertEqual("{not json", fh.read())


class CliTest(unittest.TestCase):
    def test_help_parses_and_defaults(self):
        args = b.build_arg_parser().parse_args(["--dry-run", "--direction", "pull"])
        self.assertTrue(args.dry_run)
        self.assertEqual("pull", args.direction)
        self.assertEqual("REMINDERS_PASSWORD", args.password_env)

    def test_main_requires_email(self):
        self.assertEqual(2, b.main(["--email", ""]))


if __name__ == "__main__":
    unittest.main()
