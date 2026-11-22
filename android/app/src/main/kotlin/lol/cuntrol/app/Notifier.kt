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
import androidx.core.content.ContextCompat
import lol.cuntrol.core.Channel
import lol.cuntrol.core.NotificationPlan
import lol.cuntrol.core.Op
import lol.cuntrol.core.OpState
import lol.cuntrol.core.Question
import lol.cuntrol.core.Target

/**
 * Rich notifications for new owner questions. A tap opens exactly that card. The
 * only action is "Öffnen": no answer can be given from the shade or the lock screen,
 * so a mis-tap can never decide a customer case. The lock screen shows no content.
 */
object Notifier {
    private const val ID = 1
    private const val GROUP = "questions"
    private const val OUTBOX = "outbox"

    fun channels(context: Context) {
        val nm = context.getSystemService(NotificationManager::class.java)
        nm.createNotificationChannel(NotificationChannel(Channel.SUPPORT.id, Channel.SUPPORT.label, NotificationManager.IMPORTANCE_HIGH)
            .apply { description = "Entscheidungen zu Kundenfällen von Phantasia" })
        nm.createNotificationChannel(NotificationChannel(Channel.CLAUDE.id, Channel.CLAUDE.label, NotificationManager.IMPORTANCE_DEFAULT)
            .apply { description = "Offene Fragen aus Claude-Desktop-Chats" })
        nm.createNotificationChannel(NotificationChannel(Channel.COCKPIT.id, Channel.COCKPIT.label, NotificationManager.IMPORTANCE_DEFAULT)
            .apply { description = "Karten im Cockpit, die dich brauchen" })
        nm.createNotificationChannel(NotificationChannel(OUTBOX, "Ausgang", NotificationManager.IMPORTANCE_LOW)
            .apply { description = "Was mit offline gegebenen Antworten passiert ist" })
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

    private fun body(q: Question): String = buildString {
        append(q.text)
        if (q.options.isNotEmpty()) {
            append("\n")
            q.options.forEachIndexed { i, o ->
                append("\n${i + 1}) $o"); if (i == q.recommended) append("  ★ Empfehlung")
            }
        }
        if (q.channel == Channel.CLAUDE) append("\n\nDie Antwort gibst du im Chat auf srv0.")
    }

    fun post(context: Context, q: Question) {
        if (!allowed(context)) return
        val open = openIntent(context, q.target)
        val hidden = NotificationCompat.Builder(context, q.channel.id)
            .setSmallIcon(R.drawable.ic_notify)
            .setContentTitle(if (q.channel == Channel.SUPPORT) "Neue Support-Entscheidung" else "Neue Frage in Cuntrol")
            .build()
        val n = NotificationCompat.Builder(context, q.channel.id)
            .setSmallIcon(R.drawable.ic_notify)
            .setColor(0xFF6A58D6.toInt())
            .setContentTitle(q.title)
            .setContentText(q.text.lineSequence().firstOrNull() ?: "")
            .setStyle(NotificationCompat.BigTextStyle().bigText(body(q)))
            .setContentIntent(open)
            .addAction(0, "Öffnen", open)
            .setAutoCancel(true)
            .setGroup(GROUP)
            .setCategory(NotificationCompat.CATEGORY_MESSAGE)
            .setPriority(if (q.urgent || q.channel == Channel.SUPPORT) NotificationCompat.PRIORITY_HIGH else NotificationCompat.PRIORITY_DEFAULT)
            .setVisibility(NotificationCompat.VISIBILITY_PRIVATE)
            .setPublicVersion(hidden)
            .build()
        runCatching { NotificationManagerCompat.from(context).notify(q.key, ID, n) }
    }

    fun apply(context: Context, plan: NotificationPlan) {
        val nm = NotificationManagerCompat.from(context)
        plan.cancel.forEach { nm.cancel(it, ID) }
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
                .build()
            runCatching { nm.notify(GROUP, ID, summary) }
        }
        if (plan.notified.isEmpty()) nm.cancel(GROUP, ID)
    }

    /** Push arrived, but Cuntrol could not be read: show what the push itself said. */
    fun fallback(context: Context, title: String, body: String, target: Target?) {
        if (!allowed(context)) return
        val n = NotificationCompat.Builder(context, Channel.COCKPIT.id)
            .setSmallIcon(R.drawable.ic_notify)
            .setContentTitle(title).setContentText(body)
            .setStyle(NotificationCompat.BigTextStyle().bigText("$body\n\nCuntrol war gerade nicht erreichbar; der Stand kann veraltet sein."))
            .setContentIntent(openIntent(context, target)).addAction(0, "Öffnen", openIntent(context, target))
            .setAutoCancel(true).setGroup(GROUP)
            .setVisibility(NotificationCompat.VISIBILITY_PRIVATE)
            .build()
        runCatching { NotificationManagerCompat.from(context).notify("push:" + (target?.encode() ?: title), ID, n) }
    }

    /** After the plane lands: what happened to the answers sent from the outbox. */
    fun outboxResults(context: Context, finished: List<Op>) {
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
        val n = NotificationCompat.Builder(context, OUTBOX)
            .setSmallIcon(R.drawable.ic_notify)
            .setContentTitle("Ausgang: $title")
            .setContentText(text.lineSequence().first())
            .setStyle(NotificationCompat.BigTextStyle().bigText(text))
            .setContentIntent(openIntent(context, Target(Target.OUTBOX, "all")))
            .setAutoCancel(true)
            .setVisibility(NotificationCompat.VISIBILITY_PRIVATE)
            .build()
        runCatching { NotificationManagerCompat.from(context).notify(OUTBOX, ID, n) }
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

    fun cancelAll(context: Context) = NotificationManagerCompat.from(context).cancelAll()
}
