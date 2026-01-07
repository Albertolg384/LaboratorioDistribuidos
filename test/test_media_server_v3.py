import hashlib
import json
from pathlib import Path


import Ice

from media_server import Spotifice, main

from .icetest import IceTestCase

class DummyMediaRenderI(Spotifice.MediaRender):
    """
    Servant minimo para que authenticate() pueda hacer ice_ping().
    """
    def bind_media_server(self, media_server, stream_manager, current=None):
        return

    def unbind_media_server(self, current=None):
        return

    def get_current_track(self, current=None):
        return Spotifice.TrackInfo(id="", title="", filename="")

    def load_track(self, track_id, current=None):
        return

    def load_playlist(self, playlist_id, current=None):
        return

    def play(self, current=None):
        return

    def stop(self, current=None):
        return

    def pause(self, current=None):
        return

    def get_status(self, current=None):
        return Spotifice.PlaybackStatus(
            state=Spotifice.PlaybackState.STOPPED,
            current_track_id="",
            repeat=False,
        )

    def next(self, current=None):
        return

    def previous(self, current=None):
        return

    def set_repeat(self, value, current=None):
        return


def dummy_render_main(ic):
    adapter = ic.createObjectAdapter("DummyRenderAdapter")
    servant = DummyMediaRenderI()
    adapter.add(servant, ic.stringToIdentity("dummyRender1"))
    adapter.activate()
    ic.waitForShutdown()

class TestServer(IceTestCase):
    server_port = 10000
    dummy_render_port = 10002

    def setUp(self):
        # Crear users.json minimo para v2
        users_path = Path("test/users.json")
        users_path.parent.mkdir(parents=True, exist_ok=True)

        username = "user"
        password = "secret"
        salt = "1239459d33341643"  # 8 bytes hex
        digest = hashlib.md5((password + salt).encode("utf-8")).hexdigest()

        users = {
            username: {
                "fullname": "Test user Alberto",
                "email": "testalberto.user@example.com",
                "is_premium": False,
                "created_at": "2026-01-01T00:00:00Z",
                "salt": salt,
                "digest": digest,
            }
        }
        users_path.write_text(json.dumps(users), encoding="utf-8")

        # Levantar DummyRender para authenticate()
        render_props = {
            "DummyRenderAdapter.Endpoints": f"tcp -p {self.dummy_render_port}",
        }

        render_endpoint = f"dummyRender1:default -p {self.dummy_render_port} -t 500"
        self.create_server(dummy_render_main, render_props)
        self.dummy_render = self.create_proxy(render_endpoint, Spotifice.MediaRenderPrx)

        server_props = {
            'MediaServerAdapter.Endpoints': f'tcp -p {self.server_port}',
            'MediaServer.Content': 'test/media',
            'MediaServer.Playlists': 'playlists',
            'MediaServer.UsersFile': str(users_path),
            'MediaServer.Identity': 'mediaServer1'
        }

        server_endpoint = f'mediaServer1:default -p {self.server_port} -t 500'
        self.create_server(main, server_props)
        self.sut = self.create_proxy(server_endpoint, Spotifice.MediaServerPrx)

        # Credenciales a usar para authenticate()
        self._test_username = username
        self._test_password = password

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


class SecureStreamManagerTests(TestServer):
    def _auth(self):
        return self.sut.authenticate(self.dummy_render, self._test_username, self._test_password)
    
    def test_open_stream_wrong_track(self):
        stream = self._auth()

        with self.assertRaises(Spotifice.TrackError) as cm:
            stream.open_stream("bad-track-id")

        self.assertEqual(cm.exception.item, 'bad-track-id')
        self.assertEqual(cm.exception.reason, 'Track not found')

    def test_get_audio_chunk(self):
        track_id = self.sut.get_all_tracks()[0].id
        stream = self._auth()

        stream.open_stream(track_id)
        chunk = stream.get_audio_chunk(1024)

        self.assertGreater(len(chunk), 0)

        # check same bytes as actual file
        with open('test/media/1s.mp3', 'rb') as f:
            expected = f.read(len(chunk))
            self.assertEqual(chunk, expected)

    def test_get_audio_chunk_not_open_stream(self):
        stream = self._auth()

        with self.assertRaises(Spotifice.StreamError) as cm:
            stream.get_audio_chunk(1024)

        self.assertEqual(cm.exception.reason, 'No open stream')

    def test_close_stream_manager(self):
        stream = self._auth()
        track_id = self.sut.get_all_tracks()[0].id

        stream.open_stream(track_id)
        stream.close()
        # Despues de close() el objeto ya no existe
        with self.assertRaises(Ice.ObjectNotExistException):
            stream.get_audio_chunk(1024)

    def test_open_after_close_raises(self):
        stream = self._auth()
        stream.close()
        # Despues de close() el objeto ya no existe
        with self.assertRaises(Ice.ObjectNotExistException):
            stream.open_stream("1s.mp3")

    def test_authenticate_unknown_user(self):
        with self.assertRaises(Spotifice.AuthError) as cm:
            self.sut.authenticate(self.dummy_render, "Mal Usuario", "whatever")

        self.assertEqual(cm.exception.reason, "Invalid user")
        
    def test_authenticate_wrong_password(self):
        with self.assertRaises(Spotifice.AuthError) as cm:
            self.sut.authenticate(self.dummy_render, self._test_username, "Mala Password")

        self.assertEqual(cm.exception.reason, "Invalid password")

class PlaylistManagerTests(IceTestCase):
    server_port = 10010  

    def setUp(self):
        
        # users.json minimo
        users_path = Path("test/users.json")
        users_path.parent.mkdir(parents=True, exist_ok=True)

        username = "user"
        password = "secret"
        salt = "1239459d33341643"
        digest = hashlib.md5((password + salt).encode("utf-8")).hexdigest()

        users = {
            username: {
                "fullname": "Test user Alberto",
                "email": "testalberto.user@example.com",
                "is_premium": False,
                "created_at": "2026-01-01T00:00:00Z",
                "salt": salt,
                "digest": digest,
            }
        }
        users_path.write_text(json.dumps(users), encoding="utf-8")

        server_props = {
            'MediaServerAdapter.Endpoints': f'tcp -p {self.server_port}',
            'MediaServer.Content': 'media',
            'MediaServer.Playlists': 'playlists',
            'MediaServer.UsersFile': str(users_path),
            'MediaServer.Identity': 'mediaServer1'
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