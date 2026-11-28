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

    @Test fun `fuer mich puts seen and archived decisions below and rings only new ones`() {
        // questions.py Attention.for_me and web/app.js forMeSplit split the same way.
        val new = cockpitCard("task:new") { put("attention_group", "g-new") }
        val seen = cockpitCard("task:seen", unread = false)
        val parked = cockpitCard("task:parked", unread = false) {
            put("archived", true); put("parked", JSONObject().put("state", "parked").put("reason", "seit 30 Tagen unverändert"))
        }
        val twin = cockpitCard("task:twin") { put("archived", true); put("attention_group", "g-new") }
        val all = listOf(seen, new, parked, twin, doneCard)
        val split = Attention(all).forMe(all)
        assertEquals(listOf("task:new"), split.now.map { it.id })
        assertEquals(listOf("task:seen"), split.later.map { it.id })
        assertEquals(listOf("task:parked"), split.archived.map { it.id }, "the archived twin of an open decision stays out")
        assertEquals("seit 30 Tagen unverändert", split.archived.single().parkedReason)
        assertEquals(listOf(Target(Target.COCKPIT, "task:new")), questionsOf(sync(all, emptyList()), emptyList()).map { it.target })

        // A new revision from the writer makes the card unread again: back on top, and it rings.
        val changed = cockpitCard("task:seen", revision = "r2", unread = true)
        val again = Attention(listOf(changed, new)).forMe(listOf(changed, new))
        assertEquals(setOf("task:new", "task:seen"), again.now.map { it.id }.toSet())
        assertTrue(again.later.isEmpty())
    }

    @Test fun `fuer mich keeps a seen live codex request on top`() {
        // A Codex task blocked on Veit right now never hides under "Für später", seen or not.
        val blocked = cockpitCard("task:blocked", needsOwner = false, unread = false) {
            put("codex", JSONObject().put("state", "waiting_input").put("requests", JSONArray().put(JSONObject().put("id", 1))))
        }
        val seen = cockpitCard("task:seen", unread = false)
        val split = Attention(listOf(blocked, seen)).forMe(listOf(blocked, seen))
        assertEquals(listOf("task:blocked"), split.now.map { it.id })
        assertEquals(listOf("task:seen"), split.later.map { it.id })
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

    @Test fun `an answer from this phone that fails rings the question again`() {
        val support = supportCard()
        val data = sync(emptyList(), listOf(support))
        val first = planNotifications(emptyMap(), questionsOf(data, emptyList()), firstRun = false, now = 0)
        assertEquals(1, first.post.size)
        val outbox = Outbox(MemoryOutboxStore())
        val op = outbox.inboxAnswer(support, option = 0)
        val answering = planNotifications(first.notified, questionsOf(data, listOf(op)), firstRun = false, now = 1,
            answeredHere = answeredHereKeys(data, listOf(op)))
        assertEquals(setOf(first.post.single().key), answering.cancel)
        assertTrue(answering.notified.isEmpty())
        val failed = op.copy(state = OpState.FAILED)
        val back = planNotifications(answering.notified, questionsOf(data, listOf(failed)), firstRun = false, now = 2,
            answeredHere = answeredHereKeys(data, listOf(failed)))
        assertEquals(1, back.post.size)
    }

    @Test fun `notification answers go only onto the card state the notification showed`() {
        val support = supportCard()
        val card = cockpitCard("task:need", choices = listOf("Ja", "Nein")) { put("reply_delivery", JSONObject().put("available", true)) }
        val claude = claudeCard()
        val data = sync(listOf(card), listOf(support, claude))
        val qs = questionsOf(data, emptyList()).associateBy { it.channel }
        val s = qs.getValue(Channel.SUPPORT)
        assertEquals(ReplyMode.SUPPORT, s.reply)
        assertEquals(Triple(support.id, 1, null), (resolveAnswer(data, s.target, s.pin, 1, "Nein", null) as Resolved.Support).let { Triple(it.card.id, it.option, it.text) })
        assertEquals(Triple(support.id, null, "Nur halben Rabatt"), (resolveAnswer(data, s.target, s.pin, null, null, " Nur halben Rabatt ") as Resolved.Support).let { Triple(it.card.id, it.option, it.text) })
        assertTrue(resolveAnswer(data, s.target, s.pin, 1, "Ja", null) is Resolved.Refused)
        // A Phantasia follow-up under the same id changes the instance: the old notification cannot answer it.
        val followUp = sync(listOf(card), listOf(supportCard(token = "tokB"), claude))
        assertTrue(resolveAnswer(followUp, s.target, s.pin, 0, "Ja", null) is Resolved.Refused)

        val c = qs.getValue(Channel.COCKPIT)
        assertEquals(ReplyMode.COCKPIT, c.reply)
        assertEquals(card.id to "Nein", (resolveAnswer(data, c.target, c.pin, 1, "Nein", null) as Resolved.Cockpit).let { it.card.id to it.text })
        val newer = sync(listOf(cockpitCard("task:need", revision = "r2", choices = listOf("Ja", "Nein"))), emptyList())
        assertTrue(resolveAnswer(newer, c.target, c.pin, 0, "Ja", null) is Resolved.Refused)
        val elsewhere = sync(listOf(cockpitCard("task:need", choices = listOf("Ja", "Nein"),
            replies = listOf(Reply("other", "r1", "Nein", "delivered", "", 5.0)))), emptyList())
        assertTrue(resolveAnswer(elsewhere, c.target, c.pin, 0, "Ja", null) is Resolved.Refused)

        val q = qs.getValue(Channel.CLAUDE)
        assertEquals(ReplyMode.CLAUDE, q.reply)
        assertEquals(claude.id, (resolveAnswer(data, q.target, q.pin, null, null, null) as Resolved.Claude).card.id)
    }

    @Test fun `a waiting claude chat is answered like a support decision, any other only opened`() {
        // cuntrol/inbox.py publishes `answerable` while the chat's Stop-hook waiter waits for this question.
        val waiting = claudeCard("claude:local_x:toolu_2", answerable = true, options = listOf("Ja, deployen", "Nein"))
        val data = sync(emptyList(), listOf(waiting, claudeCard()))
        val qs = questionsOf(data, emptyList()).filter { it.channel == Channel.CLAUDE }.associateBy { it.target.id }
        val q = qs.getValue(waiting.id)
        assertEquals(ReplyMode.SUPPORT, q.reply)
        assertTrue(q.freeText)
        val chosen = resolveAnswer(data, q.target, q.pin, 0, "Ja, deployen", null) as Resolved.Support
        assertEquals(waiting.id to 0, chosen.card.id to chosen.option)
        assertEquals(ReplyMode.CLAUDE, qs.getValue("claude:local_x:toolu_1").reply)

        val outbox = Outbox(MemoryOutboxStore())
        assertEquals("Ja, deployen", outbox.inboxAnswer(waiting, option = 0).label)
        kotlin.test.assertFailsWith<OutboxRejected> { outbox.inboxAnswer(claudeCard(), text = "Ja") }
    }

    @Test fun `reply field text maps chips and numbers to options`() {
        val options = listOf("Erstatten", "Ersatz schicken", "Ablehnen")
        assertEquals(1, optionFromReply(chipLabel(1, "Ersatz schicken"), options))
        assertEquals(0, optionFromReply(chipLabel(0, "Erstatten", recommended = true), options))
        assertEquals(2, optionFromReply(" 3 ", options))
        assertEquals(0, optionFromReply("Erstatten", options))
        assertEquals(null, optionFromReply("4", options))
        assertEquals(null, optionFromReply("Bitte erst anrufen", options))
    }

    @Test fun `card pictures come along, other attachments do not`() {
        val card = cockpitCard("task:pics") {
            put("attachments", JSONArray()
                .put(JSONObject().put("type", "image").put("url", "/api/attachments/a?scope=team").put("alt", "Vorher").put("width", 800).put("height", 600))
                .put(JSONObject().put("type", "table").put("title", "Werte"))
                .put(JSONObject().put("type", "image").put("url", "https://evil.example/x.png").put("alt", "fremd"))
                .put(JSONObject().put("type", "image").put("url", "/api/attachments/b?scope=team").put("caption", "Nachher")))
        }
        assertEquals(listOf(ImageRef("/api/attachments/a?scope=team", "Vorher", 800, 600), ImageRef("/api/attachments/b?scope=team", "Nachher", 0, 0)),
            imagesOf(card))
    }

    @Test fun `notification targets survive encoding`() {
        val t = Target(Target.INBOX, "claude:local_1:toolu_2")
        assertEquals(t, Target.decode(t.encode()))
        assertEquals(null, Target.decode("evil"))
    }
}
