package lol.cuntrol.app

import android.content.Intent
import android.os.Bundle
import android.widget.Toast
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.compose.runtime.getValue
import androidx.compose.runtime.collectAsState
import androidx.lifecycle.lifecycleScope
import kotlinx.coroutines.launch
import lol.cuntrol.app.ui.CockpitDetail
import lol.cuntrol.app.ui.CuntrolTheme
import lol.cuntrol.app.ui.Empty
import lol.cuntrol.app.ui.InboxDetail
import lol.cuntrol.core.Target

/**
 * One question floating over other apps (a notification bubble): the card itself,
 * with its pictures and the app's normal answer flow (confirmation, outbox).
 */
class BubbleActivity : ComponentActivity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val target = Target.decode(intent?.getStringExtra(MainActivity.EXTRA_TARGET))
        lifecycleScope.launch { Repo.sync() }
        setContent {
            val data by Repo.data.collectAsState()
            val ops by Repo.ops.collectAsState()
            val status by Repo.status.collectAsState()
            val toast: (String) -> Unit = { Toast.makeText(this, it, Toast.LENGTH_SHORT).show() }
            CuntrolTheme(Repo.settings.theme) {
                when (target?.area) {
                    Target.COCKPIT -> CockpitDetail(data.card(target.id), data, ops, status.online == true, toast,
                        onChat = { openApp(target) }) { finish() }
                    Target.INBOX -> InboxDetail(data.inboxCard(target.id), data, ops, status.online == true, toast) { finish() }
                    else -> Empty("Nichts zu zeigen", "Diese Frage ist nicht mehr da.")
                }
            }
        }
    }

    private fun openApp(target: Target) {
        startActivity(Intent(this, MainActivity::class.java).setAction(Intent.ACTION_VIEW)
            .putExtra(MainActivity.EXTRA_TARGET, target.encode()).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
    }
}
