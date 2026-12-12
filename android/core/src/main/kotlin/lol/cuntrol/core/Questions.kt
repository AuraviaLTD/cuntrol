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

/** How a question can be answered from its notification. */
enum class ReplyMode {
    /** Nothing to send from the shade (to-dos, outages): the notification only opens the card. */
    NONE,
    /** A Phantasia support decision: an option index, or a written instruction. */
    SUPPORT,
    /** A cockpit card: a choice (sent as reply text) or a written reply. */
    COCKPIT,
    /** A Claude chat question that only the chat on srv0 takes; the phone can only open it there. */
    CLAUDE,
}

/** A picture attached to a card. [url] is the cockpit path, read with the app's session. */
data class ImageRef(val url: String, val caption: String, val width: Int, val height: Int)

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
    val reply: ReplyMode = ReplyMode.NONE,
    /** A written answer is possible besides the options. */
    val freeText: Boolean = false,
    /**
     * The card state this notification shows (cockpit revision and reply ids, or the
     * inbox question instance). An answer from the notification is queued only while
     * the cached card still has this state; otherwise nothing is sent.
     */
    val pin: String = "",
    val images: List<ImageRef> = emptyList(),
    /** Who asks, as the conversation names it. */
    val sender: String = "Cuntrol",
)

fun pinOf(card: CockpitCard): String = sha(card.revision + "\u0000" + card.replies.joinToString("\u0001") { it.id })
fun pinOf(card: InboxCard): String = sha(card.instanceKey)

private val SHOWN_PICTURES = setOf("image/png", "image/jpeg", "image/webp", "image/gif")

/** A card attachment the phone shows as a picture: an image, or an attached picture file up to 6 MB. */
fun isPicture(att: org.json.JSONObject): Boolean = att.text("url").startsWith("/api/attachments/") &&
    (att.text("type") == "image" || att.text("type") == "file" && att.text("mime") in SHOWN_PICTURES && att.optLong("size", 0L) in 1..(6L shl 20))

/** A file on a card (PDF, video, a picture to open full size): opened in the phone's own viewer. */
data class CardFile(val url: String, val name: String, val mime: String, val size: Long) {
    val kind: String get() = when {
        mime == "application/pdf" -> "PDF"
        mime.startsWith("image/") -> "Bild"
        mime.startsWith("video/") -> "Video"
        mime.startsWith("audio/") -> "Audio"
        else -> "Datei"
    }
    val sizeText: String get() = if (size >= 1L shl 20) "%.1f MB".format(java.util.Locale.GERMANY, size / 1048576.0) else "${maxOf(1L, size / 1024)} KB"
}

private val SHOWN_VIDEOS = setOf("video/mp4", "video/webm", "video/quicktime", "video/3gpp")

/** Videos to approve, played right on the card (cockpit-checked MP4s and attached video files). */
fun videosOf(card: CockpitCard): List<CardFile> = filesOf(card).filter { it.mime in SHOWN_VIDEOS }

fun filesOf(card: CockpitCard): List<CardFile> = card.json.arr("attachments").objects()
    .filter { it.text("url").startsWith("/api/attachments/") && it.text("type") in setOf("file", "video") }
    .map { CardFile(it.text("url"), it.text("name").ifEmpty { it.text("title") }.ifEmpty { it.text("alt") }.ifEmpty { "Video.mp4" },
        it.text("mime").ifEmpty { "video/mp4" }, it.optLong("size", 0L)) }

/** Up to [max] pictures of a card, in the cockpit's order. */
fun imagesOf(card: CockpitCard, max: Int = 8): List<ImageRef> =
    card.json.arr("attachments").objects().filter(::isPicture)
        .take(max).map { ImageRef(it.text("url"), it.text("caption").ifEmpty { it.text("alt") }.ifEmpty { it.text("title") }.ifEmpty { it.text("name") },
            it.int("width") ?: 0, it.int("height") ?: 0) }

private fun inboxKey(c: InboxCard) = "i:" + sha(c.instanceKey)
// A reworded question (new title, next step or choices) is a new question; a new outcome text is not.
private fun cockpitKey(c: CockpitCard) = "c:" + sha(c.id + "\u0000" + c.title + "\u0000" + c.next + "\u0000" + c.choices.joinToString("\u0001"))

private fun answeredHere(outbox: List<Op>) = outbox.filter { it.kind.isAnswer && it.state != OpState.CONFLICT && it.state != OpState.FAILED }

/**
 * Keys of questions that left the list only because this phone answered them. They are
 * forgotten, so the question rings again if that answer fails or conflicts.
 */
fun answeredHereKeys(data: SyncData, outbox: List<Op>): Set<String> {
    val ops = answeredHere(outbox)
    val instances = ops.map { it.cardId to it.expected }.toSet()
    val cards = ops.filter { it.kind == OpKind.REPLY }.map { it.cardId }.toSet()
    return data.inboxCards.filter { (it.id to it.instanceKey) in instances }.map(::inboxKey).toSet() +
        data.cards.filter { it.id in cards }.map(::cockpitKey)
}

fun sha(text: String): String =
    MessageDigest.getInstance("SHA-256").digest(text.toByteArray()).joinToString("") { "%02x".format(it) }.take(32)

/** Every open owner question in one sync, minus those answered from this phone. */
fun questionsOf(data: SyncData, outbox: List<Op>, attention: Attention = Attention(data.cards, data.demo)): List<Question> {
    val answeredHere = answeredHere(outbox)
    val answeredInstances = answeredHere.map { it.cardId to it.expected }.toSet()
    val out = ArrayList<Question>()
    for (c in data.inboxCards) {
        if (!c.isOpen || c.isChat || c.isSmsWait || (c.id to c.instanceKey) in answeredInstances) continue
        val key = inboxKey(c)
        val target = Target(Target.INBOX, c.id)
        val pin = pinOf(c)
        out += when {
            c.isSupport -> Question(
                key, target, Channel.SUPPORT,
                title = "NEBULITE Support · C${c.case ?: "?"}" + (if (c.customer.isNotEmpty()) " · ${c.customer}" else ""),
                text = c.question.ifEmpty { c.title }, options = c.options, recommended = c.recommended,
                urgent = c.urgency == "urgent" || c.urgency == "critical",
                reply = ReplyMode.SUPPORT, freeText = true, pin = pin, sender = "NEBULITE Support",
            )
            c.isAlarm -> Question(key, target, Channel.SUPPORT, "NEBULITE Support · Störung", c.title + (if (c.outcome.isNotEmpty()) "\n" + c.outcome else ""),
                urgent = true, pin = pin, sender = "NEBULITE Support")
            c.isTodo -> Question(key, target, Channel.SUPPORT, "To-do · C${c.case ?: "?"}" + (if (c.customer.isNotEmpty()) " · ${c.customer}" else ""), c.title,
                pin = pin, sender = "NEBULITE Support")
            // A chat waiting through the Cuntrol Stop hook takes the answer like a support decision (inbox_answer).
            c.isClaude -> Question(key, target, Channel.CLAUDE, "Claude · " + c.chatTitle.ifEmpty { c.project }, c.title, options = c.options,
                reply = if (c.answerable) ReplyMode.SUPPORT else ReplyMode.CLAUDE, freeText = c.answerable, pin = pin, sender = "Claude")
            else -> continue // SMS waits and anything new: shown in the app, never rung
        }
    }
    val answeredCards = answeredHere.filter { it.kind == OpKind.REPLY }.map { it.cardId }.toSet()
    // Only what is new rings: seen and archived decisions wait under "Für später" (Attention.forMe).
    for (c in attention.forMe(data.cards, answeredCards).now) {
        if (attention.isLow(c)) continue // priority "Egal": shown in the app, never rung
        // Choices are shown either way; they become buttons only where the cockpit can deliver a reply.
        val writable = (c.replyAvailable || data.demo) && !c.paperclipForm
        val choices = attention.cardChoices(c)
        out += Question(
            key = cockpitKey(c), target = Target(Target.COCKPIT, c.id), channel = Channel.COCKPIT,
            title = c.project.ifEmpty { "Cuntrol" } + if (c.visibility == "private") " · privat" else "",
            text = c.title + if (c.next.isNotEmpty()) "\n" + c.next else "",
            options = choices, urgent = attention.urgencyRank(c) > 0,
            reply = if (writable) ReplyMode.COCKPIT else ReplyMode.NONE, freeText = writable,
            pin = pinOf(c), images = imagesOf(c), sender = c.project.ifEmpty { "Cuntrol" },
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
fun planNotifications(previous: Map<String, Long>, questions: List<Question>, firstRun: Boolean, now: Long,
                      answeredHere: Set<String> = emptySet()): NotificationPlan {
    val current = questions.associateBy { it.key }
    val post = if (firstRun) emptyList() else questions.filter { it.key !in previous }
    val cancel = previous.keys.filter { it !in current }.toSet()
    // Answered from this phone: forget it, so a failed or conflicting answer brings the question back with a sound.
    val notified = previous.filter { (k, at) -> k !in answeredHere && (k in current || now - at < 2 * 86_400_000L) }.toMutableMap()
    for (k in current.keys) notified[k] = now
    return NotificationPlan(post, cancel, notified)
}

/** What a tap on a notification's answer leads to, checked against the cached card. */
sealed interface Resolved {
    data class Support(val card: InboxCard, val option: Int?, val text: String?) : Resolved
    data class Cockpit(val card: CockpitCard, val text: String) : Resolved
    data class Claude(val card: InboxCard) : Resolved
    /** Nothing is sent; the notification says why. */
    data class Refused(val reason: String) : Resolved
}

/**
 * Turn a notification answer into the card it belongs to. [option] and [optionLabel]
 * come from the notification itself, never from the current cache, and the cached
 * card must still have the state ([pin]) the notification showed.
 */
fun resolveAnswer(data: SyncData, target: Target, pin: String, option: Int?, optionLabel: String?, text: String?): Resolved {
    val written = text?.trim()?.takeIf { it.isNotEmpty() }
    return when (target.area) {
        Target.INBOX -> {
            val card = data.inboxCard(target.id) ?: return Resolved.Refused("Diese Frage ist nicht mehr da.")
            if (pinOf(card) != pin) return Resolved.Refused("Die Frage hat sich geändert. Bitte in der App ansehen.")
            when {
                card.isClaude && !card.answerable -> Resolved.Claude(card)
                !card.isSupport && !card.isClaude -> Resolved.Refused("Diese Karte nimmt keine Antwort.")
                !card.isOpen -> Resolved.Refused("Diese Frage ist schon beantwortet.")
                option != null -> if (card.options.getOrNull(option) == optionLabel) Resolved.Support(card, option, null)
                    else Resolved.Refused("Die Optionen haben sich geändert. Bitte in der App ansehen.")
                written != null -> Resolved.Support(card, null, written)
                else -> Resolved.Refused("Keine Antwort angegeben.")
            }
        }
        Target.COCKPIT -> {
            val card = data.card(target.id) ?: return Resolved.Refused("Diese Karte ist nicht mehr da.")
            if (pinOf(card) != pin) return Resolved.Refused("Die Karte hat sich geändert. Bitte in der App ansehen.")
            when {
                option != null -> if (optionLabel != null && optionLabel in card.choices) Resolved.Cockpit(card, optionLabel)
                    else Resolved.Refused("Die Auswahl hat sich geändert. Bitte in der App ansehen.")
                written != null -> Resolved.Cockpit(card, written)
                else -> Resolved.Refused("Keine Antwort angegeben.")
            }
        }
        else -> Resolved.Refused("Unbekanntes Ziel.")
    }
}

/**
 * Text from the reply field: a quick-reply chip arrives as the option's own label, a
 * bare number ("2") picks that option, anything else is a written answer.
 */
fun optionFromReply(reply: String, options: List<String>): Int? {
    val t = reply.trim().removeSuffix("★").trim()
    options.indices.firstOrNull { i -> options[i] == t || chipLabel(i, options[i]) == t }?.let { return it }
    return t.toIntOrNull()?.minus(1)?.takeIf { it in options.indices }
}

/** How an option appears on a button or chip. */
/** A label cut on a word for a button of fixed width (notification actions, quick replies). */
fun shortLabel(text: String, max: Int = 24): String {
    val t = text.trim().replace(Regex("\\s+"), " ")
    if (t.length <= max) return t
    val cut = t.take(max - 1).substringBeforeLast(' ').trimEnd(',', ';', ':', '-', '–').ifBlank { t.take(max - 1) }
    return "$cut…"
}

fun chipLabel(index: Int, option: String, recommended: Boolean = false): String =
    "${index + 1} · $option" + if (recommended) " ★" else ""
