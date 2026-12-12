package lol.cuntrol.core

import org.junit.Test
import kotlin.test.assertEquals
import kotlin.test.assertNull

class LinksTest {
    @Test fun `own paths and the loopback cockpit open on cuntrol lol`() {
        assertEquals("https://cuntrol.lol/inbox/#a", Links.open("/inbox/#a"))
        assertEquals("https://cuntrol.lol/", Links.open("/"))
        assertEquals("https://cuntrol.lol/?view=inbox", Links.open("http://127.0.0.1:18882/?view=inbox"))
        assertEquals("https://cuntrol.lol", Links.open("http://localhost:18882"))
    }

    @Test fun `other links stay, unsafe ones are dropped`() {
        assertEquals("https://mail.google.com/x", Links.open("https://mail.google.com/x"))
        assertEquals("http://127.0.0.1:8765/", Links.open("http://127.0.0.1:8765/"))
        assertNull(Links.open("//evil.example/x"))
        assertNull(Links.open("javascript:alert(1)"))
        assertNull(Links.open("https://user@evil.example/"))
        assertNull(Links.open(""))
        assertNull(Links.open("relative/path"))
    }

    @Test fun `markdown links to the loopback cockpit and relative to an own source work`() {
        assertEquals("https://cuntrol.lol/inbox/", Markdown.safeHref("http://127.0.0.1:18882/inbox/", null))
        assertEquals("https://cuntrol.lol/x", Markdown.safeHref("x", "/"))
    }
}
