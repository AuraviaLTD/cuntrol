package lol.cuntrol.core

import org.json.JSONObject
import org.junit.Test
import kotlin.test.assertEquals
import kotlin.test.assertFalse
import kotlin.test.assertSame
import kotlin.test.assertTrue

class SortingTest {
    private fun card(id: String, project: String = "Demo", changed: Double? = null, verified: String? = null,
                     group: String? = null, unread: Boolean = true, revision: String = "r1") =
        cockpitCard(id, revision = revision, unread = unread) {
            put("project", project)
            if (changed != null) put("changed_at", changed)
            if (verified != null) put("verified_at", verified)
            if (group != null) put("attention_group", group)
        }

    private fun seenOp(card: CockpitCard, state: OpState = OpState.QUEUED, updated: Long = 0, flag: Boolean = true) =
        Op("op-" + card.id + "-" + state + flag, OpKind.SEEN, card.id, card.revision, flag = flag, label = "Gesehen",
            cardTitle = card.title, createdAt = updated, updatedAt = updated, state = state)

    @Test fun `priority keeps the list's own order`() {
        val list = listOf(card("b", changed = 1.0), card("a", changed = 3.0))
        assertSame(list, Sorting.cards(list, CardSort.PRIORITY))
        assertEquals(CardSort.PRIORITY, CardSort.of(null))
        assertEquals(CardSort.PRIORITY, CardSort.of("nonsense"))
        assertEquals(CardSort.NEWEST, CardSort.of("newest"))
    }

    @Test fun `newest and oldest use Cuntrol's change time, else the source's, unknown last`() {
        val old = card("old", changed = 1_000.0)
        val fresh = card("fresh", changed = 3_000.0)
        val sourceOnly = card("source", verified = "1970-01-01T00:33:20Z") // 2000 s
        val unknown = card("unknown")
        val list = listOf(unknown, old, sourceOnly, fresh)
        assertEquals(listOf("fresh", "source", "old", "unknown"), Sorting.cards(list, CardSort.NEWEST).map { it.id })
        assertEquals(listOf("old", "source", "fresh", "unknown"), Sorting.cards(list, CardSort.OLDEST).map { it.id })
        assertEquals(2_000_000L, Sorting.changedAt(sourceOnly))
    }

    @Test fun `project sorts alphabetically German style and keeps order within a project`() {
        val list = listOf(card("z1", "Zebra"), card("u1", "Übersee"), card("a1", "anton"), card("blank", ""), card("a2", "Anton"))
        assertEquals(listOf("a1", "a2", "u1", "z1", "blank"), Sorting.cards(list, CardSort.PROJECT).map { it.id })
    }

    @Test fun `inbox sorts by the time asked`() {
        fun inbox(id: String, at: String) = InboxCard(JSONObject().put("id", id).put("asked_at", at).put("project", "P"))
        val list = listOf(inbox("mid", "2026-12-02T00:00:00Z"), inbox("old", "2026-12-01T00:00:00Z"), inbox("new", "2026-12-03T00:00:00Z"))
        val time = { c: InboxCard -> java.time.Instant.parse(c.askedAt).toEpochMilli() }
        assertEquals(listOf("new", "mid", "old"), Sorting.inbox(list, CardSort.NEWEST, time).map { it.id })
        assertEquals(listOf("old", "mid", "new"), Sorting.inbox(list, CardSort.OLDEST, time).map { it.id })
        assertSame(list, Sorting.inbox(list, CardSort.PRIORITY, time))
    }

    @Test fun `a seen tap moves the card and its whole group below at once`() {
        val one = card("g1", group = "same")
        val twin = card("g2", group = "same")
        val other = card("other")
        val cards = listOf(one, twin, other)
        val shown = Seen.withPending(cards, listOf(seenOp(twin)), fetchedAt = 10)
        assertEquals(listOf(false, false, true), shown.map { it.unread })
        // Für mich: only the other decision stays on top.
        val split = Attention(shown).forMe(shown)
        assertEquals(listOf("other"), split.now.map { it.id })
        assertEquals(1, split.later.size)
    }

    @Test fun `a seen mark counts only on the revision tapped and only until the next sync shows it`() {
        val card = card("c", revision = "r2")
        val stale = seenOp(card("c", revision = "r1"))
        assertTrue(Seen.withPending(listOf(card), listOf(stale), 0).single().unread)
        // Confirmed after the data shown was fetched: still applies. Before it: the server's state counts.
        assertFalse(Seen.withPending(listOf(card), listOf(seenOp(card, OpState.DONE, updated = 20)), 10).single().unread)
        assertTrue(Seen.withPending(listOf(card), listOf(seenOp(card, OpState.DONE, updated = 5)), 10).single().unread)
        // Refused: nothing changes.
        assertTrue(Seen.withPending(listOf(card), listOf(seenOp(card, OpState.CONFLICT, updated = 20)), 10).single().unread)
    }

    @Test fun `undoing seen on this phone makes it new again`() {
        val card = card("c", unread = false)
        assertTrue(Seen.withPending(listOf(card), listOf(seenOp(card, flag = false)), 0).single().unread)
        assertSame(card, Seen.withPending(listOf(card), emptyList(), 0).single())
    }
}
