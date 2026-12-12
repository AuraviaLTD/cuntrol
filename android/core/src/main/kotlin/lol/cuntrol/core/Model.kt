package lol.cuntrol.core

import org.json.JSONObject

/** One delivery receipt of a cockpit reply, as the server reports it. */
data class Reply(
    val id: String,
    val revision: String,
    val body: String,
    val state: String,
    val receipt: String,
    val at: Double,
)

/** One entry of a card's history since the owner last marked it seen. */
data class Change(val summary: String, val at: Double)

/** A cockpit card (`/api/snapshot`). The raw JSON stays available for detail rendering. */
class CockpitCard(val json: JSONObject) {
    val id: String = json.text("id")
    val title: String = json.text("title")
    val project: String = json.text("project")
    val kind: String = json.text("kind")
    val status: String = json.text("status")
    val outcome: String = json.text("outcome")
    val next: String = json.text("next")
    val waitingOn: String = json.text("waiting_on")
    val details: String = json.text("details")
    val evidence: String = json.text("evidence")
    val visibility: String = json.text("visibility")
    val revision: String = json.text("revision")
    val unread: Boolean = json.bool("unread") == true
    val archived: Boolean = json.bool("archived") == true
    val needsOwner: Boolean = json.bool("needs_owner") == true
    val choices: List<String> = json.arr("choices").strings()
    val urgency: String = json.str("urgency") ?: "normal"
    /** urgent, normal or low (cuntrol/priority.py): the owner's hand-set value, else the source's. */
    val prioritySource: String = json.str("priority_source")?.takeIf { it in Priority.LEVELS } ?: Priority.fromUrgency(urgency)
    val priority: String = json.str("priority")?.takeIf { it in Priority.LEVELS } ?: prioritySource
    /** True when the owner set the priority by hand. */
    val priorityManual: Boolean = json.str("priority_manual") in Priority.LEVELS
    val source: String = json.text("source")
    val dueAt: String? = json.str("due_at")
    val dueOn: String? = json.str("due_on")
    val verifiedAt: String = json.text("verified_at")
    /** When Cuntrol last saw this card change (seconds); null from older servers. See [Sorting.changedAt]. */
    val changedAt: Double? = json.double("changed_at")
    val threadId: String? = json.str("thread_id")
    val attentionGroup: String? = json.str("attention_group")
    val ownerState: String = json.text("owner_state")
    val sourceError: String? = json.str("source_error")
    val sourceUrl: String? = json.str("source_url")
    val codex: JSONObject? = json.obj("codex")
    val goalPrimary: Boolean = json.bool("goal_primary") == true
    val goalWorkState: String? = json.obj("goal")?.str("work_state")
    val paperclipExecution: String? = json.str("paperclip_execution")
    val replyAvailable: Boolean = json.obj("reply_delivery")?.bool("available") ?: false
    val replyUnavailableMessage: String = json.obj("reply_delivery")?.text("message") ?: ""
    /** What can be answered on this card here (cuntrol/card_answers.py); null from older servers. */
    val answerOffer: AnswerOffer? = AnswerOffer.of(json.obj("answer_offer"))
    /** The Claude Desktop chat that sent this card (`cuntrol notify`): "Auf srv0 öffnen" opens it there. */
    val chat: String? = json.str("chat")?.takeIf { it.startsWith("local_") }
    val replies: List<Reply> = json.arr("replies").objects().map {
        Reply(it.text("id"), it.text("revision"), it.text("body"), it.text("state"), it.text("receipt"), it.double("at") ?: 0.0)
    }
    val changes: List<Change> = json.arr("changes").objects().map { Change(it.text("summary"), it.double("at") ?: 0.0) }

    val isPaperclip: Boolean get() = id.startsWith("paperclip-")
    /** A Paperclip decision with questions or a confirmation: answered with the form (PaperclipForm.kt), never free text. */
    val paperclipForm: Boolean = json.has("paperclip_questions") || json.has("paperclip_confirmation")
    val paperclipConfirmation: PaperclipConfirmation? = json.obj("paperclip_confirmation")?.let {
        PaperclipConfirmation(it.text("prompt"), it.text("accept"), it.text("reject"), it.bool("reject_requires_reason") == true)
    }
    val paperclipQuestions: List<PaperclipQuestion> = json.arr("paperclip_questions").objects().map { q ->
        PaperclipQuestion(
            prompt = q.text("prompt"), required = q.bool("required") == true, helpText = q.text("help_text"),
            allowOther = q.bool("allow_other") == true, multiple = q.str("selection_mode") == "multiple",
            options = q.arr("options").objects().map { PaperclipOption(it.text("label"), it.bool("free_text") == true) },
        )
    }
    val ownerUnavailable: Boolean get() = ownerState == "archived" || ownerState == "removed"
    /** Why the tidy rule set this card aside ("parked"); null when it was not, or was restored by hand. */
    val parkedReason: String? = json.obj("parked")?.takeIf { it.str("state") == "parked" }?.let { it.text("reason").ifBlank { "lange unverändert" } }
}

/** The result Cuntrol stored for an answer to one inbox question instance. */
data class Sent(val result: String, val answer: String, val message: String, val op: String?)

/** A Posteingang card (`/inbox/api/state`): a Phantasia decision or a Claude chat question. */
class InboxCard(val json: JSONObject) {
    val id: String = json.text("id")
    val title: String = json.text("title")
    val project: String = json.text("project")
    val kind: String = json.text("kind")
    val status: String = json.text("status")
    val needsOwner: Boolean = json.bool("needs_owner") == true
    val outcome: String = json.text("outcome")
    val next: String = json.text("next")
    val urgency: String = json.str("urgency") ?: "normal"
    val type: String = json.text("type")
    val chat: String = json.text("chat")
    val chatTitle: String = json.text("chat_title")
    val options: List<String> = json.arr("options").strings()
    val recommended: Int? = json.int("recommended")
    val customer: String = json.text("customer")
    val question: String = json.text("question")
    val case: Int? = json.int("case")
    val askedAt: String = json.text("asked_at")
    val answeredAt: String? = json.str("answered_at")
    val answer: String? = json.str("answer")
    val lastActivity: String? = json.str("last_activity")
    val dismissed: Boolean = json.bool("dismissed") == true
    val previousAnswer: String? = json.str("previous_answer")
    val caseUrl: String? = json.str("case_url")
    val pageUrl: String? = json.str("page_url")
    /** Kind of a Phantasia to-do (for example a refund to make by hand). */
    val todoKind: String? = json.str("todo_kind")
    val sent: Sent? = json.obj("sent")?.let { Sent(it.text("result"), it.text("answer"), it.text("message"), it.str("op")) }
    /** A Claude question whose chat waits through the Cuntrol Stop hook: answered on the card, the chat wakes up with it. */
    val answerable: Boolean = json.bool("answerable") == true
    /** Why a Claude question is answered only in the chat. */
    val answerNote: String? = json.str("answer_note")

    /**
     * The question instance. Phantasia reuses a case's question id for a follow-up
     * and changes only its token, so answers, hides and notifications belong to the
     * instance, never to the id alone (see `Inbox.instance()` in cuntrol/inbox.py).
     * The server sends a hash of it; the token itself never reaches the phone.
     */
    val instanceKey: String = json.str("instance_key") ?: "$id|$askedAt"

    val isSupport: Boolean get() = type == "phantasia"
    val isClaude: Boolean get() = type == "claude"
    val isChat: Boolean get() = type == "claude-chat"
    /** A support outage reported by Phantasia. */
    val isAlarm: Boolean get() = type == "alarm"
    /** Something Veit has to do by hand for a support case. */
    val isTodo: Boolean get() = type == "todo"
    /** Information only: an order waiting for SMS confirmation. Never counted, never notified. */
    val isSmsWait: Boolean get() = type == "sms_wait"

    /** Same rule as the web inbox: open, not hidden, and no answer recorded for this instance. */
    val isOpen: Boolean
        get() = needsOwner && !dismissed && kind != "Project" &&
            (sent?.result !in setOf("saved", "unknown", "closed", "sending"))
}

/** Everything one sync returned. Kept encrypted on the phone and shown offline. */
class SyncData(val json: JSONObject) {
    val etag: String = json.text("etag")
    val fetchedAt: Long = json.optLong("fetched_at", 0L)
    val cockpit: JSONObject = json.obj("cockpit") ?: JSONObject()
    val inbox: JSONObject? = json.obj("inbox")
    val csrf: String = json.str("csrf") ?: cockpit.text("csrf")
    val demo: Boolean = cockpit.bool("demo") == true
    /** A member (Luka), not Veit: only project cards, no Posteingang and no Claude chats (cuntrol/users.py). */
    val member: Boolean = cockpit.obj("user")?.bool("owner") == false
    val sourceError: String? = cockpit.str("source_error")
    val cards: List<CockpitCard> = cockpit.arr("cards").objects().map(::CockpitCard)
    val inboxCards: List<InboxCard> = (inbox?.arr("cards")?.objects() ?: emptyList()).map(::InboxCard)
    /** True when the server speaks the app protocol (`/app/api/`) and can take answers. */
    val outboxSupported: Boolean = json.bool("outbox") == true
    /** Push through Google FCM is set up on srv0 (its Firebase files are in place). */
    val pushAvailable: Boolean = json.obj("push")?.bool("available") == true

    /** The Firebase project for this app's package. Cuntrol hands it over, so the APK carries none. */
    fun firebase(packageName: String): FirebaseConfig? {
        val f = json.obj("push")?.obj("firebase") ?: return null
        val app = f.obj("apps")?.obj(packageName) ?: return null
        return FirebaseConfig(f.text("project_id"), f.text("sender_id"), app.text("app_id"), app.text("api_key")).takeIf { it.complete }
    }
    val title: String = cockpit.str("title") ?: "Cuntrol"
    /** The newest APK Cuntrol offers for the app's self-update (`app_update`), or null. */
    val appUpdate: AppUpdateInfo? = json.obj("app_update")?.let { u ->
        AppUpdateInfo(u.optLong("version_code", 0L), u.text("version_name"), u.optLong("size", 0L), u.text("sha256"))
            .takeIf { it.versionCode > 0 && it.size > 0 && Regex("[0-9a-f]{64}").matches(it.sha256) }
    }
    val feederErrors: List<String> = inbox?.obj("feeder")?.arr("errors")?.strings() ?: emptyList()

    fun card(id: String): CockpitCard? = cards.firstOrNull { it.id == id }
    fun inboxCard(id: String): InboxCard? = inboxCards.firstOrNull { it.id == id }

    fun withFetchedAt(at: Long): SyncData = SyncData(JSONObject(json.toString()).put("fetched_at", at))

    companion object {
        fun empty(): SyncData = SyncData(JSONObject())
    }
}

/** What Firebase needs to start: public values, also inside any APK that embeds them. */
data class FirebaseConfig(val projectId: String, val senderId: String, val appId: String, val apiKey: String) {
    val complete: Boolean get() = listOf(projectId, senderId, appId, apiKey).all { it.isNotBlank() }

    fun encode(): String = JSONObject().put("project_id", projectId).put("sender_id", senderId)
        .put("app_id", appId).put("api_key", apiKey).toString()

    companion object {
        fun decode(text: String?): FirebaseConfig? = text?.let {
            runCatching { JSONObject(it) }.getOrNull()?.let { j ->
                FirebaseConfig(j.text("project_id"), j.text("sender_id"), j.text("app_id"), j.text("api_key")).takeIf { c -> c.complete }
            }
        }
    }
}


/** A published app version (cuntrol/app_api.py `update_info`). */
data class AppUpdateInfo(val versionCode: Long, val versionName: String, val size: Long, val sha256: String) {
    /** The downloaded bytes are exactly this version. */
    fun matches(bytes: ByteArray): Boolean = bytes.size.toLong() == size &&
        java.security.MessageDigest.getInstance("SHA-256").digest(bytes).joinToString("") { "%02x".format(it) } == sha256
}
