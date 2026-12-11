package lol.cuntrol.app

import androidx.activity.compose.BackHandler
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.pager.HorizontalPager
import androidx.compose.foundation.pager.rememberPagerState
import androidx.compose.material3.SnackbarHostState
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.saveable.rememberSaveableStateHolder
import androidx.compose.runtime.setValue
import androidx.compose.runtime.snapshotFlow
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.testTag
import lol.cuntrol.app.ui.ChatScreen
import lol.cuntrol.app.ui.CockpitDetail
import lol.cuntrol.app.ui.InboxDetail
import lol.cuntrol.app.ui.MainScreen
import lol.cuntrol.app.ui.Tab
import lol.cuntrol.app.ui.forMe
import lol.cuntrol.core.Op
import lol.cuntrol.core.SyncData

sealed interface Screen {
    data object Main : Screen
    /**
     * A cockpit card. [ids] is the order of the list it was opened from (swiped
     * through left and right), frozen at opening so a sync does not move the cards
     * under the finger. Empty: "Für mich" if the card is in it, else the card alone.
     * [opened] tells two openings apart, so a new one starts at its own card.
     */
    data class Cockpit(val id: String, val ids: List<String> = emptyList(), val opened: Long = 0L) : Screen
    data class Inbox(val id: String) : Screen
    data class Chat(val id: String) : Screen
    /** A Claude Desktop chat on srv0 (local_…). */
    data class Desktop(val id: String) : Screen
    data object Settings : Screen
    data object Login : Screen
}

/** Where the app is. [reveal]: the card last looked at, which the list scrolls to when it is not in view. */
class Nav {
    var screen by mutableStateOf<Screen>(Screen.Main)
    var tab by mutableStateOf(Tab.ForMe)
    var focus by mutableStateOf<String?>(null)
    var reveal by mutableStateOf<String?>(null)

    fun openCockpit(id: String, ids: List<String> = emptyList()) { screen = Screen.Cockpit(id, ids, System.nanoTime()) }

    /** Back to the list, at the card that was open last. */
    fun back() {
        when (val s = screen) {
            is Screen.Cockpit -> reveal = s.id
            is Screen.Chat -> reveal = s.id
            is Screen.Desktop -> reveal = s.id
            else -> {}
        }
        screen = Screen.Main
    }

    fun selectTab(t: Tab) { tab = t; focus = null; reveal = null }
}

/**
 * The lists and the card views. The lists keep their state (scroll position,
 * filters, search) while a card is open: a [rememberSaveableStateHolder] holds the
 * main screen's saved state while it is out of composition, so back lands where
 * Veit was.
 */
@Composable
fun Browse(
    nav: Nav, data: SyncData, ops: List<Op>, status: Status, toast: (String) -> Unit, snackbar: SnackbarHostState,
    onRefresh: () -> Unit, onSettings: () -> Unit, onLogin: () -> Unit,
) {
    val saved = rememberSaveableStateHolder()
    val online = status.online == true
    BackHandler(enabled = nav.screen != Screen.Main) { nav.back() }
    when (val current = nav.screen) {
        is Screen.Cockpit -> key(current.opened) {
            val ids = current.ids.ifEmpty {
                forMe(data, ops).now.map { it.id }.takeIf { current.id in it } ?: listOf(current.id)
            }
            CardPager(ids, current.id, data, ops, online, toast,
                onPage = { if (it != (nav.screen as? Screen.Cockpit)?.id) nav.screen = current.copy(id = it) },
                onChat = { nav.screen = Screen.Chat(it) }, onBack = nav::back)
        }
        is Screen.Chat -> ChatScreen(data.card(current.id), data, ops, online, toast,
            onDetails = { nav.openCockpit(current.id) }, onBack = nav::back)
        is Screen.Desktop -> lol.cuntrol.app.ui.DesktopChatScreen(current.id, ops, online, toast, onBack = nav::back)
        is Screen.Inbox -> InboxDetail(data.inboxCard(current.id), data, ops, online, toast, onBack = nav::back)
        else -> saved.SaveableStateProvider("main") {
            MainScreen(data, ops, status, nav.tab, nav::selectTab, nav.focus,
                onRefresh = onRefresh, onSettings = onSettings, onLogin = onLogin,
                onCockpit = { id, ids -> nav.openCockpit(id, ids) },
                onInbox = { nav.screen = Screen.Inbox(it) },
                onChat = { nav.screen = if (it.startsWith("local_")) Screen.Desktop(it) else Screen.Chat(it) },
                snackbar = snackbar, reveal = nav.reveal, toast = toast)
        }
    }
}

/** Cockpit cards side by side: swipe left for the next card of the list, right for the previous one. */
@Composable
fun CardPager(
    ids: List<String>, start: String, data: SyncData, ops: List<Op>, online: Boolean, toast: (String) -> Unit,
    onPage: (String) -> Unit, onChat: (String) -> Unit, onBack: () -> Unit,
) {
    val pager = rememberPagerState(initialPage = ids.indexOf(start).coerceAtLeast(0)) { ids.size }
    LaunchedEffect(pager) { snapshotFlow { pager.settledPage }.collect { ids.getOrNull(it)?.let(onPage) } }
    HorizontalPager(pager, Modifier.fillMaxSize().testTag("card-pager"), key = { ids[it] }, beyondViewportPageCount = 1) { page ->
        val id = ids[page]
        CockpitDetail(data.card(id), data, ops, online, toast, onChat = { onChat(id) },
            position = if (ids.size > 1) "${page + 1} / ${ids.size}" else null, onBack = onBack)
    }
}
