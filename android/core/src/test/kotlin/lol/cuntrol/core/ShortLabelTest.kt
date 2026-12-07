package lol.cuntrol.core

import org.junit.Test
import kotlin.test.assertEquals
import kotlin.test.assertTrue

class ShortLabelTest {
    @Test fun `a long label is cut on a word and fits`() {
        assertEquals("Ja, mergen", shortLabel("Ja, mergen"))
        val cut = shortLabel("Wie empfohlen: Partnerzugang über die Business-ID")
        assertTrue(cut.length <= 24, cut)
        assertEquals("Wie empfohlen:…".replace(":…", "…"), shortLabel("Wie empfohlen: Partnerzugang", 16))
        assertTrue(shortLabel("Donaudampfschifffahrtsgesellschaftskapitän", 10).endsWith("…"))
    }
}
