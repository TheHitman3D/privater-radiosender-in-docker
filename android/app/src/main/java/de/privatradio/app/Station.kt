package de.privatradio.app

import android.content.Context
import android.os.Build
import androidx.annotation.StringRes
import androidx.core.content.edit
import androidx.core.net.toUri
import org.json.JSONException
import org.json.JSONObject
import java.io.IOException
import java.net.HttpURLConnection
import java.net.URL

/** Fehler mit einem Satz, den man anzeigen kann: vom Server oder aus den Texten der App. */
class StationError(@param:StringRes val text: Int, message: String? = null) : Exception(message) {
    fun show(context: Context): String = message ?: context.getString(text)
}

/** Der Server kennt dieses Telefon nicht mehr: gesperrt, abgelaufen oder Passwort geändert. */
class SignedOut : Exception()

data class Invitation(val address: String, val token: String)

data class Track(val id: Int, val kind: String, val title: String, val artist: String, val length: Double)

data class Now(val station: String, val design: String, val track: Track?, val overlay: Track?, val position: Double)

/**
 * Adresse und Anmeldung des Radios. Beides liegt nur im privaten Speicher der App. Die Anmeldung ist ein
 * Schlüssel für genau dieses Telefon, das Passwort selbst wird nicht gespeichert.
 *
 * Alle Aufrufe gehen ins Netz und dürfen nicht im Haupt-Thread laufen.
 */
class Station(context: Context) {
    private val prefs = context.getSharedPreferences("station", Context.MODE_PRIVATE)

    val address get() = prefs.getString("address", null)
    val cookie get() = prefs.getString("cookie", null)
    val name get() = prefs.getString("name", null) ?: ""
    val signedIn get() = address != null && cookie != null

    /** Prüft, ob dort ein Radio antwortet, und liefert die vollständige Adresse. */
    fun find(input: String): String {
        val host = hostOf(input) ?: throw StationError(R.string.error_address)
        val local = isLocal(host)
        // Im Heimnetz gibt es oft kein HTTPS. Überall sonst wäre die Anmeldung für andere lesbar.
        for (scheme in if (local) listOf("https", "http") else listOf("https")) {
            val address = "$scheme://$host"
            try {
                JSONObject(call(address, "GET", "/api/station").text()).getString("name")
                return address
            } catch (_: IOException) {
            } catch (_: JSONException) {
            } catch (_: StationError) {
            }
        }
        val plain = !local && runCatching { call("http://$host", "GET", "/api/station").close() }.isSuccess
        throw StationError(if (plain) R.string.error_https else R.string.error_reach)
    }

    fun redeem(address: String, token: String) =
        enter(address, "/api/login/link", JSONObject().put("token", token))

    fun signIn(address: String, name: String, password: String) =
        enter(address, "/api/login", JSONObject().put("name", name).put("password", password))

    private fun enter(address: String, path: String, body: JSONObject) {
        val response = call(address, "POST", path, body.put("app", phone()))
        val cookie = response.headerFields.entries
            .firstOrNull { it.key.equals("Set-Cookie", ignoreCase = true) }
            ?.value?.firstOrNull()?.substringBefore(';')
        response.close()
        prefs.edit(commit = true) {
            putString("address", address)
            putString("cookie", cookie ?: throw StationError(R.string.error_server))
        }
    }

    /** Was gerade zu hören ist, wenn die Wiedergabe `delay` Sekunden hinter dem Sender liegt. */
    fun now(delay: Double?): Now {
        val query = delay?.let { "?delay=${it.coerceIn(0.0, 120.0)}" } ?: ""
        val json = JSONObject(call(address!!, "GET", "/api/now$query", cookie = cookie).text())
        prefs.edit { putString("name", json.getString("name")) }
        return Now(
            json.getString("name"), json.getString("design"),
            json.optJSONObject("track")?.let(::track), json.optJSONObject("overlay")?.let(::track),
            json.getDouble("position"),
        )
    }

    private fun track(json: JSONObject) = Track(
        json.getInt("id"), json.getString("kind"), json.getString("title"), json.getString("artist"),
        json.getDouble("length"),
    )

    /** Ein Bild vom Server, oder null, wenn es keines gibt oder die Verbindung zu schlecht ist. */
    fun picture(path: String): ByteArray? = try {
        call(address!!, "GET", path, cookie = cookie).use { it.inputStream.readBytes() }
    } catch (_: IOException) {
        null
    } catch (_: StationError) {
        null
    }

    fun signOut() {
        val cookie = cookie
        forget()
        runCatching { call(address!!, "POST", "/api/logout", cookie = cookie).close() }
    }

    /** Die Adresse bleibt als Vorschlag für die nächste Anmeldung stehen. */
    fun forget() = prefs.edit(commit = true) { remove("cookie").remove("name") }

    private fun call(
        address: String, method: String, path: String, body: JSONObject? = null, cookie: String? = null,
    ): HttpURLConnection {
        val connection = URL(address + path).openConnection() as HttpURLConnection
        connection.requestMethod = method
        connection.connectTimeout = 8000
        connection.readTimeout = 8000
        connection.instanceFollowRedirects = false // der Schlüssel geht nur an diese eine Adresse
        connection.setRequestProperty("User-Agent", USER_AGENT)
        cookie?.let { connection.setRequestProperty("Cookie", it) }
        if (body != null) {
            connection.doOutput = true
            connection.setRequestProperty("Content-Type", "application/json")
            connection.outputStream.use { it.write(body.toString().toByteArray()) }
        }
        val status = connection.responseCode
        if (status in 200..299) return connection
        val text = connection.errorStream?.use { it.readBytes().decodeToString() }.orEmpty()
        connection.disconnect()
        if (status == 401 && cookie != null) throw SignedOut()
        val detail = runCatching { JSONObject(text).get("detail") as? String }.getOrNull()
        throw StationError(R.string.error_server, detail)
    }

    companion object {
        const val USER_AGENT = "Privatradio-App"

        /** Ein Einladungslink wie https://radio.example.de/einladung#… */
        fun invitation(input: String): Invitation? {
            val link = input.trim().toUri()
            val token = link.fragment
            if (link.scheme != "https" && link.scheme != "http") return null
            if (link.path != "/einladung" || token.isNullOrEmpty()) return null
            return Invitation("${link.scheme}://${link.encodedAuthority}", token)
        }

        /** Host und Port aus dem, was jemand eintippt: mit oder ohne https://, mit oder ohne Pfad. */
        fun hostOf(input: String): String? {
            val text = input.trim().substringAfter("://").substringBefore('/').substringBefore('#').lowercase()
            return text.takeIf { Regex("""[a-z0-9]([a-z0-9.-]*[a-z0-9])?(:\d{1,5})?""").matches(it) }
        }

        fun isLocal(host: String): Boolean {
            val name = host.substringBefore(':')
            val numbers = name.split('.').map { it.toIntOrNull() ?: -1 }
            if (numbers.size == 4 && numbers.all { it in 0..255 }) {
                val (a, b) = numbers
                return a == 10 || a == 127 || (a == 192 && b == 168) || (a == 172 && b in 16..31)
            }
            return '.' !in name || listOf(".local", ".lan", ".fritz.box", ".home.arpa", ".internal").any(name::endsWith)
        }

        /** Steht so in der Verwaltung unter „Zugänge“. */
        fun phone(): String {
            val model = Build.MODEL.orEmpty()
            val maker = Build.MANUFACTURER.orEmpty().replaceFirstChar(Char::uppercase)
            return (if (model.startsWith(maker, ignoreCase = true)) model else "$maker $model").trim().take(60)
                .ifEmpty { "Android" }
        }
    }
}

private fun HttpURLConnection.text(): String = use { it.inputStream.readBytes().decodeToString() }

private fun HttpURLConnection.close() = use { runCatching { it.inputStream.readBytes() } }

private inline fun <T> HttpURLConnection.use(block: (HttpURLConnection) -> T): T = try {
    block(this)
} finally {
    disconnect()
}
