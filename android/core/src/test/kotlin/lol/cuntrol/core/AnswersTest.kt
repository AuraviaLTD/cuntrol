package lol.cuntrol.core

import org.json.JSONArray
import org.json.JSONObject
import org.junit.Test
import kotlin.test.assertEquals
import kotlin.test.assertFailsWith
import kotlin.test.assertFalse
import kotlin.test.assertNull
import kotlin.test.assertTrue

/** Answers on every card: the server's offer (cuntrol/card_answers.py) as the phone reads and sends it. */
class AnswersTest {
    private val clock = Clock()
    private val store = MemoryOutboxStore()
    private var ids = 0
    private val outbox = Outbox(store, clock::tick) { "op-${++ids}" }

    private fun offer(route: String, vararg choices: Triple<String, String, Boolean>) = JSONObject()
        .put("route", route).put("target", "die fragende Session").put("free_text", true)
        .put("placeholder", "Deine Antwort …").put("note", "Wird gespeichert.").put("delivered_label", "Gespeichert")
        .put("choices", JSONArray(choices.map { (id, label, confirm) ->
            JSONObject().put("id", id).put("label", label).put("tone", "neutral").put("confirm", confirm)
        }))

    private fun notifyCard() = cockpitCard("notify-x", threadId = null) {
        put("answer_offer", offer("notify", Triple("notify:yes", "Ja, wie empfohlen", false), Triple("notify:done", "Erledigt", false)))
    }

    @Test fun `offer is read from the snapshot and older servers send none`() {
        val card = notifyCard()
        assertEquals("notify", card.answerOffer?.route)
        assertEquals(listOf("notify:yes", "notify:done"), card.answerOffer?.choices?.map { it.id })
        assertNull(cockpitCard("task:a").answerOffer)
        assertEquals("Gespeichert", Answers.deliveryLabel(card, "delivered"))
        assertEquals("Von Codex angenommen", Answers.deliveryLabel(cockpitCard("task:a"), "delivered"))
    }

    @Test fun `a choice travels by id and survives the outbox store`() {
        val card = notifyCard()
        val ch = card.answerOffer!!.choices.first()
        val op = outbox.reply(card, ch.label, label = ch.label, choice = ch.id)
        assertEquals("notify:yes", op.wireBody().getString("choice"))
        assertEquals("notify:yes", Op.fromJson(op.toJson()).choice)
        assertFalse(outbox.reply(card, "Nur Text").wireBody().has("choice"), "free text sends no choice")
    }

    @Test fun `old ops without a choice read back unchanged`() {
        val op = outbox.reply(cockpitCard("task:a"), "Los")
        val json = op.toJson().apply { remove("choice") }
        assertNull(Op.fromJson(json).choice)
    }

    @Test fun `unknown choice is refused before it queues`() {
        assertFailsWith<OutboxRejected> { outbox.reply(notifyCard(), "x", choice = "gmail:draft") }
        assertFailsWith<OutboxRejected> { outbox.reply(cockpitCard("task:a"), "x", choice = "own:0") }
        assertTrue(store.all().isEmpty())
    }

    @Test fun `a paperclip question takes free text once the server offers it`() {
        val form = cockpitCard("paperclip-attention-issue_thread_interaction-1", threadId = null) {
            put("paperclip_questions", JSONArray())
        }
        assertFailsWith<OutboxRejected> { outbox.reply(form, "Kommentar") }
        val offered = cockpitCard("paperclip-attention-issue_thread_interaction-1", threadId = null) {
            put("paperclip_questions", JSONArray())
            put("answer_offer", offer("paperclip", Triple("pc:q0:0", "Erledigt", false)))
        }
        outbox.reply(offered, "Kommentar")
        // While that answer waits, a choice for the same card state is not queued on top.
        assertFailsWith<OutboxRejected> { outbox.reply(offered, "Erledigt", choice = "pc:q0:0") }
        assertEquals(1, store.all().size)
    }

    @Test fun `a second choice for the same card state waits for the first`() {
        val card = notifyCard()
        outbox.reply(card, "Ja", choice = "notify:yes")
        assertFailsWith<OutboxRejected> { outbox.reply(card, "Erledigt", choice = "notify:done") }
    }

    @Test fun `can answer only open cards with a reachable route`() {
        val a = Attention(emptyList())
        assertTrue(Answers.canAnswer(a, notifyCard()))
        assertFalse(Answers.canAnswer(a, cockpitCard("notify-x", status = "Done", threadId = null) {
            put("answer_offer", offer("notify"))
        }))
        assertFalse(Answers.canAnswer(a, cockpitCard("task:a")))
    }
}
