package lol.cuntrol.core

import org.json.JSONArray
import org.json.JSONObject
import org.junit.Test
import java.time.LocalDate
import java.time.ZoneOffset
import kotlin.test.assertEquals
import kotlin.test.assertFailsWith
import kotlin.test.assertFalse
import kotlin.test.assertNull
import kotlin.test.assertTrue

class PrioritySearchTest {
    private fun card(id: String, urgency: String? = null, priority: String? = null, group: String? = null,
                     extra: JSONObject.() -> Unit = {}) = cockpitCard(id) {
        if (urgency != null) put("urgency", urgency)
        if (priority != null) { put("priority", priority); put("priority_manual", priority) }
        if (group != null) put("attention_group", group)
        extra()
    }

    @Test fun `old urgency values map onto three priorities`() {
        assertEquals("urgent", Priority.fromUrgency("critical"))
        assertEquals("urgent", Priority.fromUrgency("urgent"))
        assertEquals("normal", Priority.fromUrgency("normal"))
        assertEquals("normal", Priority.fromUrgency(null))
        assertEquals("low", Priority.fromUrgency("low"))
        assertEquals("urgent", card("a", urgency = "critical").priority)
        assertFalse(card("a", urgency = "critical").priorityManual)
        // The server's priority (hand-set) wins over the source.
        val lowered = card("b", urgency = "urgent", priority = "low")
        assertEquals("low", lowered.priority)
        assertEquals("urgent", lowered.prioritySource)
        assertTrue(lowered.priorityManual)
    }

    @Test fun `low sorts last and a lowered critical card is no longer critical today`() {
        val today = LocalDate.parse("2026-11-25")
        val critical = card("crit", urgency = "critical") { put("due_on", "2026-11-25") }
        val calmed = card("calm", urgency = "critical", priority = "normal") { put("due_on", "2026-11-25") }
        val low = card("low", urgency = "low")
        val normal = card("normal")
        val raised = card("raised", priority = "urgent")
        val all = listOf(low, normal, calmed, raised, critical)
        val a = Attention(all, zone = ZoneOffset.UTC, today = today)
        assertEquals(listOf(3, 0, -1, 1), listOf(critical, calmed, low, raised).map(a::urgencyRank))
        assertFalse(a.isDueCritical(calmed))
        assertEquals(listOf("crit", "raised", "normal", "calm", "low"), a.attentionCards(all).map { it.id })
        assertTrue(a.isLow(low))
    }

    @Test fun `lowering a grouped card moves the whole group out of the main list`() {
        // The server applies a priority to the whole attention group, so the list cannot fall back to a sibling.
        val one = card("g1", priority = "low", group = "same")
        val two = card("g2", priority = "low", group = "same")
        val other = card("other")
        val a = Attention(listOf(one, two, other))
        val forMe = a.attentionCards(listOf(one, two, other))
        assertEquals(listOf("other", "g1"), forMe.map { it.id })
        assertEquals(listOf("other"), forMe.filterNot(a::isLow).map { it.id })
    }

    @Test fun `low cards never ring`() {
        val data = SyncData(JSONObject().put("cockpit", JSONObject().put("cards", JSONArray(listOf(
            card("loud").json, card("quiet", urgency = "low").json, card("hushed", priority = "low").json)))))
        assertEquals(listOf(Target(Target.COCKPIT, "loud")), questionsOf(data, emptyList()).map { it.target })
    }

    @Test fun `priority op carries the level in text and is not queued twice`() {
        var ids = 0
        val outbox = Outbox(MemoryOutboxStore(), { 1000L + ids }) { "op-${++ids}" }
        val c = card("p")
        assertNull(outbox.priority(c, "normal"), "Already normal: nothing to send")
        val op = outbox.priority(c, "low")!!
        assertEquals(OpKind.PRIORITY, op.kind)
        assertEquals("priority", op.wireBody().getString("kind"))
        assertEquals("low", op.wireBody().getString("text"))
        assertEquals("r1", op.expected)
        assertEquals("Priorität: Egal", op.label)
        assertNull(outbox.priority(c, "low"), "The same change already waits")
        assertEquals("normal", outbox.priority(c, "normal")!!.text, "Changing back is a new op")
        assertFailsWith<OutboxRejected> { outbox.priority(c, "critical") }
    }

    @Test fun `a queued priority shows at once, for the whole group`() {
        var ids = 0
        val outbox = Outbox(MemoryOutboxStore(), { 1000L + ids }) { "op-${++ids}" }
        val one = card("g1", group = "same")
        val two = card("g2", group = "same")
        val alone = card("alone")
        outbox.priority(one, "low")
        val shown = Priority.withPending(listOf(one, two, alone), outbox.all()).associateBy { it.id }
        assertEquals("low", shown.getValue("g1").priority)
        assertEquals("low", shown.getValue("g2").priority)
        assertEquals("normal", shown.getValue("alone").priority)
        assertTrue(shown.getValue("g1").priorityManual)
    }

    @Test fun `search needs every word, ignores case and accents, and sees source and id`() {
        val c = card("gmail:nebulite-pascal-refund") {
            put("title", "Rückerstattung für Pascal prüfen"); put("source", "Private Mailtriage und Assistenz")
            put("next", "Stripe öffnen"); put("mail_subject", "Refund request")
        }
        val text = Search.cockpitText(c)
        assertTrue(Search.matches(text, "ruckerstattung PASCAL"))
        assertTrue(Search.matches(text, "mailtriage"))
        assertTrue(Search.matches(text, "gmail stripe"))
        assertTrue(Search.matches(text, "refund"))
        assertTrue(Search.matches(text, "  "))
        assertFalse(Search.matches(text, "pascal paypal"))
        assertTrue(Search.matches(listOf("Straße"), "strasse"))
        assertEquals(listOf("gmail:nebulite-pascal-refund"), Search.cockpit(listOf(c, card("x")), "pascal").map { it.id })
        assertEquals(emptyList(), Search.cockpit(listOf(c), "pascal", "low"))
        assertEquals(1, Search.cockpit(listOf(c), "", "normal").size)
    }

    @Test fun `inbox search finds case number, customer and chat`() {
        val support = supportCard()
        val claude = claudeCard()
        assertEquals(listOf(support.id), Search.inbox(listOf(support, claude), "c7").map { it.id })
        assertEquals(listOf(support.id), Search.inbox(listOf(support, claude), "kim rabatt").map { it.id })
        assertEquals(listOf(claude.id), Search.inbox(listOf(support, claude), "helio deploy").map { it.id })
    }
}
