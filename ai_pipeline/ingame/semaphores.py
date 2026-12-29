"""Turns every light signal of a savegame into a semaphore. AIs can only build light signals, and the test scenes are built by one.
Usage: python semaphores.py SAVE   (an uncompressed one: savegame_format = none)"""
import sys

data = bytearray(open(sys.argv[1], "rb").read())
assert data[:4] == b"OTTN", "not an uncompressed savegame"


def chunk(name, tiles, size):
    """Start of the part of the save that holds one array of the map."""
    head = name + b"\0" + (tiles * size).to_bytes(3, "big")
    at = data.find(head)
    assert at > 0 and data.find(head, at + 1) < 0, name
    return at + len(head)


tiles, count = 64 * 64, 0
kind, m2, m5 = chunk(b"MAPT", tiles, 1), chunk(b"MAP2", tiles, 2), chunk(b"MAP5", tiles, 1)
for t in range(tiles):
    if data[kind + t] >> 4 == 1 and data[m5 + t] >> 6 == 1:     # railway with signals
        data[m2 + 2 * t + 1] |= 0x88                            # the semaphore bits of both tracks
        count += 1
open(sys.argv[1], "wb").write(data)
print(count, "tiles with semaphores")
