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
import lol.cuntrol.app.ui.CuntrolTheme
import lol.cuntrol.app.ui.SettingsScreen
import lol.cuntrol.app.ui.SetupScreen
import lol.cuntrol.app.ui.Tab
import lol.cuntrol.core.Target

object BuildConfigInfo { val version: String = BuildConfig.VERSION_NAME }

class MainActivity : ComponentActivity() {
    private val nav = Nav()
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
                when (if (!status.loggedIn) Screen.Login else nav.screen) {
                    Screen.Login -> SetupScreen(Repo.settings.baseUrl, Repo.settings.accessClientId ?: "", loginError, busy) { url, id, secret, credential ->
                        busy = true
                        scope.launch {
                            loginError = Repo.connect(url, id, secret, credential)
                            busy = false
                            if (loginError == null) { nav.screen = Screen.Main; Repo.sync() }
                        }
                    }
                    Screen.Settings -> {
                        BackHandler { nav.screen = Screen.Main }
                        SettingsScreen(status, data, ops, Push.describe(this, data), theme,
                            onPush = { Push.reset(); toast("Push wird eingerichtet …"); scope.launch { Repo.sync() } },
                            onTheme = { theme = it; Repo.settings.theme = it },
                            onSignOut = { Repo.signOut(); nav.screen = Screen.Main },
                            onBack = { nav.screen = Screen.Main })
                    }
                    else -> Browse(nav, data, ops, status, toast, snackbar,
                        onRefresh = { scope.launch { Repo.sync() } },
                        onSettings = { nav.screen = Screen.Settings },
                        onLogin = { Repo.settings.session = null; scope.launch { Repo.sync() }; loginRequired() })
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
            Target.COCKPIT -> nav.openCockpit(target.id)
            Target.INBOX -> nav.screen = Screen.Inbox(target.id)
            Target.OUTBOX -> { nav.screen = Screen.Main; nav.tab = Tab.Outbox }
        }
        nav.focus = target.id
    }

    private fun askForNotifications() {
        if (Build.VERSION.SDK_INT >= 33 &&
            ContextCompat.checkSelfPermission(this, Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) {
            requestPermissions(arrayOf(Manifest.permission.POST_NOTIFICATIONS), 1)
        }
    }

    companion object {
        const val EXTRA_TARGET = "target"
    }
}
