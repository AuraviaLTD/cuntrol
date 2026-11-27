package lol.cuntrol.core

import org.json.JSONObject
import org.junit.Test
import kotlin.test.assertEquals
import kotlin.test.assertFalse
import kotlin.test.assertNull
import kotlin.test.assertTrue

class WaitingTest {
    private fun card(waiting: String, needsOwner: Boolean = true, next: String = "Ansehen") = CockpitCard(JSONObject()
        .put("id", "c1").put("title", "Karte").put("status", "Waiting").put("waiting_on", waiting)
        .put("next", next).put("needs_owner", needsOwner))

    @Test fun `a wait naming only Veit is left out where Braucht dich shows`() {
        for (w in listOf("Veit", "veit.", "Deine Antwort in Cuntrol.", "Deine Entscheidung, Freigabe oder Antwort im Paperclip-Ticket.",
                         "Deine Entscheidung im nativen Paperclip-Dialog.")) assertNull(waitingShown(card(w)), w)
    }

    @Test fun `a wait that says more stays`() {
        assertEquals("Veit: im Klarna-Tab anmelden", waitingShown(card("Veit: im Klarna-Tab anmelden")))
        assertEquals("Antwort von AMPLEE.", waitingShown(card("Antwort von AMPLEE.")))
        assertEquals("Veit", waitingShown(card("Veit", needsOwner = false)))
        assertEquals("Deine Antwort in Cuntrol. Danach baut Codex weiter.",
            waitingShown(card("Deine Antwort in Cuntrol. Danach baut Codex weiter.")))
        assertNull(waitingShown(card("Ansehen", needsOwner = false)))
    }

    @Test fun `a summary that only repeats the title is left out`() {
        fun c(title: String, outcome: String) = CockpitCard(JSONObject().put("id", "c2").put("title", title).put("outcome", outcome))
        assertTrue(repeatsTitle(c("Antwort von Maude Laberge (MUTEK) · HELIO events", "Antwort von Maude Laberge (MUTEK) · HELIO events")))
        assertTrue(repeatsTitle(c("Mergen – ok?", "Mergen - ok")))
        assertFalse(repeatsTitle(c("Lange Frage …", "Lange Frage mit mehr Text danach.")))
        assertFalse(repeatsTitle(c("", "")))
    }
}
