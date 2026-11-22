package lol.cuntrol.app.ui

import androidx.compose.foundation.isSystemInDarkTheme
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Typography
import androidx.compose.material3.darkColorScheme
import androidx.compose.material3.lightColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.runtime.Immutable
import androidx.compose.runtime.staticCompositionLocalOf
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.sp

/** Cuntrol's palette (cuntrol/web/style.css): light, and "Violett" for dark. Inbox accents from inbox/style.css. */
@Immutable
data class Palette(
    val bg: Color, val surface: Color, val ink: Color, val muted: Color, val line: Color,
    val accent: Color, val soft: Color, val warn: Color, val warnBg: Color, val nav: Color, val blue: Color,
    val inboxAccent: Color, val rec: Color, val ok: Color, val err: Color, val urgent: Color, val unclear: Color,
    val positive: Color, val positiveBg: Color, val neutral: Color, val neutralBg: Color, val negative: Color, val negativeBg: Color,
)

val Light = Palette(
    bg = Color(0xFFF6F7F9), surface = Color.White, ink = Color(0xFF202630), muted = Color(0xFF626B77), line = Color(0xFFE1E5EB),
    accent = Color(0xFF53623B), soft = Color(0xFFEDF1E7), warn = Color(0xFFA14630), warnBg = Color(0xFFFFF2EB), nav = Color(0xFFECEFF3),
    blue = Color(0xFF3B5F9D), inboxAccent = Color(0xFF6A58D6), rec = Color(0xFFE9E5FF), ok = Color(0xFF1F7A4D), err = Color(0xFFB3261E),
    urgent = Color(0xFFD9822B), unclear = Color(0xFF9A6200),
    positive = Color(0xFF287A50), positiveBg = Color(0xFFEAF6EF), neutral = Color(0xFF8B6500), neutralBg = Color(0xFFFFF3C4),
    negative = Color(0xFFA13C34), negativeBg = Color(0xFFFFF0ED),
)

val Violet = Palette(
    bg = Color(0xFF100D1B), surface = Color(0xFF1B1629), ink = Color(0xFFF5F0FF), muted = Color(0xFFB8ADC9), line = Color(0xFF3B3051),
    accent = Color(0xFFC6A4FF), soft = Color(0xFF35254F), warn = Color(0xFFFFB59E), warnBg = Color(0xFF35202E), nav = Color(0xFF251D36),
    blue = Color(0xFFD0B4FF), inboxAccent = Color(0xFF8F7FF0), rec = Color(0xFF2D2650), ok = Color(0xFF5FD39A), err = Color(0xFFFF8A80),
    urgent = Color(0xFFD9822B), unclear = Color(0xFFF0B64D),
    positive = Color(0xFF77D5A1), positiveBg = Color(0xFF173629), neutral = Color(0xFFFFD66B), neutralBg = Color(0xFF3B3218),
    negative = Color(0xFFFF9E91), negativeBg = Color(0xFF44231F),
)

val LocalPalette = staticCompositionLocalOf { Light }

@Composable
fun CuntrolTheme(theme: String, content: @Composable () -> Unit) {
    val dark = when (theme) { "dark" -> true; "light" -> false; else -> isSystemInDarkTheme() }
    val p = if (dark) Violet else Light
    val scheme = if (dark) darkColorScheme(
        primary = p.accent, onPrimary = Color(0xFF201130), background = p.bg, onBackground = p.ink, surface = p.surface,
        onSurface = p.ink, surfaceVariant = p.nav, onSurfaceVariant = p.muted, outline = p.line, secondaryContainer = p.soft,
        onSecondaryContainer = p.ink, error = p.err, surfaceContainer = p.surface, surfaceContainerHigh = p.nav,
    ) else lightColorScheme(
        primary = p.accent, onPrimary = Color.White, background = p.bg, onBackground = p.ink, surface = p.surface,
        onSurface = p.ink, surfaceVariant = p.nav, onSurfaceVariant = p.muted, outline = p.line, secondaryContainer = p.soft,
        onSecondaryContainer = p.ink, error = p.err, surfaceContainer = p.surface, surfaceContainerHigh = p.nav,
    )
    val type = Typography(
        bodyLarge = TextStyle(fontSize = 16.sp, lineHeight = 23.sp),
        bodyMedium = TextStyle(fontSize = 15.sp, lineHeight = 22.sp),
        bodySmall = TextStyle(fontSize = 13.sp, lineHeight = 18.sp),
        titleLarge = TextStyle(fontSize = 22.sp, fontWeight = FontWeight.SemiBold),
        titleMedium = TextStyle(fontSize = 17.sp, fontWeight = FontWeight.SemiBold, lineHeight = 23.sp),
        labelSmall = TextStyle(fontSize = 11.sp, fontWeight = FontWeight.SemiBold, letterSpacing = 0.3.sp),
    )
    androidx.compose.runtime.CompositionLocalProvider(LocalPalette provides p) {
        MaterialTheme(colorScheme = scheme, typography = type, content = content)
    }
}
