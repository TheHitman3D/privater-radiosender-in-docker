package de.privatradio.app

import android.content.ComponentName
import android.media.MediaMetadata
import android.media.browse.MediaBrowser
import android.media.session.MediaController
import android.media.session.PlaybackState
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import java.util.concurrent.CompletableFuture
import java.util.concurrent.TimeUnit

/**
 * Bedient das Radio über dieselbe Schnittstelle wie Android Auto. Braucht ein laufendes Radio, siehe README.
 */
@RunWith(AndroidJUnit4::class)
class AndroidAutoTest {
    private val instrumentation = InstrumentationRegistry.getInstrumentation()
    private val context = instrumentation.targetContext
    private val arguments = InstrumentationRegistry.getArguments()
    private lateinit var browser: MediaBrowser

    @Before
    fun connect() {
        val station = Station(context)
        station.signIn(station.find(arguments.getString("radio")!!), arguments.getString("name")!!, arguments.getString("password")!!)
        val connected = CompletableFuture<Unit>()
        instrumentation.runOnMainSync {
            browser = MediaBrowser(
                context, ComponentName(context, RadioService::class.java),
                object : MediaBrowser.ConnectionCallback() {
                    override fun onConnected() { connected.complete(Unit) }
                    override fun onConnectionFailed() { connected.completeExceptionally(AssertionError("abgelehnt")) }
                }, null,
            )
            browser.connect()
        }
        connected.get(60, TimeUnit.SECONDS)
    }

    @After
    fun disconnect() {
        instrumentation.runOnMainSync(browser::disconnect)
        Station(context).signOut()
    }

    private fun children(parent: String): List<MediaBrowser.MediaItem> {
        val loaded = CompletableFuture<List<MediaBrowser.MediaItem>>()
        instrumentation.runOnMainSync {
            browser.subscribe(parent, object : MediaBrowser.SubscriptionCallback() {
                override fun onChildrenLoaded(id: String, items: MutableList<MediaBrowser.MediaItem>) { loaded.complete(items) }
                override fun onError(id: String) { loaded.completeExceptionally(AssertionError("Fehler bei $id")) }
            })
        }
        return loaded.get(60, TimeUnit.SECONDS)
    }

    private fun waitFor(what: String, seconds: Int = 60, check: () -> Boolean) {
        repeat(seconds * 4) {
            if (check()) return
            Thread.sleep(250)
        }
        throw AssertionError(what)
    }

    @Test
    fun browsePlayAndShowTheSong() {
        val folder = children(browser.root).single()
        assertTrue(folder.isBrowsable)
        val radio = children(folder.mediaId!!).single()
        assertTrue(radio.isPlayable)
        assertFalse(radio.description.title.isNullOrEmpty())

        val controller = MediaController(context, browser.sessionToken)
        controller.transportControls.playFromMediaId(radio.mediaId, null)
        waitFor("spielt nicht: ${controller.playbackState}") { controller.playbackState?.state == PlaybackState.STATE_PLAYING }
        waitFor("kein Titel, Bild oder keine Länge") {
            controller.metadata?.run {
                !getString(MediaMetadata.METADATA_KEY_TITLE).isNullOrEmpty() &&
                    getLong(MediaMetadata.METADATA_KEY_DURATION) > 0 &&
                    description.iconBitmap != null
            } == true
        }
        assertNotNull(controller.sessionActivity)
        assertEquals(0L, controller.playbackState!!.actions and PlaybackState.ACTION_SEEK_TO)

        controller.transportControls.pause()
        waitFor("geht nicht aus") { controller.playbackState?.state == PlaybackState.STATE_PAUSED }
        controller.transportControls.playFromSearch("mein Radio", null)
        waitFor("Sprachsuche startet nicht") { controller.playbackState?.state == PlaybackState.STATE_PLAYING }
        controller.transportControls.stop()
    }
}
