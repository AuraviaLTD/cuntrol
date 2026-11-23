package lol.cuntrol.app

import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.ui.Modifier
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo
import androidx.compose.ui.test.performTextInput
import androidx.test.ext.junit.runners.AndroidJUnit4
import lol.cuntrol.app.ui.CockpitDetail
import lol.cuntrol.app.ui.CuntrolTheme
import lol.cuntrol.app.ui.PaperclipFormSection
import lol.cuntrol.app.ui.PaperclipQuickAnswer
import lol.cuntrol.core.CockpitCard
import lol.cuntrol.core.MemoryOutboxStore
import lol.cuntrol.core.OpKind
import lol.cuntrol.core.Outbox
import lol.cuntrol.core.PaperclipAnswer
import lol.cuntrol.core.SyncData
import org.json.JSONObject
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.annotation.Config
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull

/** Fills in the Paperclip forms on the JVM the way Veit does on the phone, and checks what goes to the outbox. */
@RunWith(AndroidJUnit4::class)
@Config(sdk = [35], application = android.app.Application::class, qualifiers = "w400dp-h860dp-xxhdpi")
class PaperclipFormUiTest {
    @get:Rule val compose = createComposeRule()
    private val data = SyncData(JSONObject(javaClass.getResource("/demo-sync.json")!!.readText()))
    private var sent: PaperclipAnswer? = null

    private fun show(card: CockpitCard) = compose.setContent {
        CuntrolTheme("light") { Column(Modifier.verticalScroll(rememberScrollState())) { PaperclipFormSection(card) { sent = it } } }
    }

    private fun tap(tagOrText: String, tag: Boolean = true) =
        (if (tag) compose.onNodeWithTag(tagOrText) else compose.onNodeWithText(tagOrText)).performScrollTo().performClick()

    private fun confirmSend() = compose.onNodeWithText("Senden").performClick()

    @Test fun `a rejection asks for its reason, then sends exactly what the cockpit would`() {
        val card = data.cards.first { it.paperclipConfirmation != null }
        show(card)
        tap("Nein, anders", tag = false)
        compose.onNodeWithText("Bitte beschreibe die andere Entscheidung.").assertExists()
        assertNull(sent)
        compose.onNodeWithTag("paperclip-reason").performTextInput("Erst nach dem Test mit drei Kunden")
        tap("Nein, anders", tag = false)
        compose.onNodeWithText("Antwort an Paperclip senden?").assertExists()
        confirmSend()
        val answer = sent!!
        assertEquals("Demo-Newsletter an alle Testkunden senden?\nAntwort: Nein, anders\nBegründung / Alternative: Erst nach dem Test mit drei Kunden", answer.text)
        assertEquals("reject", answer.response.getString("decision"))
        assertEquals("Erst nach dem Test mit drei Kunden", answer.response.getString("reason"))

        // Into the outbox as the reply op the ledger checks against the revision Veit saw.
        val op = Outbox(MemoryOutboxStore()).paperclipAnswer(card, answer)
        assertEquals(OpKind.REPLY, op.kind)
        assertEquals(card.revision, op.expected)
        assertEquals("reject", op.wireBody().getJSONObject("paperclip_response").getString("decision"))
    }

    @Test fun `an acceptance needs one tap and a confirmation`() {
        show(data.cards.first { it.paperclipConfirmation != null })
        tap("Ja, senden", tag = false)
        confirmSend()
        assertEquals("Demo-Newsletter an alle Testkunden senden?\nAntwort: Ja, senden", sent!!.text)
    }

    @Test fun `questions are answered with options, details and other`() {
        show(data.cards.first { it.paperclipQuestions.isNotEmpty() })
        tap("Antwort an Paperclip senden", tag = false)
        compose.onNodeWithText("Bitte beantworte alle Pflichtfragen.").assertExists()
        assertNull(sent)

        tap("paperclip-option-0-0")
        tap("paperclip-option-0-2") // a radio choice replaces the first one
        compose.onNodeWithTag("paperclip-text-0-2").performScrollTo().performTextInput(" kunde.example ")
        tap("paperclip-option-1-1")
        tap("paperclip-option-1-0")
        compose.onNodeWithTag("paperclip-other-1").performScrollTo().performTextInput("Kunden informieren")
        tap("Antwort an Paperclip senden", tag = false)
        confirmSend()
        val answer = sent!!
        assertEquals("Welche Domain soll der Demo-Shop bekommen?\nAntwort: Andere Domain: kunde.example\n\n" +
            "Was soll vor dem Umzug passieren?\nAntwort: Backup; Wartungsseite; Kunden informieren", answer.text)
        val answers = answer.response.getJSONArray("answers")
        val picked = answers.getJSONObject(0).getJSONArray("selections")
        assertEquals(1, picked.length())
        assertEquals(2, picked.getJSONObject(0).getInt("option"))
        assertEquals("kunde.example", picked.getJSONObject(0).getString("text"))
        assertEquals(2, answers.getJSONObject(1).getJSONArray("selections").length())
        assertEquals("Kunden informieren", answers.getJSONObject(1).getString("other"))
    }

    private fun showQuick(card: CockpitCard) = compose.setContent {
        CuntrolTheme("light") {
            Column(Modifier.verticalScroll(rememberScrollState())) { PaperclipQuickAnswer(card, onOpen = { opened = true }) { sent = it } }
        }
    }
    private var opened = false

    @Test fun `a confirmation is answered from the list card`() {
        showQuick(data.cards.first { it.paperclipConfirmation != null })
        tap("Ja, senden", tag = false)
        confirmSend()
        assertEquals("Demo-Newsletter an alle Testkunden senden?\nAntwort: Ja, senden", sent!!.text)
    }

    @Test fun `a rejection from the list card asks for its reason first`() {
        showQuick(data.cards.first { it.paperclipConfirmation != null })
        tap("Nein, anders", tag = false)
        tap("Ablehnung senden", tag = false)
        compose.onNodeWithText("Bitte beschreibe die andere Entscheidung.").assertExists()
        assertNull(sent)
        compose.onNodeWithTag("paperclip-quick-reason").performScrollTo().performTextInput("Lieber nächste Woche")
        tap("Ablehnung senden", tag = false)
        confirmSend()
        assertEquals("Demo-Newsletter an alle Testkunden senden?\nAntwort: Nein, anders\nBegründung / Alternative: Lieber nächste Woche", sent!!.text)
    }

    @Test fun `several questions open the card instead`() {
        showQuick(data.cards.first { it.paperclipQuestions.size > 1 })
        tap("2 Fragen beantworten ›", tag = false)
        assertEquals(true, opened)
        assertNull(sent)
    }

    @Test fun `the detail view always offers seen and archive, Paperclip cards included`() {
        val card = data.cards.first { it.paperclipConfirmation != null }
        compose.setContent { CuntrolTheme("light") { CockpitDetail(card, data, emptyList(), true, {}, {}) {} } }
        compose.onNodeWithText("Gesehen").assertExists()
        compose.onNodeWithText("Archivieren").assertExists()
        compose.onNodeWithTag("paperclip-form").assertExists()
    }

    @Test fun `odd markdown renders without taking the screen down`() {
        val texts = listOf("```", ">", "- ", "```\nnie geschlossen", "#", "**fett** und `code`", "[x](", "1. ", "> \n>", "")
        compose.setContent {
            CuntrolTheme("light") { Column { texts.forEach { lol.cuntrol.app.ui.Md(it, source = "https://paperclip.example/x") } } }
        }
        compose.onNodeWithText("nie geschlossen").assertExists()
    }

    @Test fun `a single question offers its fixed options on the card and the rest in the card view`() {
        val base = data.cards.first { it.paperclipQuestions.size > 1 }
        val json = JSONObject(base.json.toString())
        json.put("paperclip_questions", org.json.JSONArray().put(json.getJSONArray("paperclip_questions").getJSONObject(0).put("allow_other", true)))
        val card = CockpitCard(json)
        showQuick(card)
        compose.onNodeWithText("Andere Domain").assertDoesNotExist()
        tap("Andere Antwort ›", tag = false)
        assertEquals(true, opened)
        tap("demo.example", tag = false)
        confirmSend()
        assertEquals("Welche Domain soll der Demo-Shop bekommen?\nAntwort: demo.example", sent!!.text)
    }
}
