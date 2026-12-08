"""python -m housefm [--host H] [--port P]: serve the app on the LAN."""
import argparse
import socket

from . import __version__
from .server import CONFIG, Handler, password_file, serve


def main():
    p = argparse.ArgumentParser(prog="housefm", description="The house's speakers, from your phone.")
    p.add_argument("--host", default="0.0.0.0", help="address to listen on (default: every one, so the LAN can reach it)")
    p.add_argument("--port", type=int, default=8050, help="port (default 8050)")
    p.add_argument("--version", action="version", version=f"housefm {__version__}")
    a = p.parse_args()
    srv = serve(a.host, a.port)
    name = socket.gethostname()
    print(f"housefm {__version__}: open http://{name}:{a.port}/ on your phone (settings in {CONFIG}; "
          f"the password, asked once per phone, in {password_file()})", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        Handler.house.mixer.close()


if __name__ == "__main__":
    main()
