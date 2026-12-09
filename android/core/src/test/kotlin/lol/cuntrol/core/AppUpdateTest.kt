package lol.cuntrol.core

import org.json.JSONObject
import org.junit.Test
import kotlin.test.assertEquals
import kotlin.test.assertFalse
import kotlin.test.assertNull
import kotlin.test.assertTrue

class AppUpdateTest {
    private val bytes = "PK apk".toByteArray()
    private val sha = java.security.MessageDigest.getInstance("SHA-256").digest(bytes).joinToString("") { "%02x".format(it) }

    @Test fun syncCarriesThePublishedVersion() {
        val data = SyncData(JSONObject().put("app_update", JSONObject().put("version_code", 14).put("version_name", "1.11")
            .put("size", bytes.size).put("sha256", sha)))
        assertEquals(AppUpdateInfo(14, "1.11", bytes.size.toLong(), sha), data.appUpdate)
        assertNull(SyncData(JSONObject()).appUpdate)
        assertNull(SyncData(JSONObject().put("app_update", JSONObject().put("version_code", 14).put("size", 3).put("sha256", "x"))).appUpdate)
    }

    @Test fun onlyTheExactBytesMatch() {
        val info = AppUpdateInfo(14, "1.11", bytes.size.toLong(), sha)
        assertTrue(info.matches(bytes))
        assertFalse(info.matches("PK apX".toByteArray()))
        assertFalse(info.matches(bytes + 0))
    }
}
