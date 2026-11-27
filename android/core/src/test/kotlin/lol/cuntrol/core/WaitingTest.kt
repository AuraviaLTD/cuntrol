package lol.cuntrol.core

import org.json.JSONObject
import org.junit.Test
import kotlin.test.assertEquals
import kotlin.test.assertNull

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
}
