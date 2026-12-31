"""kitecore.parse_ticks (Rust) must give exactly what kiteconnect's own
KiteTicker._parse_binary gives: it replaces it for live ticks.

Random frames (fixed seed, so a failure repeats) are fed to both parsers.

Run from the project folder:
    python -m unittest discover -s app/tests -v
"""
from __future__ import annotations

import random
import struct
import unittest

import kitecore
from kiteconnect import KiteTicker

# kiteconnect's parser, unpatched (the app's FastKiteTicker overrides it).
_reference = KiteTicker.__new__(KiteTicker)


def kiteconnect_parse(frame: bytes) -> list[dict]:
    return KiteTicker._parse_binary(_reference, frame)


SEGMENTS = (1, 2, 3, 4, 5, 6, 7, 8, 9, 12)   # nse nfo cds bse bfo bcd mcx mcxsx indices nco


def random_packet(rng: random.Random, length: int) -> bytes:
    token = (rng.randrange(1, 1 << 24) << 8) | rng.choice(SEGMENTS)
    ints = [rng.choice((0, rng.randrange(1, 1000), rng.randrange(1 << 32))) for _ in range(length // 4 - 1)]
    return struct.pack(f">{length // 4}I", token, *ints)


def frame(packets: list[bytes]) -> bytes:
    out = struct.pack(">H", len(packets))
    for p in packets:
        out += struct.pack(">H", len(p)) + p
    return out


class TicksMatchKiteconnect(unittest.TestCase):
    def test_random_frames_match(self):
        rng = random.Random(20261221)
        for n in range(3000):
            packets = [random_packet(rng, rng.choice((8, 28, 44))) for _ in range(rng.randrange(1, 6))]
            if rng.random() < 0.2:
                # lengths neither parser uses (kiteconnect crashes on an empty packet, so none here)
                packets.insert(rng.randrange(len(packets) + 1), bytes(rng.choice((4, 12, 60))))
            f = frame(packets)
            with self.subTest(frame=n):
                self.assertEqual(kitecore.parse_ticks(f), kiteconnect_parse(f))

    def test_close_of_zero_matches(self):
        p = struct.pack(">11I", (5 << 8) | 1, 12345, 1, 2, 3, 4, 5, 6, 7, 8, 0)
        self.assertEqual(kitecore.parse_ticks(frame([p])), kiteconnect_parse(frame([p])))

    def test_empty_packet_is_skipped(self):
        # kiteconnect raises struct.error on a 0-byte packet; the Rust parser skips it.
        good = struct.pack(">2I", (5 << 8) | 1, 12345)
        self.assertEqual(kitecore.parse_ticks(frame([b"", good])), kiteconnect_parse(frame([good])))

    def test_heartbeat_matches(self):
        self.assertEqual(kitecore.parse_ticks(b"\x00"), [])
        self.assertEqual(kiteconnect_parse(b"\x00"), [])

    def test_timestamped_packets_are_left_to_kiteconnect(self):
        rng = random.Random(7)
        for length in (32, 184):
            self.assertIsNone(kitecore.parse_ticks(frame([random_packet(rng, 8), bytes(length)])))


if __name__ == "__main__":
    unittest.main()
