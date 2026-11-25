package lol.cuntrol.core

import java.security.MessageDigest

/** Where a tap on a notification leads: exactly one card. */
data class Target(val area: String, val id: String) {
    fun encode(): String = "$area:$id"

    companion object {
        const val COCKPIT = "cockpit"
        const val INBOX = "inbox"
        const val OUTBOX = "outbox"

        fun decode(value: String?): Target? {
            val area = value?.substringBefore(':', "") ?: return null
            val id = value.substringAfter(':', "")
            return if (area in setOf(COCKPIT, INBOX, OUTBOX) && id.isNotEmpty()) Target(area, id) else null
        }
    }
}

enum class Channel(val id: String, val label: String) {
    SUPPORT("support", "NEBULITE Support"),
    CLAUDE("claude", "Claude-Fragen"),
    COCKPIT("cockpit", "Für mich"),
}

/** One open owner question, as a notification shows it. */
data class Question(
    val key: String,
    val target: Target,
    val channel: Channel,
    val title: String,
    val text: String,
    val options: List<String> = emptyList(),
    val recommended: Int? = null,
    val urgent: Boolean = false,
)

fun sha(text: String): String =
    MessageDigest.getInstance("SHA-256").digest(text.toByteArray()).joinToString("") { "%02x".format(it) }.take(32)

/** Every open owner question in one sync, minus those answered from this phone. */
fun questionsOf(data: SyncData, outbox: List<Op>, attention: Attention = Attention(data.cards, data.demo)): List<Question> {
    val answeredHere = outbox.filter { it.kind.isAnswer && it.state != OpState.CONFLICT && it.state != OpState.FAILED }
    val answeredInstances = answeredHere.map { it.cardId to it.expected }.toSet()
    val out = ArrayList<Question>()
    for (c in data.inboxCards) {
        if (!c.isOpen || c.isChat || c.isSmsWait || (c.id to c.instanceKey) in answeredInstances) continue
        val key = "i:" + sha(c.instanceKey)
        val target = Target(Target.INBOX, c.id)
        out += when {
            c.isSupport -> Question(
                key, target, Channel.SUPPORT,
                title = "NEBULITE Support · C${c.case ?: "?"}" + (if (c.customer.isNotEmpty()) " · ${c.customer}" else ""),
                text = c.question.ifEmpty { c.title }, options = c.options, recommended = c.recommended,
                urgent = c.urgency == "urgent" || c.urgency == "critical",
            )
            c.isAlarm -> Question(key, target, Channel.SUPPORT, "NEBULITE Support · Störung", c.title + (if (c.outcome.isNotEmpty()) "\n" + c.outcome else ""), urgent = true)
            c.isTodo -> Question(key, target, Channel.SUPPORT, "To-do · C${c.case ?: "?"}" + (if (c.customer.isNotEmpty()) " · ${c.customer}" else ""), c.title)
            c.isClaude -> Question(key, target, Channel.CLAUDE, "Claude · " + c.chatTitle.ifEmpty { c.project }, c.title, options = c.options)
            else -> continue // SMS waits and anything new: shown in the app, never rung
        }
    }
    val answeredCards = answeredHere.filter { it.kind == OpKind.REPLY }.map { it.cardId }.toSet()
    for (c in attention.attentionCards(data.cards.filter { !it.archived }, answeredCards)) {
        if (attention.isLow(c)) continue // priority "Egal": shown in the app, never rung
        // A reworded question (new title, next step or choices) is a new question; a new outcome text is not.
        val key = "c:" + sha(c.id + "\u0000" + c.title + "\u0000" + c.next + "\u0000" + c.choices.joinToString("\u0001"))
        out += Question(
            key = key, target = Target(Target.COCKPIT, c.id), channel = Channel.COCKPIT,
            title = c.project.ifEmpty { "Cuntrol" } + if (c.visibility == "private") " · privat" else "",
            text = c.title + if (c.next.isNotEmpty()) "\n" + c.next else "",
            options = attention.cardChoices(c), urgent = attention.urgencyRank(c) > 0,
        )
    }
    return out
}

data class NotificationPlan(
    /** New questions to show. */
    val post: List<Question>,
    /** Notification keys whose question is no longer open: remove them from the shade. */
    val cancel: Set<String>,
    /** Updated memory: key to the time it was last seen open. */
    val notified: Map<String, Long>,
)

/**
 * Decide what to show after a sync. The first sync on a device starts quiet, like a
 * newly subscribed browser. A question that disappears for a while (one missing
 * feeder run) is remembered for two days and does not ring again when it returns.
 */
fun planNotifications(previous: Map<String, Long>, questions: List<Question>, firstRun: Boolean, now: Long): NotificationPlan {
    val current = questions.associateBy { it.key }
    val post = if (firstRun) emptyList() else questions.filter { it.key !in previous }
    val cancel = previous.keys.filter { it !in current }.toSet()
    val notified = previous.filter { (k, at) -> k in current || now - at < 2 * 86_400_000L }.toMutableMap()
    for (k in current.keys) notified[k] = now
    return NotificationPlan(post, cancel, notified)
}
