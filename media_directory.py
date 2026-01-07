#!/usr/bin/env python3

import sys
import logging
import threading


import Ice

Ice.loadSlice(f"-I{Ice.getSliceDir()} spotifice_v3.ice")
import Spotifice  # type: ignore  # noqa: E402

import IceStorm  # type: ignore  # noqa: E402

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("MediaDirectory")

class MediaDirectoryI(Spotifice.MediaDirectory):

    def __init__(self):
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
        with self._lock:

            removed_server = self._servers.pop(self._proxy_id(proxy), None)
            removed_render = self._renders.pop(self._proxy_id(proxy), None)

            if removed_server is not None:
                logger.info("server_down: MediaServer %s", proxy.ice_toString())
            
            elif removed_render is not None:
                logger.info("server_down: MediaRender %s", proxy.ice_toString())
            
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
    

def _get_prop(ic: Ice.Communicator, name: str, default: str) -> str:
    value = ic.getProperties().getProperty(name)
    return value if value else default

def main(ic):

    identity_str = _get_prop(ic, "MediaDirectory.Identity", "directory")
    discovery_topic_name = _get_prop(ic, "Discovery.TopicName", "DiscoveryTopic")

    # Adapter
    adapter = ic.createObjectAdapter("MediaDirectoryAdapter")
    servant = MediaDirectoryI()
    identidad_objeto = Ice.stringToIdentity(identity_str)

    directory_proxy = adapter.add(servant, identidad_objeto)
    typed_directory_proxy = Spotifice.MediaDirectoryPrx.uncheckedCast(directory_proxy)

    adapter.activate()

    logger.info("MediaDirectory ready: %s", typed_directory_proxy.ice_toString())

    # IceStorm TopicManager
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

    # Manejo con los topic
    try:
        topic = topic_manager.retrieve(discovery_topic_name)
        logger.info("Using existing topic '%s'", discovery_topic_name)

    except IceStorm.NoSuchTopic:
        topic = topic_manager.create(discovery_topic_name)
        logger.info("Created topic '%s'", discovery_topic_name)

    # Suscribirse: el subscriber es un ObjectPrx al AnnounceListener (nuestro directory)
    subscriber = typed_directory_proxy
    qos = {}  # No uso QoS especial, esto lo hago para en subscribeAndGetPublisher usar
    # los valores por defecto al suscribirme (como quiero recibir los eventos de ese topic)

    try:
        topic.subscribeAndGetPublisher(qos, subscriber)
        logger.info("Subscribed to the discovery topic: '%s'", discovery_topic_name)

    except IceStorm.AlreadySubscribed:
        logger.warning("Already subscribed to the topic: '%s'", discovery_topic_name)
    
    try:
        ic.waitForShutdown()

    finally:

        try:
            topic.unsubscribe(subscriber)
            logger.info("Unsubscribed from the topic: '%s'", discovery_topic_name)

        except Exception:
            logger.exception("Failed to unsubscribe from the topic: '%s'", discovery_topic_name)

if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit("Usage: media_directory.py <config-file>")

    try:
        with Ice.initialize(sys.argv[1]) as communicator:
            main(communicator)
    except KeyboardInterrupt:
        logger.info("Server interrupted by user.")