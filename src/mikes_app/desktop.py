"""The app in a window of its own: the server in a background thread, the page in the system's web view.

pywebview shows the page with the operating system's web view (WKWebView on macOS, WebView2 on Windows, WebKitGTK
or Qt on Linux), so no browser is involved. The web view keeps the page's preferences (localStorage) per origin,
port included, so the window keeps to one port and takes a free one only when that is busy.
"""

import json
import math
import os
import socket
import sys
import threading
import time
import urllib.request
from pathlib import Path

TITLE = "Mike's App"
HOST = "127.0.0.1"
DEFAULT_SIZE = (1440, 960)
MIN_SIZE = (900, 600)
GEOMETRY_FILE = "window.json"
BACKGROUND = "#008080"  # the page's desktop colour, shown until the page draws
ICON = Path(__file__).resolve().parent / "static" / "icon.png"

# Never route requests to this machine through a system proxy.
_local = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def app_meta(url: str, timeout: float = 1.0) -> dict | None:
    """``/api/meta`` of the Mike's App server at ``url``; None if nothing answers there or something else does."""
    try:
        with _local.open(url + "api/meta", timeout=timeout) as r:
            meta = json.load(r)
    except (OSError, ValueError):
        return None
    return meta if isinstance(meta, dict) and "version" in meta and "profiles" in meta else None


def wait_until_up(url: str, timeout: float = 30.0, alive=lambda: True) -> bool:
    """Poll until the server at ``url`` answers; False on timeout or once ``alive()`` is false."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline and alive():
        if app_meta(url, timeout=1.0) is not None:
            return True
        time.sleep(0.05)
    return False


def listen(host: str, port: int) -> socket.socket:
    """A socket bound to ``port``, or to a free port when that one is taken."""
    for p in (port, 0) if port else (0,):
        sock = socket.socket(socket.AF_INET6 if ":" in host else socket.AF_INET)
        if sys.platform != "win32":  # lets a restart rebind at once; on Windows it would share a busy port instead
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind((host, p))
            return sock
        except OSError:
            sock.close()
    raise OSError(f"no free port on {host}")


class ServerThread:
    """uvicorn serving ``app`` on a bound socket, in a daemon thread."""

    def __init__(self, app, sock: socket.socket, log_level: str = "warning"):
        import uvicorn

        self.server = uvicorn.Server(uvicorn.Config(app, log_level=log_level, timeout_graceful_shutdown=3))
        host, self.port = sock.getsockname()[:2]
        self.url = f"http://{host}:{self.port}/"
        self._thread = threading.Thread(target=self.server.run, kwargs={"sockets": [sock]}, name="server", daemon=True)

    def start(self, timeout: float = 30.0) -> bool:
        """Start serving; True once the server answers."""
        self._thread.start()
        return wait_until_up(self.url, timeout, self._thread.is_alive)

    def stop(self, timeout: float = 10.0) -> None:
        """Stop serving and wait. The app's shutdown stops the job runner's polling; jobs keep running."""
        self.server.should_exit = True
        if self._thread.ident is not None:
            self._thread.join(timeout)

    @property
    def running(self) -> bool:
        return self._thread.is_alive()


# ---- window size and position -------------------------------------------------------------------------------


def _num(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def load_geometry(path: Path) -> dict:
    try:
        g = json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return {}
    return g if isinstance(g, dict) else {}


def save_geometry(path: Path, geometry: dict) -> None:
    try:
        Path(path).write_text(json.dumps(geometry))
    except OSError as e:
        print(f"could not save the window's size and position: {e}", file=sys.stderr)


def window_geometry(saved: dict, screens: list) -> dict:
    """Size and position for the window, as create_window takes them. The saved size, within what the largest
    screen holds; the saved position only while the screens are as they were then, else centred (None)."""
    screens = [list(s) for s in screens]
    big_w = max((s[2] for s in screens), default=DEFAULT_SIZE[0])
    big_h = max((s[3] for s in screens), default=DEFAULT_SIZE[1])
    if _num(saved.get("width")) and _num(saved.get("height")):
        w, h = saved["width"], saved["height"]
    else:  # leave a margin on the main screen
        main_w, main_h = (screens[0][2], screens[0][3]) if screens else DEFAULT_SIZE
        w, h = min(DEFAULT_SIZE[0], main_w - 80), min(DEFAULT_SIZE[1], main_h - 80)
    w = int(max(MIN_SIZE[0], min(w, big_w)))
    h = int(max(MIN_SIZE[1], min(h, big_h)))
    x = y = None
    if saved.get("screens") == screens and _num(saved.get("x")) and _num(saved.get("y")):
        x, y = int(saved["x"]), int(saved["y"])
    return {"width": w, "height": h, "x": x, "y": y}


class GeometryKeeper:
    """Notes the window's size and position, except while it is full screen or maximized."""

    def __init__(self, window, screens: list):
        self.window = window
        self.screens = [list(s) for s in screens]
        self.paused = False
        self.geometry = None

    def pause(self):
        self.paused = True

    def resume(self):
        self.paused = False

    def measure(self) -> None:
        if self.paused or not self.window.events.shown.is_set():
            return
        x, y, w, h = self.window.x, self.window.y, self.window.width, self.window.height  # None once it is gone
        if all(_num(v) for v in (x, y, w, h)):
            self.geometry = {"x": int(x), "y": int(y), "width": int(w), "height": int(h), "screens": self.screens}


# ---- the window ---------------------------------------------------------------------------------------------


def reload(window, url: str) -> None:
    """Load the app afresh, e.g. after an update to its pages."""
    window.load_url(url)


def menus(window, url: str) -> list:
    """Window menus where pywebview draws them (Windows, Linux). macOS gets Reload in its own View menu."""
    from webview.menu import Menu, MenuAction

    return [Menu("View", [MenuAction("Reload", lambda: reload(window, url))])]


_close = None  # set by show(): closes its window


def close_window() -> None:
    """Close the window as the user would, keeping its size and position; run() then stops the server."""
    if _close:
        _close()


def show(url: str, root: Path, on_close=None) -> None:
    """Open the window on ``url`` and return once it is closed. ``on_close`` runs as it closes, so that it also
    runs when the app is quit from the menu (macOS ends the process right after)."""
    global _close
    try:
        import webview
    except ImportError:
        raise SystemExit("pywebview is missing from this installation; `mikes-app serve` opens the app in a browser")
    mac = sys.platform == "darwin"
    if mac:
        _cocoa_app_name()
    webview.settings["ALLOW_DOWNLOADS"] = True  # <a download> gets a Save dialog
    path = Path(root) / GEOMETRY_FILE
    screens = [(s.x, s.y, s.width, s.height) for s in webview.screens]
    window = webview.create_window(
        TITLE,
        url,
        **window_geometry(load_geometry(path), screens),
        min_size=MIN_SIZE,
        background_color=BACKGROUND,
        text_select=True,  # as in a browser; pywebview's default turns selection off
    )
    keeper = GeometryKeeper(window, screens)
    window.events.maximized += keeper.pause  # on macOS: full screen
    window.events.restored += keeper.resume

    def keep_geometry():
        keeper.measure()
        if keeper.geometry:
            save_geometry(path, keeper.geometry)

    def closing():
        keep_geometry()
        if on_close:
            on_close()

    window.events.closing += closing

    def close():  # destroy() skips the closing event
        keep_geometry()
        window.destroy()

    _close = close
    if mac:
        _cocoa_own_store()
        _cocoa_downloads()
        _cocoa_file_chooser()
        window.events.before_show += _cocoa_before_show
        window.events.shown += lambda: _cocoa_add_reload(lambda: reload(window, url))
    try:
        webview.start(private_mode=False, menu=[] if mac else menus(window, url), icon=str(ICON))
    finally:
        keep_geometry()  # Cmd+Q stops the app without closing the window


def run(root: Path, port: int) -> None:
    """Serve ``root`` on ``port`` (or a free port) and show the window; stop the server when it closes. When
    Mike's App on the same data already answers on ``port``, open a window on it instead."""
    url = f"http://{HOST}:{port}/"
    meta = app_meta(url)
    if meta and meta.get("data") == str(root):
        print(f"Mike's App is already running at {url}; opening a window on it", flush=True)
        show(url, root)
        return

    from mikes_app.restart import Relaunch, app_argv
    from mikes_app.server.app import create_app

    app = create_app(root)
    server = ServerThread(app, listen(HOST, port))
    # a restart comes back on this port, where the web view keeps the page's preferences
    app.state.relaunch = Relaunch(app_argv("--port", str(server.port), "--data", str(root)), HOST, server.port,
                                  quit=close_window)  # fmt: skip
    print(f"data: {root}", flush=True)
    if server.port != port:
        print(f"port {port} is busy, so the window uses {server.port}; the preferences the window keeps for port "
              f"{port} (map view, typed workouts, panel layout) do not apply here", flush=True)  # fmt: skip
    try:
        if not server.start():
            raise SystemExit("the server did not start")
        print(f"serving {server.url} to the window", flush=True)
        show(server.url, root, on_close=server.stop)
    finally:
        server.stop()


# ---- macOS --------------------------------------------------------------------------------------------------


def _cocoa_app_name() -> None:
    """Name the app in the menu bar (otherwise "Python"); takes effect only before the app object exists."""
    from Foundation import NSBundle

    info = NSBundle.mainBundle().infoDictionary()
    if info is not None:
        info["CFBundleName"] = TITLE


# The window keeps the page's preferences in a web-view store of its own, under this fixed identifier: a pywebview
# program in private mode (its default) clears the default store, which every program run by the same Python shares.
# WebKit keeps the store in ~/Library/WebKit/<the Python's bundle id>/WebsiteDataStore/, outside the app's own
# environment, so it outlasts upgrades. Needs macOS 14; before that the window uses the shared default store.
STORE_ID = "6DA52F18-385F-49FF-AAEE-30D92EF8F732"
_store_hooked = False


def cocoa_store_dir() -> Path | None:
    """Where WebKit keeps the window's store on macOS; None if this Python has no bundle identifier."""
    from Foundation import NSBundle

    bid = NSBundle.mainBundle().bundleIdentifier()
    return Path.home() / "Library" / "WebKit" / bid / "WebsiteDataStore" / STORE_ID.lower() if bid else None


def _cocoa_own_store() -> None:
    """Start pywebview's web views on the window's own store. A WKWebView takes its store when it is created, so
    this wraps the initializer of pywebview's WKWebView subclass."""
    global _store_hooked
    import objc
    import WebKit
    from Foundation import NSUUID
    from webview.platforms.cocoa import BrowserView

    if _store_hooked or not WebKit.WKWebsiteDataStore.respondsToSelector_("dataStoreForIdentifier:"):
        return
    host = BrowserView.WebKitHost

    def initWithFrame_configuration_(self, frame, config):
        uuid = NSUUID.alloc().initWithUUIDString_(STORE_ID)
        config.setWebsiteDataStore_(WebKit.WKWebsiteDataStore.dataStoreForIdentifier_(uuid))
        return objc.super(host, self).initWithFrame_configuration_(frame, config)

    objc.classAddMethods(host, [initWithFrame_configuration_])
    _store_hooked = True


# 98.css draws text with `-webkit-font-smoothing: none`. WebKit obeys it and draws the pixel font aliased and thin;
# Firefox ignores it and smooths the text as macOS does. The window draws text as Firefox does; the equations keep
# their own setting, which Firefox obeys too.
SMOOTHING_CSS = ":not(.katex, .katex *) { -webkit-font-smoothing: auto !important; }"


def _cocoa_before_show(window) -> None:
    """WKWebView turns the Fullscreen API off unless told; the plots' fill-the-screen buttons need it. And text is
    smoothed (SMOOTHING_CSS), from the start of every page."""
    import WebKit
    from webview.platforms.cocoa import BrowserView

    config = BrowserView.instances[window.uid].webview.configuration()
    prefs = config.preferences()
    if prefs.respondsToSelector_("setElementFullscreenEnabled:"):
        prefs.setElementFullscreenEnabled_(True)
    else:  # before macOS 12.3
        prefs.setValue_forKey_(True, "fullScreenEnabled")
    style = f"Object.assign(document.createElement('style'), {{textContent: {json.dumps(SMOOTHING_CSS)}}})"
    source = f"document.documentElement.append({style})"
    script = WebKit.WKUserScript.alloc().initWithSource_injectionTime_forMainFrameOnly_(
        source, WebKit.WKUserScriptInjectionTimeAtDocumentStart, True
    )
    config.userContentController().addUserScript_(script)


def _cocoa_downloads() -> None:
    """Save downloads where a Save panel says. pywebview's own delegate does too, but when the user chooses to
    replace a file WKDownload refuses to write over it and the download fails without a word."""
    import AppKit
    import objc
    from webview.platforms.cocoa import BrowserView

    try:
        cls = objc.lookUpClass("MikesAppDownloadDelegate")
    except objc.nosuchclass_error:

        class MikesAppDownloadDelegate(AppKit.NSObject):
            def download_decideDestinationUsingResponse_suggestedFilename_completionHandler_(
                self, download, response, name, handler
            ):
                panel = AppKit.NSSavePanel.savePanel()
                panel.setNameFieldStringValue_(name)
                if panel.runModal() != AppKit.NSModalResponseOK:
                    handler(None)
                    return
                path = panel.URL().path()
                if os.path.lexists(path):  # the panel has asked whether to replace it
                    os.remove(path)
                handler(panel.URL())

            def download_didFailWithError_resumeData_(self, download, error, data):
                print(f"download failed: {error.localizedDescription()}", file=sys.stderr, flush=True)

        cls = MikesAppDownloadDelegate
    BrowserView.DownloadDelegate = cls


def _cocoa_file_chooser() -> None:
    """Let <input type=file> offer what its accept list names by extension as well as by MIME type. pywebview's
    chooser goes by MIME type alone, which greys out .fit, .zwo and .dat files."""
    import AppKit
    import objc
    from webview.platforms.cocoa import BrowserView

    try:
        cls = objc.lookUpClass("MikesAppBrowserDelegate")
    except objc.nosuchclass_error:
        from UniformTypeIdentifiers import UTType

        def accepted(params) -> list:
            types = []
            if params.respondsToSelector_("_acceptedFileExtensions"):
                types += [
                    UTType.typeWithFilenameExtension_(str(e).lstrip(".")) for e in params._acceptedFileExtensions()
                ]
            if params.respondsToSelector_("_acceptedMIMETypes"):
                mime = [UTType.typeWithMIMEType_(str(m)) for m in params._acceptedMIMETypes()]
                types += [t for t in mime if t is not None and not t.isDynamic()]  # unknown MIME types match nothing
            return [t for t in types if t is not None]

        class MikesAppBrowserDelegate(BrowserView.BrowserDelegate):
            def webView_runOpenPanelWithParameters_initiatedByFrame_completionHandler_(
                self, webview, params, frame, handler
            ):
                panel = AppKit.NSOpenPanel.openPanel()
                panel.setCanChooseFiles_(True)
                panel.setCanChooseDirectories_(False)
                panel.setAllowsMultipleSelection_(params.allowsMultipleSelection())
                if types := accepted(params):
                    panel.setAllowedContentTypes_(types)
                handler(panel.URLs() if panel.runModal() == AppKit.NSModalResponseOK else None)

        cls = MikesAppBrowserDelegate
    BrowserView.BrowserDelegate = cls


_targets = []  # menu items hold their targets weakly


def _cocoa_add_reload(fn) -> None:
    """Put View > Reload (Cmd+R) at the top of the View menu pywebview made."""
    import AppKit
    import objc
    from PyObjCTools import AppHelper

    try:
        cls = objc.lookUpClass("MikesAppMenuTarget")
    except objc.nosuchclass_error:

        class MikesAppMenuTarget(AppKit.NSObject):
            def act_(self, sender):
                self.fn()

        cls = MikesAppMenuTarget

    def add():
        main = AppKit.NSApp.mainMenu()
        items = [main.itemAtIndex_(i) for i in range(main.numberOfItems())]
        view = next((it.submenu() for it in items if it.submenu() and it.submenu().title() == "View"), None)
        if view is None:
            return
        target = cls.alloc().init()
        target.fn = fn
        _targets.append(target)
        item = AppKit.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_("Reload", "act:", "r")
        item.setTarget_(target)
        view.insertItem_atIndex_(AppKit.NSMenuItem.separatorItem(), 0)
        view.insertItem_atIndex_(item, 0)

    AppHelper.callAfter(add)
