package lol.cuntrol.core

import org.json.JSONArray
import org.json.JSONObject
import org.junit.Test
import kotlin.test.assertEquals
import kotlin.test.assertFailsWith
import kotlin.test.assertFalse
import kotlin.test.assertNotNull
import kotlin.test.assertNull
import kotlin.test.assertTrue

const val INTERACTION = "11111111-2222-4333-8444-555555555555"

/** A native Paperclip decision as the cockpit syncs it, with a confirmation or questions from [form]. */
fun paperclipCard(
    form: JSONObject, revision: String = "r1", replies: List<Reply> = emptyList(), available: Boolean = true,
    details: String = "", sourceError: String? = null,
): CockpitCard = cockpitCard(PAPERCLIP_DECISION + INTERACTION, revision = revision, replies = replies, threadId = null) {
    put("visibility", "private"); put("kind", "Decision")
    put("source_url", "https://paperclip.example/AUR/issues/AUR-7#interaction-$INTERACTION")
    put("reply_delivery", JSONObject().put("available", available))
    if (details.isNotEmpty()) put("details", details)
    if (sourceError != null) put("source_error", sourceError)
    form.keys().forEach { put(it, form.get(it)) }
}

class PaperclipFormTest {
    private val cases: List<JSONObject> =
        JSONObject(javaClass.getResource("/paperclip-answers.json")!!.readText()).getJSONArray("cases").objects()

    private fun build(case: JSONObject): PaperclipAnswer {
        val card = paperclipCard(case.getJSONObject("card"))
        val input = case.getJSONObject("input")
        return if (card.paperclipConfirmation != null) PaperclipForm.confirm(card, input.getBoolean("accept"), input.getString("reason"))
        else PaperclipForm.answer(card, input.getJSONArray("answers").objects().map { a ->
            val texts = a.getJSONObject("texts")
            QuestionInput(
                picked = (0 until a.getJSONArray("picked").length()).map { a.getJSONArray("picked").getInt(it) }.toSet(),
                texts = texts.keys().asSequence().associate { it.toInt() to texts.getString(it) },
                other = a.getString("other"),
            )
        })
    }

    @Test fun `answers are exactly what the server rebuilds from the selection`() {
        // tests/test_app_api.py checks the same file against validate_response.
        var built = 0
        for (case in cases) {
            val name = case.getString("name")
            if (case.has("error")) {
                val e = assertFailsWith<PaperclipIncomplete>(name) { build(case) }
                assertEquals(case.getString("error"), e.message, name)
                if (case.has("question")) assertEquals(case.getInt("question"), e.question, name)
                continue
            }
            val answer = build(case)
            assertEquals(case.getString("text"), answer.text, name)
            assertTrue(case.getJSONObject("response").similar(answer.response), "$name: ${answer.response}")
            built++
        }
        assertEquals(6, built)
    }

    @Test fun `the card model reads both form shapes`() {
        val confirm = paperclipCard(cases[0].getJSONObject("card"))
        assertEquals(PaperclipConfirmation("Rollout für alle Kunden fortsetzen?", "Ja, fortsetzen", "Nein, später", true), confirm.paperclipConfirmation)
        assertTrue(confirm.paperclipQuestions.isEmpty())
        val questions = paperclipCard(cases[4].getJSONObject("card")).paperclipQuestions
        assertEquals(2, questions.size)
        assertFalse(questions[0].multiple); assertTrue(questions[0].required); assertEquals("Nur eine Region.", questions[0].helpText)
        assertTrue(questions[0].options[1].freeText)
        assertTrue(questions[1].multiple); assertTrue(questions[1].allowOther)
    }

    @Test fun `the form shows only for an open decision without an answer`() {
        val form = cases[0].getJSONObject("card")
        fun open(card: CockpitCard) = Attention(listOf(card)).paperclipFormOpen(card)
        assertTrue(open(paperclipCard(form)))
        assertFalse(open(paperclipCard(form, available = false)), "no delivery set up")
        assertFalse(open(paperclipCard(form, sourceError = "Paperclip nicht lesbar")), "stale source")
        assertFalse(open(paperclipCard(JSONObject())), "no form")
        assertFalse(open(paperclipCard(JSONObject().put("paperclip_questions", JSONArray()))), "no questions")
        val delivered = paperclipCard(form, replies = listOf(Reply("x", "r1", "…", "delivered", "", 1.0)))
        assertFalse(open(delivered), "answered")
        // An unclear earlier answer holds the form back even on a newer revision.
        val unclear = paperclipCard(form, revision = "r2", replies = listOf(Reply("x", "r1", "…", "unknown", "", 1.0)))
        assertFalse(open(unclear))
        assertNotNull(Attention(listOf(unclear)).unresolvedNativeReply(unclear))
        // A blocked earlier answer delivered nothing: answer again.
        val blocked = paperclipCard(form, replies = listOf(Reply("x", "r1", "…", "blocked", "", 1.0)))
        assertTrue(open(blocked))
        assertNull(Attention(listOf(blocked)).unresolvedNativeReply(blocked))
    }
}

class PaperclipOutboxTest {
    private val clock = Clock()
    private val store = MemoryOutboxStore()
    private var ids = 0
    private val outbox = Outbox(store, clock::tick) { "op-${++ids}" }
    private val server = FakeLedger()
    private val form = JSONObject().put("paperclip_confirmation", JSONObject().put("prompt", "Freigeben?")
        .put("accept", "Ja").put("reject", "Nein").put("reject_requires_reason", false))

    @Test fun `a form answer is a reply op carrying its selection and runs once`() {
        val card = paperclipCard(form)
        server.revisions[card.id] = card.revision
        val op = outbox.paperclipAnswer(card, PaperclipForm.confirm(card, accept = true))
        assertEquals(OpKind.REPLY, op.kind)
        val wire = op.wireBody()
        assertEquals("Freigeben?\nAntwort: Ja", wire.getString("text"))
        assertTrue(JSONObject().put("decision", "accept").put("reason", "").similar(wire.getJSONObject("paperclip_response")))
        assertEquals(card.revision, wire.getString("expected"))
        server.loseNextResponse = true
        outbox.drain(server)
        outbox.drain(server)
        assertEquals(OpState.DONE, store.get(op.opId)!!.state)
        assertEquals(1, server.executed.get())
        assertEquals(1, server.submits.get(), "after a lost response the ledger is asked, not sent the answer again")
    }

    @Test fun `the selection survives a restart and old ops read without one`() {
        val card = paperclipCard(form)
        val op = outbox.paperclipAnswer(card, PaperclipForm.confirm(card, accept = false, reason = "Später"))
        val back = Op.fromJson(JSONObject(op.toJson().toString()))
        assertEquals(op, back)
        assertTrue(JSONObject(op.response!!).similar(back.wireBody().getJSONObject("paperclip_response")))
        val old = JSONObject(op.toJson().toString()).apply { remove("paperclip_response") }
        assertNull(Op.fromJson(old).response)
        assertFalse(Op.fromJson(old).wireBody().has("paperclip_response"))
    }

    @Test fun `one decision takes one answer until the first is settled`() {
        val card = paperclipCard(form)
        server.revisions[card.id] = card.revision
        outbox.paperclipAnswer(card, PaperclipForm.confirm(card, accept = true))
        assertFailsWith<OutboxRejected> { outbox.paperclipAnswer(card, PaperclipForm.confirm(card, accept = false)) }
        val fetchedBefore = 0L
        assertEquals(setOf(card.id), outbox.locallyAnswered(fetchedBefore))
        assertTrue(Attention(listOf(card)).attentionCards(listOf(card), outbox.locallyAnswered(fetchedBefore)).isEmpty(), "leaves Für mich")
        outbox.drain(server)
        assertEquals(OpState.DONE, outbox.all().single().state)
        // Delivered, but the data on screen is from before: the card must not come back until the next sync.
        assertEquals(setOf(card.id), outbox.locallyAnswered(fetchedBefore), "stays away while the sync runs")
        // Once data fetched after the delivery is on screen, the server's own reply state decides.
        assertEquals(emptySet(), outbox.locallyAnswered(outbox.all().single().updatedAt + 1))
        // Delivered, but the sync does not show it yet: still no second answer to the same revision.
        assertFailsWith<OutboxRejected> { outbox.paperclipAnswer(card, PaperclipForm.confirm(card, accept = false)) }
    }

    @Test fun `an unclear answer blocks every later one, a conflict does not`() {
        val card = paperclipCard(form)
        server.revisions[card.id] = card.revision
        server.targetUnclear = true
        val first = outbox.paperclipAnswer(card, PaperclipForm.confirm(card, accept = true))
        outbox.drain(server)
        assertEquals(OpState.UNCLEAR, store.get(first.opId)!!.state)
        val newer = paperclipCard(form, revision = "r2")
        assertFailsWith<OutboxRejected> { outbox.paperclipAnswer(newer, PaperclipForm.confirm(newer, accept = true)) }

        outbox.discard(first.opId)
        server.targetUnclear = false
        val stale = outbox.paperclipAnswer(card, PaperclipForm.confirm(card, accept = true))
        server.revisions[card.id] = "r2" // the decision changed in Paperclip meanwhile
        outbox.drain(server)
        assertEquals(OpState.CONFLICT, store.get(stale.opId)!!.state)
        assertEquals(1, server.executed.get(), "only the unclear first answer reached the target")
        outbox.paperclipAnswer(newer, PaperclipForm.confirm(newer, accept = true))
    }

    @Test fun `free text never answers a form decision`() {
        val card = paperclipCard(form)
        val e = assertFailsWith<OutboxRejected> { outbox.reply(card, "Ja") }
        assertEquals(PAPERCLIP_FORM, e.message)
        assertFailsWith<OutboxRejected> { outbox.paperclipAnswer(cockpitCard("task:x"), PaperclipForm.confirm(card, accept = true)) }
    }
}
