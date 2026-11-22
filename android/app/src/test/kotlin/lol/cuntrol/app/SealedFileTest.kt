package lol.cuntrol.app

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Test
import java.io.File
import java.nio.file.Files
import kotlin.random.Random

/** The card cache must survive live-sized syncs (3–4 MB) and never be left half written. */
class SealedFileTest {
    private val dir: File = Files.createTempDirectory("cache").toFile()
    private val key = Random(7).nextBytes(32)

    @Test fun `five megabytes round trip through the encrypted file`() {
        val payload = buildString { while (length < 5_000_000) append("{\"id\":\"card-${length}\",\"title\":\"Ä ✓ ${length}\"},") }
        val cache = SealedFile(File(dir, "sync.bin")) { SoftwareSealer(key) }
        cache.write(payload)
        assertEquals(payload, cache.read())
        val raw = File(dir, "sync.bin").readBytes()
        assertFalse(String(raw, Charsets.ISO_8859_1).contains("card-1"))
        assertFalse(File(dir, "sync.bin.part").exists())
    }

    @Test fun `a wrong key or a damaged file reads as no cache instead of crashing`() {
        val cache = SealedFile(File(dir, "sync.bin")) { SoftwareSealer(key) }
        cache.write("{\"a\":1}")
        assertNull(SealedFile(File(dir, "sync.bin")) { SoftwareSealer(Random(8).nextBytes(32)) }.read())
        File(dir, "sync.bin").writeBytes(ByteArray(40))
        assertNull(cache.read())
        cache.delete()
        assertNull(cache.read())
    }
}
