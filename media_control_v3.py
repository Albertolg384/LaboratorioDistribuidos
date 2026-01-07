#!/usr/bin/env python3

import sys
from time import sleep

import Ice

Ice.loadSlice('-I{} spotifice_v3.ice'.format(Ice.getSliceDir()))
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

def print_status(render: Spotifice.MediaRenderPrx, label: str):
    status = render.get_status()

    # Obtener el enum que sea de PlaybackState a una cadena legible
    if status.state == Spotifice.PlaybackState.STOPPED:
        state_name = "STOPPED"
    elif status.state == Spotifice.PlaybackState.PLAYING:
        state_name = "PLAYING"
    elif status.state == Spotifice.PlaybackState.PAUSED:
        state_name = "PAUSED"
    else:
        state_name = f"UNKNOWN({status.state})"
    
    print(
        f"[STATUS - {label}] "
        f"state={state_name}, "
        f"current_track_id='{status.current_track_id}', "
        f"repeat={status.repeat}"
    )


def pick_first_alive(proxys):
    """
    Devuelve el primer proxy que responde a ping().
    """
    for proxy in proxys:
        try:
            proxy.ice_timeout(500).ice_ping()
            return proxy
        except Ice.Exception:
            continue
    return None

def main(ic):

    directory = get_proxy(ic, "MediaDirectory.Proxy", Spotifice.DirectoryPrx)

    # Credenciales
    username = ic.getProperties().getProperty("Spotifice.Username")
    password = ic.getProperties().getProperty("Spotifice.Password")

    print(username)
    print(password)

    print("\nDiscovering MediaServers/MediaRenders from MediaDirectory...")
    servers = directory.get_media_servers()
    renders = directory.get_media_renders()

    server = pick_first_alive(servers)
    render = pick_first_alive(renders)

    print("\nEstado inicial del reproductor (antes de hacer nada):")
    print_status(render, "initial")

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

    # 2. Autenticar y bindear render con server + stream
    print("\nAuthenticating MediaRender with MediaServer...")
    try:
        stream = server.authenticate(render, username, password)
    except Spotifice.AuthError as e:
        print(f"AuthError: {e.reason}")
        return
    except Spotifice.BadReference as e:
        print(f"BadReference: {e.reason}")
        return

    print("Binding MediaRender to MediaServer with SecureStreamManager...")
    render.bind_media_server(server, stream)

    # Asegurarnos de que esta todo parado
    print("Ensuring render is stopped...")
    render.stop()
    print_status(render, "after stop()")

    print("\nComprobando modo repeat por defecto (debería ser False)...")
    print_status(render, "before set_repeat")

    print("\nActivando repeat con set_repeat(True)...")
    render.set_repeat(True)
    print_status(render, "after set_repeat(True)")

    print("\nDesactivando repeat con set_repeat(False)...")
    render.set_repeat(False)
    print_status(render, "after set_repeat(False)")

    # 3. Cargar pista en el render
    print(f"\nLoading track into MediaRender: {track.id}")
    render.load_track(track.id)
    print_status(render, "after load_track")

    # ---- DEMO PLAY / PAUSE / PLAY / STOP / PLAY ----

    # PLAY 1: desde el inicio
    print("\n[PLAY 1] Playing from the beginning...")
    render.play()
    print_status(render, "after PLAY 1")
    sleep(12)

    # PAUSE
    print("\n[PAUSE] Pausing playback...")
    try:
        render.pause()
    except Spotifice.PlayerError as e:
        print(f"Error on pause(): {e.reason}")
        return

    print_status(render, "after PAUSE")
    print("Playback should now be paused. Waiting 3 seconds...")
    sleep(3)

    # PLAY 2: reanudar desde el punto actual
    print("\n[PLAY 2] Resuming with play() after pause (should continue where it left off)...")
    try:
        render.play()
    except Spotifice.PlayerError as e:
        print(f"Error on play() after pause: {e.reason}")
        return

    print_status(render, "after PLAY 2 (resume)")
    sleep(10)

    # STOP
    print("\n[STOP] Stopping playback...")
    render.stop()
    print_status(render, "after STOP")
    print("Playback stopped. Waiting 2 seconds...")
    sleep(2)

    # Re-activar repeat y comprobar que el status lo refleja
    print("\nActivando repeat de nuevo con set_repeat(True)...")
    render.set_repeat(True)
    print_status(render, "after set_repeat(True) again")

    # PLAY 3: de nuevo desde el inicio
    print("\n[PLAY 3] Playing again after stop() (should start from the beginning)...")
    try:
        render.play()
    except Spotifice.PlayerError as e:
        print(f"Error on play() after stop: {e.reason}")
        return
    
    print_status(render, "after PLAY 3")
    sleep(5)

    print("\n[FINAL STOP] Stopping playback and exiting demo...")
    render.stop()
    print_status(render, "final")
    stream.close()

if __name__ == '__main__':
    if len(sys.argv) < 2:
        sys.exit("Usage: media_control.py <config-file>")

    with Ice.initialize(sys.argv[1]) as communicator:
        main(communicator)