package lol.cuntrol.app

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import androidx.core.app.RemoteInput
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.launch
import lol.cuntrol.core.Op
import lol.cuntrol.core.OutboxRejected
import lol.cuntrol.core.Question
import lol.cuntrol.core.ReplyMode
import lol.cuntrol.core.Resolved
import lol.cuntrol.core.optionFromReply
import lol.cuntrol.core.resolveAnswer

/**
 * Answers from the notification shade. Options and written text arrive here; the
 * question travels inside the intent exactly as the notification showed it, and the
 * answer is checked against the cached card before anything enters the outbox.
 */
class NotifyReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        val q = Notifier.decode(intent.getStringExtra(Notifier.EXTRA_QUESTION)) ?: return
        val pending = goAsync()
        scope.launch {
            try {
                handle(context.applicationContext, intent, q)
            } finally {
                pending.finish()
            }
        }
    }

    private fun handle(context: Context, intent: Intent, q: Question) {
        when (intent.action) {
            Notifier.ACTION_CHOOSE -> {
                val option = intent.getIntExtra(Notifier.EXTRA_OPTION, -1).takeIf { it in q.options.indices } ?: return
                Notifier.post(context, q, Notifier.Shown.Confirm(option, null), silent = true)
            }
            Notifier.ACTION_REPLY -> {
                val typed = RemoteInput.getResultsFromIntent(intent)?.getCharSequence(Notifier.REPLY_KEY)?.toString()?.trim().orEmpty()
                val option = optionFromReply(typed, q.options)
                when {
                    // A chip or a bare number picks an option: one more tap to confirm.
                    option != null -> Notifier.post(context, q, Notifier.Shown.Confirm(option, null), silent = true)
                    typed.isEmpty() -> Notifier.post(context, q, silent = true)
                    !q.freeText -> Notifier.post(context, q, Notifier.Shown.Notice("Bitte die Nummer einer Option angeben."), silent = true)
                    // Written on purpose: no extra step.
                    else -> send(context, q, null, typed)
                }
            }
            Notifier.ACTION_SEND -> send(context, q, intent.getIntExtra(Notifier.EXTRA_OPTION, -1).takeIf { it >= 0 },
                intent.getStringExtra(Notifier.EXTRA_TEXT))
            Notifier.ACTION_BACK -> Notifier.post(context, q, silent = true)
            Notifier.ACTION_HOST -> if (q.reply == ReplyMode.CLAUDE) send(context, q, null, null)
        }
    }

    private fun send(context: Context, q: Question, option: Int?, text: String?) {
        val result = resolveAnswer(Repo.data.value, q.target, q.pin, option, option?.let { q.options.getOrNull(it) }, text)
        val op: Op? = try {
            when (result) {
                is Resolved.Support -> Repo.answer(result.card, result.option, result.text)
                is Resolved.Cockpit -> Repo.reply(result.card, result.text)
                is Resolved.Claude -> Repo.openOnHost(result.card)
                is Resolved.Refused -> { Notifier.post(context, q, Notifier.Shown.Notice("Nicht gesendet: " + result.reason), silent = true); return }
            }
        } catch (e: OutboxRejected) {
            Notifier.post(context, q, Notifier.Shown.Notice("Nicht gesendet: " + (e.message ?: "abgelehnt")), silent = true)
            return
        }
        // The question leaves the shade (answered here); the outbox notification follows it until it is through.
        Notifier.cancel(context, q.key)
        op?.let { Notifier.sending(context, it, Repo.status.value.online != false) }
    }

    companion object {
        private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    }
}
