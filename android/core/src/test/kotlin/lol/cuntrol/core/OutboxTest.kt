package lol.cuntrol.core

import org.junit.Test
import java.util.concurrent.CountDownLatch
import java.util.concurrent.Executors
import java.util.concurrent.TimeUnit
import kotlin.test.assertEquals
import kotlin.test.assertFailsWith
import kotlin.test.assertNull
import kotlin.test.assertTrue

class OutboxTest {
    private val clock = Clock()
    private val store = MemoryOutboxStore()
    private var ids = 0
    private val outbox = Outbox(store, clock::tick) { "op-${++ids}" }
    private val server = FakeLedger()

    @Test fun `a message into a Claude Desktop chat waits offline and goes out once`() {
        val chat = DesktopChat("local_11111111-2222-3333-4444-555555555555", "Shop", "shop", "Konto 1", 0, "idle", "Ruht", true, false)
        server.online = false
        val op = outbox.claudeMessage(chat, "  Bitte deployen ")
        assertEquals("Bitte deployen", op.text)
        assertEquals(OpKind.CLAUDE_MESSAGE, op.kind)
        assertFailsWith<OutboxRejected> { outbox.claudeMessage(chat, "Bitte deployen") }
        outbox.drain(server)
        assertEquals(OpState.QUEUED, store.get(op.opId)!!.state)
        server.online = true
        outbox.drain(server)
        outbox.drain(server)
        assertEquals(OpState.DONE, store.get(op.opId)!!.state)
        assertEquals(1, server.executed.get())
        assertFailsWith<OutboxRejected> { outbox.claudeMessage(chat.copy(canSend = false), "Hallo") }
        assertFailsWith<OutboxRejected> { outbox.claudeMessage(chat, "x".repeat(4001)) }
    }

    @Test fun `finished ops leave the ledger after two weeks, waiting and unclear ones stay`() {
        fun op(id: String, state: OpState, at: Long) = Op(id, OpKind.SEEN, "c", "1", label = "x", cardTitle = "t", createdAt = at, state = state)
        clock.now = 30L * 24 * 3600 * 1000
        val old = clock.now - PRUNE_AFTER_MS - 1
        store.insert(op("done-old", OpState.DONE, old))
        store.insert(op("failed-old", OpState.FAILED, old))
        store.insert(op("done-new", OpState.DONE, clock.now - 1000))
        store.insert(op("queued-old", OpState.QUEUED, old))
        store.insert(op("unclear-old", OpState.UNCLEAR, old))
        assertEquals(2, outbox.prune())
        assertEquals(setOf("done-new", "queued-old", "unclear-old"), outbox.all().map { it.opId }.toSet())
    }

    @Test fun `answer given offline is sent exactly once when the phone is back online`() {
        val card = supportCard()
        server.instances[card.id] = card.instanceKey
        server.online = false
        val op = outbox.inboxAnswer(card, option = 1)

        val offline = outbox.drain(server)
        assertTrue(offline.offline)
        assertEquals(OpState.QUEUED, store.get(op.opId)!!.state)
        assertEquals(0, server.executed.get())

        server.online = true
        outbox.drain(server)
        outbox.drain(server)
        assertEquals(OpState.DONE, store.get(op.opId)!!.state)
        assertEquals(1, server.executed.get())
        assertEquals("2) Nein", store.get(op.opId)!!.label)
    }

    @Test fun `lost response after the server executed is resolved by asking, never by sending again`() {
        val card = cockpitCard("task:a")
        server.revisions[card.id] = card.revision
        val op = outbox.reply(card, "Bitte so machen")
        server.loseNextResponse = true

        outbox.drain(server)
        assertEquals(OpState.CHECK, store.get(op.opId)!!.state)

        outbox.drain(server)
        assertEquals(OpState.DONE, store.get(op.opId)!!.state)
        assertEquals(1, server.executed.get())
        assertEquals(1, server.submits.get(), "a status question, not a second submit")
        assertEquals(1, server.statuses.get())
    }

    @Test fun `request that never reached the ledger is submitted again under the same op id`() {
        val card = cockpitCard("task:a")
        server.revisions[card.id] = card.revision
        val op = outbox.reply(card, "Los")
        server.breakNextRequest = true

        outbox.drain(server)
        assertEquals(OpState.CHECK, store.get(op.opId)!!.state)
        outbox.drain(server)
        assertEquals(OpState.DONE, store.get(op.opId)!!.state)
        assertEquals(1, server.executed.get())
        assertEquals<List<String>?>(listOf(op.opId), server.replies[card.id], "the reply id is the op id Veit's tap created")
    }

    @Test fun `op left in sending by a crash is checked after restart, not resent blindly`() {
        val card = cockpitCard("task:a")
        server.revisions[card.id] = card.revision
        val op = outbox.reply(card, "Los")
        // The app died after the request left: the server got it, the phone never saw the answer.
        store.transition(op.opId, setOf(OpState.QUEUED), OpState.SENDING, clock.tick())
        server.submit(store.get(op.opId)!!)
        assertEquals(1, server.executed.get())

        val restarted = Outbox(store, clock::tick)
        assertEquals(1, restarted.recover())
        assertEquals(OpState.CHECK, store.get(op.opId)!!.state)
        restarted.drain(server)
        assertEquals(OpState.DONE, store.get(op.opId)!!.state)
        assertEquals(1, server.executed.get())
        assertEquals(1, server.submits.get())
    }

    @Test fun `phantasia follow-up under the same question id is a conflict and gets its own answer`() {
        val first = supportCard(token = "tokA")
        val op = outbox.inboxAnswer(first, option = 0)
        // While the phone was offline Phantasia asked a follow-up: same id, new token.
        val followUp = supportCard(token = "tokB")
        server.instances[followUp.id] = followUp.instanceKey

        outbox.drain(server)
        assertEquals(OpState.CONFLICT, store.get(op.opId)!!.state)
        assertEquals(0, server.executed.get(), "never silently onto the follow-up")

        val again = outbox.inboxAnswer(followUp, option = 1)
        outbox.drain(server)
        assertEquals(OpState.DONE, store.get(again.opId)!!.state)
        assertEquals(1, server.executed.get())
    }

    @Test fun `changed card revision is a conflict`() {
        val card = cockpitCard("task:a", revision = "r1")
        server.revisions[card.id] = "r2"
        val op = outbox.reply(card, "Ja")
        outbox.drain(server)
        assertEquals(OpState.CONFLICT, store.get(op.opId)!!.state)
        assertEquals("changed", store.get(op.opId)!!.result)
        assertEquals(0, server.executed.get())
    }

    @Test fun `reply given elsewhere in the meantime is a conflict`() {
        val card = cockpitCard("task:a", replies = listOf(Reply("old", "r0", "früher", "delivered", "", 1.0)))
        server.revisions[card.id] = card.revision
        server.replies[card.id] = mutableListOf("old", "from-desktop")
        val op = outbox.reply(card, "Ja")
        outbox.drain(server)
        assertEquals(OpState.CONFLICT, store.get(op.opId)!!.state)
        assertEquals("answered", store.get(op.opId)!!.result)
    }

    @Test fun `two replies queued on the phone do not conflict with each other`() {
        val card = cockpitCard("task:a")
        server.revisions[card.id] = card.revision
        val a = outbox.reply(card, "Erstens")
        val b = outbox.reply(card, "Zweitens")
        assertTrue(a.opId in b.knownReplies)
        outbox.drain(server)
        assertEquals(OpState.DONE, store.get(a.opId)!!.state)
        assertEquals(OpState.DONE, store.get(b.opId)!!.state)
    }

    @Test fun `unclear delivery at the target stays unclear and is never retried`() {
        val card = supportCard()
        server.instances[card.id] = card.instanceKey
        server.targetUnclear = true
        val op = outbox.inboxAnswer(card, text = "Bitte anrufen")
        repeat(3) { outbox.drain(server) }
        assertEquals(OpState.UNCLEAR, store.get(op.opId)!!.state)
        assertEquals(1, server.submits.get())
        assertEquals(0, server.statuses.get())
    }

    @Test fun `foreground sync and background worker draining at once send each op once`() {
        val cards = (1..20).map { cockpitCard("task:$it") }
        cards.forEach { server.revisions[it.id] = it.revision }
        cards.forEach { outbox.reply(it, "Antwort ${it.id}") }
        // Two engines over one store: the claim is the store's compare-and-set.
        val second = Outbox(store, clock::tick)
        val pool = Executors.newFixedThreadPool(2)
        val start = CountDownLatch(1)
        listOf(outbox, second).forEach { engine -> pool.submit { start.await(); engine.drain(server) } }
        start.countDown()
        pool.shutdown()
        assertTrue(pool.awaitTermination(10, TimeUnit.SECONDS))
        assertEquals(20, server.executed.get())
        assertEquals(20, server.submits.get())
        assertTrue(store.all().all { it.state == OpState.DONE })
    }

    @Test fun `second answer to the same question instance is refused on the phone`() {
        val card = supportCard()
        outbox.inboxAnswer(card, option = 0)
        assertFailsWith<OutboxRejected> { outbox.inboxAnswer(card, option = 1) }
        val choice = cockpitCard("task:c", choices = listOf("Ja", "Nein"))
        outbox.reply(choice, "Ja")
        assertFailsWith<OutboxRejected> { outbox.reply(choice, "Nein") }
    }

    @Test fun `paperclip decisions with a form are not answered with free text`() {
        val card = cockpitCard("paperclip-attention-issue_thread_interaction-x") {
            put("paperclip_confirmation", org.json.JSONObject().put("prompt", "Freigeben?"))
        }
        assertFailsWith<OutboxRejected> { outbox.reply(card, "Ja") }
    }

    @Test fun `closed or hidden question cannot be answered`() {
        assertFailsWith<OutboxRejected> { outbox.inboxAnswer(supportCard(needsOwner = false), option = 0) }
        assertFailsWith<OutboxRejected> { outbox.inboxAnswer(claudeCard(), option = 0) }
        assertFailsWith<OutboxRejected> { outbox.inboxAnswer(supportCard(), option = 5) }
    }

    @Test fun `claude questions queue open and hide, keyed by instance`() {
        val card = claudeCard()
        server.instances[card.id] = card.instanceKey
        val open = outbox.inboxOpen(card)
        assertFailsWith<OutboxRejected> { outbox.inboxOpen(card) }
        val hide = outbox.inboxDismiss(card, undo = false)
        assertEquals(card.instanceKey, open.expected)
        outbox.drain(server)
        assertEquals(OpState.DONE, store.get(open.opId)!!.state)
        assertEquals(OpState.DONE, store.get(hide.opId)!!.state)
    }

    @Test fun `queued op can be withdrawn, op in flight cannot`() {
        val card = cockpitCard("task:a")
        val op = outbox.reply(card, "Ja")
        assertTrue(outbox.discard(op.opId))
        assertNull(store.get(op.opId))
        val other = outbox.reply(card, "Nein")
        store.transition(other.opId, setOf(OpState.QUEUED), OpState.SENDING, clock.tick())
        assertEquals(false, outbox.discard(other.opId))
    }

    @Test fun `op survives a round trip through its stored form`() {
        val op = outbox.inboxAnswer(supportCard(), text = "Bitte \"so\" ✓")
        assertEquals(op, Op.fromJson(op.toJson()))
        val wire = op.wireBody()
        assertEquals("inbox_answer", wire.getString("kind"))
        assertTrue(!wire.has("label") && !wire.has("state"))
    }
}
