package de.privatradio.app

import com.sun.net.httpserver.HttpExchange
import com.sun.net.httpserver.HttpServer
import org.json.JSONObject
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import java.net.InetSocketAddress

@RunWith(RobolectricTestRunner::class)
class StationTest {
    private val station = Station(RuntimeEnvironment.getApplication())
    private val server = HttpServer.create(InetSocketAddress("127.0.0.1", 0), 0)
    private val address get() = "http://127.0.0.1:${server.address.port}"
    private val requests = mutableListOf<Pair<String, String>>()
    private var locked = false

    @Before
    fun start() {
        server.createContext("/") { exchange ->
            requests += exchange.requestURI.toString() to exchange.requestBody.readBytes().decodeToString()
            val known = exchange.requestHeaders.getFirst("Cookie") == "radio_session=geheim" && !locked
            when (exchange.requestURI.path) {
                "/api/station" -> exchange.answer(200, """{"name": "Hitman FM"}""")
                "/api/login" -> if ("richtig" in requests.last().second) exchange.welcome(200) else
                    exchange.answer(401, """{"detail": "Name oder Passwort stimmt nicht."}""")
                "/api/login/link" -> if ("gut" in requests.last().second) exchange.welcome(204) else
                    exchange.answer(410, """{"detail": "Dieser Link ist abgelaufen."}""")
                "/api/now" -> if (known) exchange.answer(200, NOW) else exchange.answer(401, "{}")
                "/weiter" -> exchange.apply { responseHeaders["Location"] = "/api/station" }.answer(302, "")
                else -> exchange.answer(404, """{"detail": "Kein Bild"}""")
            }
        }
        server.start()
    }

    @After
    fun stop() = server.stop(0)

    private fun HttpExchange.answer(status: Int, body: String) {
        sendResponseHeaders(status, if (status == 204) -1 else body.toByteArray().size.toLong())
        if (status != 204) responseBody.write(body.toByteArray())
        close()
    }

    private fun HttpExchange.welcome(status: Int) {
        responseHeaders["Set-Cookie"] = "radio_session=geheim; HttpOnly; Max-Age=34560000; Path=/; SameSite=lax"
        answer(status, """{"role": "listener"}""")
    }

    @Test
    fun `reads invitation links`() {
        assertEquals(Invitation("https://radio.example.de", "aB-_9"), Station.invitation(" https://radio.example.de/einladung#aB-_9 "))
        assertEquals("http://10.0.0.5:8080", Station.invitation("http://10.0.0.5:8080/einladung#x")?.address)
        for (bad in listOf("radio.example.de", "https://radio.example.de/", "https://radio.example.de/einladung", "ftp://x/einladung#x")) {
            assertNull(bad, Station.invitation(bad))
        }
    }

    @Test
    fun `understands what people type`() {
        for (input in listOf("radio.example.de", "https://Radio.Example.de/", " radio.example.de/admin#/musik ")) {
            assertEquals("radio.example.de", Station.hostOf(input))
        }
        assertEquals("192.168.1.5:8080", Station.hostOf("http://192.168.1.5:8080"))
        for (bad in listOf("", "mein radio", "https://", "name@host", "a b.de")) assertNull(bad, Station.hostOf(bad))
    }

    @Test
    fun `knows the home network`() {
        for (host in listOf("192.168.1.5:8080", "10.0.0.1", "172.16.0.9", "localhost", "nas", "radio.fritz.box", "radio.home.arpa:443")) {
            assertTrue(host, Station.isLocal(host))
        }
        for (host in listOf("radio.example.de", "172.32.0.1", "8.8.8.8", "192.168.1.5.example.de", "10.example.de")) {
            assertFalse(host, Station.isLocal(host))
        }
    }

    @Test
    fun `signs in with a password and never stores it`() {
        val found = station.find("127.0.0.1:${server.address.port}")
        assertEquals(address, found)
        val error = assertThrows(StationError::class.java) { station.signIn(found, "anna", "falsch") }
        assertEquals("Name oder Passwort stimmt nicht.", error.message)
        assertFalse(station.signedIn)

        station.signIn(found, "anna", "richtig")
        assertTrue(station.signedIn)
        assertEquals("radio_session=geheim", station.cookie)
        assertEquals(Station.phone(), JSONObject(requests.last().second).getString("app"))
        val stored = RuntimeEnvironment.getApplication().getSharedPreferences("station", 0).all
        assertEquals(setOf("address", "cookie"), stored.keys)
    }

    @Test
    fun `redeems an invitation once`() {
        val error = assertThrows(StationError::class.java) { station.redeem(address, "alt") }
        assertEquals("Dieser Link ist abgelaufen.", error.message)
        station.redeem(address, "gut")
        assertTrue(station.signedIn)
    }

    @Test
    fun `reads what is playing`() {
        station.signIn(address, "anna", "richtig")
        val now = station.now(7.25)
        assertEquals("/api/now?delay=7.25", requests.last().first)
        assertEquals(Track(8, "music", "Hafen bei Nacht", "Nordlicht Trio", 63.5), now.track)
        assertEquals("ad", now.overlay?.kind)
        assertEquals("Hitman FM", station.name)
        assertNull(station.picture("/api/tracks/8/cover"))
    }

    @Test
    fun `notices when the phone was locked out`() {
        station.signIn(address, "anna", "richtig")
        locked = true
        assertThrows(SignedOut::class.java) { station.now(null) }
        station.forget()
        assertFalse(station.signedIn)
        assertEquals(address, station.address) // als Vorschlag für die nächste Anmeldung
    }

    @Test
    fun `does not follow redirects with the key`() {
        station.signIn(address, "anna", "richtig")
        assertNull(station.picture("/weiter"))
        assertEquals("/weiter", requests.last().first)
    }

    private companion object {
        const val NOW = """{"name": "Hitman FM", "tagline": "", "design": "auge", "position": 12.5, "recent": [],
            "track": {"id": 8, "kind": "music", "title": "Hafen bei Nacht", "artist": "Nordlicht Trio", "length": 63.5},
            "overlay": {"id": 3, "kind": "ad", "title": "Spot", "artist": "", "length": 5}}"""
    }
}
