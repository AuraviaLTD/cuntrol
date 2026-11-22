package lol.cuntrol.app

import android.app.Activity
import android.content.Context
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.launch
import lol.cuntrol.core.SyncData
import lol.cuntrol.core.Target
import lol.cuntrol.core.arr
import lol.cuntrol.core.objects
import lol.cuntrol.core.text
import org.json.JSONObject
import org.unifiedpush.android.connector.FailedReason
import org.unifiedpush.android.connector.PushService
import org.unifiedpush.android.connector.UnifiedPush
import org.unifiedpush.android.connector.data.PushEndpoint
import org.unifiedpush.android.connector.data.PushMessage

/**
 * UnifiedPush, through a distributor app such as ntfy: no Google services. Cuntrol
 * encrypts every message for this phone (RFC 8291); the distributor's server sees
 * ciphertext only. A message just says "new questions"; the app then syncs.
 */
class PushReceiver : PushService() {
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)

    override fun onNewEndpoint(endpoint: PushEndpoint, instance: String) {
        val keys = endpoint.pubKeySet ?: return
        Repo.settings.pushEndpoint = endpoint.url
        scope.launch {
            if (Repo.client.registerPush(endpoint.url, keys.pubKey, keys.auth)) Repo.settings.pushRegistered = endpoint.url
        }
    }

    override fun onMessage(message: PushMessage, instance: String) {
        val payload = runCatching { JSONObject(String(message.content, Charsets.UTF_8)) }.getOrNull()
        // The service may be stopped before a coroutine finishes (Doze); WorkManager will not be.
        Work.sendSoon(this)
        scope.launch {
            val status = Repo.sync()
            if (status.online != true && payload != null) {
                for (n in payload.arr("new").objects()) {
                    Notifier.fallback(this@PushReceiver, n.text("title"), n.text("body"), Target.decode(n.text("target")))
                }
            }
        }
    }

    override fun onRegistrationFailed(reason: FailedReason, instance: String) {
        Repo.settings.pushRegistered = null
    }

    override fun onUnregistered(instance: String) {
        Repo.settings.pushEndpoint = null
        Repo.settings.pushRegistered = null
    }
}

object Push {
    /** Package names of installed distributors (ntfy: io.heckel.ntfy). */
    fun distributors(context: Context): List<String> = runCatching { UnifiedPush.getDistributors(context) }.getOrDefault(emptyList())

    /** Choose a distributor (asks if there are several) and register with Cuntrol's VAPID key. */
    fun setUp(activity: Activity, data: SyncData, done: (Boolean) -> Unit) {
        val key = data.pushKey ?: return done(false)
        UnifiedPush.tryUseCurrentOrDefaultDistributor(activity) { ok ->
            if (ok) UnifiedPush.register(activity, vapid = key, messageForDistributor = "Cuntrol: neue Fragen")
            done(ok)
        }
    }

    /** Re-register after a reinstall of the distributor or a new Cuntrol key. Silent; never picks for the user. */
    fun ensureRegistered(context: Context, data: SyncData) {
        val key = data.pushKey ?: return
        if (UnifiedPush.getAckDistributor(context) == null) return
        val endpoint = Repo.settings.pushEndpoint
        if (endpoint == null || Repo.settings.pushRegistered != endpoint) {
            runCatching { UnifiedPush.register(context, vapid = key, messageForDistributor = "Cuntrol: neue Fragen") }
        }
    }

    fun unregister(context: Context) {
        runCatching { UnifiedPush.unregister(context) }
    }
}
