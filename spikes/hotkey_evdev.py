"""Spike 2.0.4 — push-to-talk hotkey via evdev (Linux, needs the 'input' group).

Watches every keyboard for ONE key only and prints its press/release events
with hold duration. Other keys are ignored (never printed or stored).

Usage:
    uv run python spikes/hotkey_evdev.py [--key KEY_RIGHTCTRL] [--seconds 120] [--count 4]
"""

import argparse
import asyncio
import time

import evdev
from evdev import ecodes


def keyboards() -> list[evdev.InputDevice]:
    devices = []
    for path in evdev.list_devices():
        dev = evdev.InputDevice(path)
        keys = dev.capabilities().get(ecodes.EV_KEY, [])
        if ecodes.KEY_A in keys and ecodes.KEY_ENTER in keys:
            devices.append(dev)
        else:
            dev.close()
    return devices


async def watch(dev: evdev.InputDevice, code: int, start: float, done: asyncio.Queue) -> None:
    pressed_at = None
    async for ev in dev.async_read_loop():
        if ev.type != ecodes.EV_KEY or ev.code != code:
            continue
        t = time.monotonic() - start
        if ev.value == 1:  # press (value 2 = autorepeat, ignored)
            pressed_at = time.monotonic()
            print(f"[{t:6.2f}s] APPUI      ({dev.name})", flush=True)
        elif ev.value == 0 and pressed_at is not None:
            held = time.monotonic() - pressed_at
            lag = time.time() - ev.timestamp()
            print(
                f"[{t:6.2f}s] RELÂCHEMENT après {held:.2f}s (délai noyau→script {lag * 1000:.1f} ms)",
                flush=True,
            )
            pressed_at = None
            done.put_nowait(held)


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--key", default="KEY_RIGHTCTRL")
    parser.add_argument("--seconds", type=float, default=120)
    parser.add_argument("--count", type=int, default=4, help="stop after this many releases")
    args = parser.parse_args()

    code = ecodes.ecodes[args.key]
    devs = keyboards()
    print(f"Claviers : {', '.join(d.name for d in devs)} — touche surveillée : {args.key}", flush=True)
    start = time.monotonic()
    done: asyncio.Queue = asyncio.Queue()
    tasks = [asyncio.create_task(watch(d, code, start, done)) for d in devs]

    async def wait_count() -> None:
        for _ in range(args.count):
            await done.get()

    try:
        await asyncio.wait_for(wait_count(), args.seconds)
    except TimeoutError:
        print("Délai écoulé.", flush=True)
    for t in tasks:
        t.cancel()
    print("Fin du test.", flush=True)


if __name__ == "__main__":
    asyncio.run(main())
