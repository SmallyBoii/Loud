"""Dev check: print where Spotify's audio process is routed. Changes nothing."""
from loud import routing, spotify, wasapi

pc = routing.PolicyConfig()
names = dict(wasapi.list_render_endpoints())
for pid in spotify.spotify_pids():
    try:
        r = pc.get(pid)
    except Exception:
        continue
    print("Spotify pid", pid, "->", names.get(r, r) if r else "Default")
