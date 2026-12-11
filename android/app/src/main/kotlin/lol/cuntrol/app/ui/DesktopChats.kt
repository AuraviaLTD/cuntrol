package lol.cuntrol.app.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import kotlinx.coroutines.delay
import lol.cuntrol.app.Repo
import lol.cuntrol.core.DesktopChat
import lol.cuntrol.core.DesktopChatList
import lol.cuntrol.core.DesktopChatView
import lol.cuntrol.core.DesktopRead
import lol.cuntrol.core.Op
import lol.cuntrol.core.OpKind
import lol.cuntrol.core.OpState

private fun stateTone(state: String) = when (state) { "wake" -> "ok"; "busy" -> "warn"; else -> "plain" }

/** Claude Desktop chats of both accounts on srv0, read live while the list is shown. */
@Composable
fun DesktopChatsList(online: Boolean, onOpen: (String) -> Unit) {
    val p = palette
    var result by remember { mutableStateOf<DesktopRead<DesktopChatList>?>(null) }
    var account by rememberSaveable { mutableStateOf("") }
    LaunchedEffect(online) {
        while (true) {
            result = Repo.desktopChats()
            delay(20_000)
        }
    }
    LazyColumn(contentPadding = PaddingValues(horizontal = 12.dp, vertical = 8.dp)) {
        item(key = "intro") {
            Muted("Deine Claude-Desktop-Chats auf srv0, beide Konten. Ist ein Chat offen, weckt ihn deine Nachricht; " +
                "arbeitet Claude gerade, folgt sie danach; sonst setzt Cuntrol den Chat fort.")
        }
        when (val r = result) {
            null -> item { Muted("Lade …") }
            is DesktopRead.Failed -> item { Empty("Chats nicht erreichbar.", r.reason) }
            is DesktopRead.Ok -> {
                val accounts = r.value.chats.map { it.account }.filter { it.isNotBlank() }.distinct().sorted()
                if (accounts.size > 1) item(key = "accounts") {
                    Row(Modifier.padding(vertical = 4.dp)) {
                        (listOf("") + accounts).forEach { a ->
                            TextButton(onClick = { account = a }) {
                                Text(a.ifEmpty { "Alle" }, color = if (account == a) p.accent else p.muted,
                                    fontWeight = if (account == a) FontWeight.SemiBold else FontWeight.Normal)
                            }
                        }
                    }
                }
                val shown = r.value.chats.filter { account.isEmpty() || it.account == account }
                if (shown.isEmpty()) item { Empty("Keine Chats.") }
                items(shown, key = { it.id }) { c ->
                    Surface(onClick = { onOpen(c.id) }) {
                        Row(verticalAlignment = Alignment.CenterVertically) {
                            Text(listOf(c.project, c.account).filter { it.isNotBlank() }.joinToString(" · "), color = p.muted,
                                style = MaterialTheme.typography.bodySmall, modifier = Modifier.weight(1f), maxLines = 1)
                            Badge(c.stateText.ifBlank { c.state }, stateTone(c.state))
                        }
                        Text(c.title, style = MaterialTheme.typography.titleMedium, color = p.ink, maxLines = 2,
                            modifier = Modifier.padding(top = 4.dp))
                        Muted(ago(c.lastActivity * 1000))
                    }
                }
            }
        }
    }
}

/** One Claude Desktop chat: its last messages, refreshed every few seconds, and a composer. */
@Composable
fun DesktopChatScreen(id: String, ops: List<Op>, online: Boolean, toast: (String) -> Unit, onBack: () -> Unit) {
    val p = palette
    var view by remember(id) { mutableStateOf<DesktopRead<DesktopChatView>?>(null) }
    var limit by rememberSaveable(id) { mutableIntStateOf(10) }
    var draft by rememberSaveable("$id:desktop") { mutableStateOf("") }
    var confirm by rememberSaveable("$id:desktopconfirm") { mutableStateOf(false) }
    var tick by remember { mutableIntStateOf(0) }
    val mine = ops.filter { it.cardId == id && it.kind == OpKind.CLAUDE_MESSAGE }
    LaunchedEffect(id, limit, tick, mine.count { it.state == OpState.DONE }) {
        while (true) {
            Repo.desktopChat(id, limit).let { if (it is DesktopRead.Ok || view !is DesktopRead.Ok) view = it }
            delay(5_000)
        }
    }
    val chat: DesktopChat? = (view as? DesktopRead.Ok)?.value?.chat
    Column(Modifier.fillMaxSize().background(p.bg).statusBarsPadding().navigationBarsPadding().imePadding()) {
        Row(Modifier.fillMaxWidth().padding(horizontal = 6.dp), verticalAlignment = Alignment.CenterVertically) {
            TextButton(onClick = onBack) { Text("‹", color = p.muted, style = MaterialTheme.typography.titleLarge) }
            Column(Modifier.weight(1f)) {
                Text(chat?.title ?: "Claude-Chat", color = p.ink, fontWeight = FontWeight.SemiBold, maxLines = 1)
                Muted(listOfNotNull(chat?.project, chat?.account, chat?.stateText).filter { it.isNotBlank() }.joinToString(" · "))
            }
            TextButton(onClick = { tick++ }) { Text("↻", color = p.accent) }
        }
        when (val v = view) {
            null -> { Muted("Lade …", Modifier.padding(12.dp).weight(1f)) }
            is DesktopRead.Failed -> Box(Modifier.weight(1f)) { Empty("Chat nicht erreichbar.", v.reason) }
            is DesktopRead.Ok -> {
                // Sent from here and not yet on srv0: shown until the chat lists it.
                val known = v.value.messages.map { it.id }.toSet()
                val pending = mine.filter { it.opId !in known && it.state != OpState.DONE }
                val state = rememberLazyListState()
                val total = v.value.messages.size + pending.size
                LaunchedEffect(total) { if (total > 0) state.scrollToItem(total) }
                LazyColumn(Modifier.weight(1f), state = state, contentPadding = PaddingValues(horizontal = 12.dp, vertical = 8.dp),
                    verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    if (v.value.more) item(key = "more") {
                        TextButton(onClick = { limit = (limit + 20).coerceAtMost(100) }) { Text("Ältere Nachrichten", color = p.accent) }
                    }
                    items(v.value.messages, key = { "m:" + it.id + it.at }) { m ->
                        val caption = listOf(
                            if (m.via == "cuntrol") (if (m.state == "failed") m.error.ifBlank { m.stateText } else m.stateText) else "",
                            if (m.via == "cuntrol") "über Cuntrol" else "",
                            ago(m.at * 1000),
                        ).filter { it.isNotBlank() }.joinToString(" · ")
                        Bubble(m.role == "me", m.text, caption,
                            when (m.state) { "delivered" -> "ok"; "failed" -> "warn"; "queued", "running" -> "pending"; else -> "plain" })
                    }
                    items(pending, key = { "o:" + it.opId }) { op ->
                        Bubble(true, op.text ?: op.label, when (op.state) {
                            OpState.QUEUED -> "Wartet auf Verbindung"
                            OpState.SENDING, OpState.CHECK -> "Wird gesendet"
                            OpState.CONFLICT, OpState.FAILED -> op.message.ifBlank { "Nicht zugestellt" }
                            OpState.UNCLEAR -> "Zustellung unklar"
                            OpState.DONE -> "Gesendet"
                        }, if (op.state.final) "warn" else "pending")
                    }
                }
                if (chat?.canSend != true) Muted("In diesen Chat kann Cuntrol nicht schreiben (kein Ordner oder keine Sitzung auf srv0).", Modifier.padding(12.dp))
                else Row(Modifier.fillMaxWidth().padding(8.dp), verticalAlignment = Alignment.Bottom) {
                    OutlinedTextField(draft, { if (it.length <= 4000) draft = it }, Modifier.weight(1f),
                        placeholder = { Text(if (online) "Nachricht an Claude" else "Nachricht (wird gesendet, sobald Netz da ist)") }, maxLines = 6)
                    TextButton(onClick = { confirm = true }, enabled = draft.isNotBlank()) {
                        Text("Senden", color = if (draft.isNotBlank()) p.accent else p.muted)
                    }
                }
            }
        }
    }
    if (confirm && chat != null) {
        ConfirmSend("Nachricht an Claude senden?", "„${draft.trim().take(400)}“\n\nin: ${chat.title}", onConfirm = {
            confirm = false
            queue(toast, online, "Nachricht wird gesendet.") { Repo.claudeMessage(chat, draft).also { draft = "" } }
        }, onDismiss = { confirm = false })
    }
}

@Composable
private fun Bubble(mine: Boolean, text: String, caption: String, tone: String) {
    val p = palette
    Box(Modifier.fillMaxWidth(), contentAlignment = if (mine) Alignment.CenterEnd else Alignment.CenterStart) {
        Column(Modifier.widthIn(max = 340.dp).clip(RoundedCornerShape(14.dp))
            .background(if (mine) p.soft else p.surface).padding(horizontal = 12.dp, vertical = 9.dp)) {
            Md(text)
            if (caption.isNotBlank()) Text(caption, style = MaterialTheme.typography.bodySmall, modifier = Modifier.padding(top = 3.dp),
                color = when (tone) { "ok" -> p.ok; "warn" -> p.warn; "pending" -> p.inboxAccent; else -> p.muted })
        }
    }
}
