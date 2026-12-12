package com.zacksimpson.reminders

import android.util.Log
import com.zacksimpson.reminders.data.AlertInbox
import com.zacksimpson.reminders.data.AlertSnoozeStore
import com.zacksimpson.reminders.data.alertInfoFor
import com.zacksimpson.reminders.screens.AlertScreen
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.flow.first
import java.lang.ref.WeakReference
import java.time.ZoneId
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.res.painterResource
import androidx.lifecycle.viewModelScope
import com.thelightphone.sdk.InitialScreen
import com.thelightphone.sdk.LightScreen
import com.thelightphone.sdk.LightViewModel
import com.thelightphone.sdk.LightWork
import com.thelightphone.sdk.SealedLightActivity
import com.thelightphone.sdk.SimpleLightScreen
import com.thelightphone.sdk.ui.LightBarButton
import com.thelightphone.sdk.ui.LightBottomBar
import com.thelightphone.sdk.ui.LightIcons
import com.thelightphone.sdk.ui.LightThemeTokens
import com.zacksimpson.reminders.data.AuthRepository
import com.zacksimpson.reminders.data.AlertSync
import com.zacksimpson.reminders.data.AuthState
import com.zacksimpson.reminders.data.TimeFormat
import com.zacksimpson.reminders.data.TimeFormatPrefs
import com.zacksimpson.reminders.data.RemindersRepository
import com.zacksimpson.reminders.data.SYNC_JOB_KEY
import com.zacksimpson.reminders.data.SYNC_NOW_TAG
import com.zacksimpson.reminders.data.RECONCILE_JOB_KEY
import com.zacksimpson.reminders.data.authStateIn
import com.zacksimpson.reminders.data.listEntries
import com.zacksimpson.reminders.data.moveEntry
import com.zacksimpson.reminders.screens.AccountScreen
import com.zacksimpson.reminders.screens.AddTaskScreen
import com.zacksimpson.reminders.screens.ListAction
import com.zacksimpson.reminders.screens.ListActionsScreen
import com.zacksimpson.reminders.screens.ListDetailScreen
import com.zacksimpson.reminders.screens.ListsTab
import com.zacksimpson.reminders.screens.NotificationsScreen
import com.zacksimpson.reminders.screens.OptionPickerScreen
import com.zacksimpson.reminders.screens.SettingsTab
import com.zacksimpson.reminders.screens.TIME_FORMAT_OPTIONS
import com.zacksimpson.reminders.screens.TaskAction
import com.zacksimpson.reminders.screens.TaskActionsScreen
import com.zacksimpson.reminders.screens.TaskBehaviorsScreen
import com.zacksimpson.reminders.screens.TaskDetailScreen
import com.zacksimpson.reminders.screens.TodayTab
import com.zacksimpson.reminders.screens.UpcomingScreen
import com.zacksimpson.reminders.screens.timeFormatKey
import com.zacksimpson.reminders.ui.RemindersTheme
import com.zacksimpson.reminders.ui.TextEditorRequest
import com.zacksimpson.reminders.ui.TextEditorScreen
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.launch
import java.time.LocalDate
import kotlin.time.Duration.Companion.minutes

/** how many screens the tool backs out of after alerts, and how long it waits between each */
private const val MAX_CLOSE_STEPS = 8
private const val CLOSE_STEP_MS = 300L

enum class Tab { LISTS, TODAY, SETTINGS }

class MainViewModel(
    private val repo: RemindersRepository,
    private val authRepo: AuthRepository,
    private val snoozeStore: AlertSnoozeStore,
    private val timeFormatPrefs: TimeFormatPrefs,
) : LightViewModel<Unit>() {
    val selectedTab = MutableStateFlow(Tab.LISTS)
    val state = repo.dataStateIn(viewModelScope)
    val authState = authRepo.authStateIn(viewModelScope)

    /** forces the Today tab's date/overdue math to re-run: once a minute while visible,
     *  and immediately whenever this screen is (re)shown (e.g. app resumed from
     *  background overnight). */
    val refreshTick = MutableStateFlow(0)

    // lives here rather than as Composable remember state: Content() gets recomposed
    // fresh whenever a pushed screen pops back to it, which discards remember-based
    // state. the ViewModel survives that round trip.
    val todayShowCompleted = MutableStateFlow(false)

    // same reasoning as todayShowCompleted.
    val listsReordering = MutableStateFlow(false)

    // set while the tool is backing out after alerts opened it
    private var closingAfterAlerts = false

    // weak since the screen holds the activity
    private var screenRef = WeakReference<SimpleLightScreen<Unit>>(null)

    init {
        viewModelScope.launch {
            while (true) {
                delay(60_000)
                refreshTick.value++
            }
        }
        viewModelScope.launch { AlertInbox.pending.collect { routePendingAlerts() } }
        viewModelScope.launch { timeFormatPrefs.use24Hour.collect { TimeFormat.use24Hour = it } }
    }

    override fun onScreenShow(screen: SimpleLightScreen<Unit>) {
        super.onScreenShow(screen)
        screenRef = WeakReference(screen)
        if (closingAfterAlerts) {
            // everything above this screen is gone, so going back now closes the tool
            closingAfterAlerts = false
            screen.goBack(null)
            return
        }
        AlertInbox.becomeCurrent(this)
        refreshTick.value++
        routePendingAlerts()
    }

    /** shows waiting alerts one at a time, then closes the tool if the alerts are what opened it */
    private fun routePendingAlerts() {
        val screen = screenRef.get()
        if (screen == null || !AlertInbox.isCurrent(this)) return
        if (AlertInbox.showing) return
        val alert = AlertInbox.takeNext(this)
        if (alert == null) {
            closeIfAlertsOpenedTheTool(screen)
            return
        }
        viewModelScope.launch {
            val info = try {
                val data = repo.appData.first()
                alertInfoFor(
                    alert.id,
                    data.tasks,
                    data.lists,
                    snoozeStore.all(),
                    ZoneId.systemDefault(),
                    data.settings.showOverdue,
                )
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                Log.e("MainViewModel", "couldn't load alert", e)
                null
            }
            if (info == null) {
                // nothing left to show, like a task finished on the desktop
                alert.dismiss()
                AlertInbox.handled(this@MainViewModel)
                routePendingAlerts()
                return@launch
            }
            screen.navigateTo(
                screenFactory = { AlertScreen(it, alert, info) },
                resultCallback = {
                    AlertInbox.handled(this@MainViewModel)
                    routePendingAlerts()
                },
            )
        }
    }

    private fun closeIfAlertsOpenedTheTool(screen: SimpleLightScreen<Unit>) {
        if (!AlertInbox.closeWhenDone || AlertInbox.showing) return
        AlertInbox.closeWhenDone = false
        val wait = AlertInbox.closeDelayMs
        AlertInbox.closeDelayMs = 0
        viewModelScope.launch {
            delay(wait)
            // screens left under the alerts come off one by one, then the main screen closes the tool
            closingAfterAlerts = true
            var tries = 0
            while (closingAfterAlerts && tries++ < MAX_CLOSE_STEPS) {
                screen.goBack(null)
                delay(CLOSE_STEP_MS)
            }
            closingAfterAlerts = false
        }
    }

    fun setTimeFormat(key: String) {
        val use24Hour = key == "24"
        // shown right away, the saved value follows
        TimeFormat.use24Hour = use24Hour
        viewModelScope.launch { timeFormatPrefs.setUse24Hour(use24Hour) }
    }

    fun select(tab: Tab) {
        selectedTab.value = tab
    }

    fun addList(title: String) {
        viewModelScope.launch { repo.addList(title) }
    }

    fun toggleTask(id: String) {
        viewModelScope.launch { repo.toggleTask(id) }
    }

    fun toggleTodayShowCompleted() {
        todayShowCompleted.value = !todayShowCompleted.value
    }

    fun startListsReordering() {
        listsReordering.value = true
    }

    fun stopListsReordering() {
        listsReordering.value = false
    }

    /** moves a stored list or the upcoming row one slot, saved in the synced list order */
    fun moveListEntry(id: String, delta: Int) {
        val data = (state.value as? DataState.Ready)?.data ?: return
        viewModelScope.launch {
            val moved = moveEntry(listEntries(data.lists, data.settings.listOrder), id, delta)
            repo.setListOrder(moved.map { it.id })
        }
    }

    override fun onCleared() {
        AlertInbox.release(this)
        authRepo.close()
    }
}

/** boot screen: the four-tab host, Lists, Today, Settings, and the Add action. */
@InitialScreen
class MainScreen(sealedActivity: SealedLightActivity) :
    LightScreen<Unit, MainViewModel>(sealedActivity) {

    override val viewModelClass: Class<MainViewModel>
        get() = MainViewModel::class.java

    override fun createViewModel() = MainViewModel(
        RemindersRepository(lightContext.dataStore),
        AuthRepository(lightContext.dataStore),
        AlertSnoozeStore(lightContext.dataStore),
        TimeFormatPrefs(lightContext.dataStore),
    )

    // alerts are kept in line from here too, and the periodic run is the heartbeat for
    // local-only users, so tomorrow's summary gets scheduled without the app open.
    override fun willShow() {
        super.willShow()
        AlertSync.attach(lightContext)
        LightWork.enqueuePeriodic(lightContext, RECONCILE_JOB_KEY, repeatInterval = 30.minutes)
    }

    // scheduling lives here, on the Screen, not in MainViewModel: a SealedLightContext
    // is only reachable via LightScreen's protected lightContext. the periodic sync only
    // exists while signed in; signing out cancels it. the one-shot poke is guarded to once
    // per process since this re-runs on every return to MainScreen. enqueuePeriodic stays
    // unguarded; its UPDATE policy is idempotent by design.
    private fun updateSyncSchedule(auth: AuthState) {
        when (auth) {
            is AuthState.SignedIn -> {
                LightWork.enqueuePeriodic(lightContext, SYNC_JOB_KEY, repeatInterval = 30.minutes)
                if (!hasPokedSyncOnLaunch) {
                    hasPokedSyncOnLaunch = true
                    LightWork.enqueue(lightContext, SYNC_JOB_KEY, tag = SYNC_NOW_TAG)
                }
            }
            AuthState.SignedOut -> LightWork.cancel(lightContext, SYNC_JOB_KEY)
            AuthState.Loading -> Unit
        }
    }

    private companion object {
        var hasPokedSyncOnLaunch = false
    }

    @Composable
    override fun Content() {
        RemindersTheme {
            val authState by viewModel.authState.collectAsState()
            LaunchedEffect(authState) { updateSyncSchedule(authState) }

            val tab by viewModel.selectedTab.collectAsState()
            val dataState by viewModel.state.collectAsState()
            val refreshTick by viewModel.refreshTick.collectAsState()
            val todayShowCompleted by viewModel.todayShowCompleted.collectAsState()
            val listsReordering by viewModel.listsReordering.collectAsState()
            Column(
                modifier = Modifier
                    .fillMaxSize()
                    .background(LightThemeTokens.colors.background),
            ) {
                Box(modifier = Modifier.weight(1f).fillMaxWidth()) {
                    when (tab) {
                        Tab.LISTS -> ListsTab(
                            state = dataState,
                            isReordering = listsReordering,
                            onAddList = {
                                navigateTo(
                                    screenFactory = { TextEditorScreen(it, TextEditorRequest("New list")) },
                                    resultCallback = { name ->
                                        name.trim().takeIf(String::isNotEmpty)?.let(viewModel::addList)
                                    },
                                )
                            },
                            onLongPressUpcoming = { viewModel.startListsReordering() },
                            onOpenUpcoming = {
                                val data = (viewModel.state.value as? DataState.Ready)?.data
                                navigateTo(screenFactory = { UpcomingScreen(it, initialData = data) })
                            },
                            onOpenList = { list ->
                                val data = (viewModel.state.value as? DataState.Ready)?.data
                                navigateTo(screenFactory = { ListDetailScreen(it, list.id, list.title, initialData = data) })
                            },
                            onLongPressList = { list ->
                                navigateTo(
                                    screenFactory = { ListActionsScreen(it, list.id) },
                                    resultCallback = { result ->
                                        when (result) {
                                            ListAction.START_REORDER -> viewModel.startListsReordering()
                                        }
                                    },
                                )
                            },
                            onStopReordering = { viewModel.stopListsReordering() },
                            onMoveListUp = { viewModel.moveListEntry(it, -1) },
                            onMoveListDown = { viewModel.moveListEntry(it, +1) },
                        )

                        Tab.TODAY -> TodayTab(
                            state = dataState,
                            showOverdue = (dataState as? DataState.Ready)?.data?.settings?.showOverdue ?: true,
                            refreshTick = refreshTick,
                            showCompleted = todayShowCompleted,
                            onToggleShowCompleted = { viewModel.toggleTodayShowCompleted() },
                            onAddTask = {
                                val data = (viewModel.state.value as? DataState.Ready)?.data
                                val defaultListId = data?.settings?.defaultListId ?: "inbox"
                                navigateTo(
                                    screenFactory = {
                                        AddTaskScreen(it, defaultListId, LocalDate.now().toString(), initialData = data)
                                    },
                                )
                            },
                            onOpenTask = { task ->
                                val data = (viewModel.state.value as? DataState.Ready)?.data
                                navigateTo(screenFactory = { TaskDetailScreen(it, task.id, initialData = data) })
                            },
                            onLongPressTask = { task ->
                                val actionsData = (viewModel.state.value as? DataState.Ready)?.data
                                navigateTo(
                                    screenFactory = { TaskActionsScreen(it, task.id, actionsData) },
                                    // TaskActionsScreen already shows the "deleted" toast
                                    // itself before returning.
                                    resultCallback = { result ->
                                        when (result) {
                                            TaskAction.DELETED -> Unit
                                            // reordering only makes sense within a single list, so
                                            // Today pushes that task's List Detail screen already
                                            // in reorder mode; a back-press lands back on Today.
                                            TaskAction.START_REORDER -> {
                                                val data = (viewModel.state.value as? DataState.Ready)?.data
                                                val listTitle = data?.lists?.firstOrNull { it.id == task.listId }?.title ?: "List"
                                                navigateTo(
                                                    screenFactory = {
                                                        ListDetailScreen(
                                                            it,
                                                            task.listId,
                                                            listTitle,
                                                            startInReorderMode = true,
                                                            initialData = data,
                                                        )
                                                    },
                                                )
                                            }
                                        }
                                    },
                                )
                            },
                            onToggle = { viewModel.toggleTask(it) },
                        )
                        Tab.SETTINGS -> SettingsTab(
                            state = dataState,
                            onOpenTaskBehaviors = {
                                val data = (viewModel.state.value as? DataState.Ready)?.data
                                navigateTo(screenFactory = { TaskBehaviorsScreen(it, data) })
                            },
                            onOpenAccount = {
                                navigateTo(screenFactory = { AccountScreen(it) })
                            },
                            onOpenNotifications = {
                                navigateTo(screenFactory = { NotificationsScreen(it) })
                            },
                            onOpenTimeFormat = {
                                navigateTo(
                                    screenFactory = { activity ->
                                        OptionPickerScreen(
                                            activity,
                                            "Time Format",
                                            TIME_FORMAT_OPTIONS,
                                            timeFormatKey(TimeFormat.use24Hour),
                                        )
                                    },
                                    resultCallback = { key -> viewModel.setTimeFormat(key) },
                                )
                            },
                        )
                    }
                }
                LightBottomBar(
                    items = listOf(
                        LightBarButton.LightIcon(LightIcons.LIST, onClick = { viewModel.select(Tab.LISTS) }),
                        LightBarButton.Icon(
                            painterResource(R.drawable.ic_today),
                            onClick = { viewModel.select(Tab.TODAY) },
                            sizeUnits = 1.9f,
                        ),
                        // Add is an action, not a tab, it opens the New Task screen.
                        LightBarButton.LightIcon(LightIcons.ADD, onClick = {
                            val data = (viewModel.state.value as? DataState.Ready)?.data
                            val defaultListId = data?.settings?.defaultListId ?: "inbox"
                            navigateTo(screenFactory = { AddTaskScreen(it, defaultListId, initialData = data) })
                        }),
                        LightBarButton.LightIcon(LightIcons.SETTINGS, onClick = { viewModel.select(Tab.SETTINGS) }),
                    ),
                )
            }
        }
    }
}
