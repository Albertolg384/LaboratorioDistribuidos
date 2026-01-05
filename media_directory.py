#!/usr/bin/env python3

import sys
import logging
import threading


import Ice

Ice.loadSlice(f"-I{Ice.getSliceDir()} spotifice_v3.ice")
import Spotifice  # type: ignore  # noqa: E402

logger = logging.getLogger("MediaDirectory")

class MediaDirectoryI(Spotifice.MediaDirectory):

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._servers = {}
        self._renders = {}

    def _proxy_id(self, proxy) -> str:
        return proxy.ice_toString()

    # --- AnnounceListener ---
    def server_up(self, proxy, current=None) -> None:
        server = Spotifice.MediaServerPrx.checkedCast(proxy)
        render = Spotifice.MediaRenderPrx.checkedCast(proxy)

        with self._lock:

            if server is not None:
                self._servers[self._proxy_id(server)] = server
                logger.info("server_up: MediaServer %s", server.ice_toString())

            elif render is not None:
                self._renders[self._proxy_id(render)] = render
                logger.info("server_up: MediaRender %s", render.ice_toString())

            else:
                logger.warning("server_up: proxy no contemplado (ni MediaServer ni MediaRender): %s",
                               proxy.ice_toString())

    def server_down(self, proxy, current=None) -> None:
        server = Spotifice.MediaServerPrx.checkedCast(proxy)
        render = Spotifice.MediaRenderPrx.checkedCast(proxy)

        with self._lock:

            if server is not None:
                self._servers.pop(self._proxy_id(server), None)
                logger.info("server_down: MediaServer %s", server.ice_toString())
            
            elif render is not None:
                self._renders.pop(self._proxy_id(render), None)
                logger.info("server_down: MediaRender %s", render.ice_toString())
            
            else:
                logger.warning("server_down: proxy no contemplado (ni MediaServer ni MediaRender): %s",
                               proxy.ice_toString())
    
    # --- Directory ---

    def get_media_servers(self, current=None):
        with self._lock:
            return list(self._servers.values())

    def get_media_renders(self, current=None):
        with self._lock:
            return list(self._renders.values())

def main(ic):
    print("Ver estructura main")

if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit("Usage: media_directory.py <config-file>")

    try:
        with Ice.initialize(sys.argv[1]) as communicator:
            main(communicator)
    except KeyboardInterrupt:
        logger.info("Server interrupted by user.")