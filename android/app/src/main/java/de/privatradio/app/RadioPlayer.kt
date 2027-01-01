package de.privatradio.app

import android.content.Context
import android.os.Handler
import android.os.Looper
import android.os.SystemClock
import androidx.annotation.OptIn
import androidx.media3.common.AudioAttributes
import androidx.media3.common.C
import androidx.media3.common.MediaItem
import androidx.media3.common.MediaMetadata
import androidx.media3.common.PlaybackException
import androidx.media3.common.Player
import androidx.media3.common.SimpleBasePlayer
import androidx.media3.common.util.UnstableApi
import androidx.media3.datasource.DataSource
import androidx.media3.datasource.DataSpec
import androidx.media3.datasource.DefaultHttpDataSource
import androidx.media3.datasource.HttpDataSource
import androidx.media3.datasource.TransferListener
import androidx.media3.exoplayer.DefaultLoadControl
import androidx.media3.exoplayer.ExoPlayer
import androidx.media3.exoplayer.source.ProgressiveMediaSource
import androidx.media3.exoplayer.upstream.DefaultLoadErrorHandlingPolicy
import androidx.media3.exoplayer.upstream.LoadErrorHandlingPolicy
import com.google.common.util.concurrent.Futures
import com.google.common.util.concurrent.ListenableFuture
import java.util.concurrent.Executors
import kotlin.math.abs
import kotlin.math.min

/**
 * Der Sender als Player für Android: Nach außen gibt es immer genau einen Titel, nämlich den, der gerade
 * läuft, mit Bild, Länge und Position. Innen spielt ExoPlayer den endlosen Stream.
 *
 * Pause heißt beim Radio abschalten. Beim Einschalten geht es live weiter, nicht an der alten Stelle.
 */
@OptIn(UnstableApi::class)
class RadioPlayer(private val context: Context, private val station: Station) :
    SimpleBasePlayer(Looper.getMainLooper()) {

    /** Was angezeigt wird. `startedAt` zählt wie SystemClock.elapsedRealtime(). */
    private data class Show(
        val key: String, val metadata: MediaMetadata, val length: Long?, val startedAt: Long,
    ) {
        fun position(): Long {
            val elapsed = (SystemClock.elapsedRealtime() - startedAt).coerceAtLeast(0)
            return length?.let { min(elapsed, it) } ?: elapsed
        }
    }

    private val main = Handler(Looper.getMainLooper())
    private val worker = Executors.newSingleThreadExecutor()
    private val exo = ExoPlayer.Builder(context)
        .setAudioAttributes(
            AudioAttributes.Builder().setUsage(C.USAGE_MEDIA).setContentType(C.AUDIO_CONTENT_TYPE_MUSIC).build(), true
        )
        .setHandleAudioBecomingNoisy(true)
        .setWakeMode(C.WAKE_MODE_NETWORK)
        // Der Server schickt beim Verbinden vier Sekunden Vorrat. Nach einem Funkloch lieber etwas mehr sammeln.
        .setLoadControl(DefaultLoadControl.Builder().setBufferDurationsMs(30_000, 60_000, 1_500, 3_000).build())
        .build()

    private var wanted = false // eingeschaltet, auch wenn die Verbindung gerade fehlt
    private var used = false // seit dem Start schon einmal eingeschaltet
    private var failures = 0
    private var problem: PlaybackException? = null
    private var suspendedAt: Long? = null
    private var frozenAt = 0L // Position beim Abschalten
    private var show = blank()
    private val reconnect = Runnable { if (wanted) connect() }
    private val lookAgain = Runnable { look() }

    /** Zeitpunkt, zu dem der Server angefangen hat zu senden. Daraus ergibt sich der Verzug. */
    @Volatile private var openedAt: Long? = null

    private var picture: Pair<String, ByteArray?>? = null // nur im worker

    init {
        exo.addListener(object : Player.Listener {
            override fun onPlaybackStateChanged(state: Int) {
                if (state == Player.STATE_READY) {
                    failures = 0
                    look()
                }
                if (state == Player.STATE_ENDED && wanted) retry() // Server neu gestartet oder Gerät gesperrt
                invalidateState()
            }

            override fun onPlayerError(error: PlaybackException) {
                val status = (error.cause as? HttpDataSource.InvalidResponseCodeException)?.responseCode
                if (status == 401) signedOut() else if (wanted) retry()
                invalidateState()
            }

            override fun onPlayWhenReadyChanged(playWhenReady: Boolean, reason: Int) {
                // Kopfhörer abgezogen, oder eine andere App hat die Wiedergabe übernommen
                if (!playWhenReady && wanted) turnOff()
                invalidateState()
            }

            override fun onPlaybackSuppressionReasonChanged(reason: Int) {
                // Telefonat: Danach live weiter statt an der alten Stelle
                if (reason != Player.PLAYBACK_SUPPRESSION_REASON_NONE) {
                    suspendedAt = SystemClock.elapsedRealtime()
                } else {
                    val since = suspendedAt
                    suspendedAt = null
                    if (since != null && wanted && SystemClock.elapsedRealtime() - since > 5_000) connect()
                }
                invalidateState()
            }
        })
        look()
    }

    override fun getState(): State {
        val playing = wanted && exo.playbackState == Player.STATE_READY
        val current = MediaItemData.Builder(show.key)
            .setMediaItem(MediaItem.Builder().setMediaId(MEDIA_ID).setMediaMetadata(show.metadata).build())
            .setMediaMetadata(show.metadata)
            .setDurationUs(show.length?.let { it * 1000 } ?: C.TIME_UNSET)
            .setIsDynamic(true)
            .setIsSeekable(false)
            .build()
        return State.Builder()
            .setAvailableCommands(COMMANDS)
            .setPlaylist(listOf(current))
            .setPlayWhenReady(wanted, Player.PLAY_WHEN_READY_CHANGE_REASON_USER_REQUEST)
            .setPlaybackState(
                when {
                    problem != null || !used -> Player.STATE_IDLE
                    !wanted || playing -> Player.STATE_READY
                    else -> Player.STATE_BUFFERING
                }
            )
            .setPlayerError(problem)
            .setPlaybackSuppressionReason(
                if (wanted) exo.playbackSuppressionReason else Player.PLAYBACK_SUPPRESSION_REASON_NONE
            )
            .setAudioAttributes(exo.audioAttributes)
            .setContentPositionMs(if (wanted) PositionSupplier(show::position) else PositionSupplier { frozenAt })
            .build()
    }

    // --- Bedienung ---------------------------------------------------------------------------

    override fun handleSetPlayWhenReady(playWhenReady: Boolean): ListenableFuture<*> {
        if (playWhenReady) turnOn() else turnOff()
        return Futures.immediateVoidFuture()
    }

    // „Abspielen“ kommt als Auswahl, Vorbereiten und Start. Es gibt nur einen Sender, es zählt nur der Start.
    override fun handleSetMediaItems(items: List<MediaItem>, startIndex: Int, startPositionMs: Long) =
        Futures.immediateVoidFuture()

    override fun handlePrepare(): ListenableFuture<*> {
        if (station.signedIn) problem = null
        return Futures.immediateVoidFuture()
    }

    override fun handleStop(): ListenableFuture<*> {
        turnOff()
        used = false
        return Futures.immediateVoidFuture()
    }

    override fun handleRelease(): ListenableFuture<*> {
        wanted = false
        main.removeCallbacksAndMessages(null)
        worker.shutdownNow()
        exo.release()
        return Futures.immediateVoidFuture()
    }

    /** Nach dem Anmelden oder Abmelden in der App. */
    fun stationChanged() {
        turnOff()
        used = false
        problem = null
        show = blank()
        look()
        invalidateState()
    }

    private fun turnOn() {
        if (wanted) return
        used = true
        if (!station.signedIn) {
            problem = error(R.string.error_not_signed_in)
            return
        }
        wanted = true
        problem = null
        failures = 0
        connect()
    }

    private fun turnOff() {
        frozenAt = show.position()
        wanted = false
        suspendedAt = null
        main.removeCallbacks(reconnect)
        main.removeCallbacks(lookAgain)
        openedAt = null
        exo.stop()
    }

    private fun signedOut() {
        turnOff()
        station.forget()
        used = true
        problem = error(R.string.error_signed_out)
    }

    private fun error(text: Int) =
        PlaybackException(context.getString(text), null, PlaybackException.ERROR_CODE_AUTHENTICATION_EXPIRED)

    // --- Verbindung --------------------------------------------------------------------------

    private fun connect() {
        val address = station.address ?: return
        val http = DefaultHttpDataSource.Factory()
            .setUserAgent(Station.USER_AGENT)
            .setDefaultRequestProperties(mapOf("Cookie" to station.cookie.orEmpty()))
            .setConnectTimeoutMs(10_000)
            .setReadTimeoutMs(10_000)
            .setTransferListener(Opened())
        val source = ProgressiveMediaSource.Factory(http)
            .setLoadErrorHandlingPolicy(NoSilentRetry)
            .createMediaSource(MediaItem.fromUri("$address/stream.mp3"))
        openedAt = null
        exo.setMediaSource(source)
        exo.prepare()
        exo.playWhenReady = true
    }

    private fun retry() {
        main.removeCallbacks(reconnect)
        main.postDelayed(reconnect, min(15_000L, 500L shl min(failures++, 5)))
    }

    private inner class Opened : TransferListener {
        override fun onTransferInitializing(source: DataSource, dataSpec: DataSpec, isNetwork: Boolean) {}
        override fun onTransferStart(source: DataSource, dataSpec: DataSpec, isNetwork: Boolean) {
            openedAt = SystemClock.elapsedRealtime()
        }
        override fun onBytesTransferred(source: DataSource, dataSpec: DataSpec, isNetwork: Boolean, bytes: Int) {}
        override fun onTransferEnd(source: DataSource, dataSpec: DataSpec, isNetwork: Boolean) {}
    }

    /** ExoPlayer würde von vorn laden, ohne dass man es merkt. Neu verbunden wird deshalb nur in retry(). */
    private object NoSilentRetry : DefaultLoadErrorHandlingPolicy() {
        override fun getRetryDelayMsFor(info: LoadErrorHandlingPolicy.LoadErrorInfo) = C.TIME_UNSET
    }

    // --- Was läuft gerade? -------------------------------------------------------------------

    /** Sekunden zwischen Sender und Lautsprecher: Vorrat beim Verbinden plus alles, was seitdem stockte. */
    private fun delay(): Double? {
        val opened = openedAt ?: return null
        return SERVER_DELAY + (SystemClock.elapsedRealtime() - opened - exo.currentPosition) / 1000.0
    }

    /** Fragt nach dem laufenden Titel und danach regelmäßig wieder, solange das Radio an ist. */
    private fun look() {
        if (!station.signedIn || worker.isShutdown) return
        val delay = delay()
        worker.execute { ask(delay) }
    }

    private fun ask(delay: Double?) {
        val asked = SystemClock.elapsedRealtime()
        val next = try {
            station.now(delay).let { it to showOf(it, asked) }
        } catch (_: SignedOut) {
            main.post {
                signedOut()
                invalidateState()
            }
            return
        } catch (_: Exception) {
            null // kein Netz; der letzte Stand bleibt stehen
        }
        main.post {
            if (!station.signedIn) return@post
            if (next != null) {
                // Kleine Abweichungen nicht übernehmen, sonst ruckelt die Zeitanzeige.
                val (_, new) = next
                val drift = abs(new.startedAt - show.startedAt)
                if (new.key != show.key || new.metadata != show.metadata || drift > 1_500) {
                    show = new
                    if (!wanted) frozenAt = new.position()
                    invalidateState()
                }
            }
            if (wanted) {
                // Kurz nach dem Ende des Titels nachsehen, sonst alle fünf Sekunden
                val rest = show.length?.let { it - show.position() + 300 } ?: LOOK_EVERY
                main.removeCallbacks(lookAgain)
                main.postDelayed(lookAgain, rest.coerceIn(700, LOOK_EVERY))
            }
        }
    }

    private fun showOf(now: Now, asked: Long): Show {
        val spot = now.overlay ?: now.track?.takeIf { it.kind != "music" }
        val track = now.track
        val title = when {
            spot != null -> context.getString(if (spot.kind == "ad") R.string.ad else R.string.jingle)
            else -> track?.title ?: context.getString(R.string.silence)
        }
        val artist = spot?.title ?: track?.artist.orEmpty()
        val metadata = metadata(title, artist, now.station)
            .setArtworkData(pictureFor(track?.takeIf { it.kind == "music" }, now.design), MediaMetadata.PICTURE_TYPE_FRONT_COVER)
            .build()
        val started = asked - (now.position * 1000).toLong()
        return Show("${track?.id}", metadata, track?.let { (it.length * 1000).toLong() }, started)
    }

    /** Das Bild zum Lied, sonst das vom Design. Das letzte bleibt im Speicher, statt es ständig neu zu laden. */
    private fun pictureFor(track: Track?, design: String): ByteArray? {
        val key = "${track?.id}/$design"
        picture?.takeIf { it.first == key }?.let { return it.second }
        val bytes = track?.let { station.picture("/api/tracks/${it.id}/cover") }
            ?: station.picture("/static/designs/$design/cover.png")
        if (bytes != null) picture = key to bytes
        return bytes
    }

    private fun blank() = Show(
        "", metadata(station.name.ifEmpty { context.getString(R.string.app_name) }, "", station.name).build(), null,
        SystemClock.elapsedRealtime(),
    )

    private fun metadata(title: String, artist: String, name: String) = MediaMetadata.Builder()
        .setTitle(title).setArtist(artist).setAlbumTitle(name).setStation(name)
        .setMediaType(MediaMetadata.MEDIA_TYPE_RADIO_STATION).setIsPlayable(true).setIsBrowsable(false)

    companion object {
        const val MEDIA_ID = "radio"

        /** LISTENER_DELAY aus app/engine.py: Vorlauf des Mischers plus Vorrat beim Verbinden. */
        private const val SERVER_DELAY = 5.0
        private const val LOOK_EVERY = 5_000L

        private val COMMANDS = Player.Commands.Builder().addAll(
            Player.COMMAND_PLAY_PAUSE, Player.COMMAND_PREPARE, Player.COMMAND_STOP, Player.COMMAND_RELEASE,
            Player.COMMAND_SET_MEDIA_ITEM, Player.COMMAND_GET_CURRENT_MEDIA_ITEM, Player.COMMAND_GET_TIMELINE,
            Player.COMMAND_GET_METADATA, Player.COMMAND_GET_AUDIO_ATTRIBUTES,
        ).build()
    }
}
