package lol.cuntrol.core

import org.json.JSONObject

/** One choice the server offers on a card (cuntrol/card_answers.py). */
data class OfferChoice(val id: String, val label: String, val tone: String, val confirm: Boolean) {
    /** One of the card's own choices: in the detail it fills the answer field, as before. */
    val own: Boolean get() = id.startsWith("own:")
}

/**
 * What can be answered on a card here, as the server publishes it (`answer_offer`):
 * where the answer goes, ready choices and whether free text is taken. The cockpit
 * (web/app.js cardAnswer) and the desktop notifier render the same offer.
 */
class AnswerOffer(json: JSONObject) {
    /** codex, paperclip, paperclip_issue, paperclip_approval or notify. */
    val route: String = json.text("route")
    val target: String = json.text("target")
    val choices: List<OfferChoice> = json.arr("choices").objects().mapNotNull { c ->
        val id = c.str("id") ?: return@mapNotNull null
        val label = c.str("label")?.takeIf { it.isNotBlank() } ?: return@mapNotNull null
        OfferChoice(id, label, c.str("tone") ?: "neutral", c.bool("confirm") == true)
    }
    val freeText: Boolean = json.bool("free_text") != false
    val placeholder: String = json.text("placeholder")
    val note: String = json.text("note")
    val deliveredLabel: String = json.text("delivered_label")

    companion object {
        fun of(json: JSONObject?): AnswerOffer? = json?.let { AnswerOffer(it) }
    }
}

/** Answers on the card itself (web: canAnswerOnCard, deliveryLabel). */
object Answers {
    fun canAnswer(a: Attention, c: CockpitCard): Boolean =
        c.answerOffer != null && a.isOpen(c) && !c.ownerUnavailable && !a.hasRuntimeRequest(c) &&
            !a.answerWasSubmitted(c) && c.sourceError == null && c.replyAvailable

    /** "Von Codex angenommen" is only true for Codex; other routes bring their own word. */
    fun deliveryLabel(c: CockpitCard, state: String): String =
        c.answerOffer?.deliveredLabel?.takeIf { state == "delivered" && it.isNotBlank() }
            ?: Attention.DELIVERY_LABELS[state] ?: state

    /** The answer field's hint in the detail view. */
    fun placeholder(c: CockpitCard): String = c.answerOffer?.placeholder?.takeIf { it.isNotBlank() } ?: "Antwort an die Aufgabe …"
}
