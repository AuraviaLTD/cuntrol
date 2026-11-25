package lol.cuntrol.core

import org.json.JSONObject
import java.text.Normalizer
import java.util.Locale

/**
 * Three priorities, as in cuntrol/priority.py and cuntrol/web/cardfilter.js.
 * A source's `urgency` maps onto them: critical and urgent are "Dringend", low is
 * "Egal", anything else "Normal". Cuntrol sends the result as `priority`; the
 * owner's hand-set value wins over the source.
 */
object Priority {
    const val URGENT = "urgent"
    const val NORMAL = "normal"
    const val LOW = "low"
    val LEVELS = listOf(URGENT, NORMAL, LOW)
    val LABELS = mapOf(URGENT to "Dringend", NORMAL to "Normal", LOW to "Egal")

    fun fromUrgency(urgency: String?): String = when (urgency) {
        "urgent", "critical" -> URGENT
        "low" -> LOW
        else -> NORMAL
    }

    /** Cards with this phone's queued priority already applied, so the list moves at once, also offline. */
    fun withPending(cards: List<CockpitCard>, ops: List<Op>): List<CockpitCard> {
        val pending = ops.filter { it.kind == OpKind.PRIORITY && it.state.active }
            .sortedBy { it.createdAt }.associate { it.cardId to (it.text ?: "") }
        if (pending.isEmpty()) return cards
        // The server sets a whole attention group at once ("Für mich" shows it as one card).
        val byGroup = cards.filter { it.id in pending && it.attentionGroup != null }
            .associate { (it.visibility + ":" + it.attentionGroup) to pending.getValue(it.id) }
        return cards.map { c ->
            val level = pending[c.id] ?: c.attentionGroup?.let { byGroup[c.visibility + ":" + it] } ?: return@map c
            val shown = level.takeIf { it in LEVELS } ?: c.prioritySource
            if (shown == c.priority) c else CockpitCard(JSONObject(c.json.toString()).put("priority", shown)
                .put("priority_manual", if (shown == c.prioritySource) JSONObject.NULL else shown))
        }
    }
}

/**
 * The cockpit's search (cuntrol/web/cardfilter.js): every word of the query must
 * appear somewhere in the card's text, in any order. Case, accents and ß do not
 * matter, so "ruckerstattung" finds "Rückerstattung".
 */
object Search {
    private val MARKS = Regex("\\p{M}+")
    private val SPACE = Regex("\\s+")

    fun normalize(text: String): String =
        MARKS.replace(Normalizer.normalize(text.lowercase(Locale.GERMAN).replace("ß", "ss"), Normalizer.Form.NFD), "")

    fun terms(query: String): List<String> = normalize(query).split(SPACE).filter { it.isNotEmpty() }

    fun matches(fields: List<String?>, query: String): Boolean {
        val terms = terms(query)
        if (terms.isEmpty()) return true
        val haystack = normalize(fields.filterNot { it.isNullOrEmpty() }.joinToString(" \u0000 "))
        return terms.all { haystack.contains(it) }
    }

    /** Title, project, texts, source, id (gmail:, paperclip-, notify-), mail and the priority's name. */
    fun cockpitText(c: CockpitCard): List<String?> = listOf(
        c.id, c.title, c.project, c.source, c.outcome, c.next, c.waitingOn, c.details,
        c.json.str("mail_subject"), c.json.str("mail_from"), c.json.str("mail_to"), c.json.str("mail_preview"),
        Priority.LABELS[c.priority],
    ) + c.json.arr("attachments").objects().map { a ->
        listOf(a.text("title"), a.text("caption"), a.arr("rows").toString(),
            a.arr("items").objects().joinToString(" ") { "${it.text("label")} ${it.text("value")} ${it.text("detail")}" }).joinToString(" ")
    }

    private val INBOX_TYPES = mapOf("phantasia" to "NEBULITE Support", "claude" to "Claude", "alarm" to "Störung Support",
        "todo" to "To-do", "sms_wait" to "Wartet auf SMS", "claude-chat" to "Claude-Chat")

    fun inboxText(c: InboxCard): List<String?> = listOf(
        c.id, c.title, c.project, c.outcome, c.next, c.question, c.customer, c.chatTitle, c.chat,
        c.case?.let { "C$it" }, c.answer, c.todoKind, INBOX_TYPES[c.type] ?: c.type,
    ) + c.options

    fun cockpit(cards: List<CockpitCard>, query: String, priority: String? = null): List<CockpitCard> =
        cards.filter { (priority !in Priority.LEVELS || it.priority == priority) && matches(cockpitText(it), query) }

    fun inbox(cards: List<InboxCard>, query: String): List<InboxCard> = cards.filter { matches(inboxText(it), query) }
}
