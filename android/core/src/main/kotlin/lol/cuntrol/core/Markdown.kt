package lol.cuntrol.core

import java.net.URI

/** One run of formatted text. [link] is a URL that is safe to open. */
data class MdSpan(
    val text: String, val bold: Boolean = false, val italic: Boolean = false, val code: Boolean = false, val link: String? = null,
)

sealed interface MdBlock {
    data class Paragraph(val spans: List<MdSpan>) : MdBlock
    data class Heading(val level: Int, val spans: List<MdSpan>) : MdBlock
    /** A list item; [marker] is "•" or the item's number ("2."), [level] its nesting depth. */
    data class Item(val marker: String, val level: Int, val spans: List<MdSpan>) : MdBlock
    data class Code(val text: String) : MdBlock
    data class Quote(val spans: List<MdSpan>) : MdBlock
}

/**
 * The Markdown agents write into cards, chats and Paperclip details: paragraphs
 * (single line breaks kept), headings, bullet and numbered lists, quotes, fenced
 * code, and inline **bold**, *italic*, `code`, links and bare https URLs. Anything
 * else stays literal text. Links follow the cockpit's rule for Paperclip details
 * (web/app.js paperclipDetailLinks): https only, no user info, and a relative link
 * only against the card's own source, on its origin.
 */
object Markdown {
    private val HEADING = Regex("^(#{1,6})\\s+(.+?)\\s*#*\\s*$")
    private val BULLET = Regex("^(\\s*)[-*+]\\s+(.*)$")
    private val NUMBER = Regex("^(\\s*)(\\d{1,4})[.)]\\s+(.*)$")
    private val RULE = Regex("^\\s*([-*_])(\\s*\\1){2,}\\s*$")
    // Order matters: code first (nothing inside it is formatted), then links, then emphasis.
    // No (?U) flag: Android's ICU engine rejects it, and its \s and \w are Unicode-aware already.
    private val INLINE = Regex(
        "`([^`\\n]+)`" +
            "|\\[([^\\]\\n]{1,500})\\]\\(([^()\\s]{1,2000})\\)" +
            "|\\*\\*(?=\\S)(.+?)(?<=\\S)\\*\\*|__(?=\\S)(.+?)(?<=\\S)__" +
            "|(?<![\\w*])\\*(?=[^\\s*])([^*\\n]+?)(?<=\\S)\\*(?![\\w*])" +
            "|(https://[^\\s<>()\\[\\]]+)",
    )

    fun parse(text: String, source: String? = null): List<MdBlock> {
        val out = ArrayList<MdBlock>()
        val lines = text.replace("\r\n", "\n").split('\n')
        val para = ArrayList<String>()
        var item: Triple<String, Int, StringBuilder>? = null
        val quote = ArrayList<String>()
        fun flush() {
            if (para.isNotEmpty()) { out += MdBlock.Paragraph(inline(para.joinToString("\n"), source)); para.clear() }
            item?.let { (marker, level, body) -> out += MdBlock.Item(marker, level, inline(body.toString(), source)) }
            item = null
            if (quote.isNotEmpty()) { out += MdBlock.Quote(inline(quote.joinToString("\n"), source)); quote.clear() }
        }
        var i = 0
        while (i < lines.size) {
            val line = lines[i]
            val trimmed = line.trim()
            if (trimmed.startsWith("```")) {
                flush()
                val body = ArrayList<String>()
                i++
                while (i < lines.size && !lines[i].trim().startsWith("```")) body += lines[i++]
                out += MdBlock.Code(body.joinToString("\n"))
                i++
                continue
            }
            val bullet = BULLET.matchEntire(line)
            val number = if (bullet == null) NUMBER.matchEntire(line) else null
            when {
                trimmed.isEmpty() -> flush()
                RULE.matches(line) && para.isEmpty() -> flush()
                HEADING.matches(trimmed) -> { flush(); HEADING.matchEntire(trimmed)!!.let { out += MdBlock.Heading(it.groupValues[1].length, inline(it.groupValues[2], source)) } }
                bullet != null -> { flush(); item = Triple("•", depth(bullet.groupValues[1]), StringBuilder(bullet.groupValues[2])) }
                number != null -> { flush(); item = Triple(number.groupValues[2] + ".", depth(number.groupValues[1]), StringBuilder(number.groupValues[3])) }
                trimmed.startsWith(">") -> {
                    if (quote.isEmpty()) flush()
                    quote += trimmed.removePrefix(">").trimStart()
                }
                // An indented line right after an item continues it.
                item != null && line.first().isWhitespace() -> item!!.third.append('\n').append(trimmed)
                else -> {
                    if (item != null || quote.isNotEmpty()) flush()
                    para += line.trimEnd()
                }
            }
            i++
        }
        flush()
        return out
    }

    private fun depth(indent: String): Int = (indent.replace("\t", "    ").length / 2).coerceAtMost(4)

    fun inline(text: String, source: String? = null): List<MdSpan> {
        val spans = ArrayList<MdSpan>()
        var offset = 0
        for (m in INLINE.findAll(text)) {
            if (m.range.first > offset) spans += MdSpan(text.substring(offset, m.range.first))
            val g = m.groupValues
            when {
                g[1].isNotEmpty() -> spans += MdSpan(g[1], code = true)
                g[2].isNotEmpty() -> {
                    val href = safeHref(g[3], source)
                    if (href == null) spans += MdSpan(m.value)
                    else spans += inline(g[2], null).map { it.copy(link = href) }
                }
                g[4].isNotEmpty() || g[5].isNotEmpty() -> spans += inline(g[4].ifEmpty { g[5] }, source).map { it.copy(bold = true) }
                g[6].isNotEmpty() -> spans += inline(g[6], source).map { it.copy(italic = true) }
                else -> {
                    // A bare URL; punctuation right after it belongs to the sentence.
                    val url = g[7].trimEnd('.', ',', ';', ':', '!', '?', '\'', '"')
                    val href = safeHref(url, null)
                    spans += if (href != null) MdSpan(url, link = href) else MdSpan(url)
                    if (url.length < g[7].length) spans += MdSpan(g[7].substring(url.length))
                }
            }
            offset = m.range.last + 1
        }
        if (offset < text.length) spans += MdSpan(text.substring(offset))
        return merge(spans)
    }

    /** The text without markup, for previews and tests. */
    fun plain(blocks: List<MdBlock>): String = blocks.joinToString("\n") { b ->
        when (b) {
            is MdBlock.Paragraph -> b.spans.text()
            is MdBlock.Heading -> b.spans.text()
            is MdBlock.Item -> "  ".repeat(b.level) + b.marker + " " + b.spans.text()
            is MdBlock.Code -> b.text
            is MdBlock.Quote -> b.spans.text()
        }
    }

    private fun List<MdSpan>.text() = joinToString("") { it.text }

    private fun merge(spans: List<MdSpan>): List<MdSpan> {
        val out = ArrayList<MdSpan>()
        for (s in spans) {
            if (s.text.isEmpty()) continue
            val last = out.lastOrNull()
            if (last != null && last.copy(text = "") == s.copy(text = "")) out[out.size - 1] = last.copy(text = last.text + s.text)
            else out += s
        }
        return out
    }

    /**
     * A link target that is safe to open: https, no user info. A relative one is
     * resolved against [source] (the card's own page) and kept only on its origin.
     */
    internal fun safeHref(ref: String, source: String?): String? = runCatching {
        val target = URI(Links.loopback(ref))
        val url = if (target.isAbsolute) target else {
            val base = URI(Links.open(source) ?: return null)
            if (!base.isAbsolute || base.host.isNullOrEmpty()) return null
            base.resolve(target).also { if (origin(it) != origin(base)) return null }
        }
        if (url.scheme?.lowercase() != "https" || url.rawUserInfo != null || url.host.isNullOrEmpty()) return null
        url.toString()
    }.getOrNull()

    private fun origin(u: URI): Triple<String, String, Int>? {
        val scheme = u.scheme?.lowercase() ?: return null
        val host = u.host?.lowercase() ?: return null
        return Triple(scheme, host, if (u.port == -1) (if (scheme == "https") 443 else 80) else u.port)
    }
}
