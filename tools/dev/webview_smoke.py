"""Dev check: pywebview + WebView2 open, JS->Python call works, then close."""
import threading, time, webview

class Api:
    def ping(self, x):
        return f"pong {x}"

def run(win):
    time.sleep(1.5)
    print("js result:", win.evaluate_js("window.pywebview.api.ping(41).then(r => document.title = r)"))
    time.sleep(1.0)
    print("title:", win.evaluate_js("document.title"))
    win.destroy()

w = webview.create_window("smoke", html="<body style='font:20px Segoe UI'>hello</body>", js_api=Api(), width=400, height=200)
webview.start(run, w, gui="edgechromium")
print("renderer ok")
