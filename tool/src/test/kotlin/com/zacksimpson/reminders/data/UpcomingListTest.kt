package com.zacksimpson.reminders.data

import kotlin.test.Test
import kotlin.test.assertEquals

class UpcomingListTest {
    private fun list(id: String, order: Int) = ReminderList(id = id, title = id, createdAt = 0L, order = order)

    private val lists = listOf(list("inbox", 0), list("work", 1), list("home", 2))

    private fun ids(entries: List<ListEntry>) = entries.map { it.id }

    @Test
    fun sitsUnderInboxByDefault() {
        assertEquals(listOf("inbox", "upcoming", "work", "home"), ids(listEntries(lists, null)))
        assertEquals(
            listOf("inbox", "upcoming", "work", "home"),
            ids(listEntries(lists, listOf("inbox", "work", "home"))),
        )
    }

    @Test
    fun sitsUnderInboxEvenWhenInboxMoved() {
        assertEquals(
            listOf("work", "inbox", "upcoming", "home"),
            ids(listEntries(lists, listOf("work", "inbox", "home"))),
        )
    }

    @Test
    fun isFirstByDefaultWhenThereIsNoInbox() {
        assertEquals(listOf("upcoming", "work"), ids(listEntries(listOf(list("work", 0)), null)))
    }

    @Test
    fun followsItsPlaceInTheSavedOrder() {
        assertEquals(
            listOf("inbox", "work", "upcoming", "home"),
            ids(listEntries(lists, listOf("inbox", "work", "upcoming", "home"))),
        )
        assertEquals(
            listOf("upcoming", "inbox", "work", "home"),
            ids(listEntries(lists, listOf("upcoming", "inbox", "work", "home"))),
        )
        assertEquals(
            listOf("inbox", "work", "home", "upcoming"),
            ids(listEntries(lists, listOf("inbox", "work", "home", "upcoming"))),
        )
    }

    @Test
    fun listsMissingFromTheOrderComeAfterTheListedOnes() {
        val got = listEntries(lists, listOf("inbox", "upcoming"))
        assertEquals(listOf("inbox", "upcoming", "work", "home"), ids(got))
    }

    @Test
    fun deletedListsInTheOrderAreSkipped() {
        val got = listEntries(lists, listOf("gone", "inbox", "upcoming", "work", "home"))
        assertEquals(listOf("inbox", "upcoming", "work", "home"), ids(got))
    }

    @Test
    fun movesOneSlotAndStopsAtTheEnds() {
        val entries = listEntries(lists, null)
        assertEquals(listOf("upcoming", "inbox", "work", "home"), ids(moveEntry(entries, "upcoming", -1)))
        assertEquals(listOf("inbox", "work", "upcoming", "home"), ids(moveEntry(entries, "upcoming", 1)))
        assertEquals(entries, moveEntry(entries, "inbox", -1))
        assertEquals(entries, moveEntry(entries, "home", 1))
    }

    @Test
    fun aMovedPlaceSurvivesBeingSavedAndLoadedAgain() {
        val moved = moveEntry(listEntries(lists, null), "upcoming", 1)
        val saved = moved.map { it.id }
        assertEquals(ids(moved), ids(listEntries(lists, saved)))
    }
}
