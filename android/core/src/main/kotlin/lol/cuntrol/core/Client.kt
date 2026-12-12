package lol.cuntrol.core

import org.json.JSONObject
import java.io.IOException
import java.net.URI
import java.net.URLEncoder

data class HttpRequest(
    val method: String,
    val url: String,
    val headers: Map<String, String>,
    val body: String? = null,
    val timeoutMs: Long = 30_000,
    /** Read the response as bytes (pictures) instead of text. */
    val binary: Boolean = false,
)

class HttpResponse(val code: Int, val body: String, val headers: Map<String, List<String>> = emptyMap(), val bytes: ByteArray? = null) {
    fun header(name: String): List<String> = headers.entries.filter { it.key.equals(name, ignoreCase = true) }.flatMap { it.value }
}

/** The request provably never reached the server (no route, DNS, refused, TLS handshake). */
class HttpNotSent(message: String) : IOException(message)

/** The request may have reached the server (timeout or broken connection after sending). */
class HttpUnclear(message: String) : IOException(message)

/** Plain HTTP without redirects and without a cookie jar; the client sets every header itself. */
fun interface Http {
    fun execute(request: HttpRequest): HttpResponse
}

/**
 * Where Cuntrol is and how to get past the tunnel. [origin] is what the server
 * (or the Caddy proxy in front of it) expects in the Origin header of a POST.
 */
data class ServerConfig(
    val baseUrl: String,
    val origin: String = originOf(baseUrl),
    val accessClientId: String? = null,
    val accessClientSecret: String? = null,
) {
    companion object {
        fun originOf(url: String): String {
            val u = URI(url.trim())
            val port = if (u.port == -1) "" else ":${u.port}"
            return "${u.scheme}://${u.host}$port"
        }
    }
}

/** Session secrets. Implemented with the Android Keystore on the phone. */
interface SessionStore {
    var session: String?
    var csrf: String?
}

class MemorySessionStore(override var session: String? = null, override var csrf: String? = null) : SessionStore

sealed interface SyncResult {
    data class Fresh(val data: SyncData) : SyncResult
    data object Unchanged : SyncResult
    data object AuthRequired : SyncResult
    data class Offline(val reason: String) : SyncResult
    data class Failed(val reason: String) : SyncResult
}

sealed interface LoginResult {
    data object Ok : LoginResult
    data class Rejected(val reason: String) : LoginResult
    data class Offline(val reason: String) : LoginResult
}

class CuntrolClient(
    private val http: Http,
    private val config: () -> ServerConfig,
    private val secrets: SessionStore,
) : OpTransport {

    private fun headers(post: Boolean): Map<String, String> {
        val cfg = config()
        val h = linkedMapOf("Accept" to "application/json", "User-Agent" to "cuntrol-android/1")
        secrets.session?.let { h["Cookie"] = "cuntrol=$it" }
        cfg.accessClientId?.takeIf { it.isNotBlank() }?.let { h["CF-Access-Client-Id"] = it }
        cfg.accessClientSecret?.takeIf { it.isNotBlank() }?.let { h["CF-Access-Client-Secret"] = it }
        if (post) {
            h["Origin"] = cfg.origin
            h["Content-Type"] = "application/json"
            h["X-Cuntrol-CSRF"] = secrets.csrf ?: ""
        }
        return h
    }

    private fun url(path: String) = config().baseUrl.trimEnd('/') + path

    private fun get(path: String, extra: Map<String, String> = emptyMap(), timeoutMs: Long = 45_000) =
        http.execute(HttpRequest("GET", url(path), headers(false) + extra, null, timeoutMs))

    private fun post(path: String, body: JSONObject, timeoutMs: Long) =
        http.execute(HttpRequest("POST", url(path), headers(true), body.toString(), timeoutMs))

    private fun rememberCookie(r: HttpResponse) {
        for (value in r.header("Set-Cookie")) {
            val pair = value.substringBefore(';').trim()
            if (pair.startsWith("cuntrol=") && pair.length > "cuntrol=".length) secrets.session = pair.removePrefix("cuntrol=")
        }
    }

    private fun json(r: HttpResponse): JSONObject? = runCatching { JSONObject(r.body) }.getOrNull()

    /** A card picture (`/api/attachments/…`, at most 6 MB). Null when it cannot be read now. */
    fun image(path: String): ByteArray? = try {
        require(path.startsWith("/api/attachments/") && ".." !in path)
        val r = http.execute(HttpRequest("GET", url(path), headers(false) + ("Accept" to "image/png,image/jpeg"), null, 30_000, binary = true))
        if (r.code == 200 && !blockedByAccess(r)) r.bytes?.takeIf { it.size in 1..(6 shl 20) } else null
    } catch (e: java.io.IOException) {
        null
    } catch (e: IllegalArgumentException) {
        null
    }

    /** A card file (`/api/attachments/…`, PDF, video …, at most 64 MB). Null when it cannot be read now. */
    fun file(path: String): ByteArray? = try {
        require(path.startsWith("/api/attachments/") && ".." !in path)
        val r = http.execute(HttpRequest("GET", url(path), headers(false) + ("Accept" to "*/*"), null, 180_000, binary = true))
        if (r.code == 200 && !blockedByAccess(r)) r.bytes?.takeIf { it.size in 1..(64 shl 20) } else null
    } catch (e: java.io.IOException) {
        null
    } catch (e: IllegalArgumentException) {
        null
    }

    /** Claude Desktop chats of both accounts, newest first. */
    fun desktopChats(limit: Int = 40): DesktopRead<DesktopChatList> =
        readJson("/app/api/claude/chats?limit=$limit") { DesktopChatList.of(it) }

    /** The last [limit] messages of one Claude Desktop chat. */
    fun desktopChat(id: String, limit: Int = 10): DesktopRead<DesktopChatView> {
        if (!Regex("local_[0-9a-f-]{36}").matches(id)) return DesktopRead.Failed("Unbekannter Chat.")
        return readJson("/app/api/claude/chat?id=$id&limit=$limit") { DesktopChatView.of(it) }
    }

    private fun <T> readJson(path: String, parse: (JSONObject) -> T): DesktopRead<T> = try {
        val r = get(path, timeoutMs = 30_000)
        when {
            blockedByAccess(r) -> DesktopRead.Failed("Cloudflare Access lässt die App nicht durch.")
            r.code == 401 -> DesktopRead.Failed("Bitte neu anmelden.")
            r.code == 404 && json(r)?.str("error") == null -> DesktopRead.Failed("Cuntrol auf srv0 ist noch nicht aktualisiert.")
            r.code == 200 -> json(r)?.let { DesktopRead.Ok(parse(it)) } ?: DesktopRead.Failed("Cuntrol hat ungültige Daten geschickt.")
            else -> DesktopRead.Failed(json(r)?.str("error") ?: "HTTP ${r.code}")
        }
    } catch (e: IOException) {
        DesktopRead.Failed(e.message ?: "Keine Verbindung.")
    }

    /** The published APK (`/app/api/update.apk`) when it is exactly [info], else null. */
    fun updateApk(info: AppUpdateInfo): ByteArray? = try {
        val r = http.execute(HttpRequest("GET", url("/app/api/update.apk"),
            headers(false) + ("Accept" to "application/vnd.android.package-archive"), null, 180_000, binary = true))
        r.bytes?.takeIf { r.code == 200 && !blockedByAccess(r) && info.matches(it) }
    } catch (e: java.io.IOException) {
        null
    }

    /** Cloudflare Access answers for the edge, before anything reaches Cuntrol. */
    private fun blockedByAccess(r: HttpResponse): Boolean =
        r.code in setOf(302, 303, 401, 403) && (r.header("cf-access-domain").isNotEmpty() ||
            r.header("Location").any { "cloudflareaccess.com" in it } || r.body.contains("Cloudflare Access", ignoreCase = true))

    // ------------------------------------------------------------ login

    fun login(token: String): LoginResult = try {
        val body = JSONObject().put("token", token.trim())
        val r = http.execute(HttpRequest("POST", url("/api/session"), headers(true) - "X-Cuntrol-CSRF", body.toString(), 30_000))
        when {
            blockedByAccess(r) -> LoginResult.Rejected("Cloudflare Access lässt die App nicht durch. Zugangsdaten des Tunnels prüfen.")
            r.code == 200 -> { rememberCookie(r); if (secrets.session != null) LoginResult.Ok else LoginResult.Rejected("Cuntrol hat keine Sitzung gesetzt.") }
            else -> LoginResult.Rejected(json(r)?.str("error") ?: "Anmeldung abgelehnt (HTTP ${r.code}).")
        }
    } catch (e: IOException) {
        LoginResult.Offline(e.message ?: "Keine Verbindung.")
    }

    /** Use a one-time device link from "Gerät verbinden" (`…/pair/<nonce>`) or a member's invite (`…/invite/<nonce>`). */
    fun pair(link: String): LoginResult = try {
        val path = URI(link.trim()).rawPath ?: ""
        require(listOf("/pair/", "/invite/").any { path.startsWith(it) && path.length > it.length })
        val r = get(path)
        when {
            blockedByAccess(r) -> LoginResult.Rejected("Cloudflare Access lässt die App nicht durch. Zugangsdaten des Tunnels prüfen.")
            r.code == 303 || r.code == 302 -> { rememberCookie(r); if (secrets.session != null) LoginResult.Ok else LoginResult.Rejected("Cuntrol hat keine Sitzung gesetzt.") }
            else -> LoginResult.Rejected(json(r)?.str("error") ?: "Der Link wurde abgelehnt (HTTP ${r.code}).")
        }
    } catch (e: IOException) {
        LoginResult.Offline(e.message ?: "Keine Verbindung.")
    } catch (e: IllegalArgumentException) {
        LoginResult.Rejected("Das ist kein Geräte- oder Einladungslink von Cuntrol (…/pair/… oder …/invite/…).")
    }

    // ------------------------------------------------------------ read

    fun sync(etag: String?): SyncResult = try {
        val r = get("/app/api/sync", if (etag.isNullOrEmpty()) emptyMap() else mapOf("If-None-Match" to "\"$etag\""))
        when {
            blockedByAccess(r) -> SyncResult.Failed("Cloudflare Access lässt die App nicht durch.")
            r.code == 304 -> SyncResult.Unchanged
            r.code == 401 -> SyncResult.AuthRequired
            r.code == 404 -> legacySync()
            r.code == 200 -> json(r)?.let { j ->
                rememberCookie(r)
                SyncData(j).also { secrets.csrf = it.csrf.ifEmpty { secrets.csrf } }.let { SyncResult.Fresh(it) }
            } ?: SyncResult.Failed("Cuntrol hat ungültige Daten geschickt.")
            r.code >= 500 -> SyncResult.Offline("Cuntrol ist gerade nicht erreichbar (HTTP ${r.code}).")
            else -> SyncResult.Failed(json(r)?.str("error") ?: "HTTP ${r.code}")
        }
    } catch (e: IOException) {
        SyncResult.Offline(e.message ?: "Keine Verbindung.")
    }

    /** A cockpit without the app module: read both views, but answers wait for the update. */
    private fun legacySync(): SyncResult {
        val snap = get("/api/snapshot")
        if (snap.code == 401) return SyncResult.AuthRequired
        if (snap.code != 200) return SyncResult.Failed("HTTP ${snap.code}")
        rememberCookie(snap)
        val cockpit = json(snap) ?: return SyncResult.Failed("Cuntrol hat ungültige Daten geschickt.")
        val inboxResponse = get("/inbox/api/state")
        val inbox = if (inboxResponse.code == 200) json(inboxResponse) else null
        val data = JSONObject().put("etag", "").put("csrf", cockpit.text("csrf")).put("outbox", false)
            .put("cockpit", cockpit).put("inbox", inbox ?: JSONObject.NULL)
        secrets.csrf = cockpit.text("csrf")
        return SyncResult.Fresh(SyncData(data))
    }

    // ------------------------------------------------------------ ops

    /** A fresh CSRF token without downloading every card. */
    private fun refreshCsrf(): Boolean = runCatching {
        val r = get("/app/api/session", timeoutMs = 20_000)
        if (r.code != 200) return false
        json(r)?.str("csrf")?.let { secrets.csrf = it; true } ?: false
    }.getOrDefault(false)

    override fun submit(op: Op): Outcome = submit(op, csrfRetried = false)

    private fun submit(op: Op, csrfRetried: Boolean): Outcome {
        val r = try {
            // The decision page can take 30 s; a shorter wait would turn a slow success into "unclear".
            post("/app/api/op", op.wireBody(), timeoutMs = 75_000)
        } catch (e: HttpNotSent) {
            return Outcome.NotSent(e.message ?: "Keine Verbindung.")
        } catch (e: IOException) {
            return Outcome.Unclear(e.message ?: "Verbindung unterbrochen.")
        }
        val body = json(r)
        return when {
            blockedByAccess(r) -> Outcome.NotSent("Cloudflare Access lässt die App nicht durch.")
            r.code == 200 && body != null -> Outcome.Server(body.text("state"), body.text("result"), body.text("message"))
            // Login, host, origin and CSRF are checked before anything changes on the server.
            r.code == 401 -> Outcome.NotSent("Bitte neu anmelden.", authRequired = true)
            r.code == 403 && body?.str("code") == "csrf_expired" && !csrfRetried ->
                if (refreshCsrf()) submit(op, csrfRetried = true) else Outcome.NotSent("Die Verbindung wird aktualisiert.")
            r.code == 403 -> Outcome.NotSent(body?.str("error") ?: "Cuntrol hat die Herkunft abgelehnt (HTTP 403).")
            r.code == 404 -> Outcome.NotSent("Cuntrol nimmt noch keine Antworten aus der App an. Sie warten im Ausgang.")
            // The ledger answers its own decisions with 200. A 4xx here was refused before it.
            r.code == 413 || r.code == 400 || r.code == 409 -> Outcome.Server("failed", "invalid", body?.str("error") ?: "Ungültige Anfrage.")
            else -> Outcome.Unclear("Cuntrol hat nicht bestätigt (HTTP ${r.code}).")
        }
    }

    override fun status(op: Op): Outcome {
        val r = try {
            get("/app/api/op?id=" + URLEncoder.encode(op.opId, "UTF-8"), timeoutMs = 20_000)
        } catch (e: IOException) {
            return Outcome.NotSent(e.message ?: "Keine Verbindung.")
        }
        val body = json(r)
        return when {
            blockedByAccess(r) -> Outcome.NotSent("Cloudflare Access lässt die App nicht durch.")
            r.code == 200 && body != null -> Outcome.Server(body.text("state"), body.text("result"), body.text("message"))
            r.code == 401 -> Outcome.NotSent("Bitte neu anmelden.", authRequired = true)
            // A status question changes nothing, so any other failure just means "ask later".
            else -> Outcome.NotSent("Cuntrol hat den Stand nicht gemeldet (HTTP ${r.code}).")
        }
    }

    // ------------------------------------------------------------ push

    /** Tell Cuntrol this phone's Firebase Installation ID, which FCM messages are addressed to. */
    fun registerPush(fid: String): Boolean = runCatching {
        val body = JSONObject().put("kind", "fcm").put("fid", fid)
        val r = post("/app/api/push/register", body, 20_000)
        if (r.code == 403 && json(r)?.str("code") == "csrf_expired" && refreshCsrf()) {
            post("/app/api/push/register", body, 20_000).code == 200
        } else r.code == 200
    }.getOrDefault(false)

    fun unregisterPush(fid: String): Boolean = runCatching {
        post("/app/api/push/unregister", JSONObject().put("fid", fid), 20_000).code == 200
    }.getOrDefault(false)
}
