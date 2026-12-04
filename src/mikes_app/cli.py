"""Command line: ``mikes-app serve``."""

import argparse
import threading
import time
import webbrowser

from mikes_app.store import fs
from mikes_app.store.profiles import create_profile, list_profiles


def serve(args) -> None:
    import uvicorn

    from mikes_app.server.app import create_app

    root = fs.data_root(args.data)
    if not list_profiles(root):
        create_profile(root, "Me", pid="me")
    print(f"data: {root}", flush=True)
    config = uvicorn.Config(create_app(root), host=args.host, port=args.port, workers=1, log_level="info")
    server = uvicorn.Server(config)
    if not args.no_browser:
        url = f"http://{'127.0.0.1' if args.host in ('0.0.0.0', '::') else args.host}:{args.port}/"

        def open_when_up():
            while not server.started and not server.should_exit:
                time.sleep(0.1)
            if server.started:
                webbrowser.open(url)

        threading.Thread(target=open_when_up, daemon=True).start()
    try:
        server.run()
    except KeyboardInterrupt:  # uvicorn re-raises Ctrl-C after its own clean shutdown
        pass


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(prog="mikes-app")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("serve", help="run the local server and open the app in a browser")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--data", help="data root (default: $MIKES_APP_HOME or ~/mikes-app-data)")
    p.add_argument("--no-browser", action="store_true")
    p.set_defaults(func=serve)

    args = parser.parse_args(argv)
    args.func(args)


if __name__ == "__main__":
    main()
