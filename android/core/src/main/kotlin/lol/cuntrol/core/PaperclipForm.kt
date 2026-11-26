package lol.cuntrol.core

import org.json.JSONArray
import org.json.JSONObject

/** Cards of native Paperclip decisions (an issue thread interaction). Only these carry a form. */
const val PAPERCLIP_DECISION = "paperclip-attention-issue_thread_interaction-"

/** A Paperclip confirmation as the cockpit projects it (`paperclip_confirmation`). */
data class PaperclipConfirmation(val prompt: String, val accept: String, val reject: String, val rejectRequiresReason: Boolean)

data class PaperclipOption(val label: String, val freeText: Boolean)

/** One of a decision's questions (`paperclip_questions`). */
data class PaperclipQuestion(
    val prompt: String,
    val required: Boolean,
    val helpText: String,
    val allowOther: Boolean,
    /** selection_mode "multiple": check boxes; otherwise one radio choice. */
    val multiple: Boolean,
    val options: List<PaperclipOption>,
)

/** What the owner filled in for one question: ticked options, details typed into free-text options, and "Sonstiges". */
data class QuestionInput(val picked: Set<Int> = emptySet(), val texts: Map<Int, String> = emptyMap(), val other: String = "")

/**
 * An answer ready for the outbox. [text] is the receipt the owner confirms and the
 * cockpit stores; [response] is the structured selection Cuntrol sends to Paperclip.
 * The server rebuilds the text from the selection and refuses the op unless both
 * match exactly (cuntrol/paperclip_response.py, validate_response).
 */
class PaperclipAnswer(val text: String, val response: JSONObject)

/**
 * This phone holds an answer to [card] that rules out another: one on its way or
 * unclear (any revision), or one delivered to this revision that the sync does not
 * show yet. A conflict or a refusal delivered nothing and does not count.
 */
fun answeredFromHere(card: CockpitCard, ops: List<Op>): Boolean = ops.any {
    it.cardId == card.id && it.kind == OpKind.REPLY &&
        (it.state.active || it.state == OpState.UNCLEAR || (it.state == OpState.DONE && it.expected == card.revision))
}

/** The form is not complete. [question] is the question to look at, if one is to blame. */
class PaperclipIncomplete(message: String, val question: Int? = null) : Exception(message)

/**
 * The cockpit's Paperclip form, ported from cuntrol/web/app.js (paperclipForm,
 * submitPaperclipForm). Keep the texts identical: the server accepts an answer only
 * if its receipt text is exactly what the web would send. The details' links
 * (paperclipDetailLinks) follow the same rule in [Markdown].
 */
object PaperclipForm {
    const val REASON_LIMIT = 3000
    const val TEXT_LIMIT = 2000
    const val ANSWER_LIMIT = 8000

    /** Accept or reject a confirmation. The reason counts only for a rejection, as in the cockpit. */
    fun confirm(card: CockpitCard, accept: Boolean, reason: String = ""): PaperclipAnswer {
        val c = card.paperclipConfirmation ?: throw PaperclipIncomplete("Diese Karte hat keine Paperclip-Bestätigung.")
        val why = reason.trim()
        val text = if (accept) "${c.prompt}\nAntwort: ${c.accept}" else {
            if (c.rejectRequiresReason && why.isEmpty()) throw PaperclipIncomplete("Bitte beschreibe die andere Entscheidung.")
            if (why.length > REASON_LIMIT) throw PaperclipIncomplete("Die Begründung darf höchstens 3.000 Zeichen haben.")
            "${c.prompt}\nAntwort: ${c.reject}" + if (why.isNotEmpty()) "\nBegründung / Alternative: $why" else ""
        }
        val response = JSONObject().put("decision", if (accept) "accept" else "reject").put("reason", if (accept) "" else why)
        return finish(text, response)
    }

    /** Answer a decision's questions. [inputs] follows the card's question order; missing ones count as empty. */
    fun answer(card: CockpitCard, inputs: List<QuestionInput>): PaperclipAnswer {
        val questions = card.paperclipQuestions
        if (questions.isEmpty()) throw PaperclipIncomplete("Diese Karte hat keine Paperclip-Fragen.")
        val lines = ArrayList<String>()
        val answers = JSONArray()
        questions.forEachIndexed { index, q ->
            val input = inputs.getOrNull(index) ?: QuestionInput()
            val chosen = input.picked.filter { it in q.options.indices }.sorted()
            if (!q.multiple && chosen.size > 1) throw PaperclipIncomplete("Bitte nur eine Option wählen.", index)
            val selections = JSONArray()
            val picked = ArrayList<String>()
            for (i in chosen) {
                val option = q.options[i]
                // Only free-text options have a details field, as in the cockpit.
                val extra = if (option.freeText) input.texts[i]?.trim().orEmpty() else ""
                if (option.freeText && extra.isEmpty()) throw PaperclipIncomplete("Bitte ergänze die Angaben zur gewählten Option.", index)
                if (extra.length > TEXT_LIMIT) throw PaperclipIncomplete("Höchstens 2.000 Zeichen pro Angabe.", index)
                selections.put(JSONObject().put("option", i).put("text", extra))
                picked += option.label + if (extra.isNotEmpty()) ": $extra" else ""
            }
            val other = if (q.allowOther) input.other.trim() else ""
            if (other.length > TEXT_LIMIT) throw PaperclipIncomplete("Höchstens 2.000 Zeichen pro Angabe.", index)
            if (other.isNotEmpty()) picked += other
            if (q.required && picked.isEmpty()) throw PaperclipIncomplete("Bitte beantworte alle Pflichtfragen.", index)
            if (picked.isNotEmpty()) lines += "${q.prompt}\nAntwort: ${picked.joinToString("; ")}"
            answers.put(JSONObject().put("selections", selections).put("other", other))
        }
        return finish(lines.joinToString("\n\n"), JSONObject().put("answers", answers))
    }

    private fun finish(text: String, response: JSONObject): PaperclipAnswer {
        if (text.isEmpty() || text.length > ANSWER_LIMIT) throw PaperclipIncomplete("Die Antwort muss zwischen 1 und 8000 Zeichen enthalten.")
        // The cockpit trims the answer before sending it (sendAnswer).
        return PaperclipAnswer(text.trim(), response)
    }
}
