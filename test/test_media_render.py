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
            'MediaServer.Content': 'test/media',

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