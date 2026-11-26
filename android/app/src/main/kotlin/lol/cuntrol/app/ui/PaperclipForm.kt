package lol.cuntrol.app.ui

import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.material3.Checkbox
import androidx.compose.material3.CheckboxDefaults
import androidx.compose.material3.LocalTextStyle
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.RadioButton
import androidx.compose.material3.RadioButtonDefaults
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateMapOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.Saver
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.runtime.snapshots.SnapshotStateMap
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import lol.cuntrol.core.CockpitCard
import lol.cuntrol.core.PaperclipAnswer
import lol.cuntrol.core.PaperclipForm
import lol.cuntrol.core.PaperclipIncomplete
import lol.cuntrol.core.QuestionInput

/** Field values of one open form, kept across rotation. Keys: reason, pick:q:o, text:q:o, other:q. */
private val FormSaver = Saver<SnapshotStateMap<String, String>, HashMap<String, String>>(
    save = { HashMap(it) }, restore = { mutableStateMapOf<String, String>().apply { putAll(it) } },
)

/** A confirmation's details (Markdown, with the links paperclipDetailLinks allows). */
@Composable
fun PaperclipDetails(c: CockpitCard) {
    if (c.details.isBlank()) return
    Text("Details", color = palette.muted, style = MaterialTheme.typography.labelSmall, modifier = Modifier.padding(top = 12.dp))
    Md(c.details, Modifier.padding(top = 2.dp), source = c.sourceUrl)
}

/**
 * Paperclip answers on a card in a list: a confirmation's two decisions, or the
 * fixed options of a decision with one single-choice question. Anything with more
 * to fill in (several questions, free text, "Sonstiges") opens the card. Each answer is shown in full before it is queued; a
 * rejection that needs a reason asks for it on the card first.
 */
@Composable
fun PaperclipQuickAnswer(c: CockpitCard, onOpen: () -> Unit, onSend: (PaperclipAnswer) -> Unit) {
    val p = palette
    var pending by remember(c.id, c.revision) { mutableStateOf<PaperclipAnswer?>(null) }
    var askReason by rememberSaveable(c.id, c.revision, "quick-ask") { mutableStateOf(false) }
    var reason by rememberSaveable(c.id, c.revision, "quick-reason") { mutableStateOf("") }
    var error by remember(c.id, c.revision) { mutableStateOf<String?>(null) }
    val confirmation = c.paperclipConfirmation
    // One single-choice question: its fixed options are buttons; free text and "Sonstiges" need the card.
    val single = c.paperclipQuestions.singleOrNull()?.takeIf { q -> !q.multiple && q.options.any { !it.freeText } }
    Column(Modifier.fillMaxWidth().padding(top = 10.dp).testTag("paperclip-quick")) {
        when {
            confirmation != null -> {
                ChoiceButton(confirmation.accept, tone = "positive") { pending = PaperclipForm.confirm(c, accept = true) }
                ChoiceButton(confirmation.reject, tone = "negative") {
                    if (confirmation.rejectRequiresReason) askReason = true else pending = PaperclipForm.confirm(c, accept = false)
                }
                if (askReason) {
                    OutlinedTextField(reason, { if (it.length <= PaperclipForm.REASON_LIMIT) reason = it },
                        Modifier.fillMaxWidth().padding(top = 6.dp).testTag("paperclip-quick-reason"), minLines = 2,
                        label = { Text("Andere Entscheidung oder Begründung") })
                    error?.let { Text(it, color = p.err, style = MaterialTheme.typography.bodySmall, modifier = Modifier.padding(top = 4.dp)) }
                    Row(Modifier.padding(top = 6.dp)) {
                        Outline("Ablehnung senden") {
                            error = null
                            try { pending = PaperclipForm.confirm(c, accept = false, reason = reason) } catch (e: PaperclipIncomplete) { error = e.message }
                        }
                    }
                }
            }
            single != null -> {
                Muted(single.prompt, Modifier.padding(bottom = 2.dp))
                single.options.forEachIndexed { i, option ->
                    if (!option.freeText) ChoiceButton(option.label) { pending = PaperclipForm.answer(c, listOf(QuestionInput(picked = setOf(i)))) }
                }
                if (single.allowOther || single.options.any { it.freeText }) Outline("Andere Antwort ›", onClick = onOpen)
            }
            else -> Outline("${c.paperclipQuestions.size} ${if (c.paperclipQuestions.size == 1) "Frage" else "Fragen"} beantworten ›", onClick = onOpen)
        }
    }
    pending?.let { answer ->
        ConfirmSend("Antwort an Paperclip senden?", answer.text.take(1500) + "\n\nan: ${c.title}",
            onConfirm = { onSend(answer) }, onDismiss = { pending = null })
    }
}

/**
 * The cockpit's Paperclip form (web/app.js: paperclipForm). Nothing is sent from
 * here: a filled-in form shows the exact answer in a confirmation, and [onSend]
 * gets it only after "Senden". The answer resolves the decision in Paperclip itself.
 */
@Composable
fun PaperclipFormSection(c: CockpitCard, onSend: (PaperclipAnswer) -> Unit) {
    val p = palette
    // A new card revision is a new question: start with an empty form.
    val values = rememberSaveable(c.id, c.revision, saver = FormSaver) { mutableStateMapOf() }
    var error by rememberSaveable(c.id, c.revision, "error") { mutableStateOf<String?>(null) }
    // The answer waiting for "Senden". Not saved: after a rotation the form asks again.
    var pending by remember(c.id, c.revision) { mutableStateOf<PaperclipAnswer?>(null) }
    fun build(block: () -> PaperclipAnswer) {
        error = null
        try { pending = block() } catch (e: PaperclipIncomplete) { error = e.message }
    }

    Column(Modifier.fillMaxWidth().padding(top = 14.dp).testTag("paperclip-form")) {
        val confirmation = c.paperclipConfirmation
        if (confirmation != null) {
            Text("Deine Entscheidung", style = MaterialTheme.typography.titleMedium, color = p.ink)
            Md(confirmation.prompt, Modifier.padding(top = 6.dp), source = c.sourceUrl)
            PaperclipDetails(c)
            OutlinedTextField(values["reason"].orEmpty(), { if (it.length <= PaperclipForm.REASON_LIMIT) values["reason"] = it },
                Modifier.fillMaxWidth().padding(top = 10.dp).testTag("paperclip-reason"), minLines = 2,
                label = { Text("Andere Entscheidung oder Begründung") },
                placeholder = { Text("Falls du eine andere Option möchtest, beschreibe sie hier.") })
            error?.let { Text(it, color = p.err, style = MaterialTheme.typography.bodySmall, modifier = Modifier.padding(top = 6.dp)) }
            Column(Modifier.padding(top = 8.dp)) {
                ChoiceButton(confirmation.accept, tone = "positive") { build { PaperclipForm.confirm(c, accept = true) } }
                ChoiceButton(confirmation.reject, tone = "negative") {
                    build { PaperclipForm.confirm(c, accept = false, reason = values["reason"].orEmpty()) }
                }
            }
        } else {
            Text("Deine Antwort an Paperclip", style = MaterialTheme.typography.titleMedium, color = p.ink)
            c.paperclipQuestions.forEachIndexed { qi, q ->
                Column(Modifier.fillMaxWidth().padding(top = 12.dp)) {
                    Md(q.prompt + if (q.required) " *" else "", style = LocalTextStyle.current.copy(fontWeight = FontWeight.SemiBold), source = c.sourceUrl)
                    if (q.helpText.isNotBlank()) Md(q.helpText, Modifier.padding(top = 2.dp), color = p.muted,
                        style = MaterialTheme.typography.bodySmall, source = c.sourceUrl)
                    q.options.forEachIndexed { oi, option ->
                        val checked = values["pick:$qi:$oi"] == "1"
                        val toggle: () -> Unit = {
                            if (q.multiple && checked) values.remove("pick:$qi:$oi")
                            else {
                                if (!q.multiple) q.options.indices.forEach { values.remove("pick:$qi:$it") }
                                values["pick:$qi:$oi"] = "1"
                            }
                        }
                        Row(Modifier.fillMaxWidth().heightIn(min = 44.dp).clickable(onClick = toggle).testTag("paperclip-option-$qi-$oi"),
                            verticalAlignment = Alignment.CenterVertically) {
                            if (q.multiple) Checkbox(checked, { toggle() }, colors = CheckboxDefaults.colors(checkedColor = p.accent))
                            else RadioButton(checked, toggle, colors = RadioButtonDefaults.colors(selectedColor = p.accent))
                            Text(option.label, color = p.ink)
                        }
                        if (option.freeText) OutlinedTextField(values["text:$qi:$oi"].orEmpty(),
                            { if (it.length <= PaperclipForm.TEXT_LIMIT) values["text:$qi:$oi"] = it },
                            Modifier.fillMaxWidth().padding(start = 12.dp).testTag("paperclip-text-$qi-$oi"),
                            placeholder = { Text("Details eintragen") }, minLines = 1)
                    }
                    if (q.allowOther) OutlinedTextField(values["other:$qi"].orEmpty(),
                        { if (it.length <= PaperclipForm.TEXT_LIMIT) values["other:$qi"] = it },
                        Modifier.fillMaxWidth().padding(top = 6.dp).testTag("paperclip-other-$qi"),
                        label = { Text("Sonstiges") }, placeholder = { Text("Eigene Antwort") })
                }
            }
            error?.let { Text(it, color = p.err, style = MaterialTheme.typography.bodySmall, modifier = Modifier.padding(top = 8.dp)) }
            Row(Modifier.padding(top = 10.dp)) {
                Outline("Antwort an Paperclip senden") {
                    build {
                        PaperclipForm.answer(c, c.paperclipQuestions.indices.map { qi ->
                            val q = c.paperclipQuestions[qi]
                            QuestionInput(
                                picked = q.options.indices.filter { values["pick:$qi:$it"] == "1" }.toSet(),
                                texts = q.options.indices.associateWith { values["text:$qi:$it"].orEmpty() },
                                other = values["other:$qi"].orEmpty(),
                            )
                        })
                    }
                }
            }
        }
        Muted("Die Antwort geht an Paperclip und gilt nur für diesen Stand der Entscheidung.", Modifier.padding(top = 6.dp))
    }
    pending?.let { answer ->
        ConfirmSend("Antwort an Paperclip senden?", answer.text.take(1500) + "\n\nan: ${c.title}",
            onConfirm = { onSend(answer) }, onDismiss = { pending = null })
    }
}
