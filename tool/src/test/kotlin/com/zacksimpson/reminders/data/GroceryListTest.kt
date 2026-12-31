package com.zacksimpson.reminders.data

import kotlin.test.Test
import kotlin.test.assertFalse
import kotlin.test.assertTrue

class GroceryListTest {
    private fun list(
        title: String,
        order: Int,
        type: ReminderListType = ReminderListType.LIST,
    ) = ReminderList(
        id = title,
        title = title,
        createdAt = 0L,
        order = order, 
        type = type,
    )

    @Test
    fun typeDecides() {
        assertTrue(list("Inbox", 0, ReminderListType.GROCERY).isGroceryList())
        assertFalse(list("Grocery list", 0, ReminderListType.LIST).isGroceryList())
    }

    @Test
    fun omittedTypeDefaultsToList() {
        assertFalse(list("Grocery list", 0).isGroceryList())
    }
}