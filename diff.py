"""Tile-based frame encoding: only send changed regions. Input: numpy BGRA (height, width, 4).

Binary packet sent to the browser (little-endian):
  [u8 type=2][u16 width][u16 height][u16 n]
  n times: [u16 x][u16 y][u32 len][len bytes JPEG]
"""
import io
import struct
import time

import numpy as np
from PIL import Image

try:  # fast resize
    import cv2
except Exception:
    cv2 = None
try:  # JPEG via libjpeg-turbo straight from BGRA, ~2-3x faster than Pillow
    import simplejpeg
except Exception:
    simplejpeg = None

TILE = 64
FULL_RATIO = 0.5       # more than 50% of tiles changed -> send the whole frame
IDLE_REFINE_SEC = 0.6  # how long the screen must stay still before resending a sharp frame
MOTION_DROP = 15       # while moving (game, video) lower the quality (hard to notice); a sharp frame follows once still


def backends():
    return f"resize={'opencv' if cv2 else 'pillow'} jpeg={'simplejpeg' if simplejpeg else 'pillow'}"


def _resize(arr, max_width):
    h, w = arr.shape[:2]
    if not max_width or w <= max_width:
        return arr
    nh = int(h * max_width / w)
    if cv2 is not None:
        return cv2.resize(arr, (max_width, nh), interpolation=cv2.INTER_LINEAR)
    im = Image.frombuffer("RGBA", (w, h), np.ascontiguousarray(arr), "raw", "RGBA", 0, 1)
    return np.asarray(im.resize((max_width, nh), Image.BILINEAR))  # still in BGRA order


def _jpeg(arr, quality, sharp=False):
    arr = np.ascontiguousarray(arr)
    if simplejpeg is not None:
        return simplejpeg.encode_jpeg(arr, quality=int(quality), colorspace="BGRA",
                                      colorsubsampling="444" if sharp else "420", fastdct=True)
    h, w = arr.shape[:2]
    im = Image.frombuffer("RGBA", (w, h), arr, "raw", "BGRA", 0, 1).convert("RGB")
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=int(quality), subsampling=0 if sharp else 2)
    return buf.getvalue()


def _pack(w, h, tiles):
    parts = [struct.pack("<BHHH", 2, w, h, len(tiles))]
    for x, y, data in tiles:
        parts.append(struct.pack("<HHI", x, y, len(data)))
        parts.append(data)
    return b"".join(parts)


def _merge_rects(grid):
    """Merge changed tiles into rectangles: join within a row, then join identical runs across rows."""
    th, tw = grid.shape
    done, active = [], {}
    for ty in range(th):
        row = grid[ty]
        runs, tx = [], 0
        while tx < tw:
            if row[tx]:
                s = tx
                while tx < tw and row[tx]:
                    tx += 1
                runs.append((s, tx - s))
            else:
                tx += 1
        new_active = {}
        for key in runs:
            if key in active:
                r = active.pop(key)
                r[3] += 1
                new_active[key] = r
            else:
                new_active[key] = [key[0], ty, key[1], 1]
        done.extend(active.values())
        active = new_active
    done.extend(active.values())
    return done


class FrameDiffer:
    def __init__(self):
        self.prev = None
        self.idle = 0
        self.refined = True
        self.enc_ms = 0.0

    def reset(self):
        self.prev = None

    def encode(self, arr, quality=60, max_width=0, fps=10, force_key=False):
        """Return bytes to send, or None if nothing changed."""
        t0 = time.perf_counter()
        try:
            return self._encode(arr, quality, max_width, fps, force_key)
        finally:
            self.enc_ms = (time.perf_counter() - t0) * 1000

    def _encode(self, arr, quality, max_width, fps, force_key):
        arr = np.ascontiguousarray(_resize(arr, max_width))
        h, w = arr.shape[:2]
        cur = arr.view(np.uint32).reshape(h, w)  # 1 pixel = 1 number -> 4x faster comparison
        hq = min(92, int(quality) + 25)

        if force_key or self.prev is None or self.prev.shape != cur.shape:
            self.prev, self.idle, self.refined = cur.copy(), 0, False
            return _pack(w, h, [(0, 0, _jpeg(arr, quality))])

        changed = cur != self.prev
        th, tw = (h + TILE - 1) // TILE, (w + TILE - 1) // TILE
        if h % TILE or w % TILE:
            pad = np.zeros((th * TILE, tw * TILE), dtype=bool)
            pad[:h, :w] = changed
            changed = pad
        grid = changed.reshape(th, TILE, tw, TILE).any(axis=(1, 3))
        n = int(grid.sum())

        if n == 0:
            self.idle += 1
            if not self.refined and self.idle >= max(1, int(fps * IDLE_REFINE_SEC)):
                self.refined = True
                return _pack(w, h, [(0, 0, _jpeg(arr, hq, sharp=True))])
            return None

        self.prev, self.idle, self.refined = cur.copy(), 0, False
        if n > FULL_RATIO * th * tw:
            return _pack(w, h, [(0, 0, _jpeg(arr, max(25, int(quality) - MOTION_DROP)))])

        tiles = []
        for sx, sy, rw, rh in _merge_rects(grid):
            x0, y0 = sx * TILE, sy * TILE
            x1, y1 = min(w, (sx + rw) * TILE), min(h, (sy + rh) * TILE)
            tiles.append((x0, y0, _jpeg(arr[y0:y1, x0:x1], quality)))
        return _pack(w, h, tiles)
