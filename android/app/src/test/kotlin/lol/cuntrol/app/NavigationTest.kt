package lol.cuntrol.app

import androidx.activity.ComponentActivity
import androidx.compose.material3.SnackbarHostState
import androidx.compose.runtime.remember
import androidx.compose.ui.semantics.SemanticsProperties
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.junit4.createAndroidComposeRule
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.assertCountEquals
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onFirst
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollToKey
import androidx.compose.ui.test.performTouchInput
import androidx.compose.ui.test.swipeLeft
import androidx.compose.ui.test.swipeRight
import androidx.test.ext.junit.runners.AndroidJUnit4
import lol.cuntrol.app.ui.CuntrolTheme
import lol.cuntrol.app.ui.Tab
import lol.cuntrol.app.ui.forMe as forMeOf
import lol.cuntrol.core.SyncData
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.annotation.Config

/** Back keeps the list where it was; a card view swipes through the list it was opened from. */
@RunWith(AndroidJUnit4::class)
@Config(sdk = [35], application = android.app.Application::class, qualifiers = "w400dp-h860dp-xxhdpi")
class NavigationTest {
    @get:Rule val compose = createAndroidComposeRule<ComponentActivity>()
    private val data = SyncData(JSONObject(javaClass.getResource("/demo-sync.json")!!.readText()))
        .withFetchedAt(System.currentTimeMillis())
    private val status = Status(loggedIn = true, online = true, lastSync = data.fetchedAt, error = "")
    private val nav = Nav()
    private val split = forMeOf(data, emptyList())
    private val forMe = split.now

    private fun show() = compose.setContent {
        CuntrolTheme("light") { Browse(nav, data, emptyList(), status, {}, remember { SnackbarHostState() }, {}, {}, {}) }
    }

    private fun offset(tag: String) =
        compose.onNodeWithTag(tag).fetchSemanticsNode().config[SemanticsProperties.VerticalScrollAxisRange].value()

    // The title line itself, not the merged card around it (whose centre may be an answer button).
    // A title can repeat in its own card (a Paperclip prompt is title and outcome): take the first.
    private fun title(text: String) = compose.onAllNodesWithText(text, useUnmergedTree = true).onFirst()

    private fun systemBack() = compose.runOnUiThread { compose.activity.onBackPressedDispatcher.onBackPressed() }

    @Test fun `back from a card lands at the same place in the list`() {
        show()
        assertTrue(forMe.size >= 3)
        compose.onNodeWithTag("list-forme").performScrollToKey(forMe[2].id)
        val before = offset("list-forme")
        assertTrue("the list has moved", before > 0f)
        title(forMe[2].title).performClick()
        compose.onNodeWithTag("card-pager").assertExists()
        assertEquals(Screen.Cockpit::class, nav.screen::class)

        systemBack()
        compose.waitForIdle()
        assertEquals(Screen.Main, nav.screen)
        assertEquals(before, offset("list-forme"), 1f)
        title(forMe[2].title).assertIsDisplayed()
    }

    @Test fun `another tab and back keeps the position too`() {
        show()
        compose.onNodeWithTag("list-forme").performScrollToKey(forMe.last().id)
        val before = offset("list-forme")
        compose.runOnIdle { nav.selectTab(Tab.All) }
        compose.onNodeWithTag("list-all").assertExists()
        compose.runOnIdle { nav.selectTab(Tab.ForMe) }
        compose.waitForIdle()
        assertEquals(before, offset("list-forme"), 1f)
    }

    @Test fun `swiping goes through the cards in Für-mich order and back shows the last one`() {
        show()
        val ids = forMe.map { it.id }
        title(forMe[0].title).performClick()
        compose.onNodeWithText("‹ 1 / ${ids.size} ›").assertIsDisplayed()

        compose.onNodeWithTag("card-pager").performTouchInput { swipeLeft() }
        compose.waitForIdle()
        assertEquals(ids[1], (nav.screen as Screen.Cockpit).id)
        compose.onNodeWithText("‹ 2 / ${ids.size} ›").assertIsDisplayed()

        compose.onNodeWithTag("card-pager").performTouchInput { swipeRight() }
        compose.waitForIdle()
        assertEquals(ids[0], (nav.screen as Screen.Cockpit).id)

        repeat(ids.size + 2) { compose.onNodeWithTag("card-pager").performTouchInput { swipeLeft() }; compose.waitForIdle() }
        assertEquals("stops at the last card", ids.last(), (nav.screen as Screen.Cockpit).id)

        systemBack()
        compose.waitForIdle()
        assertEquals(ids.last(), nav.reveal)
        title(forMe.last().title).assertIsDisplayed()
    }

    @Test fun `a card opened from a notification swipes through Für mich`() {
        show()
        compose.runOnIdle { nav.openCockpit(forMe[1].id) }
        compose.onNodeWithText("‹ 2 / ${forMe.size} ›").assertIsDisplayed()
    }

    @Test fun `seen and archived decisions wait closed under Für später`() {
        show()
        val seen = split.later.single()
        val parked = split.archived.single()
        assertEquals("task:demo-copy", seen.id)
        assertEquals("task:demo-parked", parked.id)
        compose.onNodeWithTag("list-forme").performScrollToKey("later")
        compose.onAllNodesWithText(seen.title, useUnmergedTree = true).assertCountEquals(0)
        compose.onNodeWithTag("for-later").performClick()
        compose.onNodeWithTag("list-forme").performScrollToKey(seen.id)
        title(seen.title).assertIsDisplayed()
        compose.onAllNodesWithText(parked.title, useUnmergedTree = true).assertCountEquals(0)
        compose.onNodeWithTag("list-forme").performScrollToKey("archive")
        compose.onNodeWithTag("for-later-archive").performClick()
        compose.onNodeWithTag("list-forme").performScrollToKey(parked.id)
        compose.onNodeWithText("Zurückgestellt: seit 30 Tagen unverändert").assertExists()
        compose.onNodeWithText("Wiederherstellen").assertExists()

        // Swiping follows what is shown: the open "Für später" joins the order, the closed archive does not.
        compose.onNodeWithTag("for-later-archive").performClick()
        compose.onNodeWithTag("list-forme").performScrollToKey(forMe[0].id)
        title(forMe[0].title).performClick()
        compose.onNodeWithText("‹ 1 / ${forMe.size + 1} ›").assertIsDisplayed()
    }

    @Test fun `sorting reorders Für mich and swiping follows the new order`() {
        // The new decisions changed one after another: "Neueste" turns the list around.
        val order = forMe.map { it.id }
        val json = JSONObject(data.json.toString())
        val cards = json.getJSONObject("cockpit").getJSONArray("cards")
        for (i in 0 until cards.length()) cards.getJSONObject(i).let { c ->
            order.indexOf(c.optString("id")).takeIf { it >= 0 }?.let { c.put("changed_at", 1_000.0 + it) }
        }
        val changed = SyncData(json).withFetchedAt(data.fetchedAt)
        compose.setContent {
            CuntrolTheme("light") { Browse(nav, changed, emptyList(), status, {}, remember { SnackbarHostState() }, {}, {}, {}) }
        }
        compose.onNodeWithTag("sort-forme-newest").performClick()
        val reversed = order.reversed()
        title(forMe.first { it.id == reversed[0] }.title).performClick()
        assertEquals(reversed, (nav.screen as Screen.Cockpit).ids)
        compose.onNodeWithText("‹ 1 / ${order.size} ›").assertIsDisplayed()
    }

    @Test fun `with Für später closed, swiping ends after the new decisions`() {
        show()
        title(forMe[0].title).performClick()
        compose.onNodeWithText("‹ 1 / ${forMe.size} ›").assertIsDisplayed()
    }
}
