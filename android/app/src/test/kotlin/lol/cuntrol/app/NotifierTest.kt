package lol.cuntrol.app

import android.Manifest
import android.app.Application
import android.app.Notification
import android.app.NotificationManager
import androidx.core.app.NotificationCompat
import androidx.test.core.app.ApplicationProvider
import androidx.test.ext.junit.runners.AndroidJUnit4
import lol.cuntrol.core.Channel
import lol.cuntrol.core.ImageRef
import lol.cuntrol.core.Question
import lol.cuntrol.core.ReplyMode
import lol.cuntrol.core.Target
import lol.cuntrol.core.sha
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.Shadows.shadowOf
import org.robolectric.annotation.Config
import java.io.File

/** The notification as built for the shade: conversation, pictures, answers, bubble. Fictional data only. */
@RunWith(AndroidJUnit4::class)
@Config(sdk = [35], application = Application::class)
class NotifierTest {
    private val app: Application = ApplicationProvider.getApplicationContext()
    private val nm get() = app.getSystemService(NotificationManager::class.java)

    @Before fun setUp() {
        shadowOf(app).grantPermissions(Manifest.permission.POST_NOTIFICATIONS)
        Notifier.channels(app)
    }

    private fun pictures(n: Int): List<ImageRef> = (1..n).map { i ->
        val url = "/api/attachments/test-$i?scope=team"
        // Images.has() only looks for the encrypted file; its content does not matter here.
        File(app.noBackupFilesDir, "images").apply { mkdirs() }.resolve(sha(url) + ".bin").writeBytes(byteArrayOf(1))
        ImageRef(url, "Foto $i", 800, 600)
    }

    private fun support(options: List<String>, images: List<ImageRef> = emptyList()) = Question(
        "i:test", Target(Target.INBOX, "phantasia:1:q"), Channel.SUPPORT, "NEBULITE Support · C1 · Testkunde",
        "Lampe kaputt angekommen. Wie weiter?", options, recommended = 1, reply = ReplyMode.SUPPORT, freeText = true,
        pin = "p", images = images, sender = "NEBULITE Support")

    private fun posted(): Notification = nm.activeNotifications.single { it.tag == "i:test" }.notification

    @Test fun `five options become quick-reply chips, pictures become image messages`() {
        Notifier.post(app, support(listOf("Ersatzteil", "Neue Lampe", "Erstatten", "Rücksendung", "Anrufen"), pictures(3)))
        val n = posted()
        val style = NotificationCompat.MessagingStyle.extractMessagingStyleFromNotification(n)!!
        val messages = style.messages
        assertEquals(5, messages.size) // question, options, three pictures
        assertTrue(messages[1].text.toString().contains("2 · Neue Lampe ★"))
        val uris = messages.drop(2).map { it.dataUri.toString() }
        assertTrue(uris.all { it.startsWith("content://${app.packageName}.images/") && it.endsWith(".jpg") })
        assertEquals("image/jpeg", messages[2].dataMimeType)

        assertEquals(listOf("Antworten", "Öffnen"), n.actions.map { it.title.toString() })
        val input = n.actions[0].remoteInputs.single()
        assertEquals(listOf("1 · Ersatzteil", "2 · Neue Lampe ★", "3 · Erstatten", "4 · Rücksendung", "5 · Anrufen"),
            input.choices.map { it.toString() })
        assertTrue(input.allowFreeFormInput)
        assertTrue(NotificationCompat.getAction(n, 0)!!.isAuthenticationRequired)

        assertNotNull(n.bubbleMetadata)
        assertNotNull(n.shortcutId)
        assertEquals(Notification.VISIBILITY_PRIVATE, n.visibility)
        assertNotNull(n.publicVersion)
        assertNull(n.publicVersion.extras.getCharSequence(Notification.EXTRA_TEXT))
    }

    @Test fun `two options are buttons that each carry their own option`() {
        Notifier.post(app, support(listOf("Ersatz schicken", "Erstatten")))
        val n = posted()
        assertEquals(listOf("1 · Ersatz schicken", "2 · Erstatten ★", "Antworten"), n.actions.map { it.title.toString() })
        val first = shadowOf(n.actions[0].actionIntent).savedIntent
        val second = shadowOf(n.actions[1].actionIntent).savedIntent
        assertEquals(Notifier.ACTION_CHOOSE, first.action)
        assertEquals(0, first.getIntExtra(Notifier.EXTRA_OPTION, -1))
        assertEquals(1, second.getIntExtra(Notifier.EXTRA_OPTION, -1))
        assertTrue(first.data != second.data)
        assertEquals("i:test", Notifier.decode(first.getStringExtra(Notifier.EXTRA_QUESTION))!!.key)
    }

    @Test fun `an option asks again before it is sent, and sending needs an unlocked phone`() {
        val q = support(listOf("Ersatz schicken", "Erstatten"))
        Notifier.post(app, q, Notifier.Shown.Confirm(1, null), silent = true)
        val n = posted()
        assertEquals(listOf("Senden", "Zurück"), n.actions.map { it.title.toString() })
        assertTrue(NotificationCompat.getAction(n, 0)!!.isAuthenticationRequired)
        val send = shadowOf(n.actions[0].actionIntent).savedIntent
        assertEquals(Notifier.ACTION_SEND, send.action)
        assertEquals(1, send.getIntExtra(Notifier.EXTRA_OPTION, -1))
        val last = NotificationCompat.MessagingStyle.extractMessagingStyleFromNotification(n)!!.messages.last()
        assertEquals("Senden: „2 · Erstatten“?", last.text.toString())
    }

    @Test fun `claude questions can only be opened on srv0`() {
        Notifier.post(app, Question("i:test", Target(Target.INBOX, "claude:x:y"), Channel.CLAUDE, "Claude · Chat", "Mergen?",
            listOf("Ja", "Nein"), reply = ReplyMode.CLAUDE, pin = "p", sender = "Claude"))
        assertEquals(listOf("Auf srv0 öffnen", "Öffnen"), posted().actions.map { it.title.toString() })
    }

    @Test fun `a question travels through the intent unchanged`() {
        val q = support(listOf("A", "B", "C"), pictures(2))
        assertEquals(q, Notifier.decode(Notifier.encode(q)))
    }
}
