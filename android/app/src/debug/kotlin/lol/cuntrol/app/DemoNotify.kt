package lol.cuntrol.app

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.graphics.Bitmap
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.Paint
import lol.cuntrol.core.Channel
import lol.cuntrol.core.ImageRef
import lol.cuntrol.core.Question
import lol.cuntrol.core.ReplyMode
import lol.cuntrol.core.Target

/**
 * Debug builds only: posts fictional questions so the notification layout can be
 * checked on a real phone without touching a real Cuntrol. Every answer is refused
 * ("nicht mehr da"), because no such card exists in the cache.
 *
 *   adb shell am broadcast -n lol.cuntrol.app.debug/lol.cuntrol.app.DemoNotify --es variant support
 *   variants: support (5 options, 3 pictures), two (2 options + text, 1 picture), cockpit (3 choices, 4 pictures), claude
 */
class DemoNotify : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        val pending = goAsync()
        Thread {
            try {
                Notifier.channels(context)
                val q = when (intent.getStringExtra("variant") ?: "support") {
                    "two" -> Question("demo:two", Target(Target.INBOX, "demo:two"), Channel.SUPPORT,
                        "NEBULITE Support · C901 · Testkunde", "Kunde schickt ein Foto des Ladegeräts. Ersatz oder Erstattung?",
                        listOf("Ersatz schicken", "Erstatten"), 0, reply = ReplyMode.SUPPORT, freeText = true, pin = "demo",
                        images = pictures(context, 1, "two"), sender = "NEBULITE Support")
                    "cockpit" -> Question("demo:cockpit", Target(Target.COCKPIT, "demo:cockpit"), Channel.COCKPIT,
                        "Demo-Projekt", "Welche Variante soll live gehen?\nDie Screenshots zeigen alle vier.",
                        listOf("Variante A", "Variante B", "Noch nicht"), reply = ReplyMode.COCKPIT, freeText = true, pin = "demo",
                        images = pictures(context, 4, "cockpit"), sender = "Demo-Projekt")
                    "claude" -> Question("demo:claude", Target(Target.INBOX, "demo:claude"), Channel.CLAUDE,
                        "Claude · Demo-Chat", "Soll ich den Branch mergen?", listOf("Ja", "Nein"), reply = ReplyMode.CLAUDE,
                        pin = "demo", sender = "Claude")
                    else -> Question("demo:support", Target(Target.INBOX, "demo:support"), Channel.SUPPORT,
                        "NEBULITE Support · C900 · Testkunde", "Lampe kam mit gebrochenem Arm an. Fotos vom Kunden anbei. Wie weiter?",
                        listOf("Ersatzteil schicken", "Neue Lampe schicken", "Erstatten", "Rücksendung anfordern", "Erst anrufen"), 1,
                        urgent = true, reply = ReplyMode.SUPPORT, freeText = true, pin = "demo",
                        images = pictures(context, 3, "support"), sender = "NEBULITE Support")
                }
                Notifier.post(context, q)
            } finally {
                pending.finish()
            }
        }.start()
    }

    private fun pictures(context: Context, count: Int, tag: String): List<ImageRef> {
        val colors = listOf(0xFF6A58D6, 0xFF2E9E6B, 0xFFD9822B, 0xFFC0392B).map { it.toInt() }
        return (1..count).map { i ->
            val url = "/api/attachments/demo-$tag-$i?scope=team"
            val bmp = Bitmap.createBitmap(1200, 900, Bitmap.Config.ARGB_8888)
            Canvas(bmp).apply {
                drawColor(colors[(i - 1) % colors.size])
                val p = Paint(Paint.ANTI_ALIAS_FLAG).apply { color = Color.WHITE; textSize = 140f; textAlign = Paint.Align.CENTER }
                drawText("Foto $i", 600f, 500f, p)
            }
            Images.store(context, url, bmp)
            ImageRef(url, "Testfoto $i", 1200, 900)
        }
    }
}
