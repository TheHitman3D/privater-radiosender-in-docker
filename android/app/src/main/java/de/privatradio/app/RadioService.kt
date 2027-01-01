package de.privatradio.app

import android.app.PendingIntent
import android.content.Intent
import android.os.Bundle
import androidx.annotation.OptIn
import androidx.media3.common.MediaItem
import androidx.media3.common.MediaMetadata
import androidx.media3.common.util.UnstableApi
import androidx.media3.session.DefaultMediaNotificationProvider
import androidx.media3.session.LibraryResult
import androidx.media3.session.MediaLibraryService
import androidx.media3.session.MediaSession
import androidx.media3.session.MediaSession.MediaItemsWithStartPosition
import androidx.media3.session.SessionCommand
import androidx.media3.session.SessionError
import androidx.media3.session.SessionResult
import com.google.common.collect.ImmutableList
import com.google.common.util.concurrent.Futures
import com.google.common.util.concurrent.ListenableFuture

/** Läuft weiter, wenn die App zu ist. Hier verbinden sich Android Auto, Sperrbildschirm und Lenkradtasten. */
@OptIn(UnstableApi::class)
class RadioService : MediaLibraryService() {
    private lateinit var station: Station
    private lateinit var player: RadioPlayer
    private lateinit var session: MediaLibrarySession

    override fun onCreate() {
        super.onCreate()
        station = Station(this)
        player = RadioPlayer(this, station)
        val open = PendingIntent.getActivity(
            this, 0, Intent(this, MainActivity::class.java), PendingIntent.FLAG_IMMUTABLE,
        )
        session = MediaLibrarySession.Builder(this, player, Library()).setSessionActivity(open).build()
        setMediaNotificationProvider(
            DefaultMediaNotificationProvider.Builder(this).build().apply { setSmallIcon(R.drawable.ic_radio) }
        )
    }

    override fun onGetSession(controllerInfo: MediaSession.ControllerInfo) = session

    override fun onDestroy() {
        player.release()
        session.release()
        super.onDestroy()
    }

    /**
     * Was man im Auto durchblättern kann: eine Übersicht mit dem einen Sender. Android Auto zeigt auf der
     * obersten Ebene nur Ordner an, deshalb liegt er in einem.
     */
    private inner class Library : MediaLibrarySession.Callback {
        private val root = folder("root", getString(R.string.app_name))
        private val live = folder("live", getString(R.string.live))

        private fun folder(id: String, title: String) = MediaItem.Builder().setMediaId(id).setMediaMetadata(
            MediaMetadata.Builder().setTitle(title).setIsBrowsable(true).setIsPlayable(false)
                .setMediaType(MediaMetadata.MEDIA_TYPE_FOLDER_RADIO_STATIONS).build()
        ).build()

        /** Der Sender selbst, mit Namen statt mit dem laufenden Titel. */
        private fun radio(): MediaItem {
            val name = station.name.ifEmpty { getString(R.string.app_name) }
            return MediaItem.Builder().setMediaId(RadioPlayer.MEDIA_ID).setMediaMetadata(
                MediaMetadata.Builder().setTitle(name).setStation(name).setIsBrowsable(false).setIsPlayable(true)
                    .setMediaType(MediaMetadata.MEDIA_TYPE_RADIO_STATION)
                    .setArtworkData(
                        player.mediaMetadata.artworkData, MediaMetadata.PICTURE_TYPE_FRONT_COVER
                    ).build()
            ).build()
        }

        override fun onConnect(session: MediaSession, controller: MediaSession.ControllerInfo) =
            MediaSession.ConnectionResult.AcceptedResultBuilder(session, controller).apply {
                // Nur die App selbst darf melden, dass sich die Anmeldung geändert hat.
                if (controller.packageName == packageName) {
                    setAvailableSessionCommands(
                        MediaSession.ConnectionResult.DEFAULT_SESSION_AND_LIBRARY_COMMANDS.buildUpon()
                            .add(STATION_CHANGED).build()
                    )
                }
            }.build()

        override fun onCustomCommand(
            session: MediaSession, controller: MediaSession.ControllerInfo, command: SessionCommand, args: Bundle,
        ): ListenableFuture<SessionResult> {
            if (command != STATION_CHANGED) return Futures.immediateFuture(SessionResult(SessionError.ERROR_NOT_SUPPORTED))
            player.stationChanged()
            this@RadioService.session.notifyChildrenChanged(live.mediaId, 1, null)
            return Futures.immediateFuture(SessionResult(SessionResult.RESULT_SUCCESS))
        }

        override fun onGetLibraryRoot(
            session: MediaLibrarySession, browser: MediaSession.ControllerInfo, params: LibraryParams?,
        ) = Futures.immediateFuture(LibraryResult.ofItem(root, params))

        override fun onGetChildren(
            session: MediaLibrarySession, browser: MediaSession.ControllerInfo, parentId: String, page: Int,
            pageSize: Int, params: LibraryParams?,
        ): ListenableFuture<LibraryResult<ImmutableList<MediaItem>>> = Futures.immediateFuture(
            when {
                !station.signedIn -> LibraryResult.ofError(
                    SessionError(
                        SessionError.ERROR_SESSION_AUTHENTICATION_EXPIRED, getString(R.string.error_not_signed_in)
                    )
                )
                parentId == root.mediaId -> LibraryResult.ofItemList(listOf(live), params)
                parentId == live.mediaId -> LibraryResult.ofItemList(listOf(radio()), params)
                else -> LibraryResult.ofError(SessionError.ERROR_BAD_VALUE)
            }
        )

        override fun onGetItem(
            session: MediaLibrarySession, browser: MediaSession.ControllerInfo, mediaId: String,
        ): ListenableFuture<LibraryResult<MediaItem>> = Futures.immediateFuture(
            when (mediaId) {
                root.mediaId -> LibraryResult.ofItem(root, null)
                live.mediaId -> LibraryResult.ofItem(live, null)
                RadioPlayer.MEDIA_ID -> LibraryResult.ofItem(radio(), null)
                else -> LibraryResult.ofError(SessionError.ERROR_BAD_VALUE)
            }
        )

        // Egal, was gewählt oder per Sprache gesucht wird: Es gibt nur den einen Sender.
        override fun onAddMediaItems(
            session: MediaSession, controller: MediaSession.ControllerInfo, items: List<MediaItem>,
        ): ListenableFuture<List<MediaItem>> = Futures.immediateFuture(listOf(radio()))

        override fun onPlaybackResumption(
            session: MediaSession, controller: MediaSession.ControllerInfo, isForPlayback: Boolean,
        ): ListenableFuture<MediaItemsWithStartPosition> =
            Futures.immediateFuture(MediaItemsWithStartPosition(listOf(radio()), 0, 0))
    }

    companion object {
        val STATION_CHANGED = SessionCommand("stationChanged", Bundle.EMPTY)
    }
}
