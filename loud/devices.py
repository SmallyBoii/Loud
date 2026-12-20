"""Which playback device is the headphones and which is Loud's silent input."""

VIRTUAL_HINTS = ("cable", "vb-audio", "voicemeeter", "virtual")
CABLE_URL = "https://vb-audio.com/Cable/"


def is_virtual(name):
    """True for virtual audio devices (VB-Cable and friends), which are silent: no speaker behind them."""
    lowered = name.lower()
    return any(hint in lowered for hint in VIRTUAL_HINTS)


def choose(devices, default_id, saved_output=None, saved_source=None, saved_source_name=None):
    """Pick (output_id, source_id) from [(id, name)].

    Output is the saved choice, else the Windows default, never a virtual device if a real one exists.
    Source is only ever the device the user chose: never picked automatically. It is the saved id if that
    device is connected, else a connected device with exactly the saved name (Windows can bring the same
    monitor or cable back under a new id), and never the output. source_id is None when nothing usable
    was chosen."""
    ids = [ident for ident, _ in devices]
    names = dict(devices)
    real = [i for i in ids if not is_virtual(names[i])]

    output = saved_output if saved_output in ids else None
    if output is None:
        output = default_id if default_id in real else (real[0] if real else None)

    source = saved_source if saved_source in ids else None
    if source is None and saved_source and saved_source_name:
        source = next((i for i in ids if names[i] == saved_source_name), None)
    if source == output:
        source = None
    return output, source
