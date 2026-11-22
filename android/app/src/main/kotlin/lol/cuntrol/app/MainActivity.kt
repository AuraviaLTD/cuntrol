package lol.cuntrol.app

import android.Manifest
import android.content.Intent
import android.content.pm.PackageManager
import android.os.Build
import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.BackHandler
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.compose.material3.SnackbarHostState
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.core.content.ContextCompat
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.lifecycleScope
import androidx.lifecycle.repeatOnLifecycle
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import lol.cuntrol.app.ui.ChatScreen
import lol.cuntrol.app.ui.CockpitDetail
import lol.cuntrol.app.ui.CuntrolTheme
import lol.cuntrol.app.ui.InboxDetail
import lol.cuntrol.app.ui.MainScreen
import lol.cuntrol.app.ui.SettingsScreen
import lol.cuntrol.app.ui.SetupScreen
import lol.cuntrol.app.ui.Tab
import lol.cuntrol.core.Target

object BuildConfigInfo { val version: String = BuildConfig.VERSION_NAME }

sealed interface Screen {
    data object Main : Screen
    data class Cockpit(val id: String) : Screen
    data class Inbox(val id: String) : Screen
    data class Chat(val id: String) : Screen
    data object Settings : Screen
    data object Login : Screen
}

class MainActivity : ComponentActivity() {
    private var screen by mutableStateOf<Screen>(Screen.Main)
    private var tab by mutableStateOf(Tab.ForMe)
    private var focus by mutableStateOf<String?>(null)
    private var theme by mutableStateOf("system")

    override fun onCreate(savedInstanceState: Bundle?) {
        enableEdgeToEdge()
        super.onCreate(savedInstanceState)
        theme = Repo.settings.theme
        open(intent)
        // While the app is in front: refresh every 30 s. An unchanged state costs one small request.
        lifecycleScope.launch {
            repeatOnLifecycle(Lifecycle.State.RESUMED) {
                while (true) { Repo.sync(); delay(30_000) }
            }
        }
        setContent {
            val data by Repo.data.collectAsState()
            val ops by Repo.ops.collectAsState()
            val status by Repo.status.collectAsState()
            val snackbar = remember { SnackbarHostState() }
            val scope = rememberCoroutineScope()
            val toast: (String) -> Unit = { msg -> scope.launch { snackbar.currentSnackbarData?.dismiss(); snackbar.showSnackbar(msg) } }
            var loginError by remember { mutableStateOf<String?>(null) }
            var busy by remember { mutableStateOf(false) }
            LaunchedEffect(status.loggedIn) { if (status.loggedIn) askForNotifications() }
            CuntrolTheme(theme) {
                val current = if (!status.loggedIn) Screen.Login else screen
                BackHandler(enabled = current != Screen.Main && current != Screen.Login) { screen = Screen.Main }
                when (current) {
                    Screen.Login -> SetupScreen(Repo.settings.baseUrl, Repo.settings.accessClientId ?: "", loginError, busy) { url, id, secret, credential ->
                        busy = true
                        scope.launch {
                            loginError = Repo.connect(url, id, secret, credential)
                            busy = false
                            if (loginError == null) { screen = Screen.Main; Repo.sync() }
                        }
                    }
                    Screen.Main -> MainScreen(data, ops, status, tab, { tab = it; focus = null }, focus,
                        onRefresh = { scope.launch { Repo.sync() } },
                        onSettings = { screen = Screen.Settings },
                        onLogin = { Repo.settings.session = null; scope.launch { Repo.sync() }; loginRequired() },
                        onCockpit = { screen = Screen.Cockpit(it) },
                        onInbox = { screen = Screen.Inbox(it) },
                        onChat = { screen = Screen.Chat(it) },
                        snackbar = snackbar, toast = toast)
                    is Screen.Cockpit -> CockpitDetail(data.card(current.id), data, ops, status.online == true, toast,
                        onChat = { screen = Screen.Chat(current.id) }) { screen = Screen.Main }
                    is Screen.Chat -> ChatScreen(data.card(current.id), data, ops, status.online == true, toast,
                        onDetails = { screen = Screen.Cockpit(current.id) }) { screen = Screen.Main }
                    is Screen.Inbox -> InboxDetail(data.inboxCard(current.id), data, ops, status.online == true, toast) { screen = Screen.Main }
                    Screen.Settings -> SettingsScreen(status, data, ops, pushInfo(data), theme,
                        onPush = { setUpPush(toast) },
                        onTheme = { theme = it; Repo.settings.theme = it },
                        onSignOut = { Repo.signOut(); screen = Screen.Main },
                        onBack = { screen = Screen.Main })
                }
            }
        }
    }

    private fun loginRequired() {
        Repo.signOutSessionOnly()
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        open(intent)
    }

    /** A notification tap: open exactly that card. */
    private fun open(intent: Intent?) {
        val target = Target.decode(intent?.getStringExtra(EXTRA_TARGET)) ?: return
        when (target.area) {
            Target.COCKPIT -> screen = Screen.Cockpit(target.id)
            Target.INBOX -> screen = Screen.Inbox(target.id)
            Target.OUTBOX -> { screen = Screen.Main; tab = Tab.Outbox }
        }
        focus = target.id
    }

    private fun askForNotifications() {
        if (Build.VERSION.SDK_INT >= 33 &&
            ContextCompat.checkSelfPermission(this, Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) {
            requestPermissions(arrayOf(Manifest.permission.POST_NOTIFICATIONS), 1)
        }
    }

    private fun pushInfo(data: lol.cuntrol.core.SyncData): String {
        val distributors = Push.distributors(this)
        return when {
            data.pushKey == null -> "Cuntrol bietet auf srv0 noch keinen App-Push an."
            Repo.settings.pushRegistered != null -> "Sofort-Benachrichtigungen sind an (über ${distributors.firstOrNull() ?: "UnifiedPush"})."
            distributors.isEmpty() -> "Für Sofort-Benachrichtigungen die App „ntfy“ installieren (F-Droid oder Play Store), dann hier einrichten. " +
                "ntfy sieht nur verschlüsselte Nachrichten."
            else -> "Push-App gefunden: ${distributors.joinToString()}. Noch nicht eingerichtet."
        }
    }

    private fun setUpPush(toast: (String) -> Unit) {
        val data = Repo.data.value
        if (data.pushKey == null) return toast("Cuntrol bietet auf srv0 noch keinen App-Push an.")
        if (Push.distributors(this).isEmpty()) return toast("Bitte zuerst die App „ntfy“ installieren.")
        Push.setUp(this, data) { ok -> toast(if (ok) "Push wird eingerichtet …" else "Keine Push-App ausgewählt.") }
    }

    companion object {
        const val EXTRA_TARGET = "target"
    }
}
