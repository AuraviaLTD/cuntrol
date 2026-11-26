package lol.cuntrol.core

import org.json.JSONObject
import java.time.Instant
import java.time.LocalDate
import java.time.ZoneId

/** "Für mich", split by [Attention.forMe]. */
data class ForMe(val now: List<CockpitCard>, val later: List<CockpitCard>, val archived: List<CockpitCard>)

/**
 * The cockpit's "Für mich" rules, ported from cuntrol/web/app.js so the phone
 * shows the same cards offline. Keep this in step with isAttention,
 * attentionCards and the reply helpers there.
 */
class Attention(
    private val all: List<CockpitCard>,
    private val demo: Boolean = false,
    private val zone: ZoneId = ZoneId.systemDefault(),
    private val today: LocalDate = LocalDate.now(zone),
) {
    private fun codexRuntime(c: CockpitCard): JSONObject? = if (!c.isPaperclip) c.codex else null

    private fun runtimeState(c: CockpitCard): String? {
        val r = codexRuntime(c) ?: return null
        return if (r.bool("stale") == true) "stale" else r.str("state") ?: "unknown"
    }

    fun hasActiveWork(c: CockpitCard): Boolean {
        val r = codexRuntime(c)
        val state = runtimeState(c)
        if (r != null && state == "active" && r.bool("active_for_card") != false) return true
        val group = c.attentionGroup ?: return false
        return state == "active" || all.any {
            it.id != c.id && it.attentionGroup == group && it.visibility == c.visibility && runtimeState(it) == "active"
        }
    }

    fun isWorking(c: CockpitCard): Boolean {
        if (c.sourceError != null && c.isPaperclip) return false
        if (c.id.startsWith("paperclip-issue-") && c.paperclipExecution != null) return c.paperclipExecution == "running"
        if (c.goalPrimary) return c.goalWorkState == "running"
        val state = runtimeState(c)
        return hasActiveWork(c) || (c.status == "In Progress" && (codexRuntime(c) == null || state == "unknown" || state == "stale"))
    }

    fun cardCodexRequests(c: CockpitCard): List<JSONObject> =
        (codexRuntime(c)?.arr("requests")?.objects() ?: emptyList()).filter { it.str("request_scope") != "owner" }

    fun hasRuntimeRequest(c: CockpitCard): Boolean {
        val r = codexRuntime(c) ?: return false
        if (r.bool("stale") == true || r.str("state") !in setOf("waiting_input", "waiting_approval")) return false
        return cardCodexRequests(c).any { it.obj("response")?.str("state") !in setOf("accepted", "delivered", "completed") }
    }

    fun isAttention(c: CockpitCard): Boolean =
        if (c.isPaperclip) c.id.startsWith("paperclip-attention-") && c.needsOwner && c.status != "Done"
        else !hasActiveWork(c) && (c.needsOwner || hasRuntimeRequest(c))

    fun isOpen(c: CockpitCard): Boolean = c.status != "Done"

    /** An earlier answer to the same native Paperclip decision that is still on its way or unclear (web: unresolvedNativeReply). */
    fun unresolvedNativeReply(c: CockpitCard): Reply? =
        if (c.id.startsWith(PAPERCLIP_DECISION))
            c.replies.firstOrNull { it.state in setOf("sending", "queued", "unknown") } else null

    /**
     * The Paperclip form is offered (web: paperclipForm): an open decision with a
     * confirmation or questions, readable source, delivery set up, and no answer that
     * was sent or may still arrive. An unresolved one holds the form back instead.
     */
    fun paperclipFormOpen(c: CockpitCard): Boolean =
        c.paperclipForm && c.sourceError == null && c.replyAvailable && c.id.startsWith("paperclip-attention-") &&
            c.needsOwner && unresolvedNativeReply(c) == null && !answerWasSubmitted(c) &&
            (c.paperclipConfirmation != null || c.paperclipQuestions.isNotEmpty())

    fun currentReply(c: CockpitCard): Reply? = unresolvedNativeReply(c) ?: c.replies.firstOrNull { it.revision == c.revision }

    fun isAnswered(c: CockpitCard): Boolean {
        val latest = currentReply(c)
        return latest?.state == "delivered" || (demo && latest?.state == "demo")
    }

    fun answerIsPending(c: CockpitCard): Boolean = currentReply(c)?.state in setOf("sending", "queued")

    fun answerWasSubmitted(c: CockpitCard): Boolean =
        currentReply(c)?.state in setOf("sending", "queued", "unknown", "delivered") || (demo && currentReply(c)?.state == "demo")

    fun isDueCritical(c: CockpitCard): Boolean {
        if (!isOpen(c) || c.urgency != "critical" || c.priority != Priority.URGENT) return false
        val dueAt = c.dueAt
        if (dueAt == null) {
            val on = c.dueOn ?: return false
            return runCatching { !LocalDate.parse(on).isAfter(today) }.getOrDefault(false)
        }
        return runCatching { !Instant.parse(dueAt).atZone(zone).toLocalDate().isAfter(today) }.getOrDefault(false)
    }

    /** 3 today critical, 2 critical, 1 urgent, 0 normal, -1 low ("Egal", also when set by hand). */
    fun urgencyRank(c: CockpitCard): Int = when {
        !isOpen(c) -> 0
        c.priority == Priority.LOW -> -1
        c.priority != Priority.URGENT -> 0
        isDueCritical(c) -> 3
        c.urgency == "critical" -> 2
        else -> 1
    }

    /** Priority "Egal": folded away at the bottom of "Für mich", not counted, never rung. */
    fun isLow(c: CockpitCard): Boolean = c.priority == Priority.LOW

    /** Choices the card offers on its face (web: cardChoices). */
    fun cardChoices(c: CockpitCard): List<String> {
        if (c.isPaperclip || !isOpen(c) || c.ownerUnavailable || hasRuntimeRequest(c) || answerWasSubmitted(c)) return emptyList()
        if (c.threadId == null && !demo) return emptyList()
        return if (c.needsOwner) orderedChoices(c.choices) else emptyList()
    }

    /** Cards with the same key are one decision: "Für mich" shows the first. */
    fun attentionKey(c: CockpitCard): String = (if (c.visibility == "private") "private:" else "team:") +
        (if (hasRuntimeRequest(c) && c.threadId != null) "codex:" + c.threadId else c.attentionGroup ?: c.id)

    /**
     * "Für mich" in three parts (web: forMeSplit, questions.py: Attention.for_me).
     * [ForMe.now]: decisions not seen since they last changed, in [attentionCards]
     * order, plus live Codex requests (a task is blocked on them, seen or not);
     * [ForMe.later]: the rest once marked seen; [ForMe.archived]: archived
     * ones (the tidy rule's parked ones too) that are not also open as an active
     * card. Only `now` counts and rings. A new revision makes a card unread again,
     * so it moves back up by itself.
     */
    fun forMe(cards: List<CockpitCard>, locallyAnswered: Set<String> = emptySet()): ForMe {
        val active = attentionCards(cards.filter { !it.archived }, locallyAnswered)
        val keys = active.map(::attentionKey).toSet()
        val archived = attentionCards(cards.filter { it.archived }, locallyAnswered).filter { attentionKey(it) !in keys }
        val now = { c: CockpitCard -> c.unread || hasRuntimeRequest(c) }
        return ForMe(active.filter(now), active.filterNot(now), archived)
    }

    /**
     * "Für mich": open owner decisions, most urgent first, without duplicates.
     * [locallyAnswered] holds cards with an answer waiting in the phone's outbox;
     * like a pending server reply they leave the list.
     */
    fun attentionCards(cards: List<CockpitCard>, locallyAnswered: Set<String> = emptySet()): List<CockpitCard> {
        val items = cards.filter { (isOpen(it) || hasRuntimeRequest(it)) && isAttention(it) }
            .sortedByDescending { urgencyRank(it) }
        val tasks = items.filter { it.kind != "Project" }
        val keys = HashSet<String>()
        return items.filter { c ->
            if ((isAnswered(c) || answerIsPending(c) || c.id in locallyAnswered) && !isDueCritical(c) && !hasRuntimeRequest(c)) return@filter false
            if (c.kind == "Project" && tasks.any { t ->
                    (t.visibility == "private") == (c.visibility == "private") &&
                        ((t.threadId == c.threadId && t.project == c.project) || (c.attentionGroup != null && t.attentionGroup == c.attentionGroup)) &&
                        (!isDueCritical(c) || isDueCritical(t))
                }) return@filter false
            keys.add(attentionKey(c))
        }
    }

    /** The badge the cockpit shows on a card. */
    fun badge(c: CockpitCard): String {
        val answered = isAnswered(c)
        val pending = answerIsPending(c)
        val needs = (isAttention(c) && !answered && !pending) || hasRuntimeRequest(c)
        return when {
            isWorking(c) -> "In Arbeit"
            pending -> "Wartet auf Zustellung"
            codexRuntime(c) != null -> STATUS_LABELS[c.status] ?: c.status
            answered -> "Beantwortet"
            needs -> if (c.needsOwner) "Braucht dich" else "Blockiert"
            c.unread -> "Neu"
            else -> STATUS_LABELS[c.status] ?: c.status
        }
    }

    fun needsMe(c: CockpitCard): Boolean = (isAttention(c) && !isAnswered(c) && !answerIsPending(c)) || hasRuntimeRequest(c)

    companion object {
        val STATUS_LABELS = linkedMapOf(
            "To-Do" to "Als Nächstes", "In Progress" to "In Arbeit", "Waiting" to "Wartet",
            "BLOCKER" to "Blockiert", "Done" to "Erledigt", "Failed" to "Fehlgeschlagen",
        )
        val DELIVERY_LABELS = mapOf(
            "queued" to "Wartet auf Verbindung", "sending" to "Wird zugestellt …", "delivered" to "Von Codex angenommen",
            "blocked" to "Noch nicht zugestellt", "unknown" to "Zustellung unklar", "demo" to "Demo-Antwort gespeichert",
            "superseded" to "Durch spätere Antwort ersetzt",
        )

        private val NEGATIVE = Regex(
            "^(nein\\b|no\\b|noch nicht\\b|not now\\b|nicht\\b|ablehnen\\b|decline\\b|abbrechen\\b|cancel\\b|stoppen\\b|stop\\b)|" +
                "\\b(?:brauche|benötige|nutze|möchte|will|need|use|want)\\b.{0,48}\\b(?:nicht|not)\\b", RegexOption.IGNORE_CASE,
        )
        private val POSITIVE = Regex(
            "^(ja\\b|yes\\b|ok(?:ay)?\\b|bestätig|confirm|freigeben|approve|genehmigen|sende|send\\b|weiter|proceed|bezahlen|pay\\b)|" +
                "^ich\\s+(?:brauche|benötige|nutze|möchte|will)\\b|^i\\s+(?:need|use|want)\\b", RegexOption.IGNORE_CASE,
        )

        /** positive, neutral or negative, as in the cockpit's choice colours. */
        fun choiceTone(choice: String): String {
            val text = choice.trim()
            return when {
                NEGATIVE.containsMatchIn(text) -> "negative"
                POSITIVE.containsMatchIn(text) -> "positive"
                else -> "neutral"
            }
        }

        fun orderedChoices(choices: List<String>): List<String> {
            val rank = mapOf("positive" to 0, "neutral" to 1, "negative" to 2)
            return choices.sortedBy { rank[choiceTone(it)] }
        }
    }
}
