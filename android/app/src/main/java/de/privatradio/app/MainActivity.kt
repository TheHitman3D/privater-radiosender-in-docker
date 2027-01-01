package de.privatradio.app

import android.app.Activity
import android.app.AlertDialog
import android.content.ComponentName
import android.content.Intent
import android.graphics.BitmapFactory
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.provider.MediaStore
import android.text.Editable
import android.text.TextWatcher
import android.view.View
import android.view.WindowInsets
import android.view.inputmethod.InputMethodManager
import android.widget.Button
import android.widget.EditText
import android.widget.ImageButton
import android.widget.ImageView
import android.widget.ProgressBar
import android.widget.TextView
import android.widget.Toast
import androidx.annotation.OptIn
import androidx.media3.common.C
import androidx.media3.common.Player
import androidx.media3.common.util.UnstableApi
import androidx.media3.session.MediaController
import androidx.media3.session.SessionToken
import com.google.common.util.concurrent.ListenableFuture
import kotlin.concurrent.thread

/** Anmelden und einfache Bedienung am Telefon. Gespielt wird im RadioService. */
@OptIn(UnstableApi::class)
class MainActivity : Activity() {
    private lateinit var station: Station
    private var connection: ListenableFuture<MediaController>? = null
    private var controller: MediaController? = null
    private var playAtStart = false
    private var shownArtwork: ByteArray? = null
    private val ticker = Handler(Looper.getMainLooper())
    private val tick = object : Runnable {
        override fun run() {
            showPosition()
            ticker.postDelayed(this, 500)
        }
    }

    private val address by lazy { findViewById<EditText>(R.id.address) }
    private val name by lazy { findViewById<EditText>(R.id.name) }
    private val password by lazy { findViewById<EditText>(R.id.password) }
    private val submit by lazy { findViewById<Button>(R.id.submit) }

    override fun onCreate(state: Bundle?) {
        super.onCreate(state)
        setContentView(R.layout.main)
        station = Station(this)
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
            findViewById<View>(R.id.root).setOnApplyWindowInsetsListener { view, insets ->
                val bars = insets.getInsets(
                    WindowInsets.Type.systemBars() or WindowInsets.Type.displayCutout() or WindowInsets.Type.ime()
                )
                view.setPadding(bars.left, bars.top, bars.right, bars.bottom)
                WindowInsets.CONSUMED
            }
        }
        findViewById<View>(R.id.cover).clipToOutline = true // im Layout erst ab Android 12 möglich
        address.setText(station.address.orEmpty())
        address.addTextChangedListener(object : TextWatcher {
            override fun afterTextChanged(text: Editable) = showFields()
            override fun beforeTextChanged(s: CharSequence?, start: Int, count: Int, after: Int) {}
            override fun onTextChanged(s: CharSequence?, start: Int, before: Int, count: Int) {}
        })
        submit.setOnClickListener { enter() }
        password.setOnEditorActionListener { _, _, _ -> enter().let { true } }
        findViewById<View>(R.id.play).setOnClickListener { if (controller?.playWhenReady == true) controller?.pause() else play() }
        findViewById<View>(R.id.sign_out).setOnClickListener { confirmSignOut() }
        showScreen()
        if (state == null) follow(intent)
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        follow(intent)
    }

    override fun onStart() {
        super.onStart()
        val token = SessionToken(this, ComponentName(this, RadioService::class.java))
        val pending = MediaController.Builder(this, token).buildAsync()
        connection = pending
        pending.addListener({
            if (pending.isCancelled) return@addListener
            controller = pending.get().also {
                it.addListener(object : Player.Listener {
                    override fun onEvents(player: Player, events: Player.Events) = showState()
                })
            }
            showState()
            if (playAtStart) play()
        }, mainExecutor)
        ticker.post(tick)
    }

    override fun onStop() {
        ticker.removeCallbacks(tick)
        connection?.let(MediaController::releaseFuture)
        controller = null
        super.onStop()
    }

    private fun follow(intent: Intent) {
        when (intent.action) {
            MediaStore.INTENT_ACTION_MEDIA_PLAY_FROM_SEARCH -> play()
            Intent.ACTION_VIEW -> {
                val link = intent.data ?: return
                if (station.signedIn) {
                    Toast.makeText(this, R.string.already_connected, Toast.LENGTH_LONG).show()
                } else {
                    address.setText("${link.getQueryParameter("adresse")}/einladung#${link.getQueryParameter("token")}")
                }
            }
        }
    }

    // --- Anmelden ----------------------------------------------------------------------------

    private fun showFields() {
        val invited = Station.invitation(address.text.toString()) != null
        findViewById<View>(R.id.login).visibility = if (invited) View.GONE else View.VISIBLE
        submit.setText(if (invited) R.string.redeem else R.string.connect)
    }

    private fun showError(text: String?) = findViewById<TextView>(R.id.error).run {
        this.text = text
        visibility = if (text == null) View.GONE else View.VISIBLE
    }

    private fun enter() {
        val input = address.text.toString()
        val invitation = Station.invitation(input)
        val user = name.text.toString().trim()
        val secret = password.text.toString()
        if (invitation == null && (user.isEmpty() || secret.isEmpty())) {
            return showError(getString(R.string.error_login_needed))
        }
        showError(null)
        submit.isEnabled = false
        thread {
            val error = try {
                val found = station.find(invitation?.address ?: input)
                if (invitation != null) station.redeem(found, invitation.token) else station.signIn(found, user, secret)
                null
            } catch (e: StationError) {
                e.show(this)
            } catch (_: Exception) {
                getString(R.string.error_reach)
            }
            runOnUiThread {
                submit.isEnabled = true
                if (error == null) {
                    password.text = null
                    currentFocus?.clearFocus()
                    getSystemService(InputMethodManager::class.java).hideSoftInputFromWindow(submit.windowToken, 0)
                    stationChanged()
                } else {
                    showError(error)
                }
            }
        }
    }

    private fun confirmSignOut() {
        AlertDialog.Builder(this)
            .setMessage(R.string.sign_out_question)
            .setNegativeButton(R.string.cancel, null)
            .setPositiveButton(R.string.sign_out) { _, _ ->
                thread {
                    station.signOut()
                    runOnUiThread(::stationChanged)
                }
            }
            .show()
    }

    private fun stationChanged() {
        controller?.sendCustomCommand(RadioService.STATION_CHANGED, Bundle.EMPTY)
        address.setText(station.address.orEmpty())
        showState()
    }

    // --- Radio -------------------------------------------------------------------------------

    private fun play() {
        playAtStart = controller == null
        controller?.run {
            prepare()
            play()
        }
    }

    private fun showScreen() {
        findViewById<View>(R.id.connect).visibility = if (station.signedIn) View.GONE else View.VISIBLE
        findViewById<View>(R.id.radio).visibility = if (station.signedIn) View.VISIBLE else View.GONE
    }

    private fun showState() {
        showScreen()
        val player = controller ?: return
        val error = player.playerError?.message
        if (!station.signedIn) {
            if (error != null) showError(error)
            return
        }
        val on = player.playWhenReady
        val now = player.mediaMetadata
        findViewById<TextView>(R.id.station).text = now.station
        // Ausgeschaltet fragt die App nicht weiter nach. Der letzte Titel wäre dann bald falsch.
        findViewById<TextView>(R.id.title).text = if (on) now.title else getString(R.string.radio_off)
        findViewById<TextView>(R.id.artist).text = if (on) now.artist else null
        findViewById<TextView>(R.id.hint).text = when {
            error != null -> error
            !on -> getString(R.string.off)
            player.playbackState == Player.STATE_BUFFERING -> getString(R.string.tuning)
            else -> null
        }
        findViewById<ImageButton>(R.id.play).run {
            setImageResource(if (on) R.drawable.ic_stop else R.drawable.ic_play)
            contentDescription = getString(if (on) R.string.stop else R.string.play)
        }
        if (!now.artworkData.contentEquals(shownArtwork)) {
            shownArtwork = now.artworkData
            findViewById<ImageView>(R.id.cover).setImageBitmap(
                shownArtwork?.let { BitmapFactory.decodeByteArray(it, 0, it.size) }
            )
        }
        showPosition()
    }

    private fun showPosition() {
        val length = controller?.takeIf { it.playWhenReady }?.duration?.takeIf { it != C.TIME_UNSET && it > 0 }
        val position = controller?.currentPosition ?: 0
        findViewById<ProgressBar>(R.id.progress).run {
            progress = length?.let { (1000 * position / it).toInt() } ?: 0
            visibility = if (length == null) View.INVISIBLE else View.VISIBLE
        }
        findViewById<TextView>(R.id.position).text = length?.let { clock(position) }
        findViewById<TextView>(R.id.length).text = length?.let(::clock)
    }

    private fun clock(ms: Long) = "%d:%02d".format(ms / 60_000, ms / 1000 % 60)
}
