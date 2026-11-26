package lol.cuntrol.app.ui

import androidx.compose.material3.LocalTextStyle
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.remember
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.AnnotatedString
import androidx.compose.ui.text.LinkAnnotation
import androidx.compose.ui.text.ParagraphStyle
import androidx.compose.ui.text.SpanStyle
import androidx.compose.ui.text.TextLinkStyles
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.buildAnnotatedString
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontStyle
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextDecoration
import androidx.compose.ui.text.style.TextIndent
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.text.withLink
import androidx.compose.ui.text.withStyle
import androidx.compose.ui.unit.em
import androidx.compose.ui.unit.sp
import lol.cuntrol.core.Markdown
import lol.cuntrol.core.MdBlock
import lol.cuntrol.core.MdSpan

/**
 * Markdown from agents and Paperclip as formatted text (core: Markdown). Links open
 * in the browser; only those Markdown.safeHref allows become links at all.
 * [source] is the card's own page, for relative links.
 */
@Composable
fun Md(
    text: String, modifier: Modifier = Modifier, color: Color = palette.ink, style: TextStyle = LocalTextStyle.current,
    maxLines: Int = Int.MAX_VALUE, source: String? = null,
) {
    val p = palette
    val annotated = remember(text, source, p) { markdownText(Markdown.parse(text, source), p) }
    Text(annotated, modifier, color = color, style = style, maxLines = maxLines, overflow = TextOverflow.Ellipsis)
}

fun markdownText(blocks: List<MdBlock>, p: Palette): AnnotatedString = buildAnnotatedString {
    fun spans(list: List<MdSpan>) = list.forEach { s ->
        val style = SpanStyle(
            fontWeight = if (s.bold) FontWeight.SemiBold else null,
            fontStyle = if (s.italic) FontStyle.Italic else null,
            fontFamily = if (s.code) FontFamily.Monospace else null,
            background = if (s.code) p.nav else Color.Unspecified,
        )
        if (s.link != null) withLink(LinkAnnotation.Url(s.link!!, TextLinkStyles(SpanStyle(color = p.inboxAccent, textDecoration = TextDecoration.Underline)))) {
            withStyle(style) { append(s.text) }
        } else withStyle(style) { append(s.text) }
    }
    blocks.forEachIndexed { i, b ->
        // A small gap between blocks; list items follow each other directly.
        if (i > 0 && !(b is MdBlock.Item && blocks[i - 1] is MdBlock.Item)) withStyle(ParagraphStyle(lineHeight = 6.sp)) { append("​") }
        when (b) {
            is MdBlock.Paragraph -> withStyle(ParagraphStyle()) { spans(b.spans) }
            is MdBlock.Heading -> withStyle(ParagraphStyle()) {
                withStyle(SpanStyle(fontWeight = FontWeight.Bold, fontSize = if (b.level <= 2) 1.1.em else 1.em)) { spans(b.spans) }
            }
            is MdBlock.Item -> {
                val indent = (b.level * 14).sp
                val hang = (b.level * 14 + if (b.marker == "•") 12 else 18).sp
                withStyle(ParagraphStyle(textIndent = TextIndent(firstLine = indent, restLine = hang))) {
                    withStyle(SpanStyle(color = p.muted)) { append(b.marker + " ") }
                    spans(b.spans)
                }
            }
            is MdBlock.Code -> withStyle(ParagraphStyle()) {
                withStyle(SpanStyle(fontFamily = FontFamily.Monospace, background = p.nav, fontSize = 0.9.em)) { append(b.text) }
            }
            is MdBlock.Quote -> withStyle(ParagraphStyle(textIndent = TextIndent(firstLine = 10.sp, restLine = 10.sp))) {
                withStyle(SpanStyle(color = p.muted, fontStyle = FontStyle.Italic)) { spans(b.spans) }
            }
        }
    }
}
