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

    print("Demo: repeat con pista individual (sin playlist)\n")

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

    tracks = server.get_all_tracks()
    if not tracks:
        print("No hay pistas disponibles en el servidor.")
        return

    track = tracks[0]
    print(f"Usando pista: id='{track.id}', title='{track.title}'")

    render.load_track(track.id)
    print_track(render, "después de load_track")
    print_status(render, "after load_track")

    # repeat = False
    print("\n--- CASO 1: repeat = False ---")
    print("Configurando repeat=False...")
    render.set_repeat(False)
    print_status(render, "after set_repeat(False)")

    print("Lanzando play() una vez. Cuando termine la pista, NO debe volver a sonar.")
    render.play()
    print_status(render, "after play() (repeat=False)")

    print("\n> Espera a que termine la pista.")
    print("> Luego pulsa ENTER para ver el estado actual.")
    input()
    print_status(render, "después de terminar pista (repeat=False)")

    # repeat = True
    print("\n--- CASO 2: repeat = True ---")
    print("Configurando repeat=True...")
    render.set_repeat(True)
    print_status(render, "after set_repeat(True)")

    print(
        "Lanzando play() de nuevo. Cuando termine la pista, "
        "debería volver a empezar automáticamente en bucle."
    )
    render.play()
    print_status(render, "after play() (repeat=True)")

    print(
        "\n> Deja sonar un rato. Deberías notar que al terminar, la pista se reinicia sola."
    )
    print("> Cuando quieras parar la demo, pulsa ENTER y se hará stop().")
    input()

    render.stop()
    print_status(render, "final")
    stream.close()
    print("\nFin demo pista individual")


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit("Usage: media_control_single_repeat.py <config-file>")

    with Ice.initialize(sys.argv[1]) as ic:
        main(ic)
