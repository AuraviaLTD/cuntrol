package lol.cuntrol.app.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import lol.cuntrol.app.Repo
import lol.cuntrol.core.Answers
import lol.cuntrol.core.Attention
import lol.cuntrol.core.CockpitCard
import lol.cuntrol.core.InboxCard
import lol.cuntrol.core.Op
import lol.cuntrol.core.OpKind
import lol.cuntrol.core.OpState
import lol.cuntrol.core.OutboxRejected
import lol.cuntrol.core.Priority
import lol.cuntrol.core.answeredFromHere
import lol.cuntrol.core.repeatsTitle
import lol.cuntrol.core.waitingShown

/** Run an outbox action and turn a refusal into a message instead of a crash. */
private val queueScope = CoroutineScope(SupervisorJob() + Dispatchers.Main.immediate)

/**
 * Put an action into the outbox without blocking the screen: the ledger write runs on
 * a background thread, the toast comes back on the main thread. Writes into Compose
 * state inside [block] (clearing a draft) are safe from any thread.
 */
fun queue(toast: (String) -> Unit, online: Boolean, done: String, block: () -> Op?) {
    queueScope.launch {
        try {
            withContext(Dispatchers.IO) { block() } ?: return@launch
            toast(if (online) done else "Gespeichert. Wird gesendet, sobald du wieder Netz hast.")
        } catch (e: OutboxRejected) {
            toast(e.message ?: "Nicht möglich.")
        } catch (e: Exception) {
            toast("Nicht gespeichert: ${e.message ?: e.javaClass.simpleName}")
        }
    }
}

/** The priority badge: Dringend (or Kritisch, Heute kritisch), Egal, none for Normal. ✋ = set by hand. */
fun urgencyLabel(a: Attention, c: CockpitCard): String? = when {
    !a.isOpen(c) -> null
    c.priority == Priority.LOW -> "Egal"
    c.priority != Priority.URGENT -> null
    a.isDueCritical(c) -> "Heute kritisch"
    c.urgency == "critical" -> "Kritisch"
    else -> "Dringend"
}?.let { if (c.priorityManual) "$it ✋" else it }

fun urgencyTone(c: CockpitCard): String = if (c.priority == Priority.LOW) "plain" else "warn"

/** Change the card's priority for every client; queued like every other action. */
@Composable
fun PriorityMenu(c: CockpitCard, online: Boolean, toast: (String) -> Unit, label: String = "Prio ▾") {
    if (c.status == "Done" || c.archived) return
    var open by remember { mutableStateOf(false) }
    Box {
        // Small, so it fits into the card's top row next to the status badge.
        Text(label, color = palette.muted, style = MaterialTheme.typography.bodySmall,
            modifier = Modifier.clip(RoundedCornerShape(6.dp)).clickable { open = true }.padding(horizontal = 8.dp, vertical = 6.dp))
        DropdownMenu(expanded = open, onDismissRequest = { open = false }) {
            Priority.LEVELS.forEach { level ->
                val name = Priority.LABELS.getValue(level)
                DropdownMenuItem(
                    text = { Text((if (level == c.priority) "✓ " else "   ") + name + if (level == c.prioritySource) " (Quelle)" else "",
                        fontWeight = if (level == c.priority) FontWeight.SemiBold else FontWeight.Normal) },
                    onClick = {
                        open = false
                        queue(toast, online, "Priorität: $name" + if (level == Priority.LOW) " · liegt jetzt eingeklappt unten." else ".") {
                            Repo.priority(c, level)
                        }
                    },
                )
            }
        }
    }
}

@Composable
fun DeadlineLine(a: Attention, c: CockpitCard) {
    val due = parseTime(c.dueAt)
    val text = when {
        due != null -> (if (a.isOpen(c) && due < System.currentTimeMillis()) "Frist überschritten: " else "Frist: ") + clock(due)
        c.dueOn != null -> "Gemeldetes Fristdatum: ${c.dueOn} · Uhrzeit nicht angegeben"
        else -> return
    }
    Text(text, color = palette.warn, style = MaterialTheme.typography.bodySmall, modifier = Modifier.padding(top = 4.dp))
}

/** A cockpit card in a list, like the web card: badge, text, choices, receipt. */
@Composable
fun CockpitCardItem(c: CockpitCard, a: Attention, ops: List<Op>, online: Boolean, toast: (String) -> Unit, onOpen: () -> Unit) {
    val p = palette
    val needs = a.needsMe(c)
    val mine = ops.filter { it.cardId == c.id && it.kind == OpKind.REPLY }
    val waitingHere = mine.any { it.state.active || it.state == OpState.UNCLEAR }
    var confirm by rememberSaveable(c.id) { mutableStateOf<String?>(null) }
    var more by rememberSaveable(c.id + ":more") { mutableStateOf(false) }
    var confirmChoice by rememberSaveable(c.id + ":choice") { mutableStateOf<String?>(null) }
    var writing by rememberSaveable(c.id + ":writing") { mutableStateOf(false) }
    var cardDraft by rememberSaveable(c.id + ":carddraft") { mutableStateOf("") }
    Surface(accentTop = if (needs && !waitingHere) p.warn else null, onClick = onOpen) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Text(c.project + if (c.visibility == "private") " · PRIVAT" else "", color = p.muted, style = MaterialTheme.typography.bodySmall,
                modifier = Modifier.weight(1f), maxLines = 1)
            PriorityMenu(c, online, toast)
            Badge(if (waitingHere) "Im Ausgang" else a.badge(c), if (waitingHere) "inbox" else if (needs) "warn" else if (c.unread) "new" else "plain")
        }
        urgencyLabel(a, c)?.let { Spacer(Modifier.padding(top = 4.dp)); Badge(it, urgencyTone(c)) }
        Text(c.title, style = MaterialTheme.typography.titleMedium, color = p.ink, modifier = Modifier.padding(top = 6.dp))
        DeadlineLine(a, c)
        c.parkedReason?.let { Muted("Zurückgestellt: $it", Modifier.padding(top = 4.dp)) }
        if (c.outcome.isNotBlank() && !repeatsTitle(c)) Md(c.outcome, Modifier.padding(top = 6.dp), maxLines = 4, source = c.sourceUrl)
        if (c.next.isNotBlank()) Md("Als Nächstes: " + c.next, Modifier.padding(top = 4.dp), color = p.muted, maxLines = 3,
            style = MaterialTheme.typography.bodySmall, source = c.sourceUrl)
        waitingShown(c)?.let { Md("Wartet auf: " + it, Modifier.padding(top = 2.dp), color = p.muted,
            maxLines = 2, style = MaterialTheme.typography.bodySmall, source = c.sourceUrl) }
        c.sourceError?.let { Text("$it Dieser Stand ist möglicherweise veraltet.", color = p.warn, style = MaterialTheme.typography.bodySmall, modifier = Modifier.padding(top = 6.dp)) }
        // What the question asks to approve: pictures and videos right here, other files one tap away.
        val pictures = lol.cuntrol.core.imagesOf(c, max = 3)
        val videos = lol.cuntrol.core.videosOf(c).take(2)
        pictures.forEach { CardImage(it.url, "", "", maxHeight = 220.dp) }
        videos.forEach { CardVideo(it, toast, maxHeight = 220.dp) }
        val inline = pictures.map { it.url }.toSet() + videos.map { it.url }
        val files = lol.cuntrol.core.filesOf(c).filterNot { it.url in inline }
        files.take(3).forEach { FileButton(it, toast) }
        if (files.size > 3) Muted("+ ${files.size - 3} weitere Dateien in der Karte")
        // Paperclip decisions with a form answer through the form's quick answer (app 1.5), like the cockpit's choices.
        val formCard = a.paperclipFormOpen(c)
        if (formCard && !answeredFromHere(c, ops)) PaperclipQuickAnswer(c, onOpen = onOpen) { answer ->
            queue(toast, online, "Antwort wird gesendet.") { Repo.paperclipAnswer(c, answer) }
        }
        // Every other card that needs Veit: the server's offer (cuntrol/card_answers.py). Never both on one card.
        val offer = c.answerOffer.takeUnless { formCard }
        if (offer != null && !waitingHere && c.needsOwner && Answers.canAnswer(a, c)) {
            Column(Modifier.padding(top = 10.dp)) {
                (if (more) offer.choices else offer.choices.take(3)).forEach { ch ->
                    ChoiceButton(ch.label + if (ch.confirm) "  ?" else "", enabled = true) { confirmChoice = ch.id }
                }
                if (offer.choices.size > 3 && !more) QuietButton("Weitere ${offer.choices.size - 3} Antworten") { more = true }
                if (offer.freeText) {
                    if (!writing) QuietButton(if (offer.choices.isEmpty()) "Antwort schreiben" else "Andere Antwort schreiben") { writing = true }
                    else {
                        OutlinedTextField(cardDraft, { if (it.length <= 8000) cardDraft = it }, Modifier.fillMaxWidth().padding(top = 6.dp),
                            placeholder = { Text(Answers.placeholder(c)) }, minLines = 2)
                        if (offer.note.isNotBlank()) Muted(offer.note)
                        Outline("Senden", enabled = cardDraft.isNotBlank()) { confirm = cardDraft.trim() }
                    }
                }
            }
        }
        val choices = if (offer != null || waitingHere || !c.replyAvailable) emptyList() else a.cardChoices(c)
        if (choices.isNotEmpty()) {
            Column(Modifier.padding(top = 10.dp)) {
                (if (more) choices else choices.take(3)).forEach { ChoiceButton(it, enabled = true) { confirm = it } }
                if (choices.size > 3 && !more) QuietButton("Weitere ${choices.size - 3} Antworten") { more = true }
            }
        }
        c.replies.firstOrNull()?.let { r ->
            Column(Modifier.padding(top = 8.dp).fillMaxWidth().clip(RoundedCornerShape(10.dp)).background(p.soft).padding(10.dp)) {
                Text("Deine Antwort · " + Answers.deliveryLabel(c, r.state), color = p.accent, fontWeight = FontWeight.SemiBold,
                    style = MaterialTheme.typography.bodySmall)
                Text(r.body.take(250), color = p.ink, style = MaterialTheme.typography.bodySmall)
                if (r.revision != c.revision) Muted("Antwort auf den vorherigen Kartenstand")
            }
        }
        mine.filter { it.state != OpState.DONE }.forEach { OpLine(it) }
        Row(Modifier.fillMaxWidth().padding(top = 8.dp), verticalAlignment = Alignment.CenterVertically) {
            Muted(agoIso(c.verifiedAt), Modifier.weight(1f))
            if (c.chat != null && !c.archived) OpenOnHostButton(c, ops, online, toast)
            if (c.unread) QuietButton("Gesehen") { queue(toast, online, "Als gesehen markiert.") { Repo.seen(c) } }
            if (c.archived && !c.ownerUnavailable) QuietButton("Wiederherstellen") {
                queue(toast, online, "Wird wiederhergestellt.") { Repo.archive(c, false) }
            }
            Text(if (needs) "Ansehen & antworten ↗" else "Ansehen ↗", color = p.accent, fontWeight = FontWeight.SemiBold,
                modifier = Modifier.clickable(onClick = onOpen).padding(8.dp))
        }
    }
    confirm?.let { choice ->
        ConfirmSend("Antwort senden?", "„$choice“\n\nan: ${c.title}" + if (online) "" else "\n\nOhne Netz wartet die Antwort im Ausgang.",
            onConfirm = { queue(toast, online, "Antwort wird gesendet.") { Repo.reply(c, choice).also { if (choice == cardDraft.trim()) { cardDraft = ""; writing = false } } } },
            onDismiss = { confirm = null })
    }
    confirmChoice?.let { id ->
        val offer = c.answerOffer
        val ch = offer?.choices?.firstOrNull { it.id == id }
        if (offer != null && ch != null) ConfirmSend(if (ch.confirm) "${ch.label}?" else "Antwort senden?",
            "„${ch.label}“\n\nan: ${offer.target} · ${c.title}" + (if (offer.note.isNotBlank()) "\n\n${offer.note}" else "") +
                if (online) "" else "\n\nOhne Netz wartet die Antwort im Ausgang.",
            onConfirm = { queue(toast, online, "Antwort wird gesendet.") { Repo.replyChoice(c, ch.label, ch) } }, onDismiss = { confirmChoice = null })
    }
}

private fun answerOps(card: InboxCard, ops: List<Op>) = ops.filter { it.cardId == card.id && it.kind == OpKind.INBOX_ANSWER }

/** True while this phone holds an answer to exactly this question instance. */
fun answeredHere(card: InboxCard, ops: List<Op>) =
    answerOps(card, ops).any { it.expected == card.instanceKey && it.state != OpState.CONFLICT && it.state != OpState.FAILED }

/** A Phantasia decision: options and own instruction, each with an explicit confirmation. */
@OptIn(ExperimentalLayoutApi::class)
@Composable
fun SupportCardItem(c: InboxCard, ops: List<Op>, online: Boolean, focused: Boolean, toast: (String) -> Unit) {
    val p = palette
    val here = answeredHere(c, ops)
    val open = c.isOpen && !here
    var confirm by rememberSaveable(c.instanceKey) { mutableStateOf<Int?>(null) }
    var own by rememberSaveable(c.instanceKey + ":own") { mutableStateOf(false) }
    var draft by rememberSaveable(c.instanceKey + ":draft") { mutableStateOf("") }
    var confirmText by rememberSaveable(c.instanceKey + ":ct") { mutableStateOf(false) }
    val uri = androidx.compose.ui.platform.LocalUriHandler.current
    Surface(accentLeft = if (c.urgency == "urgent" || c.urgency == "critical") p.urgent else null,
        modifier = if (focused) Modifier.border(3.dp, p.inboxAccent, RoundedCornerShape(14.dp)) else Modifier) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Text("C${c.case ?: "?"}", fontWeight = FontWeight.Bold, color = p.ink)
            Text(" · ${c.customer} · ${agoIso(c.askedAt)}", color = p.muted, style = MaterialTheme.typography.bodySmall, modifier = Modifier.weight(1f))
            if (!c.isOpen) Badge("Erledigt", "ok") else if (here) Badge("Im Ausgang", "inbox")
        }
        Md(c.question.ifEmpty { c.title }, Modifier.padding(top = 6.dp, bottom = 8.dp))
        if (open) {
            c.options.forEachIndexed { i, o ->
                val rec = i == c.recommended
                Row(Modifier.fillMaxWidth().padding(vertical = 4.dp).clip(RoundedCornerShape(10.dp))
                    .border(1.dp, if (rec) p.inboxAccent else p.line, RoundedCornerShape(10.dp))
                    .background(if (rec) p.rec else p.surface).clickable { confirm = i }.heightIn(min = 48.dp).padding(12.dp)) {
                    Text("${i + 1}) $o" + if (rec) "  ★" else "", color = p.ink)
                }
            }
            if (!own) QuietButton("Eigene Anweisung") { own = true } else {
                OutlinedTextField(draft, { if (it.length <= 2000) draft = it }, Modifier.fillMaxWidth().padding(top = 6.dp),
                    placeholder = { Text("Eigene Anweisung an Phantasia …") }, minLines = 3)
                Outline("Anweisung senden", enabled = draft.isNotBlank()) { confirmText = true }
            }
        }
        if (c.previousAnswer != null) Muted("Deine Antwort davor: ${c.previousAnswer}", Modifier.padding(top = 6.dp))
        c.sent?.let { s ->
            Text("${s.answer} — ${s.message.ifEmpty { "wird gesendet …" }}", style = MaterialTheme.typography.bodySmall, modifier = Modifier.padding(top = 6.dp),
                color = when (s.result) { "saved" -> p.ok; "failed" -> p.err; else -> p.unclear })
        }
        if (c.answeredAt != null && c.sent == null) Text("Entschieden ${agoIso(c.answeredAt)}.", color = p.ok, style = MaterialTheme.typography.bodySmall)
        answerOps(c, ops).filter { it.state != OpState.DONE || it.expected == c.instanceKey }.forEach { op ->
            OpLine(op)
            if (op.state == OpState.CONFLICT && op.expected != c.instanceKey && c.isOpen) {
                Muted("Phantasia hat inzwischen neu gefragt. Bitte die neue Frage oben beantworten.")
            }
        }
        FlowRow(horizontalArrangement = Arrangement.spacedBy(4.dp), modifier = Modifier.padding(top = 4.dp)) {
            c.caseUrl?.let { url -> LinkButton("Fall in Chatwoot") { lol.cuntrol.core.Links.open(url)?.let { runCatching { uri.openUri(it) } } } }
            c.pageUrl?.let { url -> LinkButton("Entscheidungsseite") { lol.cuntrol.core.Links.open(url)?.let { runCatching { uri.openUri(it) } } } }
            QuietButton(if (c.dismissed) "Wieder anzeigen" else "Ausblenden") {
                queue(toast, online, if (c.dismissed) "Wird wieder angezeigt." else "Ausgeblendet.") { Repo.dismiss(c, c.dismissed) }
            }
        }
    }
    confirm?.let { i ->
        ConfirmSend("Entscheidung senden?", "C${c.case} · ${c.customer}\n\n${i + 1}) ${c.options.getOrElse(i) { "" }}" +
            (if (online) "" else "\n\nOhne Netz wartet die Antwort im Ausgang. Sie geht nur an genau diese Frage."),
            onConfirm = { queue(toast, online, "Wird an Phantasia gesendet.") { Repo.answer(c, i, null) } }, onDismiss = { confirm = null })
    }
    if (confirmText) {
        ConfirmSend("Anweisung senden?", "C${c.case} · ${c.customer}\n\n${draft.trim()}",
            onConfirm = { queue(toast, online, "Wird an Phantasia gesendet.") { Repo.answer(c, null, draft).also { draft = ""; own = false } } },
            onDismiss = { confirmText = false })
    }
}

/**
 * A question from a Claude Desktop chat. A chat that waits through the Cuntrol Stop hook
 * ([InboxCard.answerable]) takes the answer here and wakes up with it; any other chat is
 * opened on srv0 and answered there.
 */
@OptIn(ExperimentalLayoutApi::class)
@Composable
fun ClaudeCardItem(c: InboxCard, ops: List<Op>, online: Boolean, focused: Boolean, toast: (String) -> Unit) {
    val p = palette
    val mine = ops.filter { it.cardId == c.id }
    val opening = mine.any { it.kind == OpKind.INBOX_OPEN && it.state.active }
    val here = answeredHere(c, ops)
    val answering = c.isOpen && c.answerable && !here
    var confirm by rememberSaveable(c.instanceKey) { mutableStateOf<Int?>(null) }
    var draft by rememberSaveable(c.instanceKey + ":draft") { mutableStateOf("") }
    var confirmText by rememberSaveable(c.instanceKey + ":ct") { mutableStateOf(false) }
    Surface(modifier = if (focused) Modifier.border(3.dp, p.inboxAccent, RoundedCornerShape(14.dp)) else Modifier) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Md(c.title, Modifier.weight(1f))
            if (!c.isOpen) Badge("Beantwortet", "ok") else if (here) Badge("Im Ausgang", "inbox")
        }
        Muted("gefragt ${agoIso(c.askedAt)}", Modifier.padding(top = 2.dp))
        if (answering) {
            c.options.forEachIndexed { i, o ->
                Row(Modifier.fillMaxWidth().padding(vertical = 4.dp).clip(RoundedCornerShape(10.dp))
                    .border(1.dp, p.line, RoundedCornerShape(10.dp)).background(p.surface)
                    .clickable { confirm = i }.heightIn(min = 48.dp).padding(12.dp)) { Text(o, color = p.ink) }
            }
            OutlinedTextField(draft, { if (it.length <= 4000) draft = it }, Modifier.fillMaxWidth().padding(top = 6.dp),
                placeholder = { Text("Deine Antwort an den Chat …") }, minLines = 2)
            Outline("Antwort senden", enabled = draft.isNotBlank()) { confirmText = true }
            Muted("Geht an den Chat auf srv0: Wartet er, wacht er damit auf; arbeitet er gerade, bekommt er sie danach; ist er beendet, läuft er damit weiter.", Modifier.padding(top = 4.dp))
        } else if (c.options.isNotEmpty()) FlowRow(horizontalArrangement = Arrangement.spacedBy(6.dp), modifier = Modifier.padding(top = 6.dp)) {
            c.options.forEach { o ->
                Text(o, color = p.muted, style = MaterialTheme.typography.bodySmall, modifier = Modifier.padding(vertical = 2.dp)
                    .clip(RoundedCornerShape(999.dp)).border(1.dp, p.line, RoundedCornerShape(999.dp)).padding(horizontal = 10.dp, vertical = 2.dp))
            }
        }
        c.sent?.let { s ->
            Text("${s.answer} — ${s.message.ifEmpty { "wird gesendet …" }}", style = MaterialTheme.typography.bodySmall, modifier = Modifier.padding(top = 6.dp),
                color = when (s.result) { "saved" -> p.ok; "failed" -> p.err; else -> p.unclear })
        }
        if (!c.isOpen && c.answer != null && c.sent == null) Text("Antwort: ${c.answer}", color = p.ok, style = MaterialTheme.typography.bodySmall, modifier = Modifier.padding(top = 6.dp))
        if (c.isOpen && !c.answerable && !here) Muted(c.answerNote ?: "Die Antwort gibst du im Chat auf srv0. Von hier aus kannst du ihn nur dort öffnen oder ausblenden.", Modifier.padding(top = 6.dp))
        mine.filter { it.state != OpState.DONE }.forEach { OpLine(it) }
        FlowRow(horizontalArrangement = Arrangement.spacedBy(4.dp), verticalArrangement = Arrangement.Center, modifier = Modifier.padding(top = 4.dp)) {
            if (c.isOpen) Outline(if (opening) "Öffnen wartet …" else "Auf srv0 öffnen", enabled = !opening) {
                queue(toast, online, "Wird auf srv0 geöffnet.") { Repo.openOnHost(c) }
            }
            QuietButton(if (c.dismissed) "Wieder anzeigen" else "Ausblenden") {
                queue(toast, online, if (c.dismissed) "Wird wieder angezeigt." else "Ausgeblendet.") { Repo.dismiss(c, c.dismissed) }
            }
        }
    }
    confirm?.let { i ->
        ConfirmSend("Antwort senden?", "${c.chatTitle.ifEmpty { c.project }}\n\n„${c.options.getOrElse(i) { "" }}“" +
            (if (online) "" else "\n\nOhne Netz wartet die Antwort im Ausgang. Sie geht nur an genau diese Frage."),
            onConfirm = { queue(toast, online, "Geht an den wartenden Chat.") { Repo.answer(c, i, null) } }, onDismiss = { confirm = null })
    }
    if (confirmText) {
        ConfirmSend("Antwort senden?", "${c.chatTitle.ifEmpty { c.project }}\n\n${draft.trim()}",
            onConfirm = { queue(toast, online, "Geht an den wartenden Chat.") { Repo.answer(c, null, draft).also { draft = "" } } },
            onDismiss = { confirmText = false })
    }
}

/** "Auf srv0 öffnen" for a cockpit card a Claude chat sent: opens that chat in Claude Desktop on the host. */
@Composable
fun OpenOnHostButton(c: CockpitCard, ops: List<Op>, online: Boolean, toast: (String) -> Unit) {
    val opening = ops.any { it.cardId == c.id && it.kind == OpKind.INBOX_OPEN && it.state.active }
    Outline(if (opening) "Öffnen wartet …" else "Auf srv0 öffnen", enabled = !opening) {
        queue(toast, online, "Wird auf srv0 geöffnet.") { Repo.openOnHost(c) }
    }
}

/** One Claude chat with its open questions and its latest summary. */
@Composable
fun ChatGroup(parent: InboxCard?, list: List<InboxCard>, ops: List<Op>, online: Boolean, focus: String?, toast: (String) -> Unit) {
    val p = palette
    val first = list.first()
    var recap by rememberSaveable("recap:" + first.chat) { mutableStateOf(false) }
    Column(Modifier.padding(top = 10.dp)) {
        Row(verticalAlignment = Alignment.Bottom) {
            Text(first.chatTitle.ifEmpty { first.project }, style = MaterialTheme.typography.titleMedium, color = p.ink, modifier = Modifier.weight(1f))
            Muted("${first.project} · ${agoIso(parent?.lastActivity ?: first.askedAt)}")
        }
        if (parent != null && parent.outcome.isNotBlank()) {
            Text(if (recap) "Letzter Stand ▴" else "Letzter Stand ▾", color = p.muted, style = MaterialTheme.typography.bodySmall,
                modifier = Modifier.clickable { recap = !recap }.padding(vertical = 4.dp))
            if (recap) Text(parent.outcome, color = p.ink, style = MaterialTheme.typography.bodySmall)
        }
        list.sortedByDescending { parseTime(it.askedAt) ?: 0 }.forEach { ClaudeCardItem(it, ops, online, it.id == focus, toast) }
    }
}

/** Phantasia's other cards: a support outage, a to-do by hand, an order waiting for SMS. Hide is the only action. */
@OptIn(ExperimentalLayoutApi::class)
@Composable
fun SupportInfoCardItem(c: InboxCard, ops: List<Op>, online: Boolean, focused: Boolean, toast: (String) -> Unit) {
    val p = palette
    val uri = androidx.compose.ui.platform.LocalUriHandler.current
    val open = if (c.isSmsWait) c.status != "Done" else c.isOpen
    Surface(accentLeft = if (c.isAlarm && open) p.err else if (c.urgency == "urgent" || c.urgency == "critical") p.urgent else null,
        modifier = if (focused) Modifier.border(3.dp, p.inboxAccent, RoundedCornerShape(14.dp)) else Modifier) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Text(if (c.isAlarm) "Störung" else "C${c.case ?: "?"}", fontWeight = FontWeight.Bold, color = if (c.isAlarm) p.err else p.ink)
            Text(if (c.isAlarm) " · seit ${agoIso(c.askedAt)}" else " · ${c.customer} · ${agoIso(c.askedAt)}", color = p.muted,
                style = MaterialTheme.typography.bodySmall, modifier = Modifier.weight(1f))
            c.todoKind?.let { Badge(it, "inbox") }
        }
        Md(c.title, Modifier.padding(top = 6.dp))
        when {
            c.isAlarm -> Muted(if (open) c.outcome else "Behoben ${agoIso(c.answeredAt)}.", Modifier.padding(top = 4.dp))
            c.isTodo -> {
                c.answer?.let { Text("Entschieden: $it", color = p.ok, style = MaterialTheme.typography.bodySmall, modifier = Modifier.padding(top = 4.dp)) }
                if (!open && c.answeredAt != null) Text("Erledigt ${agoIso(c.answeredAt)}.", color = p.ok, style = MaterialTheme.typography.bodySmall)
            }
            c.isSmsWait -> {
                if (c.outcome.isNotBlank() && c.outcome != c.title) Muted("An SMS gemeldet: ${c.outcome}", Modifier.padding(top = 4.dp))
                Muted(if (open) "Wartet auf die Bestätigung von SMS." else "Von SMS bestätigt ${agoIso(c.answeredAt)}.", Modifier.padding(top = 4.dp))
            }
        }
        ops.filter { it.cardId == c.id && it.state != OpState.DONE }.forEach { OpLine(it) }
        FlowRow(horizontalArrangement = Arrangement.spacedBy(4.dp), modifier = Modifier.padding(top = 4.dp)) {
            c.caseUrl?.let { url -> LinkButton("Fall in Chatwoot") { lol.cuntrol.core.Links.open(url)?.let { runCatching { uri.openUri(it) } } } }
            QuietButton(if (c.dismissed) "Wieder anzeigen" else "Ausblenden") {
                queue(toast, online, if (c.dismissed) "Wird wieder angezeigt." else "Ausgeblendet.") { Repo.dismiss(c, c.dismissed) }
            }
        }
    }
}
