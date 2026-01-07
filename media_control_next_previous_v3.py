#!/usr/bin/env python3

import sys
from time import sleep

import Ice

Ice.loadSlice('-I{} spotifice_v3.ice'.format(Ice.getSliceDir()))
import Spotifice  # type: ignore # noqa: E402


def get_proxy(ic, property_name, cls):
    proxy = ic.propertyToProxy(property_name)

    for _ in range(5):
        try:
            proxy.ice_ping()
            break
        except Ice.ConnectionRefusedException:
            sleep(0.5)

    obj = cls.checkedCast(proxy)
    if obj is None:
        raise RuntimeError(f'Invalid proxy for {property_name}')

    return obj


def state_to_str(state_enum: Spotifice.PlaybackState) -> str:
    if state_enum == Spotifice.PlaybackState.STOPPED:
        return "STOPPED"
    if state_enum == Spotifice.PlaybackState.PLAYING:
        return "PLAYING"
    if state_enum == Spotifice.PlaybackState.PAUSED:
        return "PAUSED"
    return f"UNKNOWN({state_enum})"


def print_status(render: Spotifice.MediaRenderPrx, label: str):
    status = render.get_status()
    state_name = state_to_str(status.state)
    print(
        f"[STATUS - {label}] "
        f"state={state_name}, "
        f"current_track_id='{status.current_track_id}', "
        f"repeat={status.repeat}"
    )


def print_current_track(render: Spotifice.MediaRenderPrx, label: str):
    track = render.get_current_track()
    if track is None:
        print(f"[TRACK  - {label}] <no track loaded>")
    else:
        print(
            f"[TRACK  - {label}] id='{track.id}', title='{track.title}'"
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

    print("Spotifice v3 demo: playlist + next + previous\n")

    print("\nDiscovering MediaServers/MediaRenders from MediaDirectory...")
    servers = directory.get_media_servers()
    renders = directory.get_media_renders()

    server = pick_first_alive(servers)
    render = pick_first_alive(renders)

    # Asegurar que render esta parado
    render.stop()
    print_status(render, "initial")

    # 1) Listo playlists y elegir la primera
    print("\nObteniendo playlists disponibles...")
    playlists = server.get_all_playlists()
    if not playlists:
        print("No hay playlists disponibles en el servidor.")
        return

    for i, pl in enumerate(playlists):
        print(f"{i}: id='{pl.id}', name='{pl.name}', tracks={len(pl.track_ids)}")

    playlist = playlists[0]
    print(f"\nUsando playlist: id='{playlist.id}', name='{playlist.name}'")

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

    # 3) Cargo playlist en el render
    print(f"\nCargando playlist '{playlist.id}' en el MediaRender...")
    render.load_playlist(playlist.id)
    print_current_track(render, "después de load_playlist")
    print_status(render, "after load_playlist")

    # 4) Activo repeat = False para empezar
    print("\nDesactivando repeat (set_repeat(False))...")
    render.set_repeat(False)
    print_status(render, "after set_repeat(False)")

    # 5) Reproduzco la primera pista
    print("\n[PLAY] Reproduciendo primera pista de la playlist...")
    render.play()
    print_status(render, "after first play")
    sleep(3)

    # 6) Hago dos next() seguidos
    print("\n[NEXT 1] next(): debería pasar a la segunda pista...")
    render.next()
    print_current_track(render, "after NEXT 1")
    print_status(render, "after NEXT 1")
    sleep(2)

    print("\n[NEXT 2] next(): debería pasar a la tercera pista (si existe)...")
    render.next()
    print_current_track(render, "after NEXT 2")
    print_status(render, "after NEXT 2")
    sleep(2)

    # 7) Hago previous() una vez
    print("\n[PREVIOUS 1] previous(): debería volver a la pista anterior...")
    render.previous()
    print_current_track(render, "after PREVIOUS 1")
    print_status(render, "after PREVIOUS 1")
    sleep(2)

    # 8) Avanzo hasta el final de la playlist con repeat=False
    print("\nAvanzando hasta la última pista con repeat=False...")
    # Hago varios next() para llegar al final.
    for _ in range(20):  # Tamanio grande para llegar al final
        before = render.get_current_track()
        render.next()
        after = render.get_current_track()
        if before.id == after.id:
            # No ha avanzado: estamos al final sin repeat
            break

    print_current_track(render, "al final de la playlist (repeat=False)")
    print_status(render, "at end repeat=False")

    print("\n[NEXT at end, repeat=False] Llamando a next() en el final con repeat=False...")
    before = render.get_current_track()
    render.next()
    after = render.get_current_track()
    print_current_track(render, "after NEXT at end (repeat=False)")
    if before.id == after.id:
        print("Correcto: next() no ha cambiado la pista al final con repeat=False")
    else:
        print("ERROR: next() cambió de pista al final con repeat=False")

    # 9) Activo repeat y pruebo que next() vuelve al principio
    print("\nActivando repeat (set_repeat(True))...")
    render.set_repeat(True)
    print_status(render, "after set_repeat(True)")

    print("\n[NEXT at end, repeat=True] Llamando a next() en el final con repeat=True...")
    before = render.get_current_track()
    render.next()
    after = render.get_current_track()
    print_current_track(render, "after NEXT at end (repeat=True)")
    if before.id != after.id:
        print("Correcto: next() ha cambiado de pista al principio con repeat=True")
    else:
        print("ERROR: next() no cambió de pista al final con repeat=True")

    print_status(render, "final")

    

    render.stop()
    stream.close()

if __name__ == '__main__':
    if len(sys.argv) < 2:
        sys.exit("Usage: media_control.py <config-file>")

    with Ice.initialize(sys.argv[1]) as communicator:
        main(communicator)