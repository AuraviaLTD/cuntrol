package lol.cuntrol.core

import org.json.JSONObject
import org.junit.Test
import kotlin.test.assertEquals
import kotlin.test.assertIs
import kotlin.test.assertTrue

class ClientTest {
    private val requests = mutableListOf<HttpRequest>()
    private val responses = ArrayDeque<(HttpRequest) -> HttpResponse>()
    private val http = Http { r -> requests += r; responses.removeFirst()(r) }
    private val secrets = MemorySessionStore(session = "S", csrf = "old")
    private val client = CuntrolClient(http, { ServerConfig("https://cuntrol.lol", accessClientId = "id", accessClientSecret = "sec") }, secrets)
    private val op = Op("op-1", OpKind.REPLY, "task:a", "r1", label = "Ja", text = "Ja", cardTitle = "A", createdAt = 1)

    private fun ok(body: JSONObject, headers: Map<String, List<String>> = emptyMap()) = { _: HttpRequest -> HttpResponse(200, body.toString(), headers) }
    private fun status(code: Int, body: JSONObject = JSONObject()) = { _: HttpRequest -> HttpResponse(code, body.toString()) }

    @Test fun `posts carry origin, csrf, session and tunnel credentials`() {
        responses += ok(JSONObject().put("state", "done").put("result", "delivered"))
        assertEquals(Outcome.Server("done", "delivered", ""), client.submit(op))
        val r = requests.single()
        assertEquals("https://cuntrol.lol/app/api/op", r.url)
        assertEquals("https://cuntrol.lol", r.headers["Origin"])
        assertEquals("old", r.headers["X-Cuntrol-CSRF"])
        assertEquals("cuntrol=S", r.headers["Cookie"])
        assertEquals("id", r.headers["CF-Access-Client-Id"])
        assertEquals("op-1", JSONObject(r.body!!).getString("op_id"))
    }

    @Test fun `expired csrf is refreshed and the identical request retried once`() {
        responses += status(403, JSONObject().put("code", "csrf_expired"))
        responses += ok(JSONObject().put("csrf", "new"))
        responses += ok(JSONObject().put("state", "done"))
        assertEquals("done", (client.submit(op) as Outcome.Server).state)
        assertEquals(listOf("POST", "GET", "POST"), requests.map { it.method })
        assertEquals("new", requests[2].headers["X-Cuntrol-CSRF"])
        assertEquals(requests[0].body, requests[2].body)
    }

    @Test fun `csrf expiring twice is not retried a second time`() {
        responses += status(403, JSONObject().put("code", "csrf_expired"))
        responses += ok(JSONObject().put("csrf", "new"))
        responses += status(403, JSONObject().put("code", "csrf_expired"))
        assertIs<Outcome.NotSent>(client.submit(op))
        assertEquals(3, requests.size)
    }

    @Test fun `login rejection and missing app api leave the op waiting`() {
        responses += status(401)
        assertTrue((client.submit(op) as Outcome.NotSent).authRequired)
        responses += status(404)
        assertIs<Outcome.NotSent>(client.submit(op))
    }

    @Test fun `server and proxy errors after sending are unclear`() {
        responses += status(500)
        assertIs<Outcome.Unclear>(client.submit(op))
        responses += status(524)
        assertIs<Outcome.Unclear>(client.submit(op))
        responses += { _ -> throw HttpUnclear("read timeout") }
        assertIs<Outcome.Unclear>(client.submit(op))
        responses += { _ -> throw HttpNotSent("no route") }
        assertIs<Outcome.NotSent>(client.submit(op))
    }

    @Test fun `cloudflare access rejection is not mistaken for an answer`() {
        responses += { _ -> HttpResponse(302, "", mapOf("Location" to listOf("https://veit.cloudflareaccess.com/cdn-cgi/access/login"))) }
        assertIs<Outcome.NotSent>(client.submit(op))
    }

    @Test fun `status reports unseen and failures keep the op in check`() {
        responses += ok(JSONObject().put("state", "unseen"))
        assertEquals("unseen", (client.status(op) as Outcome.Server).state)
        assertEquals("https://cuntrol.lol/app/api/op?id=op-1", requests.last().url)
        responses += status(502)
        assertIs<Outcome.NotSent>(client.status(op))
    }

    @Test fun `login stores the session cookie`() {
        val c = CuntrolClient(http, { ServerConfig("http://127.0.0.1:18899") }, MemorySessionStore())
        responses += ok(JSONObject().put("ok", true), mapOf("Set-Cookie" to listOf("cuntrol=abc; HttpOnly; SameSite=Strict; Path=/")))
        assertEquals(LoginResult.Ok, c.login("key"))
        assertEquals("http://127.0.0.1:18899", requests.last().headers["Origin"])
        assertTrue("X-Cuntrol-CSRF" !in requests.last().headers)
    }

    @Test fun `pairing link sets the session from the redirect`() {
        val store = MemorySessionStore()
        val c = CuntrolClient(http, { ServerConfig("https://cuntrol.lol") }, store)
        responses += { _ -> HttpResponse(303, "", mapOf("Set-Cookie" to listOf("cuntrol=xyz; HttpOnly"), "Location" to listOf("/"))) }
        assertEquals(LoginResult.Ok, c.pair("https://cuntrol.lol/pair/nonce123"))
        assertEquals("https://cuntrol.lol/pair/nonce123", requests.last().url)
        assertEquals("xyz", store.session)
    }

    @Test fun `sync sends the etag and understands not modified`() {
        responses += status(304)
        assertEquals(SyncResult.Unchanged, client.sync("abc"))
        assertEquals("\"abc\"", requests.last().headers["If-None-Match"])
        responses += ok(JSONObject().put("etag", "e2").put("csrf", "c2").put("outbox", true)
            .put("cockpit", JSONObject().put("cards", org.json.JSONArray())).put("inbox", JSONObject().put("cards", org.json.JSONArray())))
        val fresh = client.sync("abc") as SyncResult.Fresh
        assertEquals("e2", fresh.data.etag)
        assertEquals("c2", secrets.csrf)
        assertTrue(fresh.data.outboxSupported)
    }

    @Test fun `older cockpit without the app api is read through its own endpoints`() {
        responses += status(404)
        responses += ok(JSONObject().put("csrf", "c3").put("cards", org.json.JSONArray()))
        responses += ok(JSONObject().put("cards", org.json.JSONArray()))
        val fresh = client.sync(null) as SyncResult.Fresh
        assertEquals(false, fresh.data.outboxSupported)
        assertEquals(listOf("/app/api/sync", "/api/snapshot", "/inbox/api/state"), requests.map { it.url.removePrefix("https://cuntrol.lol") })
    }

    @Test fun `push registers the installation id and reads the firebase project from the sync`() {
        responses += ok(JSONObject().put("ok", true))
        assertTrue(client.registerPush("cAbCdEfGhIjKlMnOpQrStU"))
        val body = JSONObject(requests.single().body!!)
        assertEquals("https://cuntrol.lol/app/api/push/register", requests.single().url)
        assertEquals("fcm", body.getString("kind"))
        assertEquals("cAbCdEfGhIjKlMnOpQrStU", body.getString("fid"))

        val push = JSONObject().put("available", true).put("kind", "fcm").put("firebase", JSONObject()
            .put("project_id", "p").put("sender_id", "1")
            .put("apps", JSONObject().put("lol.cuntrol.app", JSONObject().put("app_id", "1:1:android:a").put("api_key", "k"))))
        val data = SyncData(JSONObject().put("cockpit", JSONObject()).put("push", push))
        assertTrue(data.pushAvailable)
        val config = data.firebase("lol.cuntrol.app")!!
        assertEquals(FirebaseConfig("p", "1", "1:1:android:a", "k"), config)
        assertEquals(config, FirebaseConfig.decode(config.encode()))
        assertEquals(null, data.firebase("lol.cuntrol.app.debug"))
        assertEquals(false, SyncData(JSONObject().put("cockpit", JSONObject())).pushAvailable)
    }
}
