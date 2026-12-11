package lol.cuntrol.core

import org.json.JSONArray
import org.json.JSONObject
import java.util.concurrent.atomic.AtomicInteger

fun cockpitCard(
    id: String, revision: String = "r1", needsOwner: Boolean = true, choices: List<String> = emptyList(),
    replies: List<Reply> = emptyList(), status: String = "Waiting", threadId: String? = "thread-1",
    unread: Boolean = true, extra: JSONObject.() -> Unit = {},
): CockpitCard = CockpitCard(JSONObject().apply {
    put("id", id); put("title", "Karte $id"); put("project", "Demo"); put("kind", "Execution")
    put("status", status); put("revision", revision); put("needs_owner", needsOwner)
    put("choices", JSONArray(choices)); put("visibility", "team"); put("archived", false)
    put("owner_state", "active"); put("unread", unread); if (threadId != null) put("thread_id", threadId)
    put("reply_delivery", JSONObject().put("available", true))
    put("replies", JSONArray().apply {
        replies.forEach { put(JSONObject().put("id", it.id).put("revision", it.revision).put("body", it.body).put("state", it.state).put("at", it.at)) }
    })
    extra()
})

fun supportCard(id: String = "phantasia:7:q1", token: String = "tokA", needsOwner: Boolean = true): InboxCard =
    InboxCard(JSONObject().apply {
        put("id", id); put("title", "Kunde fragt"); put("project", "NEBULITE Support"); put("kind", "Execution")
        put("status", "Waiting"); put("needs_owner", needsOwner); put("type", "phantasia"); put("case", 7)
        put("customer", "Kim"); put("question", "Rabatt geben?"); put("asked_at", "2026-11-21T10:00:00Z")
        put("options", JSONArray(listOf("Ja", "Nein"))); put("recommended", 0); put("dismissed", false)
        put("instance_key", sha("$id|$token"))
    })

fun claudeCard(id: String = "claude:local_x:toolu_1", answerable: Boolean = false, options: List<String> = emptyList()): InboxCard = InboxCard(JSONObject().apply {
    if (answerable) put("answerable", true)
    if (options.isNotEmpty()) put("options", org.json.JSONArray(options))
    put("id", id); put("title", "Soll ich deployen?"); put("project", "helio"); put("kind", "Execution")
    put("status", "Waiting"); put("needs_owner", true); put("type", "claude"); put("chat", "local_x")
    put("chat_title", "HELIO Deploy"); put("asked_at", "2026-11-21T11:00:00Z"); put("dismissed", false)
    put("instance_key", sha("$id|2026-11-21T11:00:00Z"))
})

/**
 * An in-memory stand-in for Cuntrol's op ledger (cuntrol/app_api.py) with the same
 * rules: an op id executes at most once; the card revision, the question instance
 * and the replies Veit had seen are checked first.
 */
class FakeLedger : OpTransport {
    val revisions = HashMap<String, String>()
    val instances = HashMap<String, String>()
    val replies = HashMap<String, MutableList<String>>()
    private val ledger = LinkedHashMap<String, Outcome.Server>()
    val executed = AtomicInteger()
    val submits = AtomicInteger()
    val statuses = AtomicInteger()

    var online = true
    /** The server executes the op, but the response is lost on the way back. */
    var loseNextResponse = false
    /** The request breaks before the server reads it (but the client cannot know). */
    var breakNextRequest = false
    /** The target (Codex, Phantasia) does not confirm: Cuntrol records "unknown". */
    var targetUnclear = false

    @Synchronized override fun submit(op: Op): Outcome {
        submits.incrementAndGet()
        if (!online) return Outcome.NotSent("offline")
        if (breakNextRequest) { breakNextRequest = false; return Outcome.Unclear("timeout") }
        val result = ledger[op.opId] ?: execute(op).also { ledger[op.opId] = it }
        if (loseNextResponse) { loseNextResponse = false; return Outcome.Unclear("timeout") }
        return result
    }

    @Synchronized override fun status(op: Op): Outcome {
        statuses.incrementAndGet()
        if (!online) return Outcome.NotSent("offline")
        return ledger[op.opId] ?: Outcome.Server("unseen")
    }

    private fun execute(op: Op): Outcome.Server {
        when (op.kind) {
            OpKind.INBOX_ANSWER, OpKind.INBOX_DISMISS, OpKind.INBOX_OPEN ->
                if (instances[op.cardId] != op.expected) return Outcome.Server("conflict", "changed", "Inzwischen neue Frage.")
            OpKind.CLAUDE_MESSAGE -> {}
            else -> {
                if (revisions[op.cardId] != op.expected) return Outcome.Server("conflict", "changed", "Karte geändert.")
                if (op.kind == OpKind.REPLY && (replies[op.cardId] ?: emptyList<String>()).any { it !in op.knownReplies })
                    return Outcome.Server("conflict", "answered", "Inzwischen anderswo beantwortet.")
            }
        }
        executed.incrementAndGet()
        if (op.kind == OpKind.REPLY) replies.getOrPut(op.cardId) { mutableListOf() }.add(op.opId)
        if (op.kind == OpKind.INBOX_ANSWER) instances.remove(op.cardId) // answered: the instance is closed
        return if (targetUnclear) Outcome.Server("unknown", "unknown", "Unklar.") else Outcome.Server("done", "delivered", "Zugestellt.")
    }
}

class Clock(var now: Long = 1_000L) { fun tick(): Long = ++now }
