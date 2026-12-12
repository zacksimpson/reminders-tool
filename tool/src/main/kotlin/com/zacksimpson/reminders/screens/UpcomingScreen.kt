package com.zacksimpson.reminders.screens

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.runtime.Composable
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.remember
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.res.painterResource
import androidx.lifecycle.viewModelScope
import com.thelightphone.sdk.LightScreen
import com.thelightphone.sdk.LightViewModel
import com.thelightphone.sdk.SealedLightActivity
import com.thelightphone.sdk.ui.LightBarButton
import com.thelightphone.sdk.ui.LightIcons
import com.thelightphone.sdk.ui.LightScrollView
import com.thelightphone.sdk.ui.LightText
import com.thelightphone.sdk.ui.LightTextVariant
import com.thelightphone.sdk.ui.LightThemeTokens
import com.thelightphone.sdk.ui.LightTopBar
import com.thelightphone.sdk.ui.LightTopBarCenter
import com.thelightphone.sdk.ui.gridUnitsAsDp
import com.zacksimpson.reminders.DataState
import com.zacksimpson.reminders.R
import com.zacksimpson.reminders.data.AppData
import com.zacksimpson.reminders.data.RemindersRepository
import com.zacksimpson.reminders.data.UPCOMING_TITLE
import com.zacksimpson.reminders.data.upcomingGroups
import com.zacksimpson.reminders.dataStateIn
import com.zacksimpson.reminders.ui.RemindersTheme
import com.zacksimpson.reminders.ui.SwipeBackContainer
import com.zacksimpson.reminders.ui.TaskRowView
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.launch
import java.time.LocalDate

class UpcomingViewModel(
    private val repo: RemindersRepository,
    initialData: AppData? = null,
) : LightViewModel<Unit>() {
    val state = repo.dataStateIn(viewModelScope, initialData?.let { DataState.Ready(it) } ?: DataState.Loading)

    // re-runs the date and overdue math, like the today tab's tick
    val refreshTick = MutableStateFlow(0)

    init {
        viewModelScope.launch {
            while (true) {
                delay(60_000)
                refreshTick.value++
            }
        }
    }

    fun toggleTask(id: String) {
        viewModelScope.launch { repo.toggleTask(id) }
    }
}

/**
 * built-in list of every open task with a date, grouped by day, then week, month and
 * year. it isn't stored, so it never syncs. overdue follows the Today setting.
 */
class UpcomingScreen(
    sealedActivity: SealedLightActivity,
    private val initialData: AppData? = null,
) : LightScreen<Unit, UpcomingViewModel>(sealedActivity) {

    override val viewModelClass: Class<UpcomingViewModel>
        get() = UpcomingViewModel::class.java

    override fun createViewModel() = UpcomingViewModel(RemindersRepository(lightContext.dataStore), initialData)

    @Composable
    override fun Content() {
        RemindersTheme {
            val state by viewModel.state.collectAsState()
            val tick by viewModel.refreshTick.collectAsState()

            SwipeBackContainer(onSwipeBack = { goBack(null) }) {
                Column(
                    modifier = Modifier
                        .fillMaxSize()
                        .background(LightThemeTokens.colors.background),
                ) {
                    LightTopBar(
                        leftButton = LightBarButton.LightIcon(LightIcons.BACK, onClick = { goBack(null) }),
                        center = LightTopBarCenter.Text(UPCOMING_TITLE),
                        rightButton = LightBarButton.Icon(
                            painterResource(R.drawable.ic_plus),
                            onClick = {
                                val d = (viewModel.state.value as? DataState.Ready)?.data
                                val listId = d?.settings?.defaultListId ?: "inbox"
                                navigateTo(
                                    screenFactory = {
                                        AddTaskScreen(
                                            it,
                                            listId,
                                            LocalDate.now().toString(),
                                            initialData = d,
                                            honorAfterAddBehavior = false,
                                            isModal = false,
                                        )
                                    },
                                )
                            },
                            sizeUnits = 1.2f,
                        ),
                        modifier = Modifier.padding(bottom = 1f.gridUnitsAsDp()),
                    )

                    when (val s = state) {
                        is DataState.Loading -> Unit

                        is DataState.Corrupt -> LightText(
                            text = s.message,
                            variant = LightTextVariant.Copy,
                            modifier = Modifier.padding(horizontal = 1.5f.gridUnitsAsDp()),
                        )

                        is DataState.Ready -> {
                            val groups = remember(s.data, tick) {
                                upcomingGroups(s.data.tasks, LocalDate.now(), s.data.settings.showOverdue)
                            }
                            fun listTitle(listId: String) =
                                s.data.lists.firstOrNull { it.id == listId }?.title ?: ""

                            if (groups.isEmpty()) {
                                Box(modifier = Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
                                    LightText(text = "no upcoming tasks", variant = LightTextVariant.Paragraph)
                                }
                            } else {
                                LightScrollView(modifier = Modifier.fillMaxSize()) {
                                    groups.forEachIndexed { index, group ->
                                        LightText(
                                            text = group.title,
                                            variant = LightTextVariant.Paragraph,
                                            modifier = Modifier
                                                .fillMaxWidth()
                                                .padding(
                                                    // lines up with the checkboxes' left edge
                                                    start = 0.9f.gridUnitsAsDp(),
                                                    // the first one only needs the gap other lists start with
                                                    top = if (index == 0) 0.7f.gridUnitsAsDp() else 1.8f.gridUnitsAsDp(),
                                                    bottom = 0.1f.gridUnitsAsDp(),
                                                ),
                                        )
                                        group.tasks.forEach { task ->
                                            TaskRowView(
                                                task = task,
                                                listTitle = listTitle(task.listId),
                                                onToggle = { viewModel.toggleTask(task.id) },
                                                onPress = {
                                                    navigateTo(screenFactory = { TaskDetailScreen(it, task.id, initialData = s.data) })
                                                },
                                                onLongPress = {
                                                    navigateTo(
                                                        screenFactory = { TaskActionsScreen(it, task.id, s.data) },
                                                        resultCallback = { result ->
                                                            when (result) {
                                                                TaskAction.DELETED -> Unit
                                                                // reordering only works within one list
                                                                TaskAction.START_REORDER -> navigateTo(
                                                                    screenFactory = {
                                                                        ListDetailScreen(
                                                                            it,
                                                                            task.listId,
                                                                            listTitle(task.listId).ifEmpty { "List" },
                                                                            startInReorderMode = true,
                                                                            initialData = s.data,
                                                                        )
                                                                    },
                                                                )
                                                            }
                                                        },
                                                    )
                                                },
                                                showYear = group.showYear,
                                            )
                                        }
                                    }
                                }
                            }
                        }
                    }
                }
            }
        }
    }
}
