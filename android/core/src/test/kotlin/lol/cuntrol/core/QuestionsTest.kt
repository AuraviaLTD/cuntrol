package lol.cuntrol.core

import org.json.JSONArray
import org.json.JSONObject
import org.junit.Test
import java.time.LocalDate
import java.time.ZoneOffset
import kotlin.test.assertEquals
import kotlin.test.assertTrue

class QuestionsTest {
    private fun sync(cards: List<CockpitCard>, inbox: List<InboxCard>) = SyncData(JSONObject()
        .put("cockpit", JSONObject().put("cards", JSONArray(cards.map { it.json })))
        .put("inbox", JSONObject().put("cards", JSONArray(inbox.map { it.json }))))

    private val attentionCard = cockpitCard("task:need", choices = listOf("Ja", "Nein"))
    private val doneCard = cockpitCard("task:done", status = "Done")
    private val answered = cockpitCard("task:answered", replies = listOf(Reply("x", "r1", "ok", "delivered", "", 1.0)))
    private val working = cockpitCard("task:working") { put("codex", JSONObject().put("state", "active")) }
    private val waitingCodex = cockpitCard("task:codex", needsOwner = false) {
        put("codex", JSONObject().put("state", "waiting_approval").put("requests", JSONArray().put(JSONObject().put("id", 1))))
    }

    @Test fun `fuer mich follows the cockpit rules`() {
        val all = listOf(attentionCard, doneCard, answered, working, waitingCodex)
        val ids = Attention(all).attentionCards(all).map { it.id }
        assertEquals(listOf("task:need", "task:codex"), ids)
        assertEquals(listOf("task:codex"), Attention(all).attentionCards(all, locallyAnswered = setOf("task:need")).map { it.id })
    }

    @Test fun `critical deadline today sorts first`() {
        val critical = cockpitCard("task:crit") { put("urgency", "critical"); put("due_on", "2026-11-22") }
        val all = listOf(attentionCard, critical)
        val a = Attention(all, zone = ZoneOffset.UTC, today = LocalDate.parse("2026-11-22"))
        assertEquals("task:crit", a.attentionCards(all).first().id)
        assertTrue(a.isDueCritical(critical))
    }

    @Test fun `choice tones match the cockpit`() {
        assertEquals("positive", Attention.choiceTone("Ja, freigeben"))
        assertEquals("negative", Attention.choiceTone("Nein danke"))
        assertEquals("negative", Attention.choiceTone("Ich brauche das nicht"))
        assertEquals("neutral", Attention.choiceTone("Später entscheiden"))
        assertEquals(listOf("Ja", "Vielleicht", "Nein"), Attention.orderedChoices(listOf("Nein", "Vielleicht", "Ja")))
    }

    @Test fun `questions cover support, claude and cockpit and skip what this phone answered`() {
        val support = supportCard()
        val claude = claudeCard()
        val data = sync(listOf(attentionCard), listOf(support, claude))
        assertEquals(3, questionsOf(data, emptyList()).size)
        val answeredHere = Outbox(MemoryOutboxStore()).inboxAnswer(support, option = 0)
        val left = questionsOf(data, listOf(answeredHere))
        assertEquals(listOf(Channel.CLAUDE, Channel.COCKPIT), left.map { it.channel })
        assertEquals(Target(Target.COCKPIT, "task:need"), left.last().target)
        assertEquals(listOf("Ja", "Nein"), left.last().options)
    }

    @Test fun `first sync is quiet, new questions ring once, closed ones are removed`() {
        val q1 = questionsOf(sync(listOf(attentionCard), emptyList()), emptyList())
        val first = planNotifications(emptyMap(), q1, firstRun = true, now = 0)
        assertTrue(first.post.isEmpty())

        val withSupport = questionsOf(sync(listOf(attentionCard), listOf(supportCard())), emptyList())
        val second = planNotifications(first.notified, withSupport, firstRun = false, now = 1000)
        assertEquals(listOf(Channel.SUPPORT), second.post.map { it.channel })

        val again = planNotifications(second.notified, withSupport, firstRun = false, now = 2000)
        assertTrue(again.post.isEmpty())

        val supportOnly = questionsOf(sync(emptyList(), listOf(supportCard())), emptyList())
        val closed = planNotifications(again.notified, supportOnly, firstRun = false, now = 3000)
        assertEquals(1, closed.cancel.size)
        assertTrue(closed.cancel.single().startsWith("c:"))
    }

    @Test fun `phantasia follow-up under the same id rings again`() {
        val before = questionsOf(sync(emptyList(), listOf(supportCard(token = "A"))), emptyList())
        val plan = planNotifications(emptyMap(), before, firstRun = true, now = 0)
        val after = questionsOf(sync(emptyList(), listOf(supportCard(token = "B"))), emptyList())
        val next = planNotifications(plan.notified, after, firstRun = false, now = 1)
        assertEquals(1, next.post.size)
        assertEquals(Target(Target.INBOX, "phantasia:7:q1"), next.post.single().target)
    }

    @Test fun `alerts and to-dos ring, sms waits never do`() {
        fun card(type: String, needsOwner: Boolean = true) = InboxCard(JSONObject().put("id", "x:$type").put("type", type)
            .put("title", "T $type").put("kind", "Execution").put("needs_owner", needsOwner).put("case", 3).put("asked_at", "2026-11-22T00:00:00Z"))
        val q = questionsOf(sync(emptyList(), listOf(card("alarm"), card("todo"), card("sms_wait"), card("sms_wait", needsOwner = false))), emptyList())
        assertEquals(listOf("NEBULITE Support · Störung", "To-do · C3"), q.map { it.title })
        assertTrue(q.all { it.channel == Channel.SUPPORT })
    }

    @Test fun `chat shows the agent's updates, my replies and what waits in the outbox`() {
        val card = cockpitCard("task:chat", replies = listOf(Reply("r1", "r1", "Bitte weiter", "delivered", "", 2000.0))) {
            put("outcome", "Entwurf fertig"); put("verified_at", "1970-01-01T00:16:40Z"); put("next", "Freigeben?")
        }
        val queued = Outbox(MemoryOutboxStore(), { 3_000_000L }).reply(card, "Ja, freigeben")
        val lines = chatTimeline(card, listOf(queued))
        assertEquals(listOf("agent", "me", "me", "agent"), lines.map { it.from })
        assertEquals(listOf("Entwurf fertig", "Bitte weiter", "Ja, freigeben"), lines.take(3).map { it.text })
        assertEquals("Wartet auf Verbindung", lines[2].caption)
        assertEquals("Offene Frage", lines.last().caption)
        assertEquals(listOf("task:chat"), chats(sync(listOf(card), emptyList()), emptyList()).map { it.id })
    }

    @Test fun `notification targets survive encoding`() {
        val t = Target(Target.INBOX, "claude:local_1:toolu_2")
        assertEquals(t, Target.decode(t.encode()))
        assertEquals(null, Target.decode("evil"))
    }
}
