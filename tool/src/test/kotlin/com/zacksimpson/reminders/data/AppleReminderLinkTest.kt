package com.zacksimpson.reminders.data

import kotlinx.serialization.json.jsonObject
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertTrue

/** Unit tests for [Task.appleReminderId], the link the desktop Apple Reminders
 *  bridge (apple-reminders-bridge/) writes so a phone task and an Apple reminder
 *  stay paired across syncs. */
class AppleReminderLinkTest {

    @Test
    fun `task JSON written before the field existed still decodes with a null link`() {
        // exactly the shape an older build (or reminders-web) would have stored:
        // no appleReminderId key at all.
        val oldJson = """{"id":"t1","title":"Buy milk","listId":"inbox","createdAt":100,
            |"order":0,"updatedAt":100,"deleted":false,"completed":false,
            |"completedAt":null,"date":null,"time":null,"recurrence":null,"subtasks":[]}
            """.trimMargin()

        val task = firestoreModelJson.decodeFromString(Task.serializer(), oldJson)

        assertEquals(null, task.appleReminderId)
        assertEquals("t1", task.id)
    }

    @Test
    fun `a linked task round-trips through Firestore's field encoding unchanged`() {
        val task = Task(
            id = "t1",
            title = "Buy milk",
            listId = "inbox",
            createdAt = 100L,
            order = 0,
            appleReminderId = "APPLE1",
        )
        val fields = firestoreModelJson.encodeToJsonElement(Task.serializer(), task).jsonObject

        val roundTripped = FirestoreValue.decodeFields(FirestoreValue.encodeFields(fields))
        val decodedTask = firestoreModelJson.decodeFromJsonElement(Task.serializer(), roundTripped)

        assertEquals(task, decodedTask)
        assertEquals("APPLE1", decodedTask.appleReminderId)
    }

    @Test
    fun `an unlinked task still writes the field explicitly as null`() {
        // encodeDefaults=true means the bridge always sees the key, linked or not,
        // instead of having to guess whether a missing key means "unlinked".
        val task = Task(id = "t1", title = "x", listId = "inbox", createdAt = 0L, order = 0)
        val fields = firestoreModelJson.encodeToJsonElement(Task.serializer(), task).jsonObject

        assertTrue("appleReminderId" in fields)
    }
}
