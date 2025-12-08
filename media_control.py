#!/usr/bin/env python3

import sys
from time import sleep

import Ice

# Usamos la version v1 del Slice
Ice.loadSlice('-I{} spotifice_v1.ice'.format(Ice.getSliceDir()))
import Spotifice  # type: ignore # noqa: E402


def get_proxy(ic, property, cls):
    proxy = ic.propertyToProxy(property)

    for _ in range(5):
        try:
            proxy.ice_ping()
            break
        except Ice.ConnectionRefusedException:
            sleep(0.5)

    object = cls.checkedCast(proxy)
    if object is None:
        raise RuntimeError(f'Invalid proxy for {property}')

    return object


def main(ic):
    server = get_proxy(ic, 'MediaServer.Proxy', Spotifice.MediaServerPrx)
    render = get_proxy(ic, 'MediaRender.Proxy', Spotifice.MediaRenderPrx)

    # 1. Listar pistas
    print("\nFetching all tracks...")
    tracks = server.get_all_tracks()
    for i, t in enumerate(tracks):
        print(f"{i}: {t.id}  ->  {t.title}")

    if not tracks:
        print("No tracks found.")
        return

    # Elijo la track de "want you gone" porque es una cancion que tiene letra y
    # asi puedo ver bien el pause y stop.
    track = tracks[38]
    print(f"\nUsing track: {track.id}  ({track.title})")

    # 2. Vincular render con el servidor
    print("\nBinding MediaRender to MediaServer...")
    render.bind_media_server(server)

    # Asegurarnos de que esta todo parado
    print("Ensuring render is stopped...")
    render.stop()

    # 3. Cargar pista en el render
    print(f"\nLoading track into MediaRender: {track.id}")
    render.load_track(track.id)

    # ---- DEMO PLAY / PAUSE / PLAY / STOP / PLAY ----

    # PLAY 1: desde el inicio
    print("\n[PLAY 1] Playing from the beginning...")
    render.play()
    sleep(12)

    # PAUSE
    print("\n[PAUSE] Pausing playback...")
    try:
        render.pause()
    except Spotifice.PlayerError as e:
        print(f"Error on pause(): {e.reason}")
        return

    print("Playback should now be paused. Waiting 3 seconds...")
    sleep(3)

    # PLAY 2: reanudar desde el punto actual
    print("\n[PLAY 2] Resuming with play() after pause (should continue where it left off)...")
    try:
        render.play()
    except Spotifice.PlayerError as e:
        print(f"Error on play() after pause: {e.reason}")
        return

    sleep(10)

    # STOP
    print("\n[STOP] Stopping playback...")
    render.stop()
    print("Playback stopped. Waiting 2 seconds...")
    sleep(2)

    # PLAY 3: de nuevo desde el inicio
    print("\n[PLAY 3] Playing again after stop() (should start from the beginning)...")
    try:
        render.play()
    except Spotifice.PlayerError as e:
        print(f"Error on play() after stop: {e.reason}")
        return

    sleep(5)

    print("\n[FINAL STOP] Stopping playback and exiting demo...")
    render.stop()


if __name__ == '__main__':
    if len(sys.argv) < 2:
        sys.exit("Usage: media_control.py <config-file>")

    with Ice.initialize(sys.argv[1]) as communicator:
        main(communicator)