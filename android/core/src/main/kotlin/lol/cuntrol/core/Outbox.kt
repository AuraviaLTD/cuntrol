package lol.cuntrol.core

import org.json.JSONObject
import java.util.UUID

enum class OpKind(val wire: String) {
    REPLY("reply"), ARCHIVE("archive"), SEEN("seen"), PRIORITY("priority"),
    INBOX_ANSWER("inbox_answer"), INBOX_OPEN("inbox_open"), INBOX_DISMISS("inbox_dismiss"),
    /** A message into a Claude Desktop chat on srv0; the card is the chat id (local_…). */
    CLAUDE_MESSAGE("claude_message");

    val isAnswer: Boolean get() = this == REPLY || this == INBOX_ANSWER || this == CLAUDE_MESSAGE

    companion object {
        fun of(wire: String): OpKind = entries.first { it.wire == wire }
    }
}

/**
 * Life of one queued action.
 *
 * QUEUED   waits for a connection; Cuntrol has provably not received it.
 * SENDING  claimed by exactly one drain; the request is in flight.
 * CHECK    the transport outcome is unclear. The next drain only *asks* Cuntrol's
 *          op ledger what happened. It submits again only when the ledger has never
 *          seen the op id, and the ledger executes an op id at most once.
 * DONE     Cuntrol executed it.
 * CONFLICT the card changed, the question instance changed, or it was answered
 *          elsewhere. Nothing was sent. Shown, never retried.
 * FAILED   Cuntrol or the target refused it definitively. Nothing was delivered.
 *          (A temporary refusal, "retry", puts the op back to QUEUED.)
 * UNCLEAR  Cuntrol tried and does not know whether the target got it (Cuntrol's own
 *          "unknown"). Never retried automatically.
 */
enum class OpState {
    QUEUED, SENDING, CHECK, DONE, CONFLICT, FAILED, UNCLEAR;

    val active: Boolean get() = this == QUEUED || this == SENDING || this == CHECK
    val final: Boolean get() = !active
}

data class Op(
    val opId: String,
    val kind: OpKind,
    val cardId: String,
    /** Cockpit: the card revision Veit saw. Inbox: the question instance key. */
    val expected: String,
    /** Cockpit replies visible when Veit answered. Any other reply means "answered elsewhere". */
    val knownReplies: List<String> = emptyList(),
    val text: String? = null,
    val option: Int? = null,
    val flag: Boolean? = null,
    /** A Paperclip form answer: the structured selection (JSON) bound to [text], its receipt. */
    val response: String? = null,
    /** A server choice on the card (cuntrol/card_answers.py): the cockpit maps its id to text and side effects. */
    val choice: String? = null,
    /** What Veit sees in the outbox: the answer, or the action. */
    val label: String,
    /** Card title at tap time, so the outbox stays readable after the card is gone. */
    val cardTitle: String,
    val createdAt: Long,
    val updatedAt: Long = createdAt,
    val state: OpState = OpState.QUEUED,
    /** The server's own result word (delivered, saved, conflict reason …). */
    val result: String = "",
    val message: String = "",
    val attempts: Int = 0,
) {
    fun toJson(): JSONObject = JSONObject()
        .put("op_id", opId).put("kind", kind.wire).put("card", cardId).put("expected", expected)
        .put("known_replies", stringsToJson(knownReplies))
        .put("text", text ?: JSONObject.NULL).put("option", option ?: JSONObject.NULL).put("flag", flag ?: JSONObject.NULL)
        .put("paperclip_response", response ?: JSONObject.NULL)
        .put("choice", choice ?: JSONObject.NULL)
        .put("label", label).put("card_title", cardTitle).put("created_at", createdAt).put("updated_at", updatedAt)
        .put("state", state.name).put("result", result).put("message", message).put("attempts", attempts)

    /** The body Cuntrol's op ledger receives. Local bookkeeping stays on the phone. */
    fun wireBody(): JSONObject = JSONObject()
        .put("op_id", opId).put("kind", kind.wire).put("card", cardId).put("expected", expected)
        .put("known_replies", stringsToJson(knownReplies))
        .also { b ->
            text?.let { b.put("text", it) }
            option?.let { b.put("option", it) }
            flag?.let { b.put("flag", it) }
            response?.let { b.put("paperclip_response", JSONObject(it)) }
            choice?.let { b.put("choice", it) }
        }

    companion object {
        fun fromJson(j: JSONObject): Op = Op(
            opId = j.text("op_id"), kind = OpKind.of(j.text("kind")), cardId = j.text("card"), expected = j.text("expected"),
            knownReplies = j.arr("known_replies").strings(), text = j.str("text"), option = j.int("option"), flag = j.bool("flag"),
            response = j.str("paperclip_response"),
            choice = j.str("choice"),
            label = j.text("label"), cardTitle = j.text("card_title"), createdAt = j.optLong("created_at"),
            updatedAt = j.optLong("updated_at"), state = OpState.valueOf(j.text("state")), result = j.text("result"),
            message = j.text("message"), attempts = j.optInt("attempts"),
        )
    }
}

/** Persistence of the outbox. [transition] must be atomic across processes and threads. */
interface OutboxStore {
    fun all(): List<Op>
    fun get(opId: String): Op?
    fun insert(op: Op)
    fun update(op: Op)
    /** Compare-and-set of the state. Returns the updated op, or null if it was not in [from]. */
    fun transition(opId: String, from: Set<OpState>, to: OpState, at: Long): Op?
    /** Atomically delete the op if its state is in [ifIn]. */
    fun delete(opId: String, ifIn: Set<OpState>): Boolean
}

class MemoryOutboxStore : OutboxStore {
    private val ops = LinkedHashMap<String, Op>()
    @Synchronized override fun all() = ops.values.toList()
    @Synchronized override fun get(opId: String) = ops[opId]
    @Synchronized override fun insert(op: Op) { require(op.opId !in ops); ops[op.opId] = op }
    @Synchronized override fun update(op: Op) { ops[op.opId] = op }
    @Synchronized override fun transition(opId: String, from: Set<OpState>, to: OpState, at: Long): Op? {
        val op = ops[opId] ?: return null
        if (op.state !in from) return null
        return op.copy(state = to, updatedAt = at).also { ops[opId] = it }
    }
    @Synchronized override fun delete(opId: String, ifIn: Set<OpState>): Boolean {
        if (ops[opId]?.state !in ifIn) return false
        ops.remove(opId); return true
    }
}

/** What one request to Cuntrol's op ledger produced. */
sealed interface Outcome {
    /**
     * Cuntrol answered. [state] is the ledger's word: done, conflict, failed, unknown,
     * sending (still running) or unseen (status only: the ledger never got this op id).
     */
    data class Server(val state: String, val result: String = "", val message: String = "") : Outcome

    /** Provably not received: no connection, DNS failure, refused before any change. */
    data class NotSent(val reason: String, val authRequired: Boolean = false) : Outcome

    /** Might have been received: timeout, broken connection, proxy error. */
    data class Unclear(val reason: String) : Outcome
}

interface OpTransport {
    fun submit(op: Op): Outcome
    fun status(op: Op): Outcome
}

class OutboxRejected(message: String) : Exception(message)

/** Finished ops older than this leave the ledger ([Outbox.prune]). */
const val PRUNE_AFTER_MS = 14L * 24 * 3600 * 1000

const val PAPERCLIP_FORM = "Diese Entscheidung beantwortest du mit dem Formular auf der Karte."

data class DrainReport(
    val attempted: Int = 0,
    val finished: List<Op> = emptyList(),
    val offline: Boolean = false,
    val authRequired: Boolean = false,
    val lastError: String = "",
)

class Outbox(
    private val store: OutboxStore,
    private val clock: () -> Long = System::currentTimeMillis,
    private val newId: () -> String = { UUID.randomUUID().toString() },
) {
    private val drainLock = Any()

    fun all(): List<Op> = store.all().sortedBy { it.createdAt }

    fun forCard(cardId: String): List<Op> = all().filter { it.cardId == cardId }

    /** Cards with an answer that waits or was sent from this phone (see [locallyAnswered]). */
    fun locallyAnswered(fetchedAt: Long): Set<String> = locallyAnswered(all(), fetchedAt)

    /**
     * After a restart, an op left in SENDING may or may not have reached Cuntrol.
     * It becomes CHECK: the ledger is asked before anything is sent again.
     */
    fun recover(): Int {
        var n = 0
        for (op in store.all()) if (op.state == OpState.SENDING) {
            store.transition(op.opId, setOf(OpState.SENDING), OpState.CHECK, clock())?.let { n++ }
        }
        return n
    }

    // ------------------------------------------------------------ enqueue

    fun reply(card: CockpitCard, text: String, label: String = text, choice: String? = null): Op {
        val body = text.trim()
        if (body.isEmpty() || body.length > 8000) throw OutboxRejected("Bitte eine Antwort mit höchstens 8.000 Zeichen eingeben.")
        // A server offer takes free text on a Paperclip question as a comment on its task.
        if (card.paperclipForm && card.answerOffer == null) throw OutboxRejected(PAPERCLIP_FORM)
        if (choice != null && card.answerOffer?.choices?.none { it.id == choice } != false) {
            throw OutboxRejected("Diese Auswahl gibt es auf der Karte nicht mehr.")
        }
        val exclusive = (card.needsOwner && card.choices.isNotEmpty()) || choice != null
        val mine = forCard(card.id).filter { it.kind == OpKind.REPLY }
        if (mine.any { it.expected == card.revision && blocksAnother(it) && (exclusive || it.text == body) }) {
            throw OutboxRejected("Für diesen Kartenstand wartet schon eine Antwort im Ausgang.")
        }
        // Replies queued earlier from this phone are known: they must not count as
        // "answered elsewhere" when this one is delivered after them.
        val known = (card.replies.map { it.id } + mine.map { it.opId }).distinct()
        return add(Op(newId(), OpKind.REPLY, card.id, card.revision, known, text = body, choice = choice, label = label,
            cardTitle = card.title, createdAt = clock()))
    }

    /**
     * A Paperclip form answer ([PaperclipForm]). It travels as a reply op carrying the
     * selection, so the ledger's rules hold unchanged: at most once per op id, only on
     * the card revision Veit saw, never after an answer from elsewhere. A native
     * decision takes one answer: nothing new while an earlier one may still arrive.
     */
    fun paperclipAnswer(card: CockpitCard, answer: PaperclipAnswer): Op {
        if (!card.paperclipForm) throw OutboxRejected("Diese Karte hat kein Antwortformular.")
        val mine = forCard(card.id).filter { it.kind == OpKind.REPLY }
        if (answeredFromHere(card, mine)) throw OutboxRejected("Für diese Entscheidung wartet schon eine Antwort im Ausgang.")
        val known = (card.replies.map { it.id } + mine.map { it.opId }).distinct()
        return add(Op(newId(), OpKind.REPLY, card.id, card.revision, known, text = answer.text, response = answer.response.toString(),
            label = answer.text, cardTitle = card.title, createdAt = clock()))
    }

    fun archive(card: CockpitCard, archived: Boolean): Op =
        add(Op(newId(), OpKind.ARCHIVE, card.id, card.revision, flag = archived,
            label = if (archived) "Archivieren" else "Wiederherstellen", cardTitle = card.title, createdAt = clock()))

    fun seen(card: CockpitCard): Op? {
        if (forCard(card.id).any { it.kind == OpKind.SEEN && it.expected == card.revision && it.state.active }) return null
        return add(Op(newId(), OpKind.SEEN, card.id, card.revision, flag = true, label = "Gesehen",
            cardTitle = card.title, createdAt = clock()))
    }

    /**
     * Set the card's priority (urgent, normal, low) for every client. The level travels in
     * `text`, which the op ledger's fingerprint covers. The source's own level removes the
     * hand-set value on the server. Null when the same change already waits in the outbox.
     */
    fun priority(card: CockpitCard, level: String): Op? {
        if (level !in Priority.LEVELS) throw OutboxRejected("Diese Priorität gibt es nicht.")
        val waiting = forCard(card.id).filter { it.kind == OpKind.PRIORITY && it.state.active }
        if (waiting.maxByOrNull { it.createdAt }?.text == level) return null
        if (waiting.isEmpty() && card.priority == level) return null
        return add(Op(newId(), OpKind.PRIORITY, card.id, card.revision, text = level,
            label = "Priorität: " + Priority.LABELS.getValue(level), cardTitle = card.title, createdAt = clock()))
    }

    fun inboxAnswer(card: InboxCard, option: Int? = null, text: String? = null): Op {
        val claude = card.isClaude && card.answerable
        if (!card.isSupport && !claude) throw OutboxRejected("Nur Support-Entscheidungen und wartende Claude-Chats werden hier beantwortet.")
        if (!card.isOpen) throw OutboxRejected("Diese Frage ist nicht mehr offen.")
        val label = when {
            option != null -> {
                if (option !in card.options.indices) throw OutboxRejected("Diese Option gibt es nicht.")
                if (claude) card.options[option] else "${option + 1}) ${card.options[option]}"
            }
            text != null && text.trim().length in 1..(if (claude) 4000 else 2000) -> text.trim()
            else -> throw OutboxRejected("Bitte eine Option wählen oder eine Antwort schreiben.")
        }
        if (forCard(card.id).any { it.kind == OpKind.INBOX_ANSWER && it.expected == card.instanceKey && blocksAnother(it) }) {
            throw OutboxRejected("Für diese Frage ist schon eine Antwort im Ausgang.")
        }
        return add(Op(newId(), OpKind.INBOX_ANSWER, card.id, card.instanceKey, option = option,
            text = if (option == null) text!!.trim() else null, label = label, cardTitle = card.title, createdAt = clock()))
    }

    /**
     * A message into a Claude Desktop chat. The op id keys the message on srv0, so a retry
     * never sends it twice. No revision: a chat takes any number of messages.
     */
    fun claudeMessage(chat: DesktopChat, text: String): Op {
        val body = text.trim()
        if (body.isEmpty() || body.length > 4000) throw OutboxRejected("Bitte eine Nachricht mit höchstens 4.000 Zeichen eingeben.")
        if (!chat.canSend) throw OutboxRejected("In diesen Chat kann Cuntrol nicht schreiben.")
        if (forCard(chat.id).any { it.kind == OpKind.CLAUDE_MESSAGE && it.text == body && it.state.active }) {
            throw OutboxRejected("Diese Nachricht wartet schon im Ausgang.")
        }
        return add(Op(newId(), OpKind.CLAUDE_MESSAGE, chat.id, "-", text = body, label = body,
            cardTitle = chat.title, createdAt = clock()))
    }

    fun inboxOpen(card: InboxCard): Op {
        if (!card.isClaude) throw OutboxRejected("Zu dieser Karte gehört kein Claude-Chat.")
        if (forCard(card.id).any { it.kind == OpKind.INBOX_OPEN && it.expected == card.instanceKey && it.state.active }) {
            throw OutboxRejected("Das Öffnen auf srv0 wartet schon im Ausgang.")
        }
        return add(Op(newId(), OpKind.INBOX_OPEN, card.id, card.instanceKey, label = "Auf srv0 öffnen",
            cardTitle = card.title, createdAt = clock()))
    }

    /** "Auf srv0 öffnen" on a cockpit card a Claude chat sent: the host opens that chat (server 09.12.). */
    fun cockpitOpen(card: CockpitCard): Op {
        if (card.chat == null) throw OutboxRejected("Zu dieser Karte gehört kein Claude-Chat.")
        if (forCard(card.id).any { it.kind == OpKind.INBOX_OPEN && it.state.active }) {
            throw OutboxRejected("Das Öffnen auf srv0 wartet schon im Ausgang.")
        }
        return add(Op(newId(), OpKind.INBOX_OPEN, card.id, card.revision.ifEmpty { "0" }, label = "Auf srv0 öffnen",
            cardTitle = card.title, createdAt = clock()))
    }

    fun inboxDismiss(card: InboxCard, undo: Boolean): Op =
        add(Op(newId(), OpKind.INBOX_DISMISS, card.id, card.instanceKey, flag = undo,
            label = if (undo) "Wieder anzeigen" else "Ausblenden", cardTitle = card.title, createdAt = clock()))

    /**
     * Forget finished ops older than [maxAgeMs]. Every read decrypts the whole ledger,
     * so an ever-growing one made each answer slower. Unclear ones stay until checked.
     */
    fun prune(maxAgeMs: Long = PRUNE_AFTER_MS): Int {
        val cutoff = clock() - maxAgeMs
        val finished = setOf(OpState.DONE, OpState.CONFLICT, OpState.FAILED)
        return store.all().count { it.state in finished && it.updatedAt < cutoff && store.delete(it.opId, ifIn = finished) }
    }

    /** Remove a finished entry, or withdraw one that still waits. An op in flight stays. */
    fun discard(opId: String): Boolean =
        store.delete(opId, ifIn = setOf(OpState.QUEUED, OpState.DONE, OpState.CONFLICT, OpState.FAILED, OpState.UNCLEAR))

    private fun blocksAnother(op: Op) = op.state != OpState.CONFLICT && op.state != OpState.FAILED

    private fun add(op: Op): Op { store.insert(op); return op }

    // ------------------------------------------------------------ drain

    /**
     * Send what waits, oldest first. Each op is claimed with a compare-and-set, so a
     * second drain (foreground sync and background worker at once) skips it.
     */
    fun drain(transport: OpTransport): DrainReport = synchronized(drainLock) {
        var report = DrainReport()
        val waiting = store.all().filter { it.state == OpState.QUEUED || it.state == OpState.CHECK }.sortedBy { it.createdAt }
        for (op in waiting) {
            val was = op.state
            val claimed = store.transition(op.opId, setOf(was), OpState.SENDING, clock()) ?: continue
            report = report.copy(attempted = report.attempted + 1)
            var submitted = was == OpState.QUEUED
            var outcome = if (submitted) transport.submit(claimed) else transport.status(claimed)
            if (!submitted && outcome is Outcome.Server && outcome.state == "unseen") {
                // The ledger never received this op id, and it executes an id at most once.
                submitted = true
                outcome = transport.submit(claimed)
            }
            val next = settle(claimed, outcome, submitted)
            store.update(next)
            if (next.state.final) report = report.copy(finished = report.finished + next)
            if (outcome is Outcome.NotSent) {
                return report.copy(offline = !outcome.authRequired, authRequired = outcome.authRequired, lastError = outcome.reason)
            }
            if (outcome is Outcome.Unclear) report = report.copy(lastError = outcome.reason)
        }
        report
    }

    private fun settle(op: Op, outcome: Outcome, submitted: Boolean): Op {
        val now = clock()
        val tried = op.copy(attempts = op.attempts + if (submitted) 1 else 0, updatedAt = now)
        return when (outcome) {
            is Outcome.NotSent -> tried.copy(state = if (submitted) OpState.QUEUED else OpState.CHECK, message = outcome.reason)
            is Outcome.Unclear -> tried.copy(state = OpState.CHECK,
                message = "Verbindung unterbrochen. Cuntrol wird gefragt, ob es angekommen ist.")
            is Outcome.Server -> when (outcome.state) {
                "done" -> tried.copy(state = OpState.DONE, result = outcome.result, message = outcome.message)
                "conflict" -> tried.copy(state = OpState.CONFLICT, result = outcome.result, message = outcome.message)
                "failed" -> tried.copy(state = OpState.FAILED, result = outcome.result, message = outcome.message)
                "unknown" -> tried.copy(state = OpState.UNCLEAR, result = outcome.result, message = outcome.message)
                // Cuntrol did nothing and forgot the op (source briefly unreadable): send it again later.
                "retry" -> tried.copy(state = OpState.QUEUED, result = outcome.result, message = outcome.message)
                // Still running on the server, or an answer this client does not know: ask again later.
                else -> tried.copy(state = OpState.CHECK, result = outcome.result,
                    message = outcome.message.ifEmpty { "Cuntrol bearbeitet die Anfrage noch." })
            }
        }
    }
}

/**
 * Cards that leave "Für mich" because this phone answered them: the answer waits, is
 * unclear, or was delivered after the data on screen was fetched ([fetchedAt]). Without
 * the last case the card came back for the length of a sync: the outbox already said
 * "delivered" while the list still showed the state from before the answer.
 */
fun locallyAnswered(ops: List<Op>, fetchedAt: Long): Set<String> =
    ops.filter { it.kind.isAnswer && (it.state.active || it.state == OpState.UNCLEAR || (it.state == OpState.DONE && it.updatedAt >= fetchedAt)) }
        .map { it.cardId }.toSet()
