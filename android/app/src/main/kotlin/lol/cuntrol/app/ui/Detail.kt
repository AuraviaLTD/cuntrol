package lol.cuntrol.app.ui

import android.graphics.Bitmap
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.produceState
import androidx.compose.runtime.remember
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalUriHandler
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import lol.cuntrol.app.Files
import lol.cuntrol.app.Images
import lol.cuntrol.app.Repo
import lol.cuntrol.core.Answers
import lol.cuntrol.core.Attention
import lol.cuntrol.core.CockpitCard
import lol.cuntrol.core.InboxCard
import lol.cuntrol.core.Op
import lol.cuntrol.core.OpKind
import lol.cuntrol.core.OpState
import lol.cuntrol.core.Priority
import lol.cuntrol.core.SyncData
import lol.cuntrol.core.answeredFromHere
import lol.cuntrol.core.arr
import lol.cuntrol.core.objects
import lol.cuntrol.core.str
import lol.cuntrol.core.strings
import lol.cuntrol.core.text
import lol.cuntrol.core.repeatsTitle
import lol.cuntrol.core.waitingShown

/** A file on the card: one tap fetches it (once) and opens it in the phone's viewer. */
@Composable
internal fun FileButton(f: lol.cuntrol.core.CardFile, toast: (String) -> Unit) {
    val context = LocalContext.current
    val scope = androidx.compose.runtime.rememberCoroutineScope()
    var busy by remember(f.url) { mutableStateOf(false) }
    Outline(if (busy) "${f.kind} wird geladen …" else "${f.kind} öffnen: ${f.name} (${f.sizeText})", enabled = !busy) {
        busy = true
        scope.launch {
            Files.open(context, f)?.let(toast)
            busy = false
        }
    }
}

/**
 * A video to approve, played right on the card: the first frame once it is on the phone, a tap
 * fetches it (once, kept encrypted) and plays it here; another tap pauses. "Vollbild" opens the
 * phone's own player for seeking.
 */
@Composable
internal fun CardVideo(f: lol.cuntrol.core.CardFile, toast: (String) -> Unit, title: String = "", maxHeight: androidx.compose.ui.unit.Dp = 360.dp) {
    val context = LocalContext.current
    val scope = androidx.compose.runtime.rememberCoroutineScope()
    var stored by remember(f.url) { mutableStateOf(Files.has(context, f)) }
    var playing by remember(f.url) { mutableStateOf(false) }
    var busy by remember(f.url) { mutableStateOf(false) }
    val poster by produceState<Bitmap?>(null, f.url, stored) {
        value = if (stored) withContext(Dispatchers.IO) { Files.poster(context, f) } else null
    }
    val ratio = poster?.let { if (it.height > 0) it.width.toFloat() / it.height else null } ?: (16f / 9f)
    if (title.isNotEmpty()) Text(title, fontWeight = FontWeight.SemiBold, modifier = Modifier.padding(top = 10.dp))
    androidx.compose.foundation.layout.Box(
        Modifier.fillMaxWidth().padding(top = 6.dp).heightIn(max = maxHeight)
            .aspectRatio(ratio.coerceIn(0.4f, 3f), matchHeightConstraintsFirst = true)
            .clip(RoundedCornerShape(10.dp)).background(androidx.compose.ui.graphics.Color.Black),
        contentAlignment = Alignment.Center,
    ) {
        if (playing) {
            androidx.compose.ui.viewinterop.AndroidView(
                modifier = Modifier.fillMaxSize(),
                factory = { ctx ->
                    android.widget.VideoView(ctx).apply {
                        setVideoURI(Files.uri(ctx, f))
                        setOnPreparedListener { start() }
                        setOnCompletionListener { playing = false }
                        setOnErrorListener { _, _, _ -> playing = false; toast("Das Video spielt hier nicht. „Vollbild“ öffnet es im Player."); true }
                        setOnClickListener { if (isPlaying) pause() else start() }
                    }
                },
                onRelease = { it.stopPlayback() },
            )
        } else {
            poster?.let { Image(it.asImageBitmap(), contentDescription = f.name, modifier = Modifier.fillMaxSize(), contentScale = ContentScale.Fit) }
            androidx.compose.foundation.layout.Box(
                Modifier.fillMaxSize().clickable(enabled = !busy) {
                    if (stored) { playing = true; return@clickable }
                    busy = true
                    scope.launch {
                        val ok = withContext(Dispatchers.IO) { Files.ensure(context, f) }
                        busy = false
                        if (ok) { stored = true; playing = true } else toast("Video gerade nicht erreichbar. Bitte gleich noch einmal.")
                    }
                },
                contentAlignment = Alignment.Center,
            ) {
                Text(if (busy) "Video wird geladen …" else if (stored) "▶" else "▶  Video ansehen (${f.sizeText})",
                    color = androidx.compose.ui.graphics.Color.White,
                    style = if (stored && !busy) MaterialTheme.typography.displaySmall else MaterialTheme.typography.titleMedium,
                    modifier = Modifier.background(androidx.compose.ui.graphics.Color(0x99000000), RoundedCornerShape(24.dp))
                        .padding(horizontal = 18.dp, vertical = 8.dp))
            }
        }
    }
    TextButton(onClick = { scope.launch { Files.open(context, f)?.let(toast) } }) { Text("Vollbild: ${f.name}") }
}

/** A card picture: from the phone if it is there, otherwise fetched once (and kept encrypted). */
@Composable
internal fun CardImage(url: String, caption: String, title: String, maxHeight: androidx.compose.ui.unit.Dp? = null) {
    val context = LocalContext.current
    val state by produceState<Pair<Boolean, Bitmap?>>(false to null, url) {
        value = true to withContext(Dispatchers.IO) { if (url.startsWith("/api/attachments/")) runCatching { Images.load(context, url) }.getOrNull() else null }
    }
    val (done, bitmap) = state
    if (title.isNotEmpty()) Text(title, fontWeight = FontWeight.SemiBold, modifier = Modifier.padding(top = 10.dp))
    when {
        bitmap != null -> Image(bitmap.asImageBitmap(), contentDescription = caption.ifEmpty { title },
            modifier = Modifier.fillMaxWidth().padding(top = 6.dp).let { m -> maxHeight?.let { m.heightIn(max = it) } ?: m }
                .clip(RoundedCornerShape(10.dp)), contentScale = if (maxHeight != null) ContentScale.Fit else ContentScale.FillWidth)
        done -> Muted("Bild gerade nicht erreichbar. Es kommt beim nächsten Abgleich.")
        else -> Muted("Bild wird geladen …")
    }
    if (caption.isNotEmpty()) Muted(caption, Modifier.padding(top = 2.dp))
}

/** A labelled text. Agents' texts are Markdown; mail, tables and evidence stay as they are ([markdown] false). */
@Composable
private fun Field(label: String, value: String?, maxLines: Int = Int.MAX_VALUE, markdown: Boolean = false, source: String? = null) {
    if (value.isNullOrBlank()) return
    Text(label, color = palette.muted, style = MaterialTheme.typography.labelSmall, modifier = Modifier.padding(top = 12.dp))
    if (markdown) Md(value, Modifier.padding(top = 2.dp), maxLines = maxLines, source = source)
    else Text(value, color = palette.ink, maxLines = maxLines, modifier = Modifier.padding(top = 2.dp))
}

@Composable
private fun Back(onBack: () -> Unit, title: String, position: String? = null) {
    Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
        TextButton(onClick = onBack) { Text("‹ Zurück", color = palette.muted) }
        Muted(title, Modifier.weight(1f))
        // Where this card sits in the list it was opened from; swipe for the neighbours.
        if (position != null) Muted("‹ $position ›", Modifier.padding(end = 8.dp))
    }
}

/** Everything the cockpit's detail dialog shows, plus this phone's outbox for the card. */
@OptIn(androidx.compose.foundation.layout.ExperimentalLayoutApi::class)
@Composable
fun CockpitDetail(c: CockpitCard?, data: SyncData, ops: List<Op>, online: Boolean, toast: (String) -> Unit, onChat: () -> Unit,
                  position: String? = null, onBack: () -> Unit) {
    val p = palette
    val uri = LocalUriHandler.current
    var draft by rememberSaveable((c?.id ?: "") + ":draft") { mutableStateOf("") }
    var confirm by rememberSaveable((c?.id ?: "") + ":confirm") { mutableStateOf<String?>(null) }
    var confirmChoice by rememberSaveable((c?.id ?: "") + ":confirmChoice") { mutableStateOf<String?>(null) }
    Column(Modifier.fillMaxSize().background(p.bg).statusBarsPadding().navigationBarsPadding().imePadding()
        .verticalScroll(rememberScrollState()).padding(horizontal = 14.dp, vertical = 8.dp)) {
        Back(onBack, c?.project ?: "", position)
        if (c == null) { Empty("Diese Karte gibt es nicht mehr.", "Sie wurde im Cockpit entfernt."); return@Column }
        val a = Attention(data.cards, data.demo)
        val shown = Priority.withPending(listOf(c), ops).first() // a queued priority shows at once
        val mine = ops.filter { it.cardId == c.id }
        val waitingHere = mine.any { it.kind == OpKind.REPLY && (it.state.active || it.state == OpState.UNCLEAR) }
        // Paperclip: an answer from this phone that the sync does not show yet blocks a second one.
        val sentHere = answeredFromHere(c, mine)
        val formOpen = a.paperclipFormOpen(c) && !sentHere
        val confirmation = c.paperclipConfirmation
        Row(verticalAlignment = Alignment.CenterVertically) {
            Text(c.project + if (c.visibility == "private") " · PRIVAT" else "", color = p.muted, modifier = Modifier.weight(1f))
            Badge(a.badge(c), if (a.needsMe(c)) "warn" else if (c.unread) "new" else "plain")
        }
        urgencyLabel(a, shown)?.let { Badge(it, urgencyTone(shown)) }
        Text(c.title, style = MaterialTheme.typography.titleLarge, color = p.ink, modifier = Modifier.padding(top = 6.dp))
        DeadlineLine(a, c)
        c.sourceError?.let { Text("$it Dieser Stand ist möglicherweise veraltet; Antworten warten auf aktuelle Daten.", color = p.warn,
            style = MaterialTheme.typography.bodySmall, modifier = Modifier.padding(top = 6.dp)) }
        // As in the cockpit: an open confirmation shows its prompt and details inside the form.
        Field("Ergebnis", c.outcome.takeUnless { (formOpen && it == confirmation?.prompt) || repeatsTitle(c) }, markdown = true, source = c.sourceUrl)
        Field("Als Nächstes", c.next, markdown = true, source = c.sourceUrl)
        Field("Wartet auf", waitingShown(c), markdown = true, source = c.sourceUrl)
        // An open confirmation shows its details inside the form.
        if (!(formOpen && confirmation != null)) Field("Details", c.details, markdown = true, source = c.sourceUrl)
        if (c.json.str("mail_subject") != null) {
            Field("E-Mail", listOfNotNull(c.json.str("mail_from")?.let { "Von: $it" }, c.json.str("mail_to")?.let { "An: $it" },
                c.json.str("mail_subject")?.let { "Betreff: $it" }, c.json.str("mail_status")?.let { "Status: $it" }).joinToString("\n"))
        }
        Field("Nachricht", c.json.str("mail_preview"))
        // Structured results: metrics and tables as text, pictures from the phone's encrypted store.
        for (att in c.json.arr("attachments").objects()) {
            val title = att.text("title")
            when (att.text("type")) {
                "metrics" -> Field(title.ifEmpty { "Werte" }, att.arr("items").objects().joinToString("\n") {
                    "${it.text("label")}: ${it.text("value")}" + (it.str("detail")?.let { d -> " · $d" } ?: "")
                })
                "table" -> Field(title.ifEmpty { "Tabelle" }, run {
                    val cols = att.arr("columns").strings()
                    att.arr("rows").let { rows -> (0 until rows.length()).joinToString("\n") { i ->
                        val r = rows.optJSONArray(i)?.strings() ?: emptyList()
                        cols.zip(r).joinToString(" · ") { (k, v) -> "$k: $v" }
                    } }
                })
                "image" -> CardImage(att.text("url"), att.str("caption") ?: att.text("alt"), title)
                "file", "video" -> {
                    val video = lol.cuntrol.core.videosOf(c).firstOrNull { it.url == att.text("url") }
                    if (video != null) CardVideo(video, toast, title)
                    else {
                        if (lol.cuntrol.core.isPicture(att)) CardImage(att.text("url"), att.str("caption") ?: "", title)
                        else if (title.isNotEmpty()) Text(title, fontWeight = FontWeight.SemiBold, modifier = Modifier.padding(top = 10.dp))
                        lol.cuntrol.core.filesOf(c).firstOrNull { it.url == att.text("url") }?.let { FileButton(it, toast) }
                    }
                    att.str("caption")?.let { Muted(it) }
                }
                else -> Unit
            }
            att.arr("sources").objects().forEach { s ->
                s.str("url")?.let { url -> LinkButton(s.text("label").ifEmpty { url }) { lol.cuntrol.core.Links.open(url)?.let { runCatching { uri.openUri(it) } } } }
            }
        }
        c.sourceUrl?.takeUnless { c.isPaperclip }?.let { url -> LinkButton("Quelle öffnen") { lol.cuntrol.core.Links.open(url)?.let { runCatching { uri.openUri(it) } } } }
        if (a.hasRuntimeRequest(c)) Text("Codex wartet auf eine Rückfrage oder Freigabe. Diese beantwortest du im Cockpit.", color = p.warn,
            modifier = Modifier.padding(top = 10.dp))
        Field("Beleg", c.evidence, maxLines = 12)

        // ---------------- answer
        // A server offer (cuntrol/card_answers.py) also takes free text on a Paperclip question, as a comment.
        val canReply = c.replyAvailable && !c.ownerUnavailable && a.isOpen(c) && !a.hasRuntimeRequest(c) &&
            (!c.paperclipForm || c.answerOffer != null)
        Row(Modifier.padding(top = 18.dp), verticalAlignment = Alignment.CenterVertically) {
            Text("Antworten", style = MaterialTheme.typography.titleMedium, color = p.ink, modifier = Modifier.weight(1f))
            if (c.chat != null && !c.archived) OpenOnHostButton(c, ops, online, toast)
            if (c.replyAvailable && !c.paperclipForm) LinkButton("Als Chat") { onChat() }
        }
        if (c.paperclipForm) {
            val hold = a.unresolvedNativeReply(c)
            when {
                formOpen -> PaperclipFormSection(c) { answer ->
                    queue(toast, online, "Antwort wird gesendet.") { Repo.paperclipAnswer(c, answer) }
                }
                c.sourceError != null -> Muted("Antworten warten auf aktuelle Daten.", Modifier.padding(top = 4.dp))
                hold != null -> Muted((if (hold.state == "unknown") "Die Zustellung deiner früheren Antwort ist noch ungeklärt. " +
                    "Eine zweite Antwort geht erst, wenn sie geklärt ist." else "Deine frühere Antwort wartet noch auf bestätigte Zustellung.") +
                    " Eine Aktualisierung der Karte ist keine neue Rückfrage.", Modifier.padding(top = 4.dp))
                sentHere -> Muted("Deine Antwort ist im Ausgang. Der nächste Abgleich bestätigt sie.", Modifier.padding(top = 4.dp))
                a.answerWasSubmitted(c) -> Muted("Diese Entscheidung ist beantwortet. Der neue Stand folgt beim nächsten Abgleich.", Modifier.padding(top = 4.dp))
                else -> Muted(c.replyUnavailableMessage.ifBlank { "Diese Entscheidung ist gerade nicht offen." }, Modifier.padding(top = 4.dp))
            }
            if (!online && formOpen) Muted("Ohne Netz wartet die Antwort im Ausgang und geht nur an diesen Stand der Entscheidung.")
        } else if (!canReply) Muted(c.replyUnavailableMessage.ifBlank { "Für diese Karte ist hier keine Antwort möglich." }, Modifier.padding(top = 4.dp))
        else {
            val choices = if (waitingHere) emptyList() else Attention.orderedChoices(if (c.needsOwner) c.choices else emptyList())
            choices.forEach { ChoiceButton(it, enabled = true) { draft = it } }
            if (choices.isNotEmpty()) Muted("Eine Auswahl füllt nur das Antwortfeld. Gesendet wird erst mit „Antwort senden“.")
            // The server's other choices act at once (with a confirmation); typed text goes along as the reason.
            val direct = if (waitingHere || !c.needsOwner || !Answers.canAnswer(a, c)) emptyList() else c.answerOffer?.choices.orEmpty().filter { !it.own }
            direct.forEach { ch -> ChoiceButton(ch.label + if (ch.confirm) "  ?" else "", enabled = true) { confirmChoice = ch.id } }
            // Some cards take only their choices (script alerts): a typed text would reach no one there.
            val freeText = c.answerOffer?.freeText != false
            if (freeText) OutlinedTextField(draft, { if (it.length <= 8000) draft = it }, Modifier.fillMaxWidth().padding(top = 8.dp),
                placeholder = { Text(Answers.placeholder(c)) }, minLines = 3)
            c.answerOffer?.note?.takeIf { it.isNotBlank() }?.let { Muted(it) }
            if (freeText) Outline("Antwort senden", enabled = draft.isNotBlank()) { confirm = draft.trim() }
            if (!online) Muted("Ohne Netz wartet die Antwort im Ausgang und geht nur an diesen Kartenstand.")
        }
        mine.forEach { OpLine(it) }

        // ---------------- history
        if (c.replies.isNotEmpty()) {
            Text("Gesendete Antworten", style = MaterialTheme.typography.titleMedium, color = p.ink, modifier = Modifier.padding(top = 18.dp))
            c.replies.forEach { r ->
                Column(Modifier.fillMaxWidth().padding(vertical = 4.dp).clip(RoundedCornerShape(10.dp)).background(p.soft).padding(10.dp)) {
                    Row { Text(Answers.deliveryLabel(c, r.state), color = p.accent, fontWeight = FontWeight.SemiBold,
                        style = MaterialTheme.typography.bodySmall, modifier = Modifier.weight(1f)); Muted(agoSeconds(r.at)) }
                    Text(r.body, color = p.ink, style = MaterialTheme.typography.bodySmall)
                    if (r.state in setOf("unknown", "blocked") && r.receipt.isNotBlank() && !r.receipt.startsWith("{")) Muted(r.receipt.take(300))
                    if (r.revision != c.revision) Muted("Antwort auf einen früheren Kartenstand")
                }
            }
        }
        if (c.changes.isNotEmpty()) {
            Text("Änderungen seit „Gesehen“", style = MaterialTheme.typography.titleMedium, color = p.ink, modifier = Modifier.padding(top = 18.dp))
            c.changes.forEach { ch ->
                Column(Modifier.padding(vertical = 4.dp)) { Muted(agoSeconds(ch.at)); Text(ch.summary, color = p.ink, style = MaterialTheme.typography.bodySmall) }
            }
        }
        if (a.isOpen(c) && !c.archived) {
            Text("Priorität", style = MaterialTheme.typography.titleMedium, color = p.ink, modifier = Modifier.padding(top = 18.dp))
            androidx.compose.foundation.layout.FlowRow(Modifier.padding(top = 6.dp), horizontalArrangement = androidx.compose.foundation.layout.Arrangement.spacedBy(6.dp),
                verticalArrangement = androidx.compose.foundation.layout.Arrangement.spacedBy(6.dp)) {
                Priority.LEVELS.forEach { level ->
                    val name = Priority.LABELS.getValue(level)
                    Text(name + if (level == shown.prioritySource) " (Quelle)" else "", color = if (shown.priority == level) p.surface else p.ink,
                        modifier = Modifier.clip(RoundedCornerShape(10.dp)).background(if (shown.priority == level) p.accent else p.nav)
                            .clickable { queue(toast, online, "Priorität: $name.") { Repo.priority(c, level) } }
                            .padding(horizontal = 12.dp, vertical = 8.dp))
                }
            }
            Muted(if (shown.priorityManual) "Von Hand gesetzt. Die Stufe der Quelle hebt das wieder auf." else "Wie die Quelle. Egal: eingeklappt unten in „Für mich“, kein Push.",
                Modifier.padding(top = 4.dp))
        }
        // Always both, Paperclip cards included: archiving hides a card in Cuntrol only and leaves Paperclip untouched.
        Row(Modifier.padding(top = 14.dp, bottom = 24.dp), verticalAlignment = Alignment.CenterVertically) {
            Outline("Gesehen") { queue(toast, online, "Als gesehen markiert.") { Repo.seen(c) } }
            if (c.ownerUnavailable) Muted("Aufgabe in Codex archiviert", Modifier.padding(start = 12.dp))
            else QuietButton(if (c.archived) "Wiederherstellen" else "Archivieren") {
                queue(toast, online, if (c.archived) "Wird wiederhergestellt." else "Wird archiviert.") { Repo.archive(c, !c.archived) }
            }
        }
    }
    confirm?.let { text ->
        ConfirmSend("Antwort senden?", "„${text.take(400)}“\n\nan: ${c?.title}", onConfirm = {
            queue(toast, online, "Antwort wird gesendet.") { c?.let { Repo.reply(it, text) }.also { draft = "" } }
        }, onDismiss = { confirm = null })
    }
    confirmChoice?.let { id ->
        val offer = c?.answerOffer
        val ch = offer?.choices?.firstOrNull { it.id == id }
        if (c != null && offer != null && ch != null) {
            val extra = draft.trim()
            ConfirmSend(if (ch.confirm) "${ch.label}?" else "Antwort senden?",
                "„${ch.label}“" + (if (extra.isNotEmpty()) "\nMit deinem Text: ${extra.take(300)}" else "") + "\n\nan: ${offer.target} · ${c.title}",
                onConfirm = { queue(toast, online, "Antwort wird gesendet.") { Repo.replyChoice(c, extra.ifEmpty { ch.label }, ch).also { draft = "" } } },
                onDismiss = { confirmChoice = null })
        }
    }
}

/** One inbox card on its own page: where a notification for it leads. */
@Composable
fun InboxDetail(c: InboxCard?, data: SyncData, ops: List<Op>, online: Boolean, toast: (String) -> Unit, onBack: () -> Unit) {
    Column(Modifier.fillMaxSize().background(palette.bg).statusBarsPadding().navigationBarsPadding().imePadding()
        .verticalScroll(rememberScrollState()).padding(horizontal = 14.dp, vertical = 8.dp)) {
        Back(onBack, if (c?.isClaude == true) "Claude-Chat" else "NEBULITE Support")
        when {
            c == null -> Empty("Diese Frage gibt es nicht mehr.", "Sie wurde inzwischen beantwortet oder entfernt.")
            c.isAlarm || c.isTodo || c.isSmsWait -> SupportInfoCardItem(c, ops, online, focused = false, toast = toast)
            c.isSupport -> {
                SupportCardItem(c, ops, online, focused = false, toast = toast)
                Muted("Kunde: ${c.customer} · ${c.project}", Modifier.padding(top = 4.dp))
                if (c.outcome.isNotBlank()) Muted(c.outcome, Modifier.padding(top = 4.dp))
            }
            else -> {
                val parent = data.inboxCards.firstOrNull { it.isChat && it.chat == c.chat }
                Text(c.chatTitle.ifEmpty { c.project }, style = MaterialTheme.typography.titleMedium, color = palette.ink)
                parent?.outcome?.takeIf { it.isNotBlank() }?.let { Field("Letzter Stand", it) }
                ClaudeCardItem(c, ops, online, focused = false, toast = toast)
                val others = data.inboxCards.filter { it.isClaude && it.chat == c.chat && it.id != c.id && it.isOpen }
                if (others.isNotEmpty()) {
                    SectionLabel("Weitere offene Fragen in diesem Chat", others.size)
                    others.forEach { ClaudeCardItem(it, ops, online, focused = false, toast = toast) }
                }
            }
        }
    }
}

@Suppress("unused")
private fun Modifier.clickableIf(enabled: Boolean, onClick: () -> Unit) = if (enabled) clickable(onClick = onClick) else this
