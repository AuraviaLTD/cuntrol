package lol.cuntrol.app

import androidx.compose.material3.SnackbarHostState
import androidx.compose.runtime.Composable
import androidx.test.ext.junit.runners.AndroidJUnit4
import com.github.takahirom.roborazzi.captureRoboImage
import lol.cuntrol.app.ui.ChatScreen
import lol.cuntrol.app.ui.CockpitDetail
import lol.cuntrol.app.ui.CuntrolTheme
import lol.cuntrol.app.ui.InboxDetail
import lol.cuntrol.app.ui.MainScreen
import lol.cuntrol.app.ui.SetupScreen
import lol.cuntrol.app.ui.Tab
import lol.cuntrol.core.MemoryOutboxStore
import lol.cuntrol.core.Op
import lol.cuntrol.core.OpState
import lol.cuntrol.core.Outbox
import lol.cuntrol.core.SyncData
import org.json.JSONObject
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/**
 * Renders the real screens with the fictional demo data (src/test/resources/demo-sync.json)
 * on the JVM. Catches crashes in the UI code and writes screenshots to build/screens/.
 */
@RunWith(AndroidJUnit4::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [35], application = android.app.Application::class, qualifiers = "w400dp-h860dp-xxhdpi")
class ScreensTest {
    private val data = SyncData(JSONObject(javaClass.getResource("/demo-sync.json")!!.readText()))
        .withFetchedAt(System.currentTimeMillis() - 3 * 60_000)
    private val ops: List<Op> = run {
        val store = MemoryOutboxStore()
        val outbox = Outbox(store)
        val support = data.inboxCards.first { it.isSupport }
        outbox.inboxAnswer(support, option = 1)
        val card = data.card("task:demo-copy")!!
        val conflict = outbox.reply(card, "Freigegeben, bitte veröffentlichen")
        store.update(conflict.copy(state = OpState.CONFLICT, result = "changed",
            message = "Die Karte hat sich geändert, seit du sie gesehen hast. Nichts gesendet."))
        outbox.all()
    }
    private val offline = Status(loggedIn = true, online = false, lastSync = data.fetchedAt, error = "Keine Verbindung.")

    private fun shot(name: String, theme: String = "light", content: @Composable () -> Unit) =
        captureRoboImage("build/screens/$name.png") { CuntrolTheme(theme) { content() } }

    private fun main(tab: Tab, theme: String = "light") = shot("main-${tab.name.lowercase()}-$theme", theme) {
        MainScreen(data, ops, offline, tab, {}, null, {}, {}, {}, {}, {}, {}, SnackbarHostState()) {}
    }

    @Test fun forMe() = main(Tab.ForMe)
    // Tall enough to show the folded "Egal" group below the cards.
    @Test @Config(qualifiers = "w400dp-h1600dp-xxhdpi") fun forMeWithLowFold() = shot("main-forme-tall") {
        MainScreen(data, ops, offline, Tab.ForMe, {}, null, {}, {}, {}, {}, {}, {}, SnackbarHostState()) {}
    }
    @Test fun inbox() = main(Tab.Inbox)
    @Test fun inboxDark() = main(Tab.Inbox, "dark")
    @Test fun chats() = main(Tab.Chats)
    @Test fun all() = main(Tab.All)
    @Test fun outbox() = main(Tab.Outbox)

    @Test fun detail() = shot("detail") {
        CockpitDetail(data.card("task:demo-color"), data, ops, false, {}, {}) {}
    }

    @Test fun chat() = shot("chat") {
        ChatScreen(data.card("task:demo-copy"), data, ops, false, {}, {}) {}
    }

    @Test fun supportQuestion() = shot("inbox-detail") {
        InboxDetail(data.inboxCards.first { it.isSupport }, data, emptyList(), true, {}) {}
    }

    @Test fun setup() = shot("setup", "dark") {
        SetupScreen("https://cuntrol.lol", "", null, false) { _, _, _, _ -> }
    }
}
