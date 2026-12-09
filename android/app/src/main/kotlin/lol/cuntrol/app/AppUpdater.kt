package lol.cuntrol.app

import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.pm.PackageInstaller
import android.os.Build
import androidx.core.app.NotificationCompat
import androidx.core.app.NotificationManagerCompat
import lol.cuntrol.core.AppUpdateInfo
import lol.cuntrol.core.CuntrolClient

/**
 * Self-update: when Cuntrol offers a newer APK in the sync, download it, check size and
 * SHA-256, and install it through the PackageInstaller. Once this app has installed itself
 * (it is then the installer of record), Android lets later updates through without a tap;
 * otherwise the system asks once, through a notification.
 */
object AppUpdater {
    private const val CHANNEL = "app_update"
    private const val NOTIFICATION = 7001
    private const val RETRY_MS = 6 * 3600_000L

    fun installedCode(context: Context): Long {
        val info = context.packageManager.getPackageInfo(context.packageName, 0)
        return if (Build.VERSION.SDK_INT >= 28) info.longVersionCode else @Suppress("DEPRECATION") info.versionCode.toLong()
    }

    /** Called after a sync. Does nothing when the app is current or this version was tried lately. */
    fun check(context: Context, info: AppUpdateInfo?, client: CuntrolClient, settings: Settings) {
        if (info == null || info.versionCode <= installedCode(context)) return
        val key = "update_tried_${info.versionCode}"
        val tried = settings.value(key)?.toLongOrNull() ?: 0L
        if (System.currentTimeMillis() - tried < RETRY_MS) return
        settings.setValue(key, System.currentTimeMillis().toString())
        val bytes = client.updateApk(info) ?: return
        install(context, info, bytes)
    }

    private fun install(context: Context, info: AppUpdateInfo, bytes: ByteArray) {
        val installer = context.packageManager.packageInstaller
        val params = PackageInstaller.SessionParams(PackageInstaller.SessionParams.MODE_FULL_INSTALL).apply {
            setAppPackageName(context.packageName)
            setSize(bytes.size.toLong())
            if (Build.VERSION.SDK_INT >= 31) setRequireUserAction(PackageInstaller.SessionParams.USER_ACTION_NOT_REQUIRED)
            if (Build.VERSION.SDK_INT >= 34) setRequestUpdateOwnership(true)
        }
        val id = installer.createSession(params)
        installer.openSession(id).use { session ->
            session.openWrite("cuntrol.apk", 0, bytes.size.toLong()).use { out ->
                out.write(bytes)
                session.fsync(out)
            }
            val result = Intent(context, UpdateReceiver::class.java).putExtra(EXTRA_NAME, info.versionName)
            val flags = PendingIntent.FLAG_UPDATE_CURRENT or (if (Build.VERSION.SDK_INT >= 31) PendingIntent.FLAG_MUTABLE else 0)
            session.commit(PendingIntent.getBroadcast(context, id, result, flags).intentSender)
        }
    }

    /** The system wants a tap before it installs: one notification that opens its dialog. */
    fun askToConfirm(context: Context, confirm: Intent, name: String) {
        val nm = context.getSystemService(NotificationManager::class.java)
        nm.createNotificationChannel(NotificationChannel(CHANNEL, "App-Updates", NotificationManager.IMPORTANCE_DEFAULT)
            .apply { description = "Eine neue Cuntrol-Version ist geladen und wartet auf deine Bestätigung" })
        val open = PendingIntent.getActivity(context, NOTIFICATION, confirm.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK),
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE)
        val n = NotificationCompat.Builder(context, CHANNEL)
            .setSmallIcon(R.drawable.ic_notify)
            .setContentTitle("Cuntrol $name ist bereit")
            .setContentText("Tippen, um das Update zu installieren. Danach kommen Updates von selbst.")
            .setContentIntent(open)
            .setAutoCancel(true)
            .build()
        runCatching { NotificationManagerCompat.from(context).notify(NOTIFICATION, n) }
    }

    const val EXTRA_NAME = "version_name"
}

class UpdateReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        val status = intent.getIntExtra(PackageInstaller.EXTRA_STATUS, PackageInstaller.STATUS_FAILURE)
        if (status == PackageInstaller.STATUS_PENDING_USER_ACTION) {
            val confirm = if (Build.VERSION.SDK_INT >= 33) intent.getParcelableExtra(Intent.EXTRA_INTENT, Intent::class.java)
            else @Suppress("DEPRECATION") intent.getParcelableExtra(Intent.EXTRA_INTENT)
            if (confirm != null) AppUpdater.askToConfirm(context, confirm, intent.getStringExtra(AppUpdater.EXTRA_NAME) ?: "")
        }
    }
}
