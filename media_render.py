#!/usr/bin/env python3

import logging
import sys
from contextlib import contextmanager

import Ice
from Ice import identityToString as id2str

from gst_player import GstPlayer

Ice.loadSlice('-I{} spotifice_v1.ice'.format(Ice.getSliceDir()))
import Spotifice  # type: ignore # noqa: E402

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("MediaRender")


class MediaRenderI(Spotifice.MediaRender):
    def __init__(self, player):
        self.player = player
        self.server: Spotifice.MediaServerPrx = None
        self.current_track: Spotifice.TrackInfo | None = None

        # Estado de la playlist en el render
        self.current_playlist: Spotifice.Playlist | None = None
        self.playlist_index: int = 0  # indice para ver el track de una playlist

        # Modo repeat
        self.repeat: bool = False

    def ensure_player_stopped(self):
        if self.player.is_playing():
            raise Spotifice.PlayerError(reason="Already playing")

    def ensure_server_bound(self):
        if not self.server:
            raise Spotifice.BadReference(reason="No MediaServer bound")
    
    def get_playback_state_enum(self) -> Spotifice.PlaybackState:
        """
        Traduce el estado del GstPlayer (string) al enum PlaybackState del Slice.
        """
        state_str = self.player.get_state()  # 'STOP', 'PLAYING', 'PAUSED'
        if state_str == "PLAYING":
            return Spotifice.PlaybackState.PLAYING
        if state_str == "PAUSED":
            return Spotifice.PlaybackState.PAUSED
        # Cualquier otro estado lo consideramos STOPPED
        return Spotifice.PlaybackState.STOPPED

    # --- RenderConnectivity ---

    def bind_media_server(self, media_server, current=None):
        try:
            proxy = media_server.ice_timeout(500)
            proxy.ice_ping()
        except Ice.ConnectionRefusedException as e:
            raise Spotifice.BadReference(reason=f"MediaServer not reachable: {e}")

        self.server = media_server
        logger.info(f"Bound to MediaServer '{id2str(media_server.ice_getIdentity())}'")

    def unbind_media_server(self, current=None):
        self.stop(current)
        self.server = None
        logger.info("Unbound MediaServer")

    # --- ContentManager ---

    def load_track(self, track_id, current=None):
        self.ensure_server_bound()

        try:
            with self.keep_playing_state(current):
                self.current_track = self.server.get_track_info(track_id)

                # Si se carga una pista "manualmente", olvido la playlist activa
                self.current_playlist = None
                self.playlist_index = 0

            logger.info(f"Current track set to: {self.current_track.title}")

        except Spotifice.TrackError as e:
            logger.error(f"Error setting track: {e.reason}")
            raise

    def get_current_track(self, current=None):
        return self.current_track

    def load_playlist(self, playlist_id, current=None):
        """
        Carga una playlist desde el MediaServer y establece como pista actual
        la primera track de la lista (playlist) que sea. Si el reproductor estaba
        reproduciendo algo, se detiene temporalmente y se reanuda con la nueva
        pista (keep_playing_state).
        """
        self.ensure_server_bound()

        try:
            with self.keep_playing_state(current):
                # Obtengo playlist del servidor
                playlist = self.server.get_playlist(playlist_id)

                if not playlist.track_ids:
                    raise Spotifice.PlaylistError(
                        playlist_id, "Playlist has no tracks"
                    )

                # Guardo esa playlist y posiciono el indice con el primer tema o track
                # de la playlist
                self.current_playlist = playlist
                self.playlist_index = 0

                first_track_id = playlist.track_ids[0]

                # Cargo la informacion de la primera pista
                self.current_track = self.server.get_track_info(first_track_id)

            logger.info(
                "Loaded playlist '%s' with %d tracks. Current track: '%s'",
                playlist.id,
                len(playlist.track_ids),
                self.current_track.title if self.current_track else "<none>",
            )

        except Spotifice.PlaylistError as e:
            logger.error(f"Error loading playlist '{playlist_id}': {e.reason}")
            raise
        except Spotifice.TrackError as e:
            logger.error(
                f"Error loading first track of playlist '{playlist_id}': {e.reason}"
            )
            raise

    # --- PlaybackController ---

    @contextmanager
    def keep_playing_state(self, current):
        playing = self.player.is_playing()
        if playing:
            self.stop(current)
        try:
            yield
        finally:
            if playing:
                self.play(current)

    def play(self, current=None):
        """
        - Si el reproductor esta PAUSADO: reanuda desde el punto actual.
        - Si esta STOPPED y hay pista cargada: empieza desde el principio
          (abre stream de nuevo).
        - Si ya esta PLAYING -> PlayerError("Already playing").
        """
        assert current, "remote invocation required"

        self.ensure_server_bound()

        if not self.current_track:
            raise Spotifice.TrackError(reason="No track loaded")

        state = self.player.get_state()
        logger.debug(f"play() called. Player state: {state}")

        # Reanudar desde pausa
        if state == "PAUSED":
            self.player.resume()
            logger.info("Resuming playback")
            return

        # Si ya esta en PLAYING, no tiene sentido volver a hacer play()
        if state == "PLAYING":
            raise Spotifice.PlayerError(reason="Already playing")

        # Estado STOPPED: empezamos desde el principio de la pista actual
        def get_chunk_hook(chunk_size):
            try:
                return self.server.get_audio_chunk(current.id, chunk_size)
            except Spotifice.IOError as e:
                logger.error(e)
            except Ice.Exception as e:
                logger.critical(e)

        self.ensure_player_stopped()

        try:
            # Abro un nuevo stream desde el principio de la pista actual
            self.server.open_stream(self.current_track.id, current.id)
        except Spotifice.BadIdentity as e:
            logger.error(f"Error starting stream: {e.reason}")
            raise Spotifice.StreamError(reason="Stream setup failed")

        self.player.configure(get_chunk_hook)
        if not self.player.confirm_play_starts():
            raise Spotifice.PlayerError(reason="Failed to confirm playback")

    def stop(self, current=None):
        if self.server and current:
            self.server.close_stream(current.id)

        if not self.player.stop():
            raise Spotifice.PlayerError(reason="Failed to confirm stop")

        logger.info("Stopped")
    
    def pause(self, current=None):
        """
        Suspende temporalmente la reproduccion.
        Al llamar a play() despues de pause(), se reanuda desde el punto actual.
        stop() puede detener la reproduccion aunque esté pausada.
        """
        state = self.player.get_state()
        logger.debug(f"pause() called. Player state: {state}")

        if state != "PLAYING":
            # No se puede pausar si no estamos reproduciendo
            raise Spotifice.PlayerError(reason="Cannot pause when not playing")

        self.player.pause()
        logger.info("Paused")
    
    def get_status(self, current=None):
        """
        Devuelve un objeto PlaybackStatus con:
          - state: STOPPED / PLAYING / PAUSED
          - current_track_id: id de la pista actual (o "" si no hay)
          - repeat: valor de self.repeat
        """
        playback_state = self.get_playback_state_enum()
        track_id = self.current_track.id if self.current_track is not None else ""

        status = Spotifice.PlaybackStatus(
            state=playback_state,
            current_track_id=track_id,
            repeat=self.repeat,
        )
        logger.debug(
            "get_status -> state=%s, track_id='%s', repeat=%s",
            playback_state,
            track_id,
            self.repeat,
        )
        return status
    
    def set_repeat(self, value, current=None):
        """
        Activa/desactiva el modo de repeticion.

        - Afecta tanto a una pista individual como a una playlist.
        - Por defecto, self.repeat es False (sin repeticion).
        """
        self.repeat = bool(value)
        logger.info("Repeat mode set to %s", self.repeat)

def main(ic, player):
    servant = MediaRenderI(player)

    adapter = ic.createObjectAdapter("MediaRenderAdapter")
    proxy = adapter.add(servant, ic.stringToIdentity("mediaRender1"))
    logger.info(f"MediaRender: {proxy}")

    adapter.activate()
    ic.waitForShutdown()

    logger.info("Shutdown")


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit("Usage: media_render.py <config-file>")

    player = GstPlayer()
    player.start()
    try:
        with Ice.initialize(sys.argv[1]) as communicator:
            main(communicator, player)
    except KeyboardInterrupt:
        logger.info("Server interrupted by user.")
    finally:
        player.shutdown()
