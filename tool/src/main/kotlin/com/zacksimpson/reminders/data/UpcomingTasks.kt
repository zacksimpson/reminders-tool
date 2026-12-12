package com.zacksimpson.reminders.data

import java.time.DayOfWeek
import java.time.LocalDate
import java.time.format.TextStyle
import java.time.temporal.TemporalAdjusters
import java.util.Locale

/** a labeled run of tasks on the upcoming screen, [showYear] adds the year to each row's date */
data class UpcomingGroup(val title: String, val tasks: List<Task>, val showYear: Boolean = false)

// weeks that get their own header after the per-day ones
private const val WEEK_GROUPS = 3L

private fun weekStart(date: LocalDate): LocalDate =
    date.with(TemporalAdjusters.previousOrSame(DayOfWeek.SUNDAY))

private fun short(date: LocalDate) = date.month.getDisplayName(TextStyle.SHORT, Locale.ENGLISH)

private fun full(date: LocalDate) = date.month.getDisplayName(TextStyle.FULL, Locale.ENGLISH)

private fun weekLabel(start: LocalDate): String {
    val end = start.plusDays(6)
    val endText = if (end.month == start.month) "${end.dayOfMonth}" else "${full(end)} ${end.dayOfMonth}"
    return "${full(start)} ${start.dayOfMonth} – $endText"
}

/**
 * every open dated task grouped for the upcoming screen: one overdue group (only when
 * [showOverdue]), then a header per day for at least the next 7 days, then per week for
 * a few weeks, then per month through the end of next year (next year's carry the year), then per year. weeks start on sunday.
 */
fun upcomingGroups(
    tasks: List<Task>,
    today: LocalDate,
    showOverdue: Boolean,
    isPastDue: (Task) -> Boolean = { isOverdue(it.date, it.time) },
): List<UpcomingGroup> {
    val (late, rest) = tasks
        .filter { !it.completed && !it.deleted && it.date != null }
        .partition(isPastDue)

    val groups = mutableListOf<UpcomingGroup>()
    if (showOverdue && late.isNotEmpty()) {
        groups += UpcomingGroup("Overdue", late.sortedWith(::compareTasksByDateThenTime))
    }

    // day headers run to the end of the week that holds today + 7
    val daysEnd = weekStart(today.plusDays(7)).plusDays(6)
    val weeksEnd = daysEnd.plusWeeks(WEEK_GROUPS)

    fun label(date: LocalDate): String = when {
        date == today -> "Today"
        date == today.plusDays(1) -> "Tomorrow"
        date <= daysEnd ->
            "${date.dayOfWeek.getDisplayName(TextStyle.FULL, Locale.ENGLISH)}, ${short(date)} ${date.dayOfMonth}"
        date <= weeksEnd -> weekLabel(weekStart(date))
        date.year == today.year -> full(date)
        date.year == today.year + 1 -> "${full(date)} ${date.year}"
        else -> date.year.toString()
    }

    // sorted by date, so a label never comes back after changing
    rest.sortedWith(::compareTasksByDateThenTime).forEach { task ->
        val date = LocalDate.parse(task.date)
        val title = label(date)
        val last = groups.lastOrNull()
        if (last != null && last.title == title && title != "Overdue") {
            groups[groups.lastIndex] = last.copy(tasks = last.tasks + task)
        } else {
            groups += UpcomingGroup(title, listOf(task), showYear = date.year > today.year + 1)
        }
    }
    return groups
}
