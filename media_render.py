#!/usr/bin/env python3

import time
import threading
import logging
import sys
from contextlib import contextmanager
import uuid

import Ice

from gst_player import GstPlayer

Ice.loadSlice('-I{} spotifice_v3.ice'.format(Ice.getSliceDir()))
import Spotifice  # type: ignore # noqa: E402

import IceStorm  # type: ignore # noqa: E402

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("MediaRender")


class MediaRenderI(Spotifice.MediaRender):
    def __init__(self, player):
        self.player = player

        self.server: Spotifice.MediaServerPrx | None = None
        self.secure_stream_manager : Spotifice.SecureStreamManagerPrx | None = None

        self.current_track: Spotifice.TrackInfo | None = None

        # Estado de la playlist en el render
        self.current_playlist: Spotifice.Playlist | None = None
        self.playlist_index: int = 0  # indice para ver el track de una playlist

        # Modo repeat
        self.repeat: bool = False

        # Historico de pistas reproducidas (ids), para previous()
        # Contiene el "camino" de pistas anteriores, sin incluir la actual
        self.history: list[str] = []

        # Lock para proteger cambios de estado desde el hook de pista agotada
        self.state_lock = threading.Lock()

    def ensure_player_stopped(self):
        if self.player.is_playing():
            raise Spotifice.PlayerError(reason="Already playing")

    def ensure_server_bound(self):
        if not self.server:
            raise Spotifice.BadReference(reason="No MediaServer bound")
        if not self.secure_stream_manager:
            raise Spotifice.BadReference(reason="No SecureStreamManager bound")
    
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

    def bind_media_server(self, media_server, secure_stream_mng, current=None):
        try:
            media_server.ice_timeout(500).ice_ping()
        except Ice.Exception as e:
            raise Spotifice.BadReference(reason=f"MediaServer not reachable: {e}")

        # Validar que el SecureStreamManager es alcanzable
        try:
            secure_stream_mng.ice_timeout(500).ice_ping()
        except Ice.Exception as e:
            raise Spotifice.BadReference(reason=f"SecureStreamManager not reachable: {e}")

        self.server = media_server
        self.secure_stream_manager = secure_stream_mng

        # Cambiar de MediaServer / Session implica reiniciar historico y estado de playlist
        self.history.clear()
        self.current_playlist = None
        self.playlist_index = 0

        logger.info(
            "Bound to MediaServer '%s' with SecureStreamManager '%s'",
            str(media_server),
            str(secure_stream_mng),
        )

    def unbind_media_server(self, current=None):

        # Aqui paro la reproduccion y cierro el stream (si existe), pero NO cierro
        # la sesion aqui: el cierre de sesion es responsabilidad del cliente haciendo la
        # llamada al close()
        self.stop(current)

        self.server = None
        self.secure_stream_manager = None


        self.history.clear()
        self.current_playlist = None
        self.playlist_index = 0
        self.current_track = None

        logger.info("Unbound MediaServer")

    # --- ContentManager ---

    def load_track(self, track_id, current=None):
        self.ensure_server_bound()

        # Guardo la pista actual (si existe) para el historico
        old_track_id = self.current_track.id if self.current_track is not None else None
        try:
            with self.keep_playing_state(current):

                # Aniado pista anterior al historico, si existe
                if old_track_id is not None:
                    self.history.append(old_track_id)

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
        
        # Siempro dejo el reproductor parado al terminar
        # (tanto si estaba PLAYING como PAUSED)
        if self.player.is_playing():
            self.stop(current)

        try:
            # Al cargar una playlist, se reinicia el histórico
            self.history.clear()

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

        # Estado STOPPED: empezamos desde el principio
        def get_chunk_hook(chunk_size):
            try:
                return self.secure_stream_manager.get_audio_chunk(chunk_size)
            except Spotifice.IOError as e:
                logger.error(e)
            except Ice.Exception as e:
                logger.critical(e)

        self.ensure_player_stopped()

        try:
            # Abro un nuevo stream desde el principio de la pista actual
            self.secure_stream_manager.open_stream(self.current_track.id)
        except Spotifice.BadIdentity as e:
            logger.error(f"Error starting stream: {e.reason}")
            raise Spotifice.StreamError(reason="Stream setup failed")

        # Configuro el player cuando tenga la pista exhausted
        self.player.configure(get_chunk_hook, track_exhausted_hook=self.on_track_exhausted)
        if not self.player.confirm_play_starts():
            raise Spotifice.PlayerError(reason="Failed to confirm playback")

    def on_track_exhausted(self):
        """
        Hook para cuando se "agota" la pista actual.
        Implementa la logica de repeat:
        - Sin playlist:
            - repeat=False: se para.
            - repeat=True: se reproduce de nuevo la misma pista.
        - Con playlist:
            - repeat=False:
                - si no es la ultima: siguiente pista.
                - si es la ultima: se para.
            - repeat=True:
                - si no es la ultima: siguiente pista.
                - si es la ultima: volver a la primera pista.
        """
        try:
            with self.state_lock:
                logger.info("Track exhausted hook called")

                if not self.current_track:
                    logger.info("No current track on exhausted situation; nothing to do")
                    return

                # Playlist cargada
                if self.current_playlist and self.current_playlist.track_ids:
                    playlist = self.current_playlist
                    total = len(playlist.track_ids)
                    idx = self.playlist_index
                    last_index = total - 1
                    old_track_id = self.current_track.id

                    if not self.repeat:
                        # repeat=False
                        if idx < last_index:
                            # No es la ultima: siguiente pista
                            new_index = idx + 1
                        else:
                            # Ultima pista y repeat=False: se para la playlist
                            logger.info(
                                "Playlist finished (repeat=False). Stopping playback."
                            )
                            return
                    else:
                        # repeat=True
                        if idx < last_index:
                            new_index = idx + 1
                        else:
                            logger.info("Going back to the first track of the playlist")
                            # Ultima pista: volver al principio de la playlist
                            new_index = 0

                    new_track_id = playlist.track_ids[new_index]

                    # Actualizo historico (para el previous)
                    if old_track_id is not None:
                        self.history.append(old_track_id)

                    # Actualizo pista y posicion de la playlist
                    try:
                        self.current_track = self.server.get_track_info(new_track_id)
                    except Spotifice.TrackError as e:
                        logger.error(
                            "Auto playback: failed to load next track '%s': %s",
                            new_track_id,
                            e.reason,
                        )
                        return

                    self.playlist_index = new_index

                    logger.info(
                        "Auto playlist advance: playlist='%s', index=%d/%d, track='%s'",
                        playlist.id,
                        self.playlist_index + 1,
                        total,
                        self.current_track.title if self.current_track else "<none>",
                    )
                # Sin playlist (pista individual)
                else:
                    if not self.repeat:
                        logger.info(
                            "Single track finished (repeat=False). Stopping playback."
                        )
                        return
                    else:
                        logger.info(
                            "Single track finished (repeat=True). Repeating track '%s'.",
                            self.current_track.id,
                        )

            # Fuera del lock, inicio la reproduccion de la nueva pista (actualizacion de pista actual)
            # Puede ser la misma pista, la siguiente pista o la primera pista.
            self.start_playback_for_current_track()

        except Exception as e:
            logger.exception("Exception in track exhausted hook: %s", e)
        
    def start_playback_for_current_track(self):
        """
        Inicia la reproduccion de la pista actual usando SecureStreamManager y
        self.current_track.
        """
        with self.state_lock:
            if not self.server or not self.current_track or not self.secure_stream_manager:
                logger.warning(
                    "Auto-playback aborted: missing server/stream_manager/current_track"
                )
                return

            track_id = self.current_track.id

            def get_chunk_hook(chunk_size):
                try:
                    return self.secure_stream_manager.get_audio_chunk(chunk_size)
                except Spotifice.IOError as e:
                    logger.error(e)
                except Ice.Exception as e:
                    logger.critical(e)

            # Aseguro que el player este parado antes de reconfigurar
            # la reproduccion de audio (el abrir ese streaming de audio)
            self.player.stop()

            try:
                self.secure_stream_manager.open_stream(track_id)
            except Spotifice.TrackError as e:
                logger.error(
                    "Auto playback: track error for '%s': %s",
                    track_id,
                    e.reason,
                )
                return
            except Spotifice.IOError as e:
                logger.error(
                    "Auto playback: IO error for '%s': %s",
                    track_id,
                    e.reason,
                )
                return
            except Ice.Exception as e:
                logger.error(
                    "Auto playback: ICE error opening stream for '%s': %s",
                    track_id,
                    e
                )
                return


            self.player.configure(
                get_chunk_hook,
                self.on_track_exhausted,
            )

            if not self.player.confirm_play_starts():
                logger.error("Auto playback: failed to confirm playback start")
            else:
                logger.info("Auto playback started for track '%s'", track_id)

    def stop(self, current=None):
        # Cerrar stream si existe
        if self.secure_stream_manager:
            try:
                self.secure_stream_manager.close_stream()
            except Ice.Exception:
                # Si la sesion ya no existe, paso, no me cargo el stop()
                pass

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

    def next(self, current=None):
        """
        Si hay una playlist cargada, avanza a la siguiente pista.
        - Si esta al final de la playlist:
            - Si repeat=False: no hace nada.
            - Si repeat=True: vuelve a la primera pista.
        - Si no hay playlist cargada, no hace nada.
        """
        # Sin playlist: no hago nada
        if not self.current_playlist or not self.current_playlist.track_ids:
            logger.debug("next() called with no active playlist; doing nothing")
            return

        self.ensure_server_bound()

        total = len(self.current_playlist.track_ids)
        idx = self.playlist_index

        # Ver el siguiente indice
        if idx < total - 1:
            new_index = idx + 1
        elif self.repeat:
            new_index = 0
        else:
            # Final de playlist y sin repeat: no hacer nada
            logger.debug(
                "next() at end of playlist with repeat=False; doing nothing"
            )
            return

        new_track_id = self.current_playlist.track_ids[new_index]
        old_track_id = self.current_track.id if self.current_track is not None else None

        # Cambio de pista conservando el estado de reproduccion
        with self.keep_playing_state(current):
            # Guardo la pista actual en ese historico.
            if old_track_id is not None:
                self.history.append(old_track_id)

            # Cargo los datos de la nueva pista
            self.current_track = self.server.get_track_info(new_track_id)
            self.playlist_index = new_index

        logger.info(
            "next() -> playlist='%s', index=%d/%d, track='%s'",
            self.current_playlist.id,
            self.playlist_index +1,
            total,
            self.current_track.title if self.current_track else "<none>",
        )

    def previous(self, current=None):
        """
        Cambia a la pista anteriormente reproducida (segun el histórico),
        independientemente de la configuracion del reproductor.

        - Si no hay pista anterior en el historico, no hace nada.
        - El historico se reinicia al cambiar de MediaServer o al cargar
          una playlist nueva (load_playlist).
        """
        # Si no hay historico, no hay pista anterior
        if not self.history:
            logger.debug("previous() called with empty history; doing nothing")
            return

        self.ensure_server_bound()

        # Obtengo la pista anterior del historico
        prev_track_id = self.history.pop()

        with self.keep_playing_state(current):
            # Cargo los mdatos de la pista anterior
            self.current_track = self.server.get_track_info(prev_track_id)

            # Si la pista pertenece a la playlist actual, actualizao el indice
            if (
                self.current_playlist is not None
                and prev_track_id in self.current_playlist.track_ids
            ):
                self.playlist_index = self.current_playlist.track_ids.index(
                    prev_track_id
                )

        logger.info(
            "previous() -> track_id='%s', title='%s'",
            prev_track_id,
            self.current_track.title if self.current_track else "<none>",
        )


def _get_prop(ic: Ice.Communicator, name: str, default: str) -> str:
    value = ic.getProperties().getProperty(name)
    return value if value else default

def _get_int_prop(ic: Ice.Communicator, name: str, default: int) -> int:
    value = ic.getProperties().getProperty(name)
    if not value:
        return default
    try:
        return int(value)
    except Exception:
        return default

def main(ic, player):

    identity_str = _get_prop(ic, "MediaRender.Identity", str(uuid.uuid4()))
    discovery_topic_name = _get_prop(ic, "Discovery.TopicName", "DiscoveryTopic")
    announce_interval = _get_int_prop(ic, "Discovery.AnnounceIntervalSecs", 15)
    
    servant = MediaRenderI(player)

    adapter = ic.createObjectAdapter("MediaRenderAdapter")

    render_proxy = adapter.add(
        servant,
        ic.stringToIdentity(identity_str)
    )

    typed_render_proxy = Spotifice.MediaRenderPrx.uncheckedCast(render_proxy)

    adapter.activate()

    logger.info("MediaRender ready: %s", typed_render_proxy.ice_toString())


    # ---- TopicManager ----

    topic_manager_proxy_str = ic.getProperties().getProperty("IceStorm.TopicManager.Proxy")

    # Hago esto para que aunque se pasen los test, evitar warning en los test porque no haya
    # en ese momento/tiempo de ejecucion un IceStorm.TopicManager.Proxy
    if not topic_manager_proxy_str:
        logger.info(
            "IceStorm.TopicManager.Proxy not set -> running without Discovery/Finder (test mode)"
            )
        ic.waitForShutdown()
        logger.info("Shutdown")
        return
    
    topic_manager_base = ic.stringToProxy(topic_manager_proxy_str)
    topic_manager = IceStorm.TopicManagerPrx.checkedCast(topic_manager_base)

    if topic_manager is None:
        raise RuntimeError("Invalid IceStorm.TopicManager.Proxy (not a TopicManagerPrx)")

    # ---- Discovery topic (publisher) ----

    try:
        discovery_topic = topic_manager.retrieve(discovery_topic_name)
        logger.info("Using existing discovery topic '%s'", discovery_topic_name)

    except IceStorm.NoSuchTopic:
        discovery_topic = topic_manager.create(discovery_topic_name)
        logger.info("Created discovery topic '%s'", discovery_topic_name)
    
    announce_publisher = Spotifice.AnnounceListenerPrx.uncheckedCast(
        discovery_topic.getPublisher()
    )

    try:
        # Anuncio inicial para obtener los que estan levantados
        try:
            announce_publisher.server_up(typed_render_proxy)
            logger.info("Announced server_up (MediaRender) to '%s'", discovery_topic_name)

        except Ice.Exception as e:
            logger.warning("Initial announce server_up failed: %s", e)

        while True:
            # Esperar el intervalo indicado entre anuncios (y permite terminar la
            # comunicacion si shutdown) Habra al menos 1 segundo entre anuncios.

            for _ in range(max(1, announce_interval)):
                if ic.isShutdown():
                    raise KeyboardInterrupt()
                time.sleep(1)

            # Anunciamiento periodico
            try:
                announce_publisher.server_up(typed_render_proxy)
                
            except Ice.Exception as e:
                logger.warning("Periodic announce server_up failed: %s", e)

    except KeyboardInterrupt:
        logger.info("Server interrupted by user.")

    finally:
        # Anuncio final para informar los que ya no estan levantados
        try:
            announce_publisher.server_down(typed_render_proxy)
            logger.info("Announced server_down: %s", typed_render_proxy.ice_toString())

        except Ice.Exception as e:
            logger.warning("Announce server_down failed: %s", e)

        try:
            ic.shutdown()

        except Exception:
            pass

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
