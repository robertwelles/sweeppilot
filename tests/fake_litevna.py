"""A fake LiteVNA-64 on a pseudo-terminal, for testing SweepPilot without hardware.

It speaks the NanoVNA-V2 / LiteVNA binary USB protocol (the same bytes the
real instrument answers), so NanoVNA-Saver's unmodified LiteVNA64 driver
detects it and sweeps it exactly as it would the real device.

The raw "measurement" is a synthetic bench: port-1 reflection of the TX
antenna, direct antenna coupling at ~9.1 ns, an optional strip resonance and
a little noise. Write a JSON scene to the control file to change what is "in
the pocket" between sweeps, e.g. {"tag": true, "f0": 4.7e9, "angle": 45}.
{"part": "short"} (or any other part in sweeppilot/simbench.py) replaces the
bench with an analyzer that has known error terms and that part attached.

    python fake_litevna.py [control.json]     # prints the pty path to use
"""
import json
import math
import os
import pty
import random
import struct
import sys
import time
import tty
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from sweeppilot import simbench  # noqa: E402

CTRL = sys.argv[1] if len(sys.argv) > 1 else None

regs = {
    0x00: 200_000_000,  # sweep start (8 bytes)
    0x10: 1_000_000,  # sweep step (8 bytes)
    0x20: 101,  # points
    0x22: 1,  # values per frequency
    0xF0: 2,  # device variant  -> HW 2.2 = LiteVNA-64
    0xF2: 2,  # hardware revision
    0xF3: 2,  # firmware major   -> FW 2.2
    0xF4: 2,  # firmware minor
}
fifo_index = 0
sweeps_served = 0


def scene() -> dict:
    if CTRL and os.path.exists(CTRL):
        try:
            with open(CTRL, encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError):
            pass
    return {}


def point(freq: float, sc: dict) -> tuple[complex, complex]:
    """Return raw (S11, S21) for one frequency."""
    if "part" in sc:
        return simbench.analyzer(freq, *simbench.part(sc["part"], freq, sc.get("f0", 433e6)),
                                 noise=sc.get("noise", 2e-5))
    w = 2 * math.pi * freq
    # TX antenna reflection: about -20 dB with a slow ripple
    s11 = 0.1 * (1 + 0.3 * math.sin(freq / 3.1e8)) * complex(
        math.cos(-w * 1.2e-9), math.sin(-w * 1.2e-9)
    )
    # direct coupling between the antennas, -45 dB at 9.1 ns
    s21 = 0.0056 * complex(math.cos(-w * 9.1e-9), math.sin(-w * 9.1e-9))
    if sc.get("tag"):
        f0 = sc.get("f0", 4.7e9)
        q = sc.get("q", 20)
        amp = sc.get("amp", 0.001) * math.sin(2 * math.radians(sc.get("angle", 45)))
        lor = amp / complex(1, 2 * q * (freq - f0) / f0)
        s21 += lor * complex(math.cos(-w * 9.6e-9), math.sin(-w * 9.6e-9))
    n = sc.get("noise", 2e-5)
    s11 += complex(random.gauss(0, n), random.gauss(0, n))
    s21 += complex(random.gauss(0, n), random.gauss(0, n))
    return s11, s21


def fifo_records(count: int) -> bytes:
    global fifo_index, sweeps_served
    sc = scene()
    out = bytearray()
    npts = regs[0x20]
    fwd = 1_000_000
    for _ in range(count):
        f = regs[0x00] + fifo_index * regs[0x10]
        s11, s21 = point(f, sc)
        out += struct.pack(
            "<iiiiiiHxxxxxx",
            fwd,
            0,
            int(s11.real * fwd),
            int(s11.imag * fwd),
            int(s21.real * fwd),
            int(s21.imag * fwd),
            fifo_index,
        )
        fifo_index += 1
        if fifo_index >= npts:
            fifo_index = 0
            sweeps_served += 1
    time.sleep(count * float(os.environ.get("FAKE_VNA_PT_DELAY", "0.0003")))
    return bytes(out)


def serve(fd: int) -> None:
    global fifo_index
    buf = bytearray()

    def need(n: int) -> bool:
        while len(buf) < n:
            chunk = os.read(fd, 4096)
            if not chunk:
                raise EOFError
            buf.extend(chunk)
        return True

    while True:
        need(1)
        cmd = buf[0]
        if cmd == 0x00:  # NOP
            del buf[:1]
        elif cmd == 0x0D:  # INDICATE -> '2'
            del buf[:1]
            os.write(fd, b"2")
        elif cmd == 0x10:  # READ 1 byte
            need(2)
            addr = buf[1]
            del buf[:2]
            os.write(fd, bytes([regs.get(addr, 0) & 0xFF]))
        elif cmd == 0x11:  # READ2
            need(2)
            addr = buf[1]
            del buf[:2]
            val = 4100 if addr == 0x5C else regs.get(addr, 0)
            os.write(fd, struct.pack("<H", val & 0xFFFF))
        elif cmd == 0x12:  # READ4
            need(2)
            addr = buf[1]
            del buf[:2]
            os.write(fd, struct.pack("<I", regs.get(addr, 0) & 0xFFFFFFFF))
        elif cmd in (0x20, 0x21, 0x22, 0x23):  # WRITE 1/2/4/8
            size = {0x20: 1, 0x21: 2, 0x22: 4, 0x23: 8}[cmd]
            need(2 + size)
            addr = buf[1]
            val = int.from_bytes(buf[2 : 2 + size], "little")
            del buf[: 2 + size]
            if addr == 0x30:  # clear FIFO
                fifo_index = 0
            else:
                regs[addr] = val
                if addr in (0x00, 0x10, 0x20):
                    fifo_index = 0
        elif cmd == 0x18:  # READFIFO addr n
            need(3)
            n = buf[2]
            del buf[:3]
            os.write(fd, fifo_records(n))
        else:  # unknown byte: drop it (the real device ignores junk too)
            del buf[:1]


def main() -> None:
    master, slave = pty.openpty()
    tty.setraw(master)
    tty.setraw(slave)
    print(os.ttyname(slave), flush=True)
    try:
        serve(master)
    except (EOFError, OSError):
        pass


if __name__ == "__main__":
    main()
