package lol.cuntrol.core

import java.net.URI

/**
 * Where a card link opens in the browser. The cockpit's own paths ("/inbox/#x") and its
 * loopback address (http://127.0.0.1:18882, no browser login there) go to [WEB]; any
 * other http(s) link stays as it is; anything else is not opened (null).
 */
object Links {
    const val WEB = "https://cuntrol.lol"
    private val LOOPBACK = Regex("^https?://(?:127\\.0\\.0\\.1|localhost|\\[::1]):18882(?=[/?#]|$)", RegexOption.IGNORE_CASE)

    /** The cockpit's loopback address moved to [web]; anything else unchanged. */
    fun loopback(url: String, web: String = WEB): String = LOOPBACK.replace(url, web.trimEnd('/'))

    fun open(url: String?, web: String = WEB): String? {
        val ref = url?.trim().orEmpty()
        if (ref.isEmpty()) return null
        val moved = when {
            LOOPBACK.containsMatchIn(ref) -> LOOPBACK.replace(ref, web.trimEnd('/'))
            ref.startsWith("/") && !ref.startsWith("//") -> web.trimEnd('/') + ref
            else -> ref
        }
        return runCatching {
            val u = URI(moved)
            moved.takeIf { u.scheme?.lowercase() in setOf("http", "https") && !u.host.isNullOrEmpty() && u.rawUserInfo == null }
        }.getOrNull()
    }
}
