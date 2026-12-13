"""The desktop app (FloorplanCAD.app on macOS): one window with everything in it, namely the plans folder's
files with a page for each, the rules, the materials and live 3D, and the button that installs or updates the
Claude extension. The pages are the program's own (served on this computer only) shown in the system's web view,
so nothing opens in a browser and nothing goes online. Closing the window quits the app."""

from __future__ import annotations


import sys
import webbrowser


def run() -> int:
    from .studio import start

    url = start(open_browser=False) + "?app=1"
    try:
        import webview  # pywebview: the system's own web view (WebKit on macOS, Edge WebView2 on Windows)

        webview.settings["ALLOW_DOWNLOADS"] = True  # Download buttons save to the Downloads folder
        webview.settings["OPEN_EXTERNAL_LINKS_IN_BROWSER"] = True  # only links to other websites leave the app
        webview.create_window("Floorplan CAD", url, width=1440, height=920, min_size=(980, 640), text_select=True,
                              background_color="#120d0b")
        webview.start(gui="edgechromium" if sys.platform == "win32" else None)
        return 0
    except Exception as e:  # noqa: BLE001  (e.g. a Windows PC without the Edge WebView2 runtime)
        return _in_browser(url, e)


def _in_browser(url: str, why: Exception) -> int:
    """No web view on this computer: show the app in the browser instead, and keep running until told to stop."""
    webbrowser.open(url)
    msg = (f"Floorplan CAD is open in your web browser at {url}\n\n"
           f"(Its own window needs Microsoft Edge WebView2, which is missing or failed: {why}.)\n\n"
           "Keep this box open while you use it. Click OK to quit Floorplan CAD.")
    import threading

    if sys.platform == "win32":
        import ctypes

        if ctypes.windll.user32.MessageBoxW(None, msg, "Floorplan CAD", 0x40):  # returns once OK is clicked
            return 0
        # 0: the box couldn't be shown at all; keep serving rather than quit before anyone saw the app
    else:
        print(msg)
    threading.Event().wait()
    return 0
