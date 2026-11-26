package lol.cuntrol.core

import org.junit.Test
import kotlin.test.assertEquals

class MarkdownTest {
    private val source = "https://paperclip.example/AUR/issues/AUR-7#interaction-x"

    @Test fun `blocks - paragraphs, headings, lists, quotes and code`() {
        val blocks = Markdown.parse(
            "## Stand\nZeile eins\nZeile zwei\n\n- erster Punkt\n  geht weiter\n- zweiter\n  - tiefer\n\n" +
                "1. Schritt\n2) Schritt\n\n> Zitat\n> weiter\n\n```\nval x = 1\n  **kein** Format\n```\nEnde", source)
        assertEquals(listOf(
            MdBlock.Heading(2, listOf(MdSpan("Stand"))),
            MdBlock.Paragraph(listOf(MdSpan("Zeile eins\nZeile zwei"))),
            MdBlock.Item("•", 0, listOf(MdSpan("erster Punkt\ngeht weiter"))),
            MdBlock.Item("•", 0, listOf(MdSpan("zweiter"))),
            MdBlock.Item("•", 1, listOf(MdSpan("tiefer"))),
            MdBlock.Item("1.", 0, listOf(MdSpan("Schritt"))),
            MdBlock.Item("2.", 0, listOf(MdSpan("Schritt"))),
            MdBlock.Quote(listOf(MdSpan("Zitat\nweiter"))),
            MdBlock.Code("val x = 1\n  **kein** Format"),
            MdBlock.Paragraph(listOf(MdSpan("Ende"))),
        ), blocks)
    }

    @Test fun `inline - bold, italic, code and nesting`() {
        assertEquals(listOf(
            MdSpan("Bitte "), MdSpan("jetzt", bold = true), MdSpan(" den "), MdSpan("Build", italic = true),
            MdSpan(" mit "), MdSpan("./gradlew test", code = true), MdSpan(" prüfen, "), MdSpan("ganz", bold = true),
            MdSpan(" wichtig", bold = true, code = true),
        ), Markdown.inline("Bitte **jetzt** den *Build* mit `./gradlew test` prüfen, __ganz` wichtig`__"))
        // Snake case, a lone star and arithmetic stay literal.
        assertEquals(listOf(MdSpan("snake_case_name, 2 * 3 * 4 und * frei")), Markdown.inline("snake_case_name, 2 * 3 * 4 und * frei"))
        assertEquals(listOf(MdSpan("**offen")), Markdown.inline("**offen"))
    }

    @Test fun `links keep the cockpit's rule for Paperclip details`() {
        val spans = Markdown.inline(
            "Siehe [Plan](https://docs.example/plan) und [Ticket](/AUR/issues/AUR-8), nicht [fremd](//evil.example/x), " +
                "[http](http://docs.example/a), [login](https://user:pw@docs.example/) oder [js](javascript:alert(1)).", source)
        assertEquals(listOf(
            MdSpan("Siehe "),
            MdSpan("Plan", link = "https://docs.example/plan"),
            MdSpan(" und "),
            MdSpan("Ticket", link = "https://paperclip.example/AUR/issues/AUR-8"),
            MdSpan(", nicht [fremd](//evil.example/x), [http](http://docs.example/a), [login](https://user:pw@docs.example/) oder [js](javascript:alert(1))."),
        ), spans)
        assertEquals(listOf(MdSpan("[a](/x)")), Markdown.inline("[a](/x)", null), "no source: no relative link")
        assertEquals(listOf(MdSpan("**fett**", link = "https://docs.example/").copy(text = "fett", bold = true)),
            Markdown.inline("[**fett**](https://docs.example/)"))
    }

    @Test fun `bare https addresses become links without the sentence's punctuation`() {
        assertEquals(listOf(
            MdSpan("Läuft auf "), MdSpan("https://demo.example/app", link = "https://demo.example/app"), MdSpan(". Und http://alt.example bleibt Text."),
        ), Markdown.inline("Läuft auf https://demo.example/app. Und http://alt.example bleibt Text."))
    }

    @Test fun `plain text for previews`() {
        assertEquals("Stand\n• **a**\n  • b", Markdown.plain(Markdown.parse("# Stand\n- `**a**`\n  - b")))
        assertEquals(emptyList(), Markdown.parse(""))
    }

    @Test fun `broken markup never throws and stays readable`() {
        val odd = listOf("```", ">", "- ", "```\nnie geschlossen", "#", "**", "[x](", "1. ", "* * *", "> \n>", "\n\n\n", "`", "[](https://a.example)")
        for (text in odd) Markdown.parse(text, "https://paperclip.example/x")
        assertEquals(listOf(MdBlock.Code("nie geschlossen")), Markdown.parse("```\nnie geschlossen"))
        assertEquals(listOf(MdBlock.Item("•", 0, emptyList())), Markdown.parse("- "))
    }
}
