import sys

if "--self-test" in sys.argv:
    # Packaging check only. No settings, devices, routing or window.
    import struct
    import os
    from webview.platforms import winforms
    from loud import webapp
    from loud.dense import loudcore

    if not os.path.isfile(webapp.ui_file()) or "pywebviewready" not in webapp.page_content(webapp.ui_file()):
        sys.exit(1)
    if getattr(sys, "frozen", False):
        for notice in ("LICENSE", "Licenses/Previous-MIT.txt", "Licenses/THIRD-PARTY-NOTICES.txt"):
            if not os.path.isfile(os.path.join(os.path.dirname(__file__), notice)):
                sys.exit(1)
    state, delay = loudcore.create(48000, 0)
    packet = struct.pack("<ff", 0.125, -0.125) * 480
    for _ in range(25):
        pcm, _input, peak, _lowest, _energy = loudcore.process(state, packet, 12, True)
    if not (0 < delay < 480 and 0.1 < peak < 0.967 and len(pcm) == len(packet)):
        sys.exit(1)
elif "--restore-route" in sys.argv:
    from loud.helper import main
    main()
else:
    from loud.webapp import main
    main()
