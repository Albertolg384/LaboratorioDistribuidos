#!/usr/bin/env python3

import calendar
import hashlib
import secrets
import json
import logging
import sys
from datetime import datetime
import time
from pathlib import Path
import uuid

import Ice

Ice.loadSlice('-I{} spotifice_v3.ice'.format(Ice.getSliceDir()))
import Spotifice  # type: ignore # noqa: E402

import IceStorm  # type: ignore # noqa: E402


logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("MediaServer")


def parse_utc_format_to_timestamp(value: str) -> int:
    """
    Parse UTC format like '2025-12-30T00:00:00Z' to unix timestamp (seconds).
    """
    try:
        dt = datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ")
        return int(calendar.timegm(dt.timetuple()))
    except Exception as e:
        raise ValueError(f"Invalid datetime '{value}': {e}")

def parse_ddmmyyyy_to_timestamp(value: str) -> int:
    """
    Parse '30-12-2025' to unix timestamp (seconds), treated as UTC.
    """
    try:
        dt = datetime.strptime(value, "%d-%m-%Y")
        return int(calendar.timegm(dt.timetuple()))
    except Exception as e:
        raise ValueError(f"Invalid date '{value}': {e}")

def verify_password(password: str, salt: str, digest: str) -> bool:
    calc = hashlib.md5((password + salt).encode("utf-8")).hexdigest()
    return secrets.compare_digest(calc, digest)

class StreamedFile:
    def __init__(self, track_info: Spotifice.TrackInfo, media_dir):
        self.track = track_info
        filepath = media_dir / track_info.filename

        try:
            self.file = open(filepath, 'rb')
        except Exception as e:
            raise Spotifice.IOError(track_info.filename, f"Error opening media file: {e}")

    def read(self, size) -> bytes:
        return self.file.read(size)

    def close(self) -> None:
        try:
            if self.file:
                self.file.close()
        except Exception as e:
            logger.error(f"Error closing file for track '{self.track.id}': {e}")

class SecureStreamManagerI(Spotifice.SecureStreamManager):
    """
    Per session object (per client). Implements a session + SecureStreamManager.
    """

    def __init__(self, media_server: "MediaServerI", user_info: Spotifice.UserInfo):
        self._server = media_server
        self._user_info = user_info
        self._stream = None # StreamedFile o None

    # ---- Session ----
    def get_user_info(self, current=None):
        return self._user_info
    
    def close(self, current=None):
        # Idempotente: cierro stream si lo hay y elimino/destruyo ese objeto remoto
        self.close_stream(current)
        try:
            if current is not None:
                current.adapter.remove(current.id)
                logger.info(
                    "Session closed and SecureStreamManager eliminated: %s",
                    Ice.identityToString(current.id),
                )
        except Exception as e:
            # close() debe ser idempotente: si ya no existe se ignorara
            logger.warning("SecureStreamManager remove failed (ignored): %s", e)

    # ---- SecureStreamManager ----
    def open_stream(self, track_id, current=None):
        self._server.ensure_track_exists(track_id)

        # Si habia otro stream abierto, lo cierro
        self.close_stream(current)

        track = self._server.tracks[track_id]
        self._stream = StreamedFile(track, self._server.media_dir)

        logger.info(
            "User '%s' open_stream(track='%s')",
            self._user_info.username,
            track_id
        )

    def close_stream(self, current=None):
        if self._stream is not None:
            track_id = self._stream.track.id
            self._stream.close()
            self._stream = None

            session_id = Ice.identityToString(current.id) if current else "unknown"

            logger.info(
                "Closed stream: session='%s', user='%s', track='%s'",
                session_id,
                self._user_info.username,
                track_id,
            )

    def get_audio_chunk(self, chunk_size, current=None):
        if self._stream is None:
            raise Spotifice.StreamError(reason="No open stream")
        
        try:
            data = self._stream.read(chunk_size)

            if not data:

                logger.info(
                    "Track exhausted for user '%s': '%s'",
                    self._user_info.username,
                    self._stream.track.id,
                )

                self.close_stream(current)

            return data
        
        except Exception as e:
            raise Spotifice.IOError(
                self._stream.track.filename, f"Error reading file: {e}"
            )

class MediaServerI(Spotifice.MediaServer):
    def __init__(self, media_dir, playlist_dir, users_file):
        self.media_dir = Path(media_dir)
        self.playlist_dir = Path(playlist_dir)
        self.users_file = Path(users_file)

        self.tracks = {}
        
        # playlists
        self.playlists = {}

        # users
        self.users = {}

        # Contador para identidades de sesion
        self.session_counter = 0

        self.load_media()
        self.load_playlists()
        self.load_users()

    # ---- Metodos de apoyo ----
    def ensure_track_exists(self, track_id)-> None:
        if track_id not in self.tracks:
            raise Spotifice.TrackError(track_id, "Track not found")

    def load_media(self)-> None:
        for filepath in sorted(Path(self.media_dir).iterdir()):
            if not filepath.is_file() or filepath.suffix.lower() != ".mp3":
                continue

            self.tracks[filepath.name] = self.track_info(filepath)

        logger.info(f"Load media:  {len(self.tracks)} tracks")

    @staticmethod
    def track_info(filepath) -> Spotifice.TrackInfo:
        return Spotifice.TrackInfo(
            id=filepath.name,
            title=filepath.stem,
            filename=filepath.name)
    
    # Carga de playlists

    def load_playlists(self) -> None:
        if not self.playlist_dir.exists():
            logger.warning(f"Playlist directory does not exist: {self.playlist_dir}")
            return

        loaded_playlist_counter = 0
        for filepath in sorted(self.playlist_dir.iterdir()):
            if not filepath.is_file() or filepath.suffix.lower() not in {".playlist", ".json"}:
                continue

            try:
                data = json.loads(filepath.read_text(encoding="utf-8"))
                playlist_id = str(data["id"])
                name = str(data.get("name", ""))
                description = str(data.get("description", ""))
                owner = str(data.get("owner", ""))

                created_at_str = str(data.get("created_at", ""))
                try:
                    created_at = parse_ddmmyyyy_to_timestamp(created_at_str)
                except Exception:
                    created_at = parse_utc_format_to_timestamp(created_at_str)

                track_ids = data.get("track_ids", [])
                # Advierto a traves de logs si alguna pista no existe en el MediaServer.
                # Construyo una lista de tracks validos
                valid_track_ids = []
                for tid in track_ids:
                    tid = str(tid)
                    if tid in self.tracks:
                        valid_track_ids.append(tid)
                    else:
                        logger.warning(
                            f"Playlist '{playlist_id}' references unknown track '{tid}'"
                        )
                if not valid_track_ids:
                    logger.warning(
                        "Playlist '%s' has no valid tracks after filtering", playlist_id
                    )

                playlist = Spotifice.Playlist(
                    id=str(playlist_id),
                    name=str(name),
                    description=str(description),
                    owner=str(owner),
                    created_at=created_at,
                    track_ids=valid_track_ids,
                )

                self.playlists[playlist_id] = playlist
                loaded_playlist_counter += 1

            except Exception as e:
                logger.error(f"Error loading playlist from '{filepath}': {e}")

        logger.info(f"Load playlists: {loaded_playlist_counter} playlists")
    
    # Carga de usuarios

    def load_users(self) -> None:
        try:
            raw = self.users_file.read_text(encoding="utf-8")
            data = json.loads(raw)
        except Exception as e:
            raise Spotifice.IOError(str(self.users_file), f"Error loading users file: {e}")

        loaded_users_counter = 0
        for username, user_data in data.items():
            try:
                username = str(username)
                fullname = str(user_data["fullname"])
                email = str(user_data["email"])
                is_premium = bool(user_data["is_premium"])
                created_at_str = str(user_data["created_at"])
                salt = str(user_data["salt"])
                digest = str(user_data["digest"])

                created_at = parse_utc_format_to_timestamp(created_at_str)

                info = Spotifice.UserInfo(
                    username=username,
                    fullname=fullname,
                    email=email,
                    is_premium=is_premium,
                    created_at=created_at,
                )

                self.users[username] = {
                    "info": info,
                    "salt": salt,
                    "digest": digest,
                }

                loaded_users_counter += 1

            except Exception as e:
                logger.error("Invalid user entry '%s' in users file: %s", username, e)

        logger.info("Load users: %d users", loaded_users_counter)

    def new_session_identity(self) -> Ice.Identity:
        self.session_counter += 1
        return Ice.Identity(name=f"session{self.session_counter}", category="session")
    
    # ---- MusicLibrary ----
    def get_all_tracks(self, current=None):
        return list(self.tracks.values())

    def get_track_info(self, track_id, current=None):
        self.ensure_track_exists(track_id)
        return self.tracks[track_id]
    
    # PlaylistManager
    def get_all_playlists(self, current=None):
        # idempotente: devuelvo todas las playlists conocidas
        return list(self.playlists.values())

    def get_playlist(self, playlist_id, current=None):
        try:
            return self.playlists[playlist_id]
        except KeyError:
            raise Spotifice.PlaylistError(
                playlist_id, "Playlist not found"
            )
    
    # ---- AuthManager ----
    def authenticate(self, media_render, username, password, current=None):
        """
        Metodo que funciona como una factoria de objetos remotos (SecureStreamManager)
        """
        # Compruebo que el render es alcanzable para el servidor.
        try:
            proxy = media_render.ice_timeout(500)
            proxy.ice_ping()
        except Ice.Exception as e:
            raise Spotifice.BadReference(reason=f"MediaRender not reachable: {e}")

        # Compruebo que sea un usuario valido
        if username not in self.users:
            raise Spotifice.AuthError(username, "Invalid user")

        user_data = self.users[username]
        salt = user_data["salt"]
        digest = user_data["digest"]

        # Compruebo la password
        if not verify_password(password, salt, digest):
            raise Spotifice.AuthError(username, "Invalid password")

        # Creo el objeto de la sesion (SecureStreamManager) y devuelvo el proxy
        # que realmente necesito
        if current is None:
            raise RuntimeError("remote invocation required")

        session_identity = self.new_session_identity()
        servant = SecureStreamManagerI(self, user_data["info"])
        session_proxy = current.adapter.add(servant, session_identity)
        typed_session_proxy = Spotifice.SecureStreamManagerPrx.uncheckedCast(session_proxy)

        logger.info("Authenticated user '%s'. Session: %s", username, typed_session_proxy)
        return typed_session_proxy
    
    # ---- MediaFinder ----
    def find_track(self, track_id, listener, current=None):
        """
        Si tengo la pista, aviso al listener.
        """
        if listener is None:
            return

        if track_id in self.tracks:
            
            try:
                track = self.tracks[track_id]
                listener.track_found(track, self._self_prx)
                logger.info("Finder: track_found('%s')", track_id)

            except Ice.Exception as e:
                logger.warning("Finder failed calling listener.track_found: %s", e)

    def find_playlist(self, playlist_id, listener, current=None):
        """
        Si tengo la playlist, aviso al listener.
        """
        if listener is None:
            return

        if playlist_id in self.playlists:

            try:
                playlist = self.playlists[playlist_id]
                listener.playlist_found(playlist, self._self_prx)
                logger.info("Finder: playlist_found('%s')", playlist_id)

            except Ice.Exception as e:
                logger.warning("Finder failed calling listener.playlist_found: %s", e)
    
    # Se actualiza desde main para que MediaFinder pueda enviar track_found o
    # playlist_found con ese proxy
    def _set_self_proxy(self, proxy: Spotifice.MediaServerPrx) -> None:
        self._self_prx = proxy
    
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
    
def main(ic):
    properties = ic.getProperties()

    media_dir = properties.getPropertyWithDefault(
        'MediaServer.Content',
        'media'
    )

    playlist_dir = properties.getPropertyWithDefault(
        'MediaServer.Playlists',
        'playlists'
    )

    users_file = properties.getPropertyWithDefault(
        'MediaServer.UsersFile',
        'users.json'
    )

    identity_str = _get_prop(ic, "MediaServer.Identity", str(uuid.uuid4()))
    discovery_topic_name = _get_prop(ic, "Discovery.TopicName", "DiscoveryTopic")
    finder_topic_name = _get_prop(ic, "Finder.TopicName", "FinderTopic")
    announce_interval = _get_int_prop(ic, "Discovery.AnnounceIntervalSecs", 15)

    adapter = ic.createObjectAdapter("MediaServerAdapter")

    servant = MediaServerI(
        Path(media_dir),
        Path(playlist_dir),
        Path(users_file)
    )

    server_proxy = adapter.add(
        servant,
        Ice.stringToIdentity(identity_str)
    )
    
    typed_server_proxy = Spotifice.MediaServerPrx.uncheckedCast(server_proxy)

    servant._set_self_proxy(typed_server_proxy)

    adapter.activate()

    logger.info("MediaServer ready: %s", typed_server_proxy.ice_toString())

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

    # ---- Finder topic (subscriber) ----

    try:
        finder_topic = topic_manager.retrieve(finder_topic_name)
        logger.info("Using existing finder topic '%s'", finder_topic_name)
        
    except IceStorm.NoSuchTopic:
        finder_topic = topic_manager.create(finder_topic_name)
        logger.info("Created finder topic '%s'", finder_topic_name)

    finder_subscriber = Spotifice.MediaFinderPrx.uncheckedCast(
        typed_server_proxy
    )

    qos = {} # No uso QoS especial, esto lo hago para en subscribeAndGetPublisher usar
    # los valores por defecto al suscribirme (como quiero recibir los eventos de ese topic)

    try:
        finder_topic.subscribeAndGetPublisher(qos, finder_subscriber)
        logger.info("Subscribed to the finder topic: '%s'", finder_topic_name)

    except IceStorm.AlreadySubscribed:
        logger.warning("Already subscribed to the finder topic: '%s'", finder_topic_name)

    try:
        # Anuncio inicial para obtener los que estan levantados
        try:
            announce_publisher.server_up(typed_server_proxy)
            logger.info("Announced server_up: %s", typed_server_proxy.ice_toString())

        except Ice.Exception as e:
            logger.warning("Initial announce server_up failed: %s", e)

        while True:
            # Eperar el intervalo indicado entre anuncios (y permite terminar la
            # comunicacion si shutdown) Habra al menos 1 segundo entre anuncios.

            for _ in range(max(1, announce_interval)):
                if ic.isShutdown():
                    raise KeyboardInterrupt()
                time.sleep(1)

            # Anunciamiento periodico
            try:
                announce_publisher.server_up(typed_server_proxy)
                
            except Ice.Exception as e:
                logger.warning("Periodic announce server_up failed: %s", e)

    except KeyboardInterrupt:
        logger.info("Server interrupted by user.")

    finally:
        # Anuncio final para informar los que ya no estan levantados
        try:
            announce_publisher.server_down(typed_server_proxy)
            logger.info("Announced server_down: %s", typed_server_proxy.ice_toString())

        except Ice.Exception as e:
            logger.warning("Announce server_down failed: %s", e)

 
        try:
            finder_topic.unsubscribe(finder_subscriber)
            logger.info("Unsubscribed from finder topic: '%s'", finder_topic_name)

        except Exception:
            logger.exception("Failed to unsubscribe from finder topic")

        try:
            ic.shutdown()

        except Exception:
            pass

        logger.info("Shutdown")


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit("Usage: media_server.py <config-file>")

    try:
        with Ice.initialize(sys.argv[1]) as communicator:
            main(communicator)
    except KeyboardInterrupt:
        logger.info("Server interrupted by user.")
