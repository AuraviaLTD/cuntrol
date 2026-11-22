package lol.cuntrol.app

import android.content.Context
import com.google.android.gms.common.ConnectionResult
import com.google.android.gms.common.GoogleApiAvailability
import com.google.android.gms.tasks.Tasks
import com.google.firebase.FirebaseApp
import com.google.firebase.FirebaseOptions
import com.google.firebase.messaging.FirebaseMessaging
import com.google.firebase.messaging.FirebaseMessagingService
import com.google.firebase.messaging.RemoteMessage
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.launch
import lol.cuntrol.core.FirebaseConfig
import lol.cuntrol.core.SyncData
import java.util.concurrent.TimeUnit

/**
 * Push through Google FCM, addressed by the Firebase Installation ID (registration tokens
 * are deprecated). A message is a wake-up without content ("n new"): Google
 * sees that one arrived, never which question. The app then syncs and builds the
 * notification itself, so a tap opens exactly that card.
 */
class FcmService : FirebaseMessagingService() {
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)

    /** FCM knows this phone by its Firebase Installation ID; Cuntrol must learn every new one. */
    override fun onRegistered(installationId: String) {
        if (Repo.settings.pushId == installationId && Repo.settings.pushRegistered == installationId) return
        Repo.settings.pushId = installationId
        Work.sendSoon(this) // the next sync registers it with Cuntrol
    }

    override fun onUnregistered(installationId: String) {
        if (Repo.settings.pushId == installationId) Repo.settings.pushId = null
    }

    override fun onMessageReceived(message: RemoteMessage) {
        val fresh = message.data["new"]?.toIntOrNull() ?: 0
        // The service may be stopped before a coroutine finishes (Doze); WorkManager will not be.
        Work.sendSoon(this)
        scope.launch {
            val status = Repo.sync()
            if (status.online != true && fresh > 0 && Repo.settings.session != null) Notifier.fallback(this@FcmService, fresh)
        }
    }
}

object Push {
    /** Start Firebase with the project Cuntrol named. Null without one, or when it cannot start. */
    @Synchronized
    fun firebase(context: Context): FirebaseApp? {
        val config = FirebaseConfig.decode(runCatching { Repo.settings.firebase }.getOrNull()) ?: return null
        val options = FirebaseOptions.Builder().setProjectId(config.projectId).setApplicationId(config.appId)
            .setApiKey(config.apiKey).setGcmSenderId(config.senderId).build()
        val current = FirebaseApp.getApps(context).firstOrNull { it.name == FirebaseApp.DEFAULT_APP_NAME }
        if (current != null) {
            if (current.options == options) return current
            runCatching { current.delete() } // a new project on srv0
        }
        return runCatching { FirebaseApp.initializeApp(context, options) }.getOrNull()
    }

    fun playServices(context: Context): Boolean = runCatching {
        GoogleApiAvailability.getInstance().isGooglePlayServicesAvailable(context) == ConnectionResult.SUCCESS
    }.getOrDefault(false)

    /**
     * After a sync that reached Cuntrol (background thread). Registers with FCM once; the
     * installation ID then arrives in FcmService.onRegistered, and the next pass hands it to
     * Cuntrol.
     */
    @Synchronized
    fun ensureRegistered(context: Context, data: SyncData) {
        if (!data.pushAvailable) return
        val config = data.firebase(context.packageName) ?: return
        val settings = Repo.settings
        if (settings.firebase != config.encode()) { // first project, or a new one on srv0
            settings.firebase = config.encode()
            settings.pushId = null
            settings.pushRegistered = null
        }
        val id = settings.pushId
        if (id != null && settings.pushRegistered == id) return
        if (id != null) {
            if (Repo.client.registerPush(id)) settings.pushRegistered = id
            return
        }
        if (!playServices(context) || firebase(context) == null) return
        val messaging = runCatching { FirebaseMessaging.getInstance() }.getOrNull() ?: return
        messaging.isAutoInitEnabled = true // off in the manifest until there is a login; keeps a changed ID coming
        runCatching { Tasks.await(messaging.register(), 30, TimeUnit.SECONDS) }
        settings.pushId?.let { if (Repo.client.registerPush(it)) settings.pushRegistered = it }
    }

    /** Settings → "Push erneut einrichten": ask FCM again and tell Cuntrol. */
    fun reset() {
        Repo.settings.pushId = null
        Repo.settings.pushRegistered = null
    }

    /** Sign-out: FCM forgets this phone, so Cuntrol's next message gets a 404 and drops it. */
    fun unregister() {
        runCatching {
            val messaging = FirebaseMessaging.getInstance()
            messaging.isAutoInitEnabled = false
            messaging.unregister()
        }
    }

    /** One line for the settings screen. */
    fun describe(context: Context, data: SyncData): String = when {
        !data.outboxSupported -> "Cuntrol auf srv0 kennt die App-Schnittstelle noch nicht."
        !data.pushAvailable -> "Auf srv0 ist noch kein Firebase-Projekt eingerichtet."
        data.firebase(context.packageName) == null -> "Das Firebase-Projekt auf srv0 kennt diese App (${context.packageName}) nicht."
        !playServices(context) -> "Auf diesem Telefon fehlen die Google Play-Dienste."
        Repo.settings.pushRegistered != null -> "Sofort-Benachrichtigungen sind an (Google FCM). Google sieht nur, dass eine Nachricht kam, nicht welche Frage."
        else -> "Wird beim nächsten Abgleich eingerichtet."
    }
}
