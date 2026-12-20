"""Native stereo DSP. Source builds keep compiler outputs under build/native."""
import ctypes
import sys
from typing import TYPE_CHECKING

# PF_AVX2_INSTRUCTIONS_AVAILABLE includes operating system support.
if TYPE_CHECKING:
    from . import _native as loudcore
elif ctypes.windll.kernel32.IsProcessorFeaturePresent(40):
    if getattr(sys, "frozen", False):
        import loudfast as loudcore
    else:
        from build.native import loudfast as loudcore
elif getattr(sys, "frozen", False):
    import loudcore
else:
    from build.native import loudcore

FRAME_BYTES = 8  # two little-endian float32 samples
