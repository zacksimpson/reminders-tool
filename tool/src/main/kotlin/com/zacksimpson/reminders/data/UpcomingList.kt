package com.zacksimpson.reminders.data

const val UPCOMING_ID = "upcoming"
const val UPCOMING_TITLE = "Upcoming"

/** a row in the lists tab, either a stored list or the built-in upcoming one */
sealed interface ListEntry {
    val id: String

    data class Stored(val list: ReminderList) : ListEntry {
        override val id: String get() = list.id
    }

    data object Upcoming : ListEntry {
        override val id: String = UPCOMING_ID
    }
}

/**
 * the lists with the upcoming row slotted in. its spot is saved in [listOrder] like any
 * list, as the id "upcoming", so every device agrees. until it's listed it sits under
 * inbox, or first when there's no inbox. clients that don't know the id skip it.
 */
fun listEntries(lists: List<ReminderList>, listOrder: List<String>?): List<ListEntry> {
    val sorted = RemindersLogic.applyOrder(lists, ReminderList::id, listOrder) { it.order }
    val stored = sorted.map<ReminderList, ListEntry>(ListEntry::Stored)
    if (listOrder != null && UPCOMING_ID in listOrder) {
        // lists missing from the order keep their sorted position after the listed ones
        val position = stored.withIndex().associate { (index, entry) -> entry.id to index }
        return RemindersLogic.applyOrder(stored + ListEntry.Upcoming, ListEntry::id, listOrder) {
            position[it.id] ?: 0
        }
    }
    val inbox = sorted.indexOfFirst { it.id == "inbox" }
    return stored.toMutableList().apply { add(inbox + 1, ListEntry.Upcoming) }
}

/** [entries] after moving [id] one slot, unchanged at either end */
fun moveEntry(entries: List<ListEntry>, id: String, delta: Int): List<ListEntry> {
    val from = entries.indexOfFirst { it.id == id }
    val to = from + delta
    if (from < 0 || to !in entries.indices) return entries
    return entries.toMutableList().apply { add(to, removeAt(from)) }
}
