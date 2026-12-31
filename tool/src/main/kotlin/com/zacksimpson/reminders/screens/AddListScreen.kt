package com.zacksimpson.reminders.screens

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.lifecycle.viewModelScope
import com.thelightphone.sdk.LightScreen
import com.thelightphone.sdk.LightViewModel
import com.thelightphone.sdk.SealedLightActivity
import com.thelightphone.sdk.ui.gridUnitsAsDp
import com.thelightphone.sdk.ui.lightClickable
import com.thelightphone.sdk.ui.LightIcon
import com.thelightphone.sdk.ui.LightIcons
import com.thelightphone.sdk.ui.LightScrollView
import com.thelightphone.sdk.ui.LightText
import com.thelightphone.sdk.ui.LightTextVariant
import com.thelightphone.sdk.ui.LightThemeTokens
import com.thelightphone.sdk.ui.LightTopBar
import com.thelightphone.sdk.ui.LightTopBarCenter
import com.zacksimpson.reminders.data.ReminderList
import com.zacksimpson.reminders.data.ReminderListType
import com.zacksimpson.reminders.data.RemindersRepository
import com.zacksimpson.reminders.ui.RemindersTheme
import com.zacksimpson.reminders.ui.TapField
import com.zacksimpson.reminders.ui.TextEditorRequest
import com.zacksimpson.reminders.ui.TextEditorScreen
import com.zacksimpson.reminders.ui.TitleField
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.launch

val LIST_TYPE_OPTIONS = listOf(
    PickerOption("list", "List"),
    PickerOption("grocery", "Grocery"),
)

// Note to dry this up later
fun reminderListTypeFromKey(key: String): ReminderListType =
    if (key == "grocery") ReminderListType.GROCERY else ReminderListType.LIST

class AddListViewModel(
    private val repo: RemindersRepository
) : LightViewModel<Unit>() {
    val title = MutableStateFlow("")
    val type = MutableStateFlow(ReminderListType.LIST)

    fun setTitle(value: String) {
        this.title.value = value
    }

    fun setType(type: ReminderListType) {
        this.type.value = type
    }

    fun save(onSaved: (ReminderList) -> Unit) {
        val trimmedTitle = title.value.trim()
        
        if (trimmedTitle.isEmpty()) return

        viewModelScope.launch {
            onSaved(repo.addList(trimmedTitle, type.value))
        }
    }
}

class AddListScreen(sealedActivity: SealedLightActivity) : LightScreen<Unit, AddListViewModel>(sealedActivity) {
    override val viewModelClass: Class<AddListViewModel> get() = AddListViewModel::class.java
    override fun createViewModel() = AddListViewModel(RemindersRepository(lightContext.dataStore))

    @Composable
    override fun Content() {
        RemindersTheme {
            val title by viewModel.title.collectAsState()
            val type by viewModel.type.collectAsState()

            Column(
                modifier = Modifier
                    .fillMaxSize()
                    .background(LightThemeTokens.colors.background),
            ) {
                LightTopBar(
                    leftButton = null,
                    center = LightTopBarCenter.Text("New list"),
                    rightButton = null,
                    modifier = Modifier.padding(bottom = 1f.gridUnitsAsDp()),
                )

                LightScrollView(
                    modifier = Modifier.weight(1f).fillMaxWidth(),
                ) {
                    TitleField(
                        value = title,
                        placeholder = "List name",
                        onClick = {
                            navigateTo(
                                screenFactory = { TextEditorScreen(it, TextEditorRequest("List name", title)) },
                                resultCallback = { viewModel.setTitle(it) },
                            )
                        },
                    )

                    TapField(
                        label = "Type",
                        value = type.name.replaceFirstChar { it.uppercase() },
                        onClick = {
                            navigateTo(
                                screenFactory = { OptionPickerScreen(it, "List type", LIST_TYPE_OPTIONS, type.name.lowercase()) },
                                resultCallback = { key -> viewModel.setType(reminderListTypeFromKey(key)) },
                            )
                        },
                    )

                    Box(
                        modifier = Modifier
                            .fillMaxWidth()
                            .padding(vertical = 1f.gridUnitsAsDp()),
                    ) {
                        LightIcon(
                            LightIcons.CLOSE,
                            size = 1.75f,
                            modifier = Modifier
                                .align(Alignment.Center)
                                .lightClickable { goBack(null) },
                        )
                        LightText(
                            text = "SAVE",
                            variant = LightTextVariant.Button,
                            modifier = Modifier
                                .align(Alignment.CenterEnd)
                                .padding(end = 2f.gridUnitsAsDp())
                                .lightClickable {
                                    viewModel.save { created ->
                                        goBack(null)
                                        if (created.type == ReminderListType.GROCERY) {
                                            navigateTo(screenFactory = {
                                                ListDetailScreen(it, created.id, created.title, initialData = null)
                                            })
                                        }
                                    }
                                },
                        )
                    }
                }
            }
        }
    }
}
