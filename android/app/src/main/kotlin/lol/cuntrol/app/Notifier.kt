package lol.cuntrol.app

import android.Manifest
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Build
import androidx.core.app.NotificationCompat
import androidx.core.app.NotificationManagerCompat
import androidx.core.app.Person
import androidx.core.app.RemoteInput
import androidx.core.content.ContextCompat
import androidx.core.content.LocusIdCompat
import androidx.core.content.pm.ShortcutInfoCompat
import androidx.core.content.pm.ShortcutManagerCompat
import androidx.core.graphics.drawable.IconCompat
import lol.cuntrol.core.shortLabel
import lol.cuntrol.core.Channel
import lol.cuntrol.core.ImageRef
import lol.cuntrol.core.NotificationPlan
import lol.cuntrol.core.Op
import lol.cuntrol.core.OpState
import lol.cuntrol.core.Question
import lol.cuntrol.core.ReplyMode
import lol.cuntrol.core.Target
import lol.cuntrol.core.chipLabel
import lol.cuntrol.core.sha
import org.json.JSONArray
import org.json.JSONObject

/**
 * Rich notifications for owner questions: a conversation with the question, every
 * option and up to eight card pictures, and answers right from the shade.
 *
 * - An option (button or quick-reply chip) first turns the notification into
 *   "Senden?" with Senden / Zurück, so a stray tap in the shade never decides a case.
 *   A written answer is deliberate and goes out directly.
 * - Sending needs an unlocked phone; the lock screen shows no content.
 * - Every answer goes through the outbox: exactly once, and only while the card still
 *   has the state the notification showed. Otherwise nothing is sent and the
 *   notification says so.
 * - Each question is a conversation with a shortcut, so it can float as a bubble.
 */
object Notifier {
    private const val ID = 1
    private const val GROUP = "questions"
    private const val OUTBOX = "outbox"
    private const val OUTBOX_ALERT = "outbox_alert"
    private const val SHORTCUT_PREFIX = "q-"

    const val ACTION_CHOOSE = "lol.cuntrol.app.notify.CHOOSE"
    const val ACTION_REPLY = "lol.cuntrol.app.notify.REPLY"
    const val ACTION_SEND = "lol.cuntrol.app.notify.SEND"
    const val ACTION_BACK = "lol.cuntrol.app.notify.BACK"
    const val ACTION_HOST = "lol.cuntrol.app.notify.HOST"
    const val EXTRA_QUESTION = "question"
    const val EXTRA_OPTION = "option"
    const val EXTRA_TEXT = "text"
    const val REPLY_KEY = "reply"

    /** What a question notification currently shows. */
    sealed interface Shown {
        data object Ask : Shown
        data class Confirm(val option: Int?, val text: String?) : Shown
        data class Notice(val text: String) : Shown
    }

    fun channels(context: Context) {
        val nm = context.getSystemService(NotificationManager::class.java)
        nm.createNotificationChannel(NotificationChannel(Channel.SUPPORT.id, Channel.SUPPORT.label, NotificationManager.IMPORTANCE_HIGH)
            .apply { description = "Entscheidungen zu Kundenfällen von Phantasia" })
        nm.createNotificationChannel(NotificationChannel(Channel.CLAUDE.id, Channel.CLAUDE.label, NotificationManager.IMPORTANCE_DEFAULT)
            .apply { description = "Offene Fragen aus Claude-Desktop-Chats" })
        nm.createNotificationChannel(NotificationChannel(Channel.COCKPIT.id, Channel.COCKPIT.label, NotificationManager.IMPORTANCE_DEFAULT)
            .apply { description = "Karten im Cockpit, die dich brauchen" })
        nm.createNotificationChannel(NotificationChannel(OUTBOX, "Ausgang", NotificationManager.IMPORTANCE_LOW)
            .apply { description = "Antworten, die gesendet werden oder gesendet wurden" })
        nm.createNotificationChannel(NotificationChannel(OUTBOX_ALERT, "Ausgang: Probleme", NotificationManager.IMPORTANCE_HIGH)
            .apply { description = "Eine Antwort wurde nicht gesendet, hatte einen Konflikt oder ist unklar" })
    }

    private fun allowed(context: Context) = Build.VERSION.SDK_INT < 33 ||
        ContextCompat.checkSelfPermission(context, Manifest.permission.POST_NOTIFICATIONS) == PackageManager.PERMISSION_GRANTED

    fun openIntent(context: Context, target: Target?): PendingIntent {
        val intent = Intent(context, MainActivity::class.java)
            .setAction(Intent.ACTION_VIEW)
            .setData(Uri.parse("cuntrol://open/" + Uri.encode(target?.encode() ?: "home")))
            .putExtra(MainActivity.EXTRA_TARGET, target?.encode())
            .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_CLEAR_TOP or Intent.FLAG_ACTIVITY_SINGLE_TOP)
        return PendingIntent.getActivity(context, (target?.encode() ?: "home").hashCode(), intent,
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)
    }

    // ------------------------------------------------------------ questions in intents

    fun encode(q: Question): String = JSONObject()
        .put("key", q.key).put("target", q.target.encode()).put("channel", q.channel.name).put("title", q.title)
        .put("text", q.text).put("options", JSONArray(q.options)).put("recommended", q.recommended ?: -1)
        .put("urgent", q.urgent).put("reply", q.reply.name).put("free", q.freeText).put("pin", q.pin).put("sender", q.sender)
        .put("images", JSONArray(q.images.map { JSONObject().put("url", it.url).put("caption", it.caption).put("w", it.width).put("h", it.height) }))
        .toString()

    fun decode(text: String?): Question? = runCatching {
        val j = JSONObject(text!!)
        val opts = j.getJSONArray("options").let { a -> (0 until a.length()).map(a::getString) }
        val imgs = j.getJSONArray("images").let { a -> (0 until a.length()).map(a::getJSONObject) }
            .map { ImageRef(it.getString("url"), it.optString("caption"), it.optInt("w"), it.optInt("h")) }
        Question(j.getString("key"), Target.decode(j.getString("target"))!!, Channel.valueOf(j.getString("channel")),
            j.getString("title"), j.getString("text"), opts, j.optInt("recommended", -1).takeIf { it >= 0 }, j.optBoolean("urgent"),
            ReplyMode.valueOf(j.getString("reply")), j.optBoolean("free"), j.optString("pin"), imgs, j.optString("sender", "Cuntrol"))
    }.getOrNull()

    /**
     * Two PendingIntents that differ only in extras are the same one; the data URI
     * names question, action and option so option 2 can never send option 1.
     */
    private fun action(context: Context, q: Question, action: String, option: Int? = null, text: String? = null, mutable: Boolean = false): PendingIntent {
        val data = Uri.parse("cuntrol-notify://$action/${Uri.encode(q.key)}/${option ?: "-"}/${sha(text ?: "")}")
        val intent = Intent(context, NotifyReceiver::class.java).setAction(action).setData(data)
            .putExtra(EXTRA_QUESTION, encode(q))
        option?.let { intent.putExtra(EXTRA_OPTION, it) }
        text?.let { intent.putExtra(EXTRA_TEXT, it) }
        val flags = PendingIntent.FLAG_UPDATE_CURRENT or if (mutable) PendingIntent.FLAG_MUTABLE else PendingIntent.FLAG_IMMUTABLE
        return PendingIntent.getBroadcast(context, data.hashCode(), intent, flags)
    }

    private fun replyAction(context: Context, q: Question, label: String, chips: List<String>): NotificationCompat.Action {
        val input = RemoteInput.Builder(REPLY_KEY)
            .setLabel(if (q.freeText) "Antwort oder Nummer der Option" else "Nummer der Option")
            .setChoices(chips.map { shortLabel(it, 40) }.toTypedArray())
            .setAllowFreeFormInput(true)
            .build()
        return NotificationCompat.Action.Builder(0, label, action(context, q, ACTION_REPLY, mutable = true))
            .addRemoteInput(input)
            .setAllowGeneratedReplies(false)
            .setSemanticAction(NotificationCompat.Action.SEMANTIC_ACTION_REPLY)
            .setAuthenticationRequired(true) // a written answer goes out directly
            .build()
    }

    // ------------------------------------------------------------ building

    private val me: Person = Person.Builder().setName("Du").setKey("me").build()

    private fun sender(context: Context, q: Question): Person = Person.Builder()
        .setName(q.sender).setKey("sender:" + q.sender).setImportant(true)
        .setIcon(IconCompat.createWithResource(context, R.mipmap.ic_launcher))
        .build()

    private fun optionsText(q: Question) = q.options.mapIndexed { i, o -> chipLabel(i, o, i == q.recommended) }.joinToString("\n")

    private fun shortcutId(q: Question) = SHORTCUT_PREFIX + sha(q.key).take(24)

    private fun pushShortcut(context: Context, q: Question, who: Person) {
        val intent = Intent(context, MainActivity::class.java).setAction(Intent.ACTION_VIEW)
            .setData(Uri.parse("cuntrol://open/" + Uri.encode(q.target.encode())))
            .putExtra(MainActivity.EXTRA_TARGET, q.target.encode())
        val shortcut = ShortcutInfoCompat.Builder(context, shortcutId(q))
            .setShortLabel(q.title.take(24)).setLongLabel(q.title.take(60))
            .setIcon(IconCompat.createWithResource(context, R.mipmap.ic_launcher))
            .setIntent(intent).setLongLived(true).setPerson(who)
            .setLocusId(LocusIdCompat(shortcutId(q)))
            .build()
        runCatching { ShortcutManagerCompat.pushDynamicShortcut(context, shortcut) }
    }

    private fun bubble(context: Context, q: Question): NotificationCompat.BubbleMetadata {
        val intent = Intent(context, BubbleActivity::class.java).setAction(Intent.ACTION_VIEW)
            .setData(Uri.parse("cuntrol://bubble/" + Uri.encode(q.target.encode())))
            .putExtra(MainActivity.EXTRA_TARGET, q.target.encode())
        val pi = PendingIntent.getActivity(context, q.key.hashCode(), intent, PendingIntent.FLAG_MUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)
        return NotificationCompat.BubbleMetadata.Builder(pi, IconCompat.createWithResource(context, R.mipmap.ic_launcher))
            .setDesiredHeight(720).setAutoExpandBubble(false).setSuppressNotification(false)
            .build()
    }

    /**
     * Show (or update) one question. Text and buttons come first; pictures already on
     * the phone are included, the rest is added by [Repo] with a silent update.
     */
    fun post(context: Context, q: Question, shown: Shown = Shown.Ask, silent: Boolean = false) {
        if (!allowed(context)) return
        val who = sender(context, q)
        val now = System.currentTimeMillis()
        val style = NotificationCompat.MessagingStyle(me).setConversationTitle(q.title).setGroupConversation(false)
        style.addMessage(q.text, now, who)
        if (q.options.isNotEmpty()) style.addMessage(optionsText(q), now, who)
        q.images.filter { Images.has(context, it.url) }.forEachIndexed { i, img ->
            style.addMessage(NotificationCompat.MessagingStyle.Message(img.caption.ifEmpty { "Bild ${i + 1}" }, now, who)
                .setData("image/jpeg", Images.uri(context, img.url)))
        }
        if (q.reply == ReplyMode.CLAUDE) style.addMessage("Die Antwort gibst du im Chat auf srv0.", now, who)
        when (shown) {
            is Shown.Confirm -> style.addMessage("Senden: „${shown.option?.let { chipLabel(it, q.options[it]) } ?: shown.text}“?", now, null as Person?)
            is Shown.Notice -> style.addMessage(shown.text, now, null as Person?)
            Shown.Ask -> Unit
        }

        val open = openIntent(context, q.target)
        val hidden = NotificationCompat.Builder(context, q.channel.id)
            .setSmallIcon(R.drawable.ic_notify)
            .setContentTitle(if (q.channel == Channel.SUPPORT) "Neue Support-Entscheidung" else "Neue Frage in Cuntrol")
            .build()
        pushShortcut(context, q, who)
        val b = NotificationCompat.Builder(context, q.channel.id)
            .setSmallIcon(R.drawable.ic_notify)
            .setColor(0xFF6A58D6.toInt())
            .setStyle(style)
            .setContentTitle(q.title)
            .setContentText(q.text.lineSequence().firstOrNull() ?: "")
            .setContentIntent(open)
            .setShortcutId(shortcutId(q))
            .setLocusId(LocusIdCompat(shortcutId(q)))
            .setBubbleMetadata(bubble(context, q))
            .setGroup(GROUP)
            .setCategory(NotificationCompat.CATEGORY_MESSAGE)
            .setPriority(if (q.urgent || q.channel == Channel.SUPPORT) NotificationCompat.PRIORITY_HIGH else NotificationCompat.PRIORITY_DEFAULT)
            .setVisibility(NotificationCompat.VISIBILITY_PRIVATE)
            .setPublicVersion(hidden)
            .setOnlyAlertOnce(true)
            .setSilent(silent)

        when (shown) {
            is Shown.Confirm -> {
                b.addAction(NotificationCompat.Action.Builder(0, "Senden",
                    action(context, q, ACTION_SEND, shown.option, shown.text)).setAuthenticationRequired(true).build())
                b.addAction(NotificationCompat.Action.Builder(0, "Zurück", action(context, q, ACTION_BACK)).build())
            }
            is Shown.Notice -> b.addAction(0, "Öffnen", open).setAutoCancel(true)
            Shown.Ask -> addAnswerActions(context, q, b, open)
        }
        runCatching { NotificationManagerCompat.from(context).notify(q.key, ID, b.build()) }
    }

    /** At most three buttons fit: options as buttons where they fit, otherwise quick-reply chips. */
    private fun addAnswerActions(context: Context, q: Question, b: NotificationCompat.Builder, open: PendingIntent) {
        val n = q.options.size
        val chips = q.options.mapIndexed { i, o -> chipLabel(i, o, i == q.recommended) }
        when (q.reply) {
            ReplyMode.SUPPORT, ReplyMode.COCKPIT -> when {
                n in 1..2 || (n == 3 && !q.freeText) -> {
                    q.options.forEachIndexed { i, _ -> b.addAction(0, shortLabel(chips[i]), action(context, q, ACTION_CHOOSE, i)) }
                    if (q.freeText && n <= 2) b.addAction(replyAction(context, q, "Antworten", emptyList()))
                }
                n >= 3 -> { b.addAction(replyAction(context, q, "Antworten", chips)); b.addAction(0, "Öffnen", open) }
                q.freeText -> { b.addAction(replyAction(context, q, "Antworten", emptyList())); b.addAction(0, "Öffnen", open) }
                else -> b.addAction(0, "Öffnen", open)
            }
            ReplyMode.CLAUDE -> {
                b.addAction(0, "Auf srv0 öffnen", action(context, q, ACTION_HOST))
                b.addAction(0, "Öffnen", open)
            }
            ReplyMode.NONE -> b.addAction(0, "Öffnen", open)
        }
    }

    fun isShowing(context: Context, key: String): Boolean = runCatching {
        context.getSystemService(NotificationManager::class.java).activeNotifications.any { it.tag == key && it.id == ID }
    }.getOrDefault(false)

    fun cancel(context: Context, key: String) {
        NotificationManagerCompat.from(context).cancel(key, ID)
        runCatching { ShortcutManagerCompat.removeLongLivedShortcuts(context, listOf(SHORTCUT_PREFIX + sha(key).take(24))) }
    }

    fun apply(context: Context, plan: NotificationPlan) {
        val nm = NotificationManagerCompat.from(context)
        plan.cancel.forEach { cancel(context, it) }
        plan.post.forEach { post(context, it) }
        if (plan.post.isNotEmpty() && allowed(context)) {
            val count = plan.notified.size
            val summary = NotificationCompat.Builder(context, plan.post.first().channel.id)
                .setSmallIcon(R.drawable.ic_notify)
                .setContentTitle("Cuntrol")
                .setContentText("Offene Fragen")
                .setGroup(GROUP).setGroupSummary(true).setAutoCancel(true)
                .setContentIntent(openIntent(context, null))
                .setVisibility(NotificationCompat.VISIBILITY_PRIVATE)
                .setNumber(count)
                .setSilent(true)
                .build()
            runCatching { nm.notify(GROUP, ID, summary) }
        }
        if (plan.notified.isEmpty()) nm.cancel(GROUP, ID)
    }

    /** A push said "new questions", but Cuntrol could not be read. The push names none, so this one says only that. */
    fun fallback(context: Context, count: Int) {
        if (!allowed(context)) return
        val title = if (count == 1) "Neue Frage in Cuntrol" else "$count neue Fragen in Cuntrol"
        val body = "Cuntrol war gerade nicht erreichbar. Öffnen lädt den Stand."
        val n = NotificationCompat.Builder(context, Channel.COCKPIT.id)
            .setSmallIcon(R.drawable.ic_notify)
            .setContentTitle(title).setContentText(body)
            .setContentIntent(openIntent(context, null)).addAction(0, "Öffnen", openIntent(context, null))
            .setAutoCancel(true).setGroup(GROUP)
            .setVisibility(NotificationCompat.VISIBILITY_PRIVATE)
            .build()
        runCatching { NotificationManagerCompat.from(context).notify("push", ID, n) }
    }

    // ------------------------------------------------------------ the outbox

    /** An answer from the shade is in the outbox: say so until it is through. */
    fun sending(context: Context, op: Op, online: Boolean) {
        if (!allowed(context)) return
        val n = NotificationCompat.Builder(context, OUTBOX)
            .setSmallIcon(R.drawable.ic_notify)
            .setContentTitle(if (online) "Wird gesendet: ${op.label}" else "Wartet auf Verbindung: ${op.label}")
            .setContentText(op.cardTitle.take(80))
            .setContentIntent(openIntent(context, Target(Target.OUTBOX, "all")))
            .setOngoing(false).setSilent(true)
            .setVisibility(NotificationCompat.VISIBILITY_PRIVATE)
            .build()
        runCatching { NotificationManagerCompat.from(context).notify("op:" + op.opId, ID, n) }
    }

    /** After the plane lands: what happened to the answers sent from the outbox. */
    fun outboxResults(context: Context, finished: List<Op>) {
        val nm = NotificationManagerCompat.from(context)
        finished.forEach { nm.cancel("op:" + it.opId, ID) }
        val shown = finished.filter { it.kind.isAnswer || it.state != OpState.DONE }.filter { it.kind != lol.cuntrol.core.OpKind.SEEN }
        if (shown.isEmpty() || !allowed(context)) return
        val done = shown.count { it.state == OpState.DONE }
        val trouble = shown.filter { it.state != OpState.DONE }
        val title = buildList {
            if (done > 0) add("$done gesendet")
            trouble.count { it.state == OpState.CONFLICT }.takeIf { it > 0 }?.let { add("$it Konflikt" + if (it > 1) "e" else "") }
            trouble.count { it.state == OpState.UNCLEAR }.takeIf { it > 0 }?.let { add("$it unklar") }
            trouble.count { it.state == OpState.FAILED }.takeIf { it > 0 }?.let { add("$it nicht zugestellt") }
        }.joinToString(" · ")
        val text = shown.joinToString("\n") { "${stateWord(it.state)}: ${it.label} · ${it.cardTitle.take(60)}" }
        val n = NotificationCompat.Builder(context, if (trouble.isEmpty()) OUTBOX else OUTBOX_ALERT)
            .setSmallIcon(R.drawable.ic_notify)
            .setContentTitle("Ausgang: $title")
            .setContentText(text.lineSequence().first())
            .setStyle(NotificationCompat.BigTextStyle().bigText(text))
            .setContentIntent(openIntent(context, Target(Target.OUTBOX, "all")))
            .setAutoCancel(true)
            .setVisibility(NotificationCompat.VISIBILITY_PRIVATE)
            .build()
        runCatching { nm.notify(OUTBOX, ID, n) }
    }

    fun stateWord(state: OpState) = when (state) {
        OpState.QUEUED -> "Wartet auf Verbindung"
        OpState.SENDING -> "Wird gesendet"
        OpState.CHECK -> "Wird geprüft"
        OpState.DONE -> "Gesendet"
        OpState.CONFLICT -> "Konflikt, nicht gesendet"
        OpState.FAILED -> "Nicht zugestellt"
        OpState.UNCLEAR -> "Zustellung unklar"
    }

    fun cancelAll(context: Context) {
        NotificationManagerCompat.from(context).cancelAll()
        runCatching { ShortcutManagerCompat.removeAllDynamicShortcuts(context) }
    }
}
