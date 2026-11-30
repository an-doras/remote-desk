"""Screen / window capture on Windows."""
import ctypes
import io
import threading
import time

import mss
import numpy as np
import win32con
import win32gui
import win32ui
from PIL import Image

import wgc

try:  # DXGI Desktop Duplication: GPU capture, many times faster than mss
    import dxcam
except Exception:
    dxcam = None


class CaptureError(Exception):
    pass


def set_dpi_aware():
    """Call before creating the GUI so capture and cursor coordinates match at 125%/150% scaling."""
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


_tls = threading.local()


def _sct():
    # mss is not thread-safe -> one instance per thread
    if not hasattr(_tls, "sct"):
        _tls.sct = mss.mss()
    return _tls.sct


# ---------------- list sources ----------------
def list_monitors():
    with mss.mss() as s:
        out = []
        for i, m in enumerate(s.monitors):
            name = "All monitors" if i == 0 else f"Monitor {i}"
            out.append({"type": "monitor", "index": i,
                        "label": f"{name} ({m['width']}x{m['height']})"})
        return out


def list_windows():
    res = []

    def cb(hwnd, _):
        if not win32gui.IsWindowVisible(hwnd):
            return True
        title = win32gui.GetWindowText(hwnd).strip()
        if not title:
            return True
        ex = win32gui.GetWindowLong(hwnd, win32con.GWL_EXSTYLE)
        if ex & win32con.WS_EX_TOOLWINDOW:
            return True
        l, t, r, b = win32gui.GetWindowRect(hwnd)
        if r - l < 80 or b - t < 60:
            return True
        res.append({"type": "window", "hwnd": hwnd, "title": title, "label": title})
        return True

    win32gui.EnumWindows(cb, None)
    return res


def find_window(source):
    hwnd = source.get("hwnd")
    if hwnd and win32gui.IsWindow(hwnd):
        return hwnd
    # hwnd changes after the app reopens -> find by title
    title = source.get("title", "")
    for w in list_windows():
        if w["title"] == title:
            return w["hwnd"]
    for w in list_windows():
        if title and title in w["title"]:
            return w["hwnd"]
    return None


def focus_window(hwnd):
    try:
        if win32gui.IsIconic(hwnd):
            win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
        if win32gui.GetForegroundWindow() != hwnd:
            # tap Alt so Windows allows SetForegroundWindow
            ctypes.windll.user32.keybd_event(0x12, 0, 0, 0)
            ctypes.windll.user32.keybd_event(0x12, 0, 2, 0)
            win32gui.SetForegroundWindow(hwnd)
    except Exception:
        pass


# ---------------- capture ----------------
# Every returned image is numpy uint8 (height, width, 4) in BGRA order.
# grab() must be called from ONE thread (the server uses a 1-worker executor) because dxcam/mss are thread-bound.

def _mss_grab(sct, rect):
    shot = sct.grab(rect)
    return np.frombuffer(shot.bgra, np.uint8).reshape(shot.height, shot.width, 4)


def _print_window(hwnd, w, h):
    hwnd_dc = win32gui.GetWindowDC(hwnd)
    mfc_dc = win32ui.CreateDCFromHandle(hwnd_dc)
    save_dc = mfc_dc.CreateCompatibleDC()
    bmp = win32ui.CreateBitmap()
    try:
        bmp.CreateCompatibleBitmap(mfc_dc, w, h)
        save_dc.SelectObject(bmp)
        # 2 = PW_RENDERFULLCONTENT: can capture GPU-rendered apps even when occluded
        if not ctypes.windll.user32.PrintWindow(hwnd, save_dc.GetSafeHdc(), 2):
            return None
        info = bmp.GetInfo()
        bits = bmp.GetBitmapBits(True)
        return np.frombuffer(bits, np.uint8).reshape(info["bmHeight"], info["bmWidth"], 4)
    finally:
        win32gui.DeleteObject(bmp.GetHandle())
        save_dc.DeleteDC()
        mfc_dc.DeleteDC()
        win32gui.ReleaseDC(hwnd, hwnd_dc)


_dx = {"cam": None, "failed": dxcam is None, "last": None,
       "err": "" if dxcam is not None else "dxcam not installed"}


def _dx_open(m):
    """Dual-GPU laptop: the display may be attached to GPU 1 rather than GPU 0 -> try each in turn."""
    errs = []
    for dev in range(4):
        try:
            cam = dxcam.create(device_idx=dev, output_color="BGRA")
            if cam is None:
                errs.append(f"gpu{dev}: None")
                continue
            f = None
            for _ in range(15):
                f = cam.grab()
                if f is not None:
                    break
                time.sleep(0.02)
            if f is None or f.shape[0] != m["height"] or f.shape[1] != m["width"]:
                errs.append(f"gpu{dev}: wrong size/no frame")
                try:
                    cam.release()
                except Exception:
                    pass
                continue
            _dx["last"] = f
            _dx["dev"] = dev
            return cam
        except IndexError:
            break  # no more GPUs
        except Exception as e:
            errs.append(f"gpu{dev}: {type(e).__name__}")
    raise RuntimeError("no GPU could capture (" + "; ".join(errs) + ")")


def _dx_grab(m):
    """Primary monitor only. On error fall back, then retry 10s later."""
    if _dx["failed"]:
        if dxcam is None or time.time() - _dx.get("fail_t", 0) < 10:
            return None
        _dx["failed"] = False
    try:
        if _dx["cam"] is None:
            _dx["cam"] = _dx_open(m)
            return _dx["last"]
        f = _dx["cam"].grab()  # None if the screen hasn't changed since last time
        if f is not None:
            if f.shape[0] != m["height"] or f.shape[1] != m["width"]:
                raise RuntimeError("screen size changed")
            _dx["last"] = f
        return _dx["last"]
    except Exception as e:
        if _dx["cam"] is not None:
            try:
                _dx["cam"].release()
            except Exception:
                pass
        _dx["failed"] = True
        _dx["fail_t"] = time.time()
        _dx["cam"] = None
        _dx["last"] = None
        _dx["err"] = f"{type(e).__name__}: {e}"[:200]
        return None


def capture_backend():
    return "mss" if _dx["failed"] else "dxgi"


def dx_error():
    """GPU capture error shown on the web page (prefer WGC since it's the primary path)."""
    return wgc.last_err


def _ext_bounds(hwnd):
    """The window's real frame (excluding the invisible border) = exactly what WGC captures."""
    import ctypes.wintypes as wt
    rect = wt.RECT()
    try:
        ok = ctypes.windll.dwmapi.DwmGetWindowAttribute(
            wt.HWND(hwnd), 9, ctypes.byref(rect), ctypes.sizeof(rect)) == 0  # DWMWA_EXTENDED_FRAME_BOUNDS
    except Exception:
        ok = False
    return (rect.left, rect.top, rect.right, rect.bottom) if ok else None


def _unoccluded(hwnd, l, t, r, b):
    """Probe 9 points inside the window: every point belongs to the window itself -> not occluded."""
    for fx in (0.05, 0.5, 0.95):
        for fy in (0.1, 0.5, 0.95):
            x, y = int(l + (r - l) * fx), int(t + (b - t) * fy)
            try:
                h = win32gui.WindowFromPoint((x, y))
                if not h or win32gui.GetAncestor(h, 2) != hwnd:  # 2 = GA_ROOT
                    return False
            except Exception:
                return False
    return True


def grab(source):
    """Return (BGRA numpy image, region). region = the real screen area used to map cursor coordinates."""
    sct = _sct()
    if source.get("type") == "window":
        hwnd = find_window(source)
        if not hwnd:
            raise CaptureError("Window not found: " + source.get("title", ""))
        if win32gui.IsIconic(hwnd):
            raise CaptureError("Window is minimized")
        l, t, r, b = win32gui.GetWindowRect(hwnd)
        w, h = r - l, b - t
        if w <= 0 or h <= 0:
            raise CaptureError("Window has zero size")
        # 1) WGC: GPU capture, even when occluded
        arr = wgc.grab(("w", hwnd), hwnd=hwnd)
        if arr is not None:
            eb = _ext_bounds(hwnd) or (l, t, r, b)
            return arr, {"left": eb[0], "top": eb[1], "width": eb[2] - eb[0], "height": eb[3] - eb[1],
                         "hwnd": hwnd, "via": "wgc"}
        arr, via = None, "printwindow"
        # Window not occluded & on the primary monitor -> crop from the DXGI frame (much faster than PrintWindow)
        visible = win32gui.GetForegroundWindow() == hwnd or _unoccluded(hwnd, l, t, r, b)
        if visible:
            pm = next((m for m in sct.monitors[1:] if m["left"] == 0 and m["top"] == 0), None)
            if pm:
                full = _dx_grab(pm)
                cl, ct = max(l, 0), max(t, 0)  # a maximized window has a -8px negative border
                cr, cb = min(r, pm["width"]), min(b, pm["height"])
                if full is not None and cr - cl > 0 and cb - ct > 0 and (cr - cl) * (cb - ct) >= 0.9 * w * h:
                    arr, via = full[ct:cb, cl:cr], "dxgi"
                    l, t, w, h = cl, ct, cr - cl, cb - ct
        if arr is None and visible:  # DXGI broken: grab the screen region (clip the border that sticks out of the screen)
            vs = sct.monitors[0]
            cl, ct = max(l, vs["left"]), max(t, vs["top"])
            cr, cb = min(r, vs["left"] + vs["width"]), min(b, vs["top"] + vs["height"])
            if cr - cl > 0 and cb - ct > 0:
                l, t, w, h = cl, ct, cr - cl, cb - ct
                arr, via = _mss_grab(sct, {"left": l, "top": t, "width": w, "height": h}), "mss"
        if arr is None:
            try:
                arr = _print_window(hwnd, w, h)
                if arr is not None and not arr[:, :, :3].any():  # completely black image
                    arr = None
            except Exception:
                arr = None
        if arr is None:  # fallback: grab the screen region (the window must be visible)
            arr, via = _mss_grab(sct, {"left": l, "top": t, "width": w, "height": h}), "mss"
        elif via == "printwindow":
            via = "printwindow: window occluded" if not visible else "printwindow"
        return arr, {"left": l, "top": t, "width": w, "height": h, "hwnd": hwnd, "via": via}

    idx = int(source.get("index", 1))
    if idx < 0 or idx >= len(sct.monitors):
        idx = 1 if len(sct.monitors) > 1 else 0
    m = sct.monitors[idx]
    arr, via = None, "dxgi"
    primary = m.get("is_primary", m["left"] == 0 and m["top"] == 0)
    if idx >= 1:
        f = wgc.grab(("m", idx), monitor_index=None if primary else idx)
        if f is not None and f.shape[0] == m["height"] and f.shape[1] == m["width"]:
            arr, via = f, "wgc"
    if arr is None and idx >= 1 and m["left"] == 0 and m["top"] == 0:  # primary monitor
        arr = _dx_grab(m)
    if arr is None:
        arr, via = _mss_grab(sct, m), "mss"
    return arr, {"left": m["left"], "top": m["top"],
                 "width": m["width"], "height": m["height"], "hwnd": None, "via": via}
