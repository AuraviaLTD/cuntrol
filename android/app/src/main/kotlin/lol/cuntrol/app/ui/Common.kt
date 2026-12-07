package lol.cuntrol.app.ui

import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ColumnScope
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.IntrinsicSize
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import lol.cuntrol.app.Notifier
import lol.cuntrol.core.Attention
import lol.cuntrol.core.Op
import lol.cuntrol.core.OpState
import java.time.Instant
import java.time.ZoneId
import java.time.format.DateTimeFormatter
import java.util.Locale

val palette: Palette @Composable get() = LocalPalette.current

fun parseTime(value: String?): Long? = value?.takeIf { it.isNotBlank() }?.let { runCatching { Instant.parse(it).toEpochMilli() }.getOrNull() }

fun ago(millis: Long?, now: Long = System.currentTimeMillis()): String {
    if (millis == null || millis <= 0) return ""
    val s = (now - millis).coerceAtLeast(0) / 1000
    return when {
        s < 90 -> "gerade eben"
        s < 5400 -> "vor ${Math.round(s / 60.0)} Min."
        s < 129600 -> "vor ${Math.round(s / 3600.0)} Std."
        else -> "vor ${Math.round(s / 86400.0)} Tagen"
    }
}

fun agoIso(value: String?) = ago(parseTime(value))
fun agoSeconds(seconds: Double) = ago((seconds * 1000).toLong())

private val clockFormat = DateTimeFormatter.ofPattern("d. MMM, HH:mm", Locale.GERMAN)
fun clock(millis: Long): String = Instant.ofEpochMilli(millis).atZone(ZoneId.systemDefault()).format(clockFormat)

@Composable
fun Surface(modifier: Modifier = Modifier, accentTop: Color? = null, accentLeft: Color? = null, onClick: (() -> Unit)? = null,
            content: @Composable ColumnScope.() -> Unit) {
    val p = palette
    val shape = RoundedCornerShape(14.dp)
    Column(modifier.fillMaxWidth().padding(vertical = 6.dp).clip(shape).background(p.surface).border(1.dp, p.line, shape)
        .let { if (onClick != null) it.clickable(onClick = onClick) else it }) {
        if (accentTop != null) Box(Modifier.fillMaxWidth().height(3.dp).background(accentTop))
        Row(Modifier.height(IntrinsicSize.Min)) {
            if (accentLeft != null) Box(Modifier.width(4.dp).fillMaxHeight().background(accentLeft))
            Column(Modifier.padding(horizontal = 15.dp, vertical = 14.dp), content = content)
        }
    }
}

@Composable
fun Badge(text: String, tone: String = "plain") {
    val p = palette
    val (fg, bg) = when (tone) {
        "warn" -> p.warn to p.warnBg
        "new" -> p.accent to p.soft
        "ok" -> p.ok to p.soft
        "unclear" -> p.unclear to p.warnBg
        "inbox" -> p.inboxAccent to p.rec
        else -> p.muted to p.nav
    }
    Text(text, color = fg, fontSize = 10.sp, fontWeight = FontWeight.SemiBold, letterSpacing = 0.3.sp,
        modifier = Modifier.clip(RoundedCornerShape(5.dp)).background(bg).padding(horizontal = 7.dp, vertical = 3.dp))
}

@Composable
fun SectionLabel(text: String, count: Int? = null) {
    Row(Modifier.fillMaxWidth().padding(top = 18.dp, bottom = 4.dp), verticalAlignment = Alignment.CenterVertically) {
        Text(text.uppercase(Locale.GERMAN), color = palette.muted, fontSize = 13.sp, fontWeight = FontWeight.SemiBold, letterSpacing = 0.8.sp)
        if (count != null) Text("  $count", color = palette.muted, fontSize = 12.sp)
    }
}

@Composable
fun Muted(text: String, modifier: Modifier = Modifier) {
    if (text.isNotBlank()) Text(text, color = palette.muted, style = MaterialTheme.typography.bodySmall, modifier = modifier)
}

@Composable
fun Empty(title: String, text: String = "") {
    Column(Modifier.fillMaxWidth().padding(vertical = 48.dp), horizontalAlignment = Alignment.CenterHorizontally) {
        Text(title, fontWeight = FontWeight.SemiBold, color = palette.ink)
        if (text.isNotEmpty()) Muted(text, Modifier.padding(top = 4.dp))
    }
}

/** A cockpit choice, coloured by tone like the web cockpit. */
@Composable
fun ChoiceButton(choice: String, enabled: Boolean = true, tone: String = Attention.choiceTone(choice), onClick: () -> Unit) {
    val p = palette
    val (fg, bg) = when (tone) { "positive" -> p.positive to p.positiveBg; "negative" -> p.negative to p.negativeBg; else -> p.neutral to p.neutralBg }
    val symbol = when (tone) { "positive" -> "✓"; "negative" -> "×"; else -> "•" }
    Row(Modifier.fillMaxWidth().padding(vertical = 3.dp).clip(RoundedCornerShape(10.dp)).border(2.dp, if (enabled) fg else p.line, RoundedCornerShape(10.dp))
        .background(if (enabled) bg else p.nav).clickable(enabled = enabled, onClick = onClick).heightIn(min = 48.dp).padding(horizontal = 12.dp, vertical = 9.dp),
        verticalAlignment = Alignment.CenterVertically) {
        Box(Modifier.size(24.dp).clip(CircleShape).background(if (enabled) fg else p.muted), contentAlignment = Alignment.Center) {
            Text(symbol, color = p.surface, fontWeight = FontWeight.ExtraBold, fontSize = 15.sp)
        }
        Spacer(Modifier.width(8.dp))
        // weight: a long label wraps inside the button instead of running past its edge.
        Text(choice, color = if (enabled) fg else p.muted, fontWeight = FontWeight.SemiBold, modifier = Modifier.weight(1f))
    }
}

@Composable
fun QuietButton(text: String, enabled: Boolean = true, onClick: () -> Unit) {
    TextButton(onClick = onClick, enabled = enabled) { Text(text, color = if (enabled) palette.muted else palette.line) }
}

@Composable
fun LinkButton(text: String, onClick: () -> Unit) {
    TextButton(onClick = onClick) { Text(text, color = palette.inboxAccent) }
}

@Composable
fun Outline(text: String, enabled: Boolean = true, onClick: () -> Unit) {
    OutlinedButton(onClick = onClick, enabled = enabled, border = BorderStroke(1.dp, palette.line), shape = RoundedCornerShape(10.dp)) {
        Text(text, color = if (enabled) palette.ink else palette.muted)
    }
}

/** The explicit second step before anything is queued to be sent. */
@Composable
fun ConfirmSend(title: String, text: String, confirm: String = "Senden", onConfirm: () -> Unit, onDismiss: () -> Unit) {
    AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text(title) },
        text = { Text(text) },
        confirmButton = { TextButton(onClick = { onConfirm(); onDismiss() }) { Text(confirm, fontWeight = FontWeight.SemiBold) } },
        dismissButton = { TextButton(onClick = onDismiss) { Text("Abbrechen") } },
    )
}

fun opTone(op: Op) = when (op.state) {
    OpState.DONE -> "ok"
    OpState.CONFLICT, OpState.FAILED -> "warn"
    OpState.UNCLEAR -> "unclear"
    else -> "inbox"
}

/** One answer or action from this phone, with what happened to it. */
@Composable
fun OpLine(op: Op, showCard: Boolean = false) {
    val p = palette
    val color = when (op.state) {
        OpState.DONE -> p.ok; OpState.CONFLICT, OpState.FAILED -> p.err; OpState.UNCLEAR -> p.unclear; else -> p.inboxAccent
    }
    Column(Modifier.fillMaxWidth().padding(vertical = 4.dp).clip(RoundedCornerShape(10.dp)).background(p.nav).padding(10.dp)) {
        Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            Badge(Notifier.stateWord(op.state), opTone(op))
            Muted(ago(op.updatedAt))
        }
        if (showCard) Text(op.cardTitle, color = p.muted, style = MaterialTheme.typography.bodySmall, modifier = Modifier.padding(top = 4.dp), maxLines = 2)
        Text(op.label, color = p.ink, modifier = Modifier.padding(top = 4.dp))
        val note = when {
            op.message.isNotBlank() && op.state != OpState.QUEUED -> op.message
            op.state == OpState.QUEUED -> "Wird gesendet, sobald Cuntrol erreichbar ist."
            else -> ""
        }
        if (note.isNotBlank()) Text(note, color = color, style = MaterialTheme.typography.bodySmall, modifier = Modifier.padding(top = 4.dp))
    }
}
