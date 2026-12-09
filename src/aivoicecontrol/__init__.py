"""AIVoiceControl: voice dictation and voice-driven desktop assistant."""

import os

# numpy's OpenBLAS starts one thread per core, and they spin a while after each product before
# sleeping. The voice wake encoder (wake/voice.py) runs every half second on small matrices:
# with 32 cores, the threads never slept and the app used ~16 cores while idle (9 December
# 2026); one thread is faster (60 ms instead of over 400 ms) for 12 % of one core. Set here,
# before anything imports numpy; an explicit value in the environment is kept.
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")

__version__ = "0.1.0"
