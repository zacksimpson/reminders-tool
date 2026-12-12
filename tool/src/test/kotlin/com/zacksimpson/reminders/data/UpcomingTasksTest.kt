package com.zacksimpson.reminders.data

import java.time.LocalDate
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertTrue

class UpcomingTasksTest {
    // a saturday
    private val today = LocalDate.of(2026, 3, 14)

    private fun task(
        id: String,
        date: String?,
        time: String? = null,
        done: Boolean = false,
        deleted: Boolean = false,
        order: Int = 0,
    ) = Task(
        id = id, title = id, listId = "inbox", date = date, time = time,
        completed = done, createdAt = 0L, order = order, deleted = deleted,
    )

    private fun groups(tasks: List<Task>, showOverdue: Boolean = true, now: LocalDate = today) =
        upcomingGroups(tasks, now, showOverdue) { it.date!! < now.toString() }

    private fun titles(tasks: List<Task>, showOverdue: Boolean = true, now: LocalDate = today) =
        groups(tasks, showOverdue, now).map { it.title }

    @Test
    fun noDatedTasksMeansNoGroups() {
        assertTrue(groups(listOf(task("a", null), task("b", null))).isEmpty())
    }

    @Test
    fun groupsRunFromOverdueThroughDaysWeeksMonthsAndYears() {
        val tasks = listOf(
            task("a", "2026-03-09"),
            task("b", "2026-03-14"),
            task("c", "2026-03-15"),
            task("d", "2026-03-16"),
            task("e", "2026-03-21"),
            task("f", "2026-03-22"),
            task("g", "2026-03-29"),
            task("h", "2026-04-21"),
            task("i", "2026-12-31"),
            task("j", "2027-02-03"),
            task("k", "2028-05-01"),
        )
        assertEquals(
            listOf(
                "Overdue", "Today", "Tomorrow", "Monday, Mar 16", "Saturday, Mar 21",
                "March 22 – 28", "March 29 – April 4", "April", "December", "February 2027", "2028",
            ),
            titles(tasks),
        )
    }

    @Test
    fun overdueIsHiddenWhenTheTodaySettingHidesIt() {
        val tasks = listOf(task("a", "2026-03-09"), task("b", "2026-03-14"))
        assertEquals(listOf("Today"), titles(tasks, showOverdue = false))
    }

    @Test
    fun completedDeletedAndUndatedTasksAreLeftOut() {
        val tasks = listOf(
            task("done", "2026-03-15", done = true),
            task("gone", "2026-03-15", deleted = true),
            task("none", null),
            task("kept", "2026-03-15"),
        )
        val got = groups(tasks)
        assertEquals(1, got.size)
        assertEquals(listOf("kept"), got[0].tasks.map { it.id })
    }

    @Test
    fun sameDayTasksSortUntimedFirstThenByTime() {
        val tasks = listOf(
            task("late", "2026-03-15", "18:00"),
            task("none", "2026-03-15"),
            task("early", "2026-03-15", "08:00"),
        )
        assertEquals(listOf("none", "early", "late"), groups(tasks)[0].tasks.map { it.id })
    }

    @Test
    fun weeksStartOnSunday() {
        // sunday starts a new week, saturday ends the one before it
        assertEquals(listOf("March 22 – 28"), titles(listOf(task("a", "2026-03-22"))))
        assertEquals(listOf("March 22 – 28"), titles(listOf(task("a", "2026-03-28"))))
        assertEquals(listOf("March 29 – April 4"), titles(listOf(task("a", "2026-03-29"))))
    }

    @Test
    fun dayHeadersCoverAtLeastSevenDaysAheadOnAnyWeekday() {
        // today is a monday, so day headers run through the saturday of the next week
        val monday = LocalDate.of(2026, 3, 16)
        assertEquals(listOf("Saturday, Mar 28"), titles(listOf(task("a", "2026-03-28")), now = monday))
        assertEquals(listOf("March 29 – April 4"), titles(listOf(task("a", "2026-03-29")), now = monday))
    }

    @Test
    fun aWeekCanCrossIntoTheNextYear() {
        val december = LocalDate.of(2026, 12, 12)
        val tasks = listOf(task("a", "2026-12-27"), task("b", "2027-01-02"), task("c", "2027-01-20"))
        val got = groups(tasks, now = december)
        assertEquals(listOf("December 27 – January 2", "January 2027"), got.map { it.title })
        assertEquals(listOf(false, false), got.map { it.showYear })
    }

    @Test
    fun onlyYearGroupsShowTheYearOnRows() {
        val got = groups(listOf(task("a", "2026-12-31"), task("b", "2027-02-03"), task("c", "2028-02-03")))
        assertEquals(listOf("December", "February 2027", "2028"), got.map { it.title })
        assertEquals(listOf(false, false, true), got.map { it.showYear })
    }
}
