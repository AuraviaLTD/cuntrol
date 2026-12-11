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
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import lol.cuntrol.app.Repo
import lol.cuntrol.core.Attention
import lol.cuntrol.core.CockpitCard
import lol.cuntrol.core.Op
import lol.cuntrol.core.SyncData
import lol.cuntrol.core.chatTimeline
import lol.cuntrol.core.chats

/** Two lists: conversations behind cards, and the Claude Desktop chats on srv0 (both accounts). */
@Composable
fun ChatsTab(data: SyncData, ops: List<Op>, onOpen: (String) -> Unit, reveal: String? = null, online: Boolean = true) {
    val p = palette
    var desktop by rememberSaveable { mutableStateOf(reveal?.startsWith("local_") == true) }
    Column(Modifier.fillMaxSize()) {
        Row(Modifier.fillMaxWidth().padding(horizontal = 8.dp)) {
            listOf(false to "Aufgaben", true to "Claude Desktop").forEach { (value, label) ->
                TextButton(onClick = { desktop = value }) {
                    Text(label, color = if (desktop == value) p.accent else p.muted,
                        fontWeight = if (desktop == value) FontWeight.SemiBold else FontWeight.Normal)
                }
            }
        }
        if (desktop) DesktopChatsList(online, onOpen) else TaskChats(data, ops, onOpen, reveal)
    }
}

/** Every task that takes replies, as a list of conversations. */
@Composable
private fun TaskChats(data: SyncData, ops: List<Op>, onOpen: (String) -> Unit, reveal: String?) {
    val p = palette
    val list = chats(data, ops)
    val state = androidx.compose.foundation.lazy.rememberLazyListState()
    RevealCard(state, reveal) { id -> list.take(150).indexOfFirst { it.id == id }.let { if (it < 0) -1 else it + 1 } }
    LazyColumn(state = state, contentPadding = PaddingValues(horizontal = 12.dp, vertical = 8.dp)) {
        item(key = "intro") { Muted("Gespräche mit den Agents hinter deinen Karten: Codex-Aufgaben und Projekt-Agenten. Ohne Netz wartet deine Nachricht im Ausgang.") }
        if (list.isEmpty()) item { Empty("Noch keine Gespräche.", "Karten, die Antworten annehmen, erscheinen hier.") }
        items(list.take(150), key = { it.id }) { c ->
            val last = chatTimeline(c, ops).lastOrNull { it.at != Long.MAX_VALUE }
            Surface(onClick = { onOpen(c.id) }) {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Text(c.project + if (c.isPaperclip) " · Agent" else "", color = p.muted, style = MaterialTheme.typography.bodySmall,
                        modifier = Modifier.weight(1f), maxLines = 1)
                    if (c.needsOwner) Badge("Braucht dich", "warn")
                }
                Text(c.title, style = MaterialTheme.typography.titleMedium, color = p.ink, maxLines = 2, modifier = Modifier.padding(top = 4.dp))
                last?.let {
                    Text((if (it.from == "me") "Du: " else "") + it.text, color = p.muted, maxLines = 2,
                        style = MaterialTheme.typography.bodySmall, modifier = Modifier.padding(top = 4.dp))
                    Muted(ago(it.at))
                }
            }
        }
    }
}

/** The conversation with the agent behind one card, with a composer that works offline. */
@Composable
fun ChatScreen(c: CockpitCard?, data: SyncData, ops: List<Op>, online: Boolean, toast: (String) -> Unit, onDetails: () -> Unit, onBack: () -> Unit) {
    val p = palette
    var draft by rememberSaveable((c?.id ?: "") + ":chat") { mutableStateOf("") }
    var confirm by rememberSaveable((c?.id ?: "") + ":chatconfirm") { mutableStateOf(false) }
    Column(Modifier.fillMaxSize().background(p.bg).statusBarsPadding().navigationBarsPadding().imePadding()) {
        Row(Modifier.fillMaxWidth().padding(horizontal = 6.dp), verticalAlignment = Alignment.CenterVertically) {
            TextButton(onClick = onBack) { Text("‹", color = p.muted, style = MaterialTheme.typography.titleLarge) }
            Column(Modifier.weight(1f)) {
                Text(c?.title ?: "Gespräch", color = p.ink, fontWeight = FontWeight.SemiBold, maxLines = 1)
                Muted((c?.project ?: "") + if (c?.isPaperclip == true) " · Agent" else " · Codex")
            }
            if (c != null) TextButton(onClick = onDetails) { Text("Karte", color = p.accent) }
        }
        if (c == null) { Empty("Diese Karte gibt es nicht mehr."); return@Column }
        val messages = chatTimeline(c, ops)
        val state = rememberLazyListState()
        LaunchedEffect(messages.size) { if (messages.isNotEmpty()) state.scrollToItem(messages.size - 1) }
        LazyColumn(Modifier.weight(1f), state = state, contentPadding = PaddingValues(horizontal = 12.dp, vertical = 8.dp),
            verticalArrangement = Arrangement.spacedBy(8.dp)) {
            items(messages) { m ->
                val mine = m.from == "me"
                Box(Modifier.fillMaxWidth(), contentAlignment = if (mine) Alignment.CenterEnd else Alignment.CenterStart) {
                    Column(Modifier.widthIn(max = 320.dp).clip(RoundedCornerShape(14.dp))
                        .background(if (mine) p.soft else p.surface).padding(horizontal = 12.dp, vertical = 9.dp)) {
                        Md(m.text, source = c.sourceUrl)
                        val caption = listOf(m.caption, if (m.at in 1 until Long.MAX_VALUE - 1) ago(m.at) else "").filter { it.isNotBlank() }.joinToString(" · ")
                        Text(caption, style = MaterialTheme.typography.bodySmall, modifier = Modifier.padding(top = 3.dp),
                            color = when (m.tone) { "ok" -> p.ok; "warn" -> p.warn; "pending" -> p.inboxAccent; else -> p.muted })
                    }
                }
            }
        }
        val a = Attention(data.cards, data.demo)
        val canSend = c.replyAvailable && !c.ownerUnavailable && a.isOpen(c) && !a.hasRuntimeRequest(c) && !c.paperclipForm
        if (!canSend) Muted(if (c.paperclipForm) lol.cuntrol.core.PAPERCLIP_FORM else c.replyUnavailableMessage.ifBlank { "Hier ist gerade keine Nachricht möglich." }, Modifier.padding(12.dp))
        else Row(Modifier.fillMaxWidth().padding(8.dp), verticalAlignment = Alignment.Bottom) {
            OutlinedTextField(draft, { if (it.length <= 8000) draft = it }, Modifier.weight(1f),
                placeholder = { Text(if (online) "Nachricht an den Agent" else "Nachricht (wird gesendet, sobald Netz da ist)") }, maxLines = 6)
            TextButton(onClick = { confirm = true }, enabled = draft.isNotBlank()) { Text("Senden", color = if (draft.isNotBlank()) p.accent else p.muted) }
        }
    }
    if (confirm && c != null) {
        ConfirmSend("Nachricht senden?", "„${draft.trim().take(400)}“\n\nan: ${c.title}", onConfirm = {
            queue(toast, online, "Nachricht wird gesendet.") { Repo.reply(c, draft).also { draft = "" } }
        }, onDismiss = { confirm = false })
    }
}
