"""Command line: ``mikes-app`` opens the window, ``mikes-app serve`` serves a browser or phone."""

import argparse
import threading
import time
import webbrowser

from mikes_app.store import fs
from mikes_app.store.profiles import create_profile, list_profiles


def _root(data):
    root = fs.data_root(data)
    if not list_profiles(root):
        create_profile(root, "Me", pid="me")
    return root


def window(args) -> None:
    from mikes_app import desktop

    try:
        desktop.run(_root(args.data), args.port)
    except KeyboardInterrupt:  # Ctrl-C in the terminal; the server has stopped by now
        pass


def serve(args) -> None:
    import uvicorn

    from mikes_app.restart import Relaunch, app_argv
    from mikes_app.server.app import create_app

    root = _root(args.data)
    print(f"data: {root}", flush=True)
    app = create_app(root)
    config = uvicorn.Config(
        app, host=args.host, port=args.port, workers=1, log_level="info", timeout_graceful_shutdown=3
    )
    server = uvicorn.Server(config)
    argv = app_argv("serve", "--host", args.host, "--port", str(args.port), "--data", str(root), "--no-browser")
    app.state.relaunch = Relaunch(argv, args.host, args.port, quit=lambda: setattr(server, "should_exit", True))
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


def import_legacy(args) -> None:
    """Reads the sources only; the library gets copies."""
    from pathlib import Path

    from mikes_app.store import activities
    from mikes_app.store.fs import NotFound, profile_dir

    root = fs.data_root(args.data)
    try:
        profile_dir(root, args.profile)
    except NotFound:
        create_profile(root, args.profile, pid=args.profile)
    added = skipped = 0
    for folder in args.runs + args.rides:
        paths = sorted(Path(folder).expanduser().rglob("*.fit"))
        print(f"{folder}: {len(paths)} FIT files", flush=True)
        for k in range(0, len(paths), 50):
            out = activities.add_files(root, args.profile, [(p.name, p.read_bytes()) for p in paths[k : k + 50]])
            added += len(out["added"])
            skipped += len(out["skipped"])
            print(f"  {min(k + 50, len(paths))} of {len(paths)}", flush=True)
    if args.runs or args.rides:
        print(f"added {added}, skipped {skipped} (already present, duplicates or unreadable)")
    for surface, path in (("road", args.road_table), ("trail", args.trail_table)):
        if path:
            from mikes_app.core.curves import GradeCurve
            from mikes_app.store import curves

            c = curves.add_curve(root, args.profile, GradeCurve.load(path), Path(path).stem, "imported", surface)
            curves.set_current(root, args.profile, **{surface: c["id"]})
            print(f"{surface} grade adjustment: {path} -> {c['id']} (current)")


def install_launcher(args) -> None:
    from mikes_app import launcher

    passed = [*(["--port", str(args.port)] if args.port else []), *(["--data", args.data] if args.data else [])]
    app = launcher.install(passed)
    print(f"installed {app}; Spotlight, Launchpad and Finder now open the app from there")


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(
        prog="mikes-app", description="Without a command, opens Mike's App in a window of its own."
    )
    parser.add_argument("--port", type=int, default=8765, help="the window's local port (a free one if it is busy)")
    parser.add_argument("--data", help="data folder (default: $MIKES_APP_HOME or ~/mikes-app-data)")
    parser.set_defaults(func=window)
    sub = parser.add_subparsers(dest="command")

    p = sub.add_parser("serve", help="run the local server for a browser or a phone, and open it in a browser")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--data", help="data folder (default: $MIKES_APP_HOME or ~/mikes-app-data)")
    p.add_argument("--no-browser", action="store_true")
    p.set_defaults(func=serve)

    p = sub.add_parser("import-legacy", help="copy FIT files and grade tables into a profile (sources untouched)")
    p.add_argument("--profile", default="me", help="profile id; created if missing")
    p.add_argument("--runs", action="append", default=[], metavar="DIR", help="folder of run .fit files")
    p.add_argument("--rides", action="append", default=[], metavar="DIR", help="folder of ride .fit files")
    p.add_argument(
        "--road-table", metavar="FILE", help="grade table to import and make the current road grade adjustment"
    )
    p.add_argument(
        "--trail-table", metavar="FILE", help="grade table to import and make the current trail grade adjustment"
    )
    p.add_argument("--data", help="data folder (default: $MIKES_APP_HOME or ~/mikes-app-data)")
    p.set_defaults(func=import_legacy)

    p = sub.add_parser("install-launcher", help="macOS: add Mike's App to ~/Applications, for Spotlight and the Dock")
    p.add_argument("--port", type=int, help="the port the launcher passes on (default: the window's own default)")
    p.add_argument("--data", help="the data folder the launcher passes on (default: as for mikes-app)")
    p.set_defaults(func=install_launcher)

    args = parser.parse_args(argv)
    args.func(args)


if __name__ == "__main__":
    main()
