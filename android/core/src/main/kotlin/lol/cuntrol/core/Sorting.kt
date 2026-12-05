package lol.cuntrol.core

import org.json.JSONObject
import java.text.Collator
import java.time.Instant
import java.util.Locale

/**
 * How Veit wants a list ordered. [PRIORITY] keeps the list's own order ("Für mich":
 * most urgent first, as the cockpit; "Alle": urgent, then new, then recent). The
 * others sort within each section of a list, so what counts as new, the badge and
 * the push stay as they are.
 */
enum class CardSort(val key: String, val label: String) {
    PRIORITY("priority", "Priorität"),
    NEWEST("newest", "Neueste"),
    OLDEST("oldest", "Älteste"),
    PROJECT("project", "Projekt");

    companion object {
        fun of(key: String?): CardSort = entries.firstOrNull { it.key == key } ?: PRIORITY
    }
}

object Sorting {
    private val collator: Collator = Collator.getInstance(Locale.GERMAN).apply { strength = Collator.SECONDARY }

    /**
     * When the card last changed, in milliseconds: Cuntrol's own time of its latest
     * revision (`changed_at`), else the time its source gives. Null when neither is known.
     */
    fun changedAt(c: CockpitCard): Long? = c.changedAt?.let { (it * 1000).toLong() }
        ?: c.verifiedAt.takeIf { it.isNotBlank() }?.let { runCatching { Instant.parse(it).toEpochMilli() }.getOrNull() }

    /** [list] in the chosen order. Stable: cards that tie keep the list's own order. Unknown times go last. */
    fun cards(list: List<CockpitCard>, sort: CardSort): List<CockpitCard> = when (sort) {
        CardSort.PRIORITY -> list
        CardSort.NEWEST -> list.sortedWith(compareBy<CockpitCard> { changedAt(it) == null }.thenByDescending { changedAt(it) ?: 0L })
        CardSort.OLDEST -> list.sortedWith(compareBy<CockpitCard> { changedAt(it) == null }.thenBy { changedAt(it) ?: 0L })
        CardSort.PROJECT -> list.sortedWith(compareBy<CockpitCard> { it.project.isBlank() }.thenComparator { a, b -> collator.compare(a.project, b.project) })
    }

    /** Posteingang: [PRIORITY] keeps its own order (oldest question first); the times are when it was asked. */
    fun inbox(list: List<InboxCard>, sort: CardSort, time: (InboxCard) -> Long?): List<InboxCard> = when (sort) {
        CardSort.NEWEST -> list.sortedWith(compareBy<InboxCard> { time(it) == null }.thenByDescending { time(it) ?: 0L })
        CardSort.OLDEST -> list.sortedWith(compareBy<InboxCard> { time(it) == null }.thenBy { time(it) ?: 0L })
        CardSort.PROJECT -> list.sortedWith(compareBy<InboxCard> { it.project.isBlank() }.thenComparator { a, b -> collator.compare(a.project, b.project) })
        CardSort.PRIORITY -> list
    }
}

/**
 * "Gesehen" from this phone counts at once, also offline: the card leaves the new
 * decisions on top as soon as Veit taps, not only after the next full sync. Like the
 * server (store.mark_seen with App.attention_peers) the mark takes the card's
 * attention group along, since "Für mich" shows the group as one decision.
 *
 * It holds while the op waits or was confirmed after the data shown was fetched, and
 * only while the card still has the revision that was marked: a card that changed
 * since is new again. A refused op (conflict, failed) changes nothing.
 */
object Seen {
    fun withPending(cards: List<CockpitCard>, ops: List<Op>, fetchedAt: Long): List<CockpitCard> {
        val marks = ops.filter { it.kind == OpKind.SEEN && (it.state.active || (it.state == OpState.DONE && it.updatedAt >= fetchedAt)) }
        if (marks.isEmpty()) return cards
        val byId = cards.associateBy { it.id }
        val direct = HashMap<String, Boolean>()
        val groups = HashMap<String, Boolean>()
        for (op in marks.sortedBy { it.createdAt }) { // the latest tap on a card wins
            val c = byId[op.cardId] ?: continue
            if (c.revision != op.expected) continue
            val seen = op.flag != false
            direct[c.id] = seen
            c.attentionGroup?.let { groups[c.visibility + ":" + it] = seen }
        }
        if (direct.isEmpty()) return cards
        return cards.map { c ->
            val seen = direct[c.id] ?: c.attentionGroup?.let { groups[c.visibility + ":" + it] } ?: return@map c
            if (c.unread == !seen) c else CockpitCard(JSONObject(c.json.toString()).put("unread", !seen))
        }
    }
}
