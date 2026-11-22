package lol.cuntrol.core

import java.time.Instant

/** One line of the conversation with the agent behind a card. */
data class ChatMessage(
    /** "me" or "agent". */
    val from: String,
    val text: String,
    /** Epoch milliseconds; 0 when unknown (shown last). */
    val at: Long,
    /** Small caption: delivery state for mine, source for the agent's. */
    val caption: String = "",
    /** ok, pending, warn: how the caption is coloured. */
    val tone: String = "",
    val opId: String? = null,
)

private fun iso(value: String?): Long = value?.let { runCatching { Instant.parse(it).toEpochMilli() }.getOrNull() } ?: 0L

/**
 * The conversation for a card, built only from what Cuntrol already records: the
 * agent's published checkpoints (outcome, changes since "seen"), the bound Codex turn
 * (live activity and result), and the owner's replies with their delivery state,
 * including those still waiting in this phone's outbox.
 */
fun chatTimeline(card: CockpitCard, ops: List<Op>): List<ChatMessage> {
    val out = ArrayList<ChatMessage>()
    val sent = card.replies.map { it.id }.toSet()
    val agent = if (card.isPaperclip) "Paperclip" else "Projektstand"
    if (card.changes.isEmpty()) {
        if (card.outcome.isNotBlank()) out += ChatMessage("agent", card.outcome, iso(card.verifiedAt), agent)
    } else {
        card.changes.forEach { out += ChatMessage("agent", it.summary, (it.at * 1000).toLong(), agent) }
    }
    for (r in card.replies) {
        val progress = r.state.let { Attention.DELIVERY_LABELS[it] ?: it }
        out += ChatMessage("me", r.body, (r.at * 1000).toLong(), progress,
            when (r.state) { "delivered", "demo" -> "ok"; "unknown", "blocked" -> "warn"; else -> "pending" }, r.id)
    }
    for (op in ops) {
        if (op.cardId != card.id || op.kind != OpKind.REPLY || op.opId in sent) continue
        out += ChatMessage("me", op.text ?: op.label, op.createdAt, when (op.state) {
            OpState.QUEUED -> "Wartet auf Verbindung"
            OpState.SENDING, OpState.CHECK -> "Wird gesendet"
            OpState.DONE -> "Gesendet"
            OpState.CONFLICT -> "Konflikt, nicht gesendet"
            OpState.FAILED -> "Nicht zugestellt"
            OpState.UNCLEAR -> "Zustellung unklar"
        }, when (op.state) { OpState.DONE -> "ok"; OpState.CONFLICT, OpState.FAILED, OpState.UNCLEAR -> "warn"; else -> "pending" }, op.opId)
    }
    // Codex output appears only for turns bound to Cuntrol's own replies (runtime.scope_runtime).
    val codex = if (card.isPaperclip) null else card.codex
    if (codex != null) {
        val observed = iso(codex.str("observed_at")).takeIf { it > 0 } ?: Long.MAX_VALUE
        codex.obj("result")?.str("text")?.takeIf { it.isNotBlank() }?.let { out += ChatMessage("agent", it, observed, "Codex") }
        codex.obj("activity")?.str("text")?.takeIf { it.isNotBlank() }?.let { out += ChatMessage("agent", it, observed, "Codex arbeitet …", "pending") }
        codex.obj("error")?.str("text")?.takeIf { it.isNotBlank() }?.let { out += ChatMessage("agent", it, observed, "Codex-Fehler", "warn") }
    }
    val sorted = out.sortedBy { if (it.at == 0L) Long.MAX_VALUE - 1 else it.at }
    // The agent's open question closes the conversation, as the next thing to answer.
    val ask = listOf(card.next.takeIf { it.isNotBlank() }?.let { "Als Nächstes: $it" },
        card.waitingOn.takeIf { it.isNotBlank() && it != card.next }?.let { "Wartet auf: $it" }).filterNotNull()
    return if (ask.isEmpty() || !card.needsOwner) sorted else sorted + ChatMessage("agent", ask.joinToString("\n"), Long.MAX_VALUE, "Offene Frage", "warn")
}

/** Conversations worth listing: cards that take replies, most recent exchange first. */
fun chats(data: SyncData, ops: List<Op>): List<CockpitCard> {
    val mine = ops.filter { it.kind == OpKind.REPLY }.groupBy { it.cardId }
    fun last(c: CockpitCard): Long = maxOf(
        c.replies.maxOfOrNull { (it.at * 1000).toLong() } ?: 0L,
        mine[c.id]?.maxOf { it.createdAt } ?: 0L,
        c.changes.maxOfOrNull { (it.at * 1000).toLong() } ?: 0L,
        iso(c.verifiedAt),
    )
    return data.cards.filter { !it.archived && it.replyAvailable && (it.replies.isNotEmpty() || it.id in mine || it.needsOwner) }
        .sortedByDescending(::last)
}
