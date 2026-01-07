#!/usr/bin/env python3

import sys
from time import sleep

import Ice

Ice.loadSlice('-I{} spotifice_v3.ice'.format(Ice.getSliceDir()))
import Spotifice  # type: ignore # noqa: E402


def get_proxy(ic, prop, cls):
    proxy = ic.propertyToProxy(prop)
    for _ in range(5):
        try:
            proxy.ice_ping()
            break
        except Ice.ConnectionRefusedException:
            sleep(0.5)

    obj = cls.checkedCast(proxy)
    if obj is None:
        raise RuntimeError(f"Invalid proxy for {prop}")

    return obj


def state_str(state):
    if state == Spotifice.PlaybackState.STOPPED:
        return "STOPPED"
    if state == Spotifice.PlaybackState.PLAYING:
        return "PLAYING"
    if state == Spotifice.PlaybackState.PAUSED:
        return "PAUSED"
    return f"UNKNOWN({state})"


def print_status(render, label):
    s = render.get_status()
    print(
        f"[STATUS - {label}] state={state_str(s.state)}, "
        f"current_track_id='{s.current_track_id}', repeat={s.repeat}"
    )


def print_track(render, label):
    t = render.get_current_track()
    if t is None:
        print(f"[TRACK  - {label}] <no track loaded>")
    else:
        print(f"[TRACK  - {label}] id='{t.id}', title='{t.title}'")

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

    print("Demo: repeat con playlist ===\n")

    print("\nDiscovering MediaServers/MediaRenders from MediaDirectory...")
    servers = directory.get_media_servers()
    renders = directory.get_media_renders()

    server = pick_first_alive(servers)
    render = pick_first_alive(renders)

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
    
    render.stop()
    print_status(render, "initial")

    playlists = server.get_all_playlists()
    if not playlists:
        print("No hay playlists disponibles en el servidor.")
        return

    # Uso la primera playlist disponible
    pl = playlists[0]
    print(
        f"Usando playlist: id='{pl.id}', name='{pl.name}', "
        f"tracks={len(pl.track_ids)}"
    )

    # Cargar playlist (no inicia reproducción)
    render.load_playlist(pl.id)
    print_track(render, "después de load_playlist")
    print_status(render, "after load_playlist")

    # repeat = False
    print("\n--- CASO 1: repeat = False ---")
    print("Configurando repeat=False...")
    render.set_repeat(False)
    print_status(render, "after set_repeat(False)")

    print(
        "\nLanzando play(). Debería reproducir todas las pistas en orden.\n"
        "- Entre pista y pista, el propio render pasará a la siguiente.\n"
        "- Al terminar la ÚLTIMA pista, la reproducción se parará."
    )
    render.play()
    print_status(render, "after play() (repeat=False)")

    print(
        "\n> Deja sonar la playlist (o al menos las primeras pistas).\n"
        "> Cuando creas que ha terminado la última pista, pulsa ENTER para ver el estado."
    )
    input()
    print_status(render, "después de terminar playlist (repeat=False)")
    print_track(render, "después de terminar playlist (repeat=False)")

    # repeat = True
    print("\n--- CASO 2: repeat = True ---")
    print("Configurando repeat=True...")
    render.set_repeat(True)
    print_status(render, "after set_repeat(True)")

    print(
        "\nVolvemos a reproducir desde el principio de la playlist.\n"
        "Cargamos la playlist de nuevo para situarnos en la primera pista."
    )
    render.load_playlist(pl.id)
    print_track(render, "después de load_playlist (repeat=True)")
    print_status(render, "after load_playlist (repeat=True)")

    print(
        "\nLanzando play(). Ahora, cuando termine la última pista, "
        "debería volver automáticamente a la PRIMERA pista y seguir en bucle."
    )
    render.play()
    print_status(render, "after play() (repeat=True)")

    print(
        "\n> Deja sonar varias pistas y, si esperas lo suficiente, "
        "hasta que vuelva a empezar la playlist.\n"
        "> Cuando quieras terminar la demo, pulsa ENTER y se hará stop()."
    )
    input()

    render.stop()
    print_status(render, "final")

    print("\nFin demo playlist ===")


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit("Usage: media_control_playlist_repeat.py <config-file>")

    with Ice.initialize(sys.argv[1]) as ic:
        main(ic)