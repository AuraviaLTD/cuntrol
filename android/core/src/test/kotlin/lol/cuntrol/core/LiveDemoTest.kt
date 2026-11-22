package lol.cuntrol.core

import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assume.assumeTrue
import org.junit.Test
import java.io.File
import kotlin.test.assertEquals
import kotlin.test.assertTrue

/**
 * The airplane test against a real cockpit: a demo Cuntrol with the app module,
 * fictional records and a stub decision page that logs every call. It runs only when
 * CUNTROL_E2E_URL and CUNTROL_E2E_DIR point at such a demo (never at the live cockpit):
 *
 *   CUNTROL_E2E_URL=http://127.0.0.1:18899 CUNTROL_E2E_DIR=/path/to/demo ./gradlew :core:test
 *
 * "Offline" is a base URL whose port is closed: the request fails before it leaves,
 * exactly like airplane mode. The app uses the same client and outbox code.
 */
class LiveDemoTest {
    private val url = System.getenv("CUNTROL_E2E_URL")
    private val dir = System.getenv("CUNTROL_E2E_DIR")?.let(::File)
    private val run = System.nanoTime().toString(36)

    private fun writeAtomic(target: File, json: JSONObject) {
        val tmp = File(target.parentFile, "." + target.name + ".part")
        tmp.writeText(json.toString())
        assertTrue(tmp.renameTo(target))
    }

    private fun phantasia(case: Int, token: String) = JSONObject()
        .put("id", "phantasia:$case:e2e$run").put("kind", "Execution").put("title", "E2E-Frage $case").put("project", "NEBULITE Support")
        .put("visibility", "private").put("status", "Waiting").put("needs_owner", true)
        .put("inbox", JSONObject().put("type", "phantasia").put("case", case).put("token", token).put("customer", "E2E")
            .put("question", "Testfrage $case?").put("options", JSONArray(listOf("Ja", "Nein"))).put("asked_at", "2026-11-22T02:00:00Z"))

    private fun cockpit(id: String, next: String, choices: List<String> = emptyList()) = JSONObject()
        .put("id", id).put("title", "E2E $id").put("project", "E2E").put("kind", "Execution").put("status", "Waiting")
        .put("outcome", "Test").put("next", next).put("needs_owner", true).put("choices", JSONArray(choices))
        .put("thread_id", "e2e-thread").put("visibility", "team").put("team_safe", true).put("verified_at", "2026-11-22T02:00:00Z")

    private fun fetched(): List<String> = File(dir, "fetched.log").let { if (it.exists()) it.readLines() else emptyList() }

    @Test fun `answers given offline arrive exactly once, changed questions become conflicts`() {
        assumeTrue("set CUNTROL_E2E_URL and CUNTROL_E2E_DIR to a demo cockpit", url != null && dir != null)
        val inbox = File(dir, "inbox")
        val records = File(dir, "records")
        val supportA = File(inbox, "e2e-a-$run.json").also { writeAtomic(it, phantasia(951, "tok-a1")) }
        val supportB = File(inbox, "e2e-b-$run.json").also { writeAtomic(it, phantasia(952, "tok-b1")) }
        val replyCard = File(records, "e2e-r-$run.json").also { writeAtomic(it, cockpit("task:e2e-r-$run", "Freigeben?")) }
        val choiceCard = File(records, "e2e-c-$run.json").also { writeAtomic(it, cockpit("task:e2e-c-$run", "Farbe?", listOf("Salbei", "Weiß"))) }
        Thread.sleep(2500) // the cockpit imports source files once a second

        var base = url!!
        val session = MemorySessionStore()
        val client = CuntrolClient(OkHttpHttp(), { ServerConfig(base, ServerConfig.originOf(url)) }, session)
        assertEquals(LoginResult.Ok, client.login(File(dir, "state/access-token").readText().trim()))
        val data = (client.sync(null) as SyncResult.Fresh).data
        assertTrue(data.outboxSupported)
        val outbox = Outbox(MemoryOutboxStore())
        val before = fetched().size

        // ---- on the plane: four answers, nothing reachable
        base = "http://127.0.0.1:9"
        val a = outbox.inboxAnswer(data.inboxCard("phantasia:951:e2e$run")!!, option = 1)
        val b = outbox.inboxAnswer(data.inboxCard("phantasia:952:e2e$run")!!, option = 0)
        val r = outbox.reply(data.card("task:e2e-r-$run")!!, "Freigegeben")
        val c = outbox.reply(data.card("task:e2e-c-$run")!!, "Salbei")
        assertTrue(outbox.drain(client).offline)
        assertTrue(outbox.all().all { it.state == OpState.QUEUED })
        assertEquals(before, fetched().size)

        // ---- meanwhile at home: Phantasia asks a follow-up on B, and card R gets a new next step
        writeAtomic(supportB, phantasia(952, "tok-b2"))
        writeAtomic(replyCard, cockpit("task:e2e-r-$run", "Neue Frage: lieber später?"))
        Thread.sleep(2500)

        // ---- landing
        base = url
        outbox.drain(client)
        outbox.drain(client)
        val got = outbox.all().associateBy { it.opId }
        assertEquals(OpState.DONE, got[a.opId]!!.state, got[a.opId]!!.message)
        assertEquals("saved", got[a.opId]!!.result)
        assertEquals(OpState.CONFLICT, got[b.opId]!!.state, "the follow-up must not receive the earlier answer")
        assertEquals(OpState.CONFLICT, got[r.opId]!!.state, "a changed card must not receive the earlier answer")
        assertEquals(OpState.DONE, got[c.opId]!!.state, got[c.opId]!!.message)
        assertEquals(before + 1, fetched().size, "exactly one call to the decision page")
        assertTrue(fetched().last().contains("t=tok-a1") && fetched().last().contains("a=1"))

        // ---- a lost response: asking again changes nothing
        assertEquals("done", (client.submit(got[a.opId]!!) as Outcome.Server).state)
        assertEquals("done", (client.status(got[a.opId]!!) as Outcome.Server).state)
        assertEquals(before + 1, fetched().size)

        // ---- the follow-up can be answered on its own
        val fresh = (client.sync(null) as SyncResult.Fresh).data
        val followUp = fresh.inboxCard("phantasia:952:e2e$run")!!
        assertTrue(followUp.isOpen)
        val b2 = outbox.inboxAnswer(followUp, option = 1)
        outbox.drain(client)
        assertEquals(OpState.DONE, outbox.all().first { it.opId == b2.opId }.state)
        assertEquals(before + 2, fetched().size)
        assertTrue(fetched().last().contains("t=tok-b2"))

        supportA.delete(); supportB.delete(); replyCard.delete(); choiceCard.delete()
    }
}
