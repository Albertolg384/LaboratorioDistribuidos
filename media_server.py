#!/usr/bin/env python3

import calendar
import hashlib
import secrets
import json
import logging
import sys
from datetime import datetime
from pathlib import Path

import Ice

Ice.loadSlice('-I{} spotifice_v2.ice'.format(Ice.getSliceDir()))
import Spotifice  # type: ignore # noqa: E402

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
        self.stream = None # StreamedFile o None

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
    def __init__(self, media_dir, playlist_dir):
        self.media_dir = Path(media_dir)
        self.playlist_dir = Path(playlist_dir)

        self.tracks: dict[str, Spotifice.TrackInfo] = {}
        self.active_streams: dict[str, StreamedFile] = {}   # media_render_id -> StreamedFile
        
        # playlists
        self.playlists: dict[str, Spotifice.Playlist] = {}

        self.load_media()
        self.load_playlists()

    def ensure_track_exists(self, track_id):
        if track_id not in self.tracks:
            raise Spotifice.TrackError(track_id, "Track not found")

    def load_media(self):
        for filepath in sorted(Path(self.media_dir).iterdir()):
            if not filepath.is_file() or filepath.suffix.lower() != ".mp3":
                continue

            self.tracks[filepath.name] = self.track_info(filepath)

        logger.info(f"Load media:  {len(self.tracks)} tracks")

    @staticmethod
    def track_info(filepath):
        return  Spotifice.TrackInfo(
            id=filepath.name,
            title=filepath.stem,
            filename=filepath.name)
    
    # Carga de playlists

    def load_playlists(self):
        if not self.playlist_dir.exists():
            logger.warning(f"Playlist directory does not exist: {self.playlist_dir}")
            return

        count = 0
        for filepath in sorted(self.playlist_dir.iterdir()):
            if not filepath.is_file() or not filepath.suffix.lower().endswith("playlist"):
                continue

            try:
                with filepath.open("r", encoding="utf-8") as f:
                    data = json.load(f)

                playlist_id = data["id"]
                name = data.get("name", "")
                description = data.get("description", "")
                owner = data.get("owner", "")
                created_at_str = data.get("created_at", "").strip()
                track_ids = data.get("track_ids", [])

                # Parseo fecha "dd-mm-aaaa" a timestamp.
                created_at = 0
                if created_at_str:
                    try:
                        dt = datetime.strptime(created_at_str, "%d-%m-%Y")
                        created_at = int(dt.timestamp())
                    except ValueError:
                        logger.warning(
                            f"Invalid created_at format '{created_at_str}' "
                            f"in playlist '{playlist_id}', using 0"
                        )

                # Advierto a traves de logs si alguna pista no existe en el MediaServer.
                # Construyo una lista de tracks validos
                valid_track_ids = []
                for tid in track_ids:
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
                    id=playlist_id,
                    name=name,
                    description=description,
                    owner=owner,
                    created_at=created_at,
                    track_ids=valid_track_ids,
                )

                self.playlists[playlist_id] = playlist
                count += 1

            except Exception as e:
                logger.error(f"Error loading playlist from '{filepath}': {e}")

        logger.info(f"Load playlists: {count} playlists")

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

    adapter = ic.createObjectAdapter("MediaServerAdapter")

    servant = MediaServerI(
        Path(media_dir),
        Path(playlist_dir),
        Path(users_file)
    )

    proxy = adapter.add(
        servant,
        ic.stringToIdentity("mediaServer1")
    )

    logger.info(f"MediaServer: {proxy}")

    adapter.activate()
    ic.waitForShutdown()

    logger.info("Shutdown")


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit("Usage: media_server.py <config-file>")

    try:
        with Ice.initialize(sys.argv[1]) as communicator:
            main(communicator)
    except KeyboardInterrupt:
        logger.info("Server interrupted by user.")
