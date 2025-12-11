from time import sleep
from gst_player import GstPlayer
from media_render import Spotifice
from media_render import main as render_main
from media_server import main as server_main

from .icetest import IceTestCase


class TestRender(IceTestCase):
    render_port = 10001
    server_port = 10000

    def setUp(self):
        server_props = {
            'MediaServerAdapter.Endpoints': f'tcp -p {self.server_port}',
            'MediaServer.Content': 'media',

            'MediaServer.Playlists': 'playlists'
            }
        server_endpoint = f'mediaServer1:default -p {self.server_port} -t 500'
        self.create_server(server_main, server_props)

        player = GstPlayer()
        player.start()
        self.addCleanup(player.shutdown)

        render_props = {
            'MediaRenderAdapter.Endpoints': f'tcp -p {self.render_port}'}
        render_enpoint = f'mediaRender1:default -p {self.render_port} -t 500'
        self.create_server(render_main, render_props, player)

        self.server = self.create_proxy(server_endpoint, Spotifice.MediaServerPrx)
        self.sut = self.create_proxy(render_enpoint, Spotifice.MediaRenderPrx)


class PlaybackTests(TestRender):
    def test_id(self):
        self.assertEqual(self.sut.ice_id(), '::Spotifice::MediaRender')

    def test_stop_is_idempotent(self):
        self.sut.stop()
        self.sut.stop()

    def test_play_unbound_server(self):
        with self.assertRaises(Spotifice.BadReference) as cm:
            self.sut.play()

        self.assertEqual(cm.exception.reason, "No MediaServer bound")

    def test_play_unloaded_track(self):
        self.sut.bind_media_server(self.server)

        with self.assertRaises(Spotifice.TrackError) as cm:
            self.sut.play()

        self.assertEqual(cm.exception.reason, "No track loaded")

    def test_normal_play(self):
        tracks = self.server.get_all_tracks()
        self.sut.bind_media_server(self.server)
        self.sut.load_track(tracks[1].id)

        self.sut.play()

    def test_can_not_play_if_player_busy(self):
        tracks = self.server.get_all_tracks()
        self.sut.bind_media_server(self.server)
        self.sut.load_track(tracks[1].id)

        self.sut.play()

        with self.assertRaises(Spotifice.PlayerError) as cm:
            self.sut.play()

        self.assertEqual(cm.exception.reason, "Already playing")
    
    def test_pause_when_not_playing_raises(self):
        """
        No se puede pausar si no se esta reproduciendo.
        Debe lanzar PlayerError("Cannot pause when not playing").
        """
        # Sin servidor, sin pista, sin reproduccion
        with self.assertRaises(Spotifice.PlayerError) as cm:
            self.sut.pause()

        self.assertEqual(cm.exception.reason, "Cannot pause when not playing")

        # Incluso con servidor y pista cargada, pero sin play() previo
        tracks = self.server.get_all_tracks()
        self.sut.bind_media_server(self.server)
        self.sut.load_track(tracks[0].id)

        with self.assertRaises(Spotifice.PlayerError) as cm2:
            self.sut.pause()

        self.assertEqual(cm2.exception.reason, "Cannot pause when not playing")

    def test_pause_and_resume_with_play(self):
        """
        Si se hace play(), luego pause() y luego play() de nuevo,
        no debe lanzarse excepcion, y la segunda llamada a play()
        debe interpretarse como reanudar desde pausa.
        """
        tracks = self.server.get_all_tracks()
        self.sut.bind_media_server(self.server)
        self.sut.load_track(tracks[0].id)

        # Empezamos a reproducir
        self.sut.play()

        # Pausamos
        self.sut.pause()

        # Reanudo con play()
        # Si la implementacion no soporta reanudar, esto fallaria
        self.sut.play()  # no debe lanzar excepcion

    def test_stop_while_paused_then_play_restarts(self):
        """
        Si se hace play(), pause(), stop(), entonces la siguiente
        llamada a play() debe empezar de nuevo la pista (sin error).
        No comprouebo posicion exacta, solo que las operaciones
        se permiten sin excepciones.
        """
        tracks = self.server.get_all_tracks()
        self.sut.bind_media_server(self.server)
        self.sut.load_track(tracks[0].id)

        # Reproducir
        self.sut.play()

        # Pausar
        self.sut.pause()

        # stop() debe ser capaz de detener aunque este pausado
        self.sut.stop()

        # Y ahora play() debe empezar desde el principio sin error
        self.sut.play()

    def test_repeat_is_disabled_by_default(self):
        """
        Por defecto, el modo repeat debe estar desactivado (False).
        """
        status = self.sut.get_status()
        self.assertFalse(status.repeat)

    def test_set_repeat_true_and_false(self):
        """
        set_repeat(True) activa la repeticion y set_repeat(False) la desactiva.
        get_status().repeat debe reflejarlo.
        """
        # Activar repeat
        self.sut.set_repeat(True)
        status = self.sut.get_status()
        self.assertTrue(status.repeat)

        # Desactivar repeat
        self.sut.set_repeat(False)
        status = self.sut.get_status()
        self.assertFalse(status.repeat)
    
    def test_next_without_playlist_does_nothing(self):
        """
        Si no hay playlist cargada, next() no debe cambiar la pista actual ni lanzar errores.
        """
        tracks = self.server.get_all_tracks()
        self.sut.bind_media_server(self.server)

        # Cargamos una pista individual (sin playlist)
        self.sut.load_track(tracks[0].id)
        current = self.sut.get_current_track()
        self.assertEqual(current.id, tracks[0].id)

        # next() no deberia cambiar nada
        self.sut.next()
        current_after = self.sut.get_current_track()
        self.assertEqual(current_after.id, tracks[0].id)

    def test_previous_without_history_does_nothing(self):
        """
        Si no hay historico (solo se ha cargado una pista), previous()
        no debe cambiar la pista actual ni lanzar errores.
        """
        tracks = self.server.get_all_tracks()
        self.sut.bind_media_server(self.server)

        # Primera pista: historico vacio
        self.sut.load_track(tracks[0].id)
        current = self.sut.get_current_track()
        self.assertEqual(current.id, tracks[0].id)

        # previous() sin historico: no cambia la pista
        self.sut.previous()
        current_after = self.sut.get_current_track()
        self.assertEqual(current_after.id, tracks[0].id)

    def test_previous_goes_to_last_track_in_history(self):
        """
        previous() debe cambiar a la pista anteriormente reproducida,
        usando el historico mantenido por load_track().
        """
        tracks = self.server.get_all_tracks()
        self.sut.bind_media_server(self.server)

        # Primera pista
        self.sut.load_track(tracks[0].id)
        # Segunda pista (la primera entra en el histórico)
        self.sut.load_track(tracks[1].id)

        current = self.sut.get_current_track()
        self.assertEqual(current.id, tracks[1].id)

        # previous() debe volver a la primera pista
        self.sut.previous()
        current_after = self.sut.get_current_track()
        self.assertEqual(current_after.id, tracks[0].id)
    
    def get_first_playlist(self):
        playlists = self.server.get_all_playlists()
        self.assertGreater(len(playlists), 0, "No playlists available in server")
        return playlists[0]

    def test_next_with_playlist_advances_track(self):
        """
        Con una playlist cargada, next() debe avanzar a la siguiente pista
        mientras no se haya llegado al final.
        """
        playlist = self.get_first_playlist()
        if len(playlist.track_ids) < 2:
            self.skipTest("Playlist has fewer than 2 tracks")

        self.sut.bind_media_server(self.server)
        self.sut.load_playlist(playlist.id)

        current = self.sut.get_current_track()
        self.assertEqual(current.id, playlist.track_ids[0])

        # next(): debe ir a la segunda pista de la playlist
        self.sut.next()
        current_after = self.sut.get_current_track()
        self.assertEqual(current_after.id, playlist.track_ids[1])

    def test_next_at_end_without_repeat_does_nothing(self):
        """
        Al llegar al final de la playlist, si repeat=False, next() no cambia de pista.
        """
        playlist = self.get_first_playlist()
        total = len(playlist.track_ids)
        if total < 1:
            self.skipTest("Playlist has no tracks")

        self.sut.bind_media_server(self.server)
        self.sut.set_repeat(False)
        self.sut.load_playlist(playlist.id)

        # Avanzo hasta la ultima pista
        for _ in range(total - 1):
            self.sut.next()

        last = self.sut.get_current_track()
        self.assertEqual(last.id, playlist.track_ids[-1])

        # next() estando en la ultima y repeat=False: no cambia
        self.sut.next()
        after = self.sut.get_current_track()
        self.assertEqual(after.id, playlist.track_ids[-1])

    def test_next_at_end_with_repeat_backs_to_first(self):
        """
        Al llegar al final de la playlist, si repeat=True, next() debe volver al
        primer track de la playlist.
        """
        playlist = self.get_first_playlist()
        total = len(playlist.track_ids)
        if total < 1:
            self.skipTest("Playlist has no tracks")

        self.sut.bind_media_server(self.server)
        self.sut.set_repeat(True)
        self.sut.load_playlist(playlist.id)

        # Avanzo hasta la ultima pista
        for _ in range(total - 1):
            self.sut.next()

        last = self.sut.get_current_track()
        self.assertEqual(last.id, playlist.track_ids[-1])

        # next() estando en la ultima y repeat=True: vuelve a la primera pista
        self.sut.next()
        after = self.sut.get_current_track()
        self.assertEqual(after.id, playlist.track_ids[0])

    def test_previous_with_playlist_uses_history(self):
        """
        Con una playlist cargada, despues de avanzar con next(), previous()
        debe volver a la pista anterior usando el historico.
        """
        playlist = self.get_first_playlist()
        if len(playlist.track_ids) < 2:
            self.skipTest("Playlist has fewer than 2 tracks")

        self.sut.bind_media_server(self.server)
        self.sut.load_playlist(playlist.id)

        # Primera pista
        first = self.sut.get_current_track()
        self.assertEqual(first.id, playlist.track_ids[0])

        # Segunda pista
        self.sut.next()
        second = self.sut.get_current_track()
        self.assertEqual(second.id, playlist.track_ids[1])

        # Primera pista
        self.sut.previous()
        back = self.sut.get_current_track()
        self.assertEqual(back.id, playlist.track_ids[0])
    
    def test_history_resets_on_bind_media_server(self):
        """
        El historico debe vaciarse al cambiar de MediaServer.
        """
        tracks = self.server.get_all_tracks()
        self.sut.bind_media_server(self.server)

        # Cargo dos pistas para el historico: [track0] -> track1 (actual)
        self.sut.load_track(tracks[0].id)
        self.sut.load_track(tracks[1].id)

        # Verifico que el historico tiene 1 elemento (la primera pista)
        t_before = self.sut.get_current_track()
        self.assertEqual(t_before.id, tracks[1].id)

        # Hago previous para comprobar que el historial funciona
        self.sut.previous()
        t_prev = self.sut.get_current_track()
        self.assertEqual(t_prev.id, tracks[0].id)

        # Cargo dos pistas para tener algo en el historial
        self.sut.load_track(tracks[0].id) # historico vacio tras previous()
        self.sut.load_track(tracks[1].id) # historico = [track0]

        # Se cambia de MediaServer
        self.sut.bind_media_server(self.server)

        # previous() debe NO hacer nada (historico vacío)
        current = self.sut.get_current_track()
        self.sut.previous()
        current_after = self.sut.get_current_track()

        self.assertEqual(
            current_after.id,
            current.id,
            "El histórico debería haberse reiniciado tras bind_media_server()"
        )

    def test_history_resets_on_load_playlist(self):
        """
        El historico debe vaciarse si se carga una playlist.
        """
        tracks = self.server.get_all_tracks()
        self.sut.bind_media_server(self.server)

        self.sut.load_track(tracks[0].id)
        self.sut.load_track(tracks[1].id)

        # Ahora el historico contiene [track0]
        # Compruebo que funciona previo a la playlist
        self.sut.previous()
        t_prev = self.sut.get_current_track()
        self.assertEqual(t_prev.id, tracks[0].id)

        self.sut.load_track(tracks[1].id) # historial vacio de nuevo
        self.sut.load_track(tracks[2].id) # historial = [track1]

        # Ver que el historial tiene contenido
        before_playlist = self.sut.get_current_track()
        self.assertEqual(before_playlist.id, tracks[2].id)

        # Ahora cargo una playlist, por tanto, historial debe reiniciarse
        playlists = self.server.get_all_playlists()
        if not playlists:
            self.skipTest("No playlists available for this test")

        self.sut.load_playlist(playlists[0].id)

        # previous() ya no deberia volver a ninguna pista
        current = self.sut.get_current_track()
        self.sut.previous()
        current_after = self.sut.get_current_track()

        self.assertEqual(
            current_after.id,
            current.id,
            "El histórico debería haberse reiniciado tras load_playlist()"
        )

    def test_pause_without_track(self):
        """
        Si no hay nada reproduciendose (ni pista cargada en play),
        pause() debe lanzar PlayerError("Cannot pause when not playing").
        """
        # Estado inicial: sin servidor vinculado, sin pista, STOPPED
        status = self.sut.get_status()
        self.assertEqual(status.state, Spotifice.PlaybackState.STOPPED)
        self.assertEqual(status.current_track_id, "")
        self.assertFalse(status.repeat)

        # Llamo a pause() en este estado debe fallar
        with self.assertRaises(Spotifice.PlayerError) as cm:
            self.sut.pause()

        self.assertEqual(cm.exception.reason, "Cannot pause when not playing")

        # El estado debe seguir siendo STOPPED
        status_after = self.sut.get_status()
        self.assertEqual(status_after.state, Spotifice.PlaybackState.STOPPED)
        self.assertEqual(status_after.current_track_id, "")
    
    def test_get_playlist(self):
        """
        Compruebo que el MediaServer devuelve correctamente una playlist
        existente mediante get_playlist().
        """
        # Obtengo todas las playlists disponibles
        playlists = self.server.get_all_playlists()
        self.assertGreater(len(playlists), 0, "No hay playlists disponibles")

        pl = playlists[0]

        # Recupero esa playlist por su id
        fetched_playlist = self.server.get_playlist(pl.id)

        # Deben coincidir los campos básicos
        self.assertEqual(fetched_playlist.id, pl.id)
        self.assertEqual(fetched_playlist.name, pl.name)
        self.assertEqual(fetched_playlist.owner, pl.owner)
        self.assertEqual(fetched_playlist.description, pl.description)
        self.assertEqual(fetched_playlist.created_at, pl.created_at)
        self.assertEqual(fetched_playlist.track_ids, pl.track_ids)

        # Debe tener alguna pista (despues de filtrar tracks invalidos)
        self.assertGreater(len(fetched_playlist.track_ids), 0)

    def test_load_playlist_dont_play(self):
        """
        Cargar una playlist con load_playlist() debe:
        - Establecer la primera pista de la playlist como pista actual.
        - NO iniciar la reproduccion (estado STOPPED).
        """
        playlists = self.server.get_all_playlists()
        self.assertGreater(len(playlists), 0, "No hay playlists disponibles")

        pl = playlists[0]
        self.assertGreater(len(pl.track_ids), 0, "La playlist no tiene pistas")

        # Vinculo el render al servidor
        self.sut.bind_media_server(self.server)

        # Aseguro estado inicial de parado
        status_before = self.sut.get_status()
        self.assertEqual(status_before.state, Spotifice.PlaybackState.STOPPED)

        # Cargo la playlist
        self.sut.load_playlist(pl.id)

        # La pista actual debe ser la primera de la playlist
        current = self.sut.get_current_track()
        self.assertIsNotNone(current)
        self.assertEqual(current.id, pl.track_ids[0])

        # Y el estado debe seguir siendo STOPPED (no reproduce automaticamente)
        status_after = self.sut.get_status()
        self.assertEqual(status_after.state, Spotifice.PlaybackState.STOPPED)

    def test_load_track_cancels_playlist(self):
        """
        Cargo una pista individual mediante load_track() para cancelar
        la playlist cargada: despues de eso, next() ya no debe avanzar por la playlist.
        """
        playlists = self.server.get_all_playlists()
        self.assertGreater(len(playlists), 0, "No hay playlists disponibles")

        pl = playlists[0]
        self.assertGreater(len(pl.track_ids), 0, "La playlist no tiene pistas")

        self.sut.bind_media_server(self.server)

        # Cargo la playlist
        self.sut.load_playlist(pl.id)
        current = self.sut.get_current_track()
        self.assertIsNotNone(current)
        self.assertEqual(current.id, pl.track_ids[0])

        # Elegir una pista cualquiera de la libreria
        tracks = self.server.get_all_tracks()
        self.assertGreater(len(tracks), 0)
        track_to_load = tracks[38]

        # Cargo esa pista con load_track(): esto debe cancelar la playlist
        self.sut.load_track(track_to_load.id)
        current_after_load_track = self.sut.get_current_track()
        self.assertIsNotNone(current_after_load_track)
        self.assertEqual(current_after_load_track.id, track_to_load.id)

        # Llamo a next(): como ya no hay playlist activa, no debe cambiar de pista
        self.sut.next()
        current_after_next = self.sut.get_current_track()
        self.assertEqual(
            current_after_next.id,
            track_to_load.id,
            "Después de load_track(), next() no debería avanzar por la antigua playlist",
        )

    def test_next_dont_play_if_stopped(self):
        """
        Si el reproductor esta parado y se llama a next() con una playlist cargada,
        debe cambiar la pista actual pero mantenerse en estado STOPPED (no empezar a reproducir).
        """
        playlists = self.server.get_all_playlists()
        self.assertGreater(len(playlists), 0, "No hay playlists disponibles")

        pl = playlists[0]
        if len(pl.track_ids) < 2:
            self.skipTest("La playlist tiene menos de 2 pistas")

        self.sut.bind_media_server(self.server)

        # Estado inicial: STOPPED
        status_before = self.sut.get_status()
        self.assertEqual(status_before.state, Spotifice.PlaybackState.STOPPED)

        # Cargo playlist (no reproduce)
        self.sut.load_playlist(pl.id)
        current = self.sut.get_current_track()
        self.assertIsNotNone(current)
        self.assertEqual(current.id, pl.track_ids[0])

        # Confirmo que sigo en estado de parada
        status_after_load = self.sut.get_status()
        self.assertEqual(status_after_load.state, Spotifice.PlaybackState.STOPPED)

        # Llamo a next(): debe avanzar a la segunda pista, pero seguir STOPPED
        self.sut.next()
        current_after_next = self.sut.get_current_track()
        self.assertIsNotNone(current_after_next)
        self.assertEqual(current_after_next.id, pl.track_ids[1])

        status_after_next = self.sut.get_status()
        self.assertEqual(
            status_after_next.state,
            Spotifice.PlaybackState.STOPPED,
            "next() no debería arrancar la reproducción si el reproductor estaba parado",
        )

class PlaybackStatusTests(IceTestCase):
    """
    Esta clase usa test/media para poder trabajar con pistas muy cortas (las de test/media)
    y no tener que esperar mucho tiempo en pasar tests.
    """
    render_port = 11001
    server_port = 11000

    def setUp(self):
        server_props = {
            'MediaServerAdapter.Endpoints': f'tcp -p {self.server_port}',
            'MediaServer.Content': 'test/media',
            'MediaServer.Playlists': 'playlists'
        }
        server_endpoint = f'mediaServer1:default -p {self.server_port} -t 500'
        self.create_server(server_main, server_props)

        player = GstPlayer()
        player.start()
        self.addCleanup(player.shutdown)

        render_props = {
            'MediaRenderAdapter.Endpoints': f'tcp -p {self.render_port}',
        }
        render_endpoint = f'mediaRender1:default -p {self.render_port} -t 500'
        self.create_server(render_main, render_props, player)

        self.server = self.create_proxy(server_endpoint, Spotifice.MediaServerPrx)
        self.sut = self.create_proxy(render_endpoint, Spotifice.MediaRenderPrx)

    def test_state_is_stopped_when_exhausted_track(self):
        """
        Cuando se agota la pista (sin playlist y repeat=False),
        el estado del reproductor debe ser STOPPED.
        """
        # Uso la primera pista disponible
        tracks = self.server.get_all_tracks()
        self.assertGreater(len(tracks), 0)

        self.sut.bind_media_server(self.server)
        self.sut.set_repeat(False) # repeat desactivado: no se repite la pista

        # Cargo la pista y empiezo a reproducir
        self.sut.load_track(tracks[0].id)
        self.sut.play()

        # Dejo que se reproduza 1s.mp3
        sleep(3)

        # Ahora el estado debe ser STOPPED
        status = self.sut.get_status()
        self.assertEqual(status.state, Spotifice.PlaybackState.STOPPED)
        # La pista sigue siendo la misma, solo que parada
        self.assertEqual(status.current_track_id, tracks[0].id)