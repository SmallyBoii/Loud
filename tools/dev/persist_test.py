import os, sys
from loud import routing, wasapi
wasapi.init_com()
spk = wasapi.default_render_endpoint_id()
mon = [i for i, n in wasapi.list_render_endpoints() if 'AMD' in n][0]
r = wasapi.SharedRender(spk, 48000)   # opens a session, never started: silent
pc = routing.PolicyConfig()
got = pc.get(os.getpid())
print(sys.argv[1], 'pid', os.getpid(), 'route at start:', 'monitor' if got == mon else got)
if sys.argv[1] == 'set': pc.set(os.getpid(), mon); print('  set to monitor ->', pc.get(os.getpid()) == mon)
if sys.argv[1] == 'clear': pc.set(os.getpid(), None); print('  cleared ->', pc.get(os.getpid()))
r.close()
