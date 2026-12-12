package lol.cuntrol.core

import org.json.JSONArray
import org.json.JSONObject
import org.junit.Test
import kotlin.test.assertEquals

class CardFilesTest {
    private fun card(vararg atts: JSONObject) = CockpitCard(JSONObject().put("id", "notify-x").put("title", "T")
        .put("attachments", JSONArray(atts.toList())))

    @Test fun picturesShowAndFilesOpen() {
        val png = JSONObject().put("type", "image").put("url", "/api/attachments/a?scope=private").put("alt", "Blatt")
        val webp = JSONObject().put("type", "file").put("url", "/api/attachments/b?scope=private").put("name", "x.webp")
            .put("mime", "image/webp").put("size", 2048)
        val pdf = JSONObject().put("type", "file").put("url", "/api/attachments/c?scope=private").put("name", "angebot.pdf")
            .put("mime", "application/pdf").put("size", 3L shl 20)
        val c = card(png, webp, pdf)
        assertEquals(listOf("/api/attachments/a?scope=private", "/api/attachments/b?scope=private"), imagesOf(c).map { it.url })
        assertEquals(listOf("x.webp" to "Bild", "angebot.pdf" to "PDF"), filesOf(c).map { it.name to it.kind })
        assertEquals("3,0 MB", filesOf(c)[1].sizeText)
        assertEquals(emptyList(), videosOf(c))
    }

    @Test fun videosPlayOnTheCard() {
        val mp4 = JSONObject().put("type", "video").put("url", "/api/attachments/v?scope=private").put("alt", "clip.mp4")
        val mov = JSONObject().put("type", "file").put("url", "/api/attachments/m?scope=private").put("name", "take.mov")
            .put("mime", "video/quicktime").put("size", 5L shl 20)
        val wav = JSONObject().put("type", "file").put("url", "/api/attachments/w?scope=private").put("name", "ton.wav")
            .put("mime", "audio/wav").put("size", 1024)
        val c = card(mp4, mov, wav)
        assertEquals(listOf("/api/attachments/v?scope=private", "/api/attachments/m?scope=private"), videosOf(c).map { it.url })
        assertEquals(listOf("Video", "Video"), videosOf(c).map { it.kind })
        assertEquals(emptyList(), imagesOf(c))
    }
}
