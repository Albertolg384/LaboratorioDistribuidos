import Ice

from media_server import Spotifice, main

from .icetest import IceTestCase


class TestServer(IceTestCase):
    server_port = 10000

    def setUp(self):
        server_props = {
            'MediaServerAdapter.Endpoints': f'tcp -p {self.server_port}',
            'MediaServer.Content': 'test/media',

            'MediaServer.Playlists': 'playlists'
        }
        server_endpoint = f'mediaServer1:default -p {self.server_port} -t 500'
        self.create_server(main, server_props)
        self.sut = self.create_proxy(server_endpoint, Spotifice.MediaServerPrx)


class MusicLibraryTests(TestServer):
    def test_get_all_tracks(self):
        tracks = self.sut.get_all_tracks()
        self.assertEqual(len(tracks), 4)
        self.assertEqual(tracks[0].id, '1s.mp3')

    def test_get_track_info(self):
        track = self.sut.get_track_info('1s.mp3')
        self.assertEqual(track.id, '1s.mp3')
        self.assertEqual(track.title, '1s')

    def test_get_track_info_wrong_track(self):
        with self.assertRaises(Spotifice.TrackError) as cm:
            self.sut.get_track_info('bad-track-id')

        self.assertEqual(cm.exception.item, 'bad-track-id')
        self.assertEqual(cm.exception.reason, 'Track not found')


class StreamManagerTests(TestServer):
    def test_open_stream_wrong_track(self):
        track_id = 'bad-track-id'
        render_id = self.client_ic.stringToIdentity('bad-render-id')

        with self.assertRaises(Spotifice.TrackError) as cm:
            self.sut.open_stream(track_id, render_id)

        self.assertEqual(cm.exception.item, 'bad-track-id')
        self.assertEqual(cm.exception.reason, 'Track not found')

    def test_open_stream_wrong_render(self):
        tracks = self.sut.get_all_tracks()
        track_id = tracks[0].id
        render_id = Ice.Identity(name='')

        with self.assertRaises(Spotifice.BadIdentity) as cm:
            self.sut.open_stream(track_id, render_id)

        self.assertEqual(cm.exception.item, '')
        self.assertEqual(cm.exception.reason, 'Invalid render identity')

    def test_get_audio_chunk(self):
        track_id = self.sut.get_all_tracks()[0].id
        render_id = Ice.Identity(name='fake-render-id')

        self.sut.open_stream(track_id, render_id)
        chunk = self.sut.get_audio_chunk(render_id, 1024)

        self.assertGreater(len(chunk), 0)

        # check same bytes as actual file
        with open('test/media/1s.mp3', 'rb') as f:
            expected = f.read(len(chunk))
            self.assertEqual(chunk, expected)

    def test_get_audio_chunk_not_open_stream(self):
        render_id = Ice.Identity(name='missing-render-id')

        with self.assertRaises(Spotifice.StreamError) as cm:
            self.sut.get_audio_chunk(render_id, 1024)

        self.assertEqual(cm.exception.item, 'missing-render-id')
        self.assertEqual(cm.exception.reason, 'No open stream for render')

class PlaylistManagerTests(IceTestCase):
    server_port = 10010  

    def setUp(self):
        server_props = {
            'MediaServerAdapter.Endpoints': f'tcp -p {self.server_port}',
            'MediaServer.Content': 'media',
            'MediaServer.Playlists': 'playlists',
        }
        server_endpoint = f'mediaServer1:default -p {self.server_port} -t 500'
        self.create_server(main, server_props)
        self.sut = self.create_proxy(server_endpoint, Spotifice.MediaServerPrx)

    def test_get_all_playlists_playlist_structure(self):
        """
        Compruebo que get_all_playlists() devuelve las playlists
        y que su estructura (campos) es tan bien.
        """
        playlists = self.sut.get_all_playlists()
        self.assertGreater(len(playlists), 0, "El servidor no ha cargado playlists")

        pl = playlists[0]

        self.assertIsInstance(pl.id, str)
        self.assertNotEqual(pl.id, "")

        self.assertIsInstance(pl.name, str)
        self.assertIsInstance(pl.description, str)
        self.assertIsInstance(pl.owner, str)

        # created_at debe ser un long/int (timestamp)
        self.assertIsInstance(pl.created_at, int)

        # track_ids debe ser una secuencia de strings
        self.assertIsInstance(pl.track_ids, list)
        for tid in pl.track_ids:
            self.assertIsInstance(tid, str)

    def test_get_playlist_with_invalid_id_raises_exception(self):
        """
        Comprueba que get_playlist() genera un PlaylistError si el
        ID no es válido. Intento recuperar una playlist con un identificador
        inexistente y verifica que MusicLibrary genere un PlaylistError que
        contenga el identificador no valido en la carga de la excepcion.
        """
        invalid_id = "non-existent-playlist-id"

        with self.assertRaises(Spotifice.PlaylistError) as cm:
            self.sut.get_playlist(invalid_id)

        exc = cm.exception
        self.assertEqual(exc.item, invalid_id)

    
    def test_playlist_tracks_exist_in_music_library(self):
        """
        Comprueba que todas las entradas de la playlist hagan referencia
        a pistas validas de la biblioteca.

        Recorro todas las playlist y compruebo que cada track_id referenciado
        corresponde a una pista real recuperable mediante get_track_info().
        """
        playlists = self.sut.get_all_playlists()
        self.assertGreater(len(playlists), 0, "El servidor no ha cargado playlists")

        for pl in playlists:
            for t_id in pl.track_ids:
                track = self.sut.get_track_info(t_id)
                self.assertEqual(track.id, t_id)

    def test_playlists_have_non_empty_names(self):
        """
        Compruebo que las playlist tengan nombres que no esten vacios ni en blanco.
        """
        playlists = self.sut.get_all_playlists()
        self.assertGreater(len(playlists), 0, "El servidor no ha cargado playlists")

        for pl in playlists:
            self.assertIsInstance(pl.name, str)
            self.assertNotEqual(pl.name.strip(), "")