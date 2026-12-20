"""Dev tool: open the real window (same WebView2 renderer and size) on the ?demo sample state and save a PNG of it.
The sample uses fictional device names and plays no sound; Spotify and audio devices are not touched.

    python tools/dev/demo_window.py Docs/screenshots/loud.png
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import webview  # noqa: E402

import capture_window  # noqa: E402
from loud.webapp import DEFAULT_SIZE, dark_title_bar, ui_file, windows_is_dark  # noqa: E402

TITLE = "Reelgain demo"     # not "Reelgain", so a running Reelgain is never captured by mistake


def main(out):
    dark = windows_is_dark()
    window = webview.create_window(TITLE, url=ui_file(), width=DEFAULT_SIZE[0], height=DEFAULT_SIZE[1],
                                   background_color="#1d1f24" if dark else "#f3f3f3")

    def shoot():
        time.sleep(1.5)
        window.evaluate_js("if (!location.search) location.search = 'demo'")
        time.sleep(1.5)
        dark_title_bar(window.native.Handle.ToInt64(), dark)
        time.sleep(2.0)
        capture_window.capture(TITLE, out, skip_title_bar=True)    # dev runs show Python's icon there, not Reelgain's
        window.destroy()

    webview.start(shoot, gui="edgechromium", private_mode=False, storage_path=os.path.join(os.environ["TEMP"], "loud-demo-webview"))


if __name__ == "__main__":
    main(sys.argv[1])
