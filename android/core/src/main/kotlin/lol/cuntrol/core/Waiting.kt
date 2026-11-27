package lol.cuntrol.core

private val OWNER_NAMES = setOf("veit", "veit nachtmann", "owner", "project owner", "du", "dich", "dir")
private val OWNER_TURN = Regex("^deine (antwort|entscheidung|freigabe)\\b", RegexOption.IGNORE_CASE)
private val SECOND_SENTENCE = Regex("[.!?]\\s+\\S")

/** True when a wait names only Veit: "Veit", "Deine Antwort in Cuntrol." and the like. */
fun ownerOnlyWait(waitingOn: String): Boolean {
    val w = waitingOn.trim()
    return w.trimEnd('.').lowercase() in OWNER_NAMES ||
        (OWNER_TURN.containsMatchIn(w) && w.length <= 100 && !SECOND_SENTENCE.containsMatchIn(w))
}

/**
 * What a card shows as "Wartet auf", or null. A card that needs Veit already says so with
 * "Braucht dich", so a wait that only names him is left out. Same rule as `ownerOnlyWait`
 * in cuntrol/web/app.js.
 */
fun waitingShown(c: CockpitCard): String? {
    val w = c.waitingOn.trim()
    if (w.isEmpty() || w == c.next.trim()) return null
    return w.takeUnless { c.needsOwner && ownerOnlyWait(it) }
}

private fun copyKey(text: String) = text.lowercase().replace(Regex("[\\s.,;:!?–—-]+"), " ").trim()

/** True when the summary only repeats the title, as a short notify question does. Same as `repeatsTitle` in app.js. */
fun repeatsTitle(c: CockpitCard): Boolean = c.title.isNotBlank() && copyKey(c.outcome) == copyKey(c.title)
