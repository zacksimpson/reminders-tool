package com.zacksimpson.reminders.screens

import androidx.compose.foundation.combinedClickable
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.res.painterResource
import com.thelightphone.sdk.ui.LightBarButton
import com.thelightphone.sdk.ui.LightScrollView
import com.thelightphone.sdk.ui.LightText
import com.thelightphone.sdk.ui.LightTextVariant
import com.thelightphone.sdk.ui.LightTopBar
import com.thelightphone.sdk.ui.LightTopBarCenter
import com.thelightphone.sdk.ui.gridUnitsAsDp
import com.zacksimpson.reminders.DataState
import com.zacksimpson.reminders.R
import com.zacksimpson.reminders.data.ListEntry
import com.zacksimpson.reminders.data.ReminderList
import com.zacksimpson.reminders.data.UPCOMING_TITLE
import com.zacksimpson.reminders.data.listEntries
import com.zacksimpson.reminders.ui.ReorderArrows

/**
 * lists tab: header plus every list sorted by order, with the built-in Upcoming row
 * slotted in where the user put it. tap a list to open it, long-press for
 * Rename/Reorder/Clear Completed/Delete (Upcoming goes straight to reordering), `+` to
 * add one. in reorder mode, tap/long-press are disabled and up/down arrows appear instead.
 */
@Composable
fun ListsTab(
    state: DataState,
    isReordering: Boolean,
    onAddList: () -> Unit,
    onOpenUpcoming: () -> Unit,
    onLongPressUpcoming: () -> Unit,
    onOpenList: (ReminderList) -> Unit,
    onLongPressList: (ReminderList) -> Unit,
    onStopReordering: () -> Unit,
    onMoveListUp: (String) -> Unit,
    onMoveListDown: (String) -> Unit,
) {
    Column(modifier = Modifier.fillMaxSize()) {
        LightTopBar(
            leftButton = null,
            center = LightTopBarCenter.Text("Lists"),
            rightButton = if (isReordering) {
                LightBarButton.Text("DONE", onClick = onStopReordering)
            } else {
                // ic_plus's artwork fills its box edge-to-edge, unlike LightIcons' own
                // icons, sizeUnits reduced to match BACK's visual weight.
                LightBarButton.Icon(painterResource(R.drawable.ic_plus), onClick = onAddList, sizeUnits = 1.2f)
            },
            modifier = Modifier.padding(bottom = 1f.gridUnitsAsDp()),
        )

        when (state) {
            is DataState.Loading -> Unit

            is DataState.Corrupt -> LightText(
                text = state.message,
                variant = LightTextVariant.Copy,
                modifier = Modifier.padding(horizontal = 1f.gridUnitsAsDp()),
            )

            is DataState.Ready -> LightScrollView(
                modifier = Modifier.fillMaxSize(),
            ) {
                val entries = listEntries(state.data.lists, state.data.settings.listOrder)
                entries.forEachIndexed { index, entry ->
                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        LightText(
                            text = when (entry) {
                                is ListEntry.Stored -> entry.list.title
                                ListEntry.Upcoming -> UPCOMING_TITLE
                            },
                            variant = LightTextVariant.Heading,
                            modifier = Modifier
                                .weight(1f)
                                .combinedClickable(
                                    onClick = {
                                        if (!isReordering) {
                                            when (entry) {
                                                is ListEntry.Stored -> onOpenList(entry.list)
                                                ListEntry.Upcoming -> onOpenUpcoming()
                                            }
                                        }
                                    },
                                    onLongClick = if (isReordering) null else {
                                        {
                                            when (entry) {
                                                is ListEntry.Stored -> onLongPressList(entry.list)
                                                ListEntry.Upcoming -> onLongPressUpcoming()
                                            }
                                        }
                                    },
                                )
                                .padding(
                                    start = 1.5f.gridUnitsAsDp(),
                                    // matches ActionRow/OptionPickerScreen/TapField's vertical inset.
                                    top = 0.75f.gridUnitsAsDp(),
                                    bottom = 0.75f.gridUnitsAsDp(),
                                ),
                        )
                        if (isReordering) {
                            ReorderArrows(
                                isFirst = index == 0,
                                isLast = index == entries.lastIndex,
                                onMoveUp = { onMoveListUp(entry.id) },
                                onMoveDown = { onMoveListDown(entry.id) },
                            )
                        }
                    }
                }
            }
        }
    }
}
