r"""Capture diagnostics. Run: .venv\Scripts\python.exe diag.py  (keep the game window open)"""
import time
import traceback

import capture

capture.set_dpi_aware()
import mss  # noqa: E402
import win32gui  # noqa: E402


def bench(fn, n=10):
    fn()
    t = time.perf_counter()
    for _ in range(n):
        fn()
    return (time.perf_counter() - t) / n * 1000


print("=== Monitors (mss) ===")
with mss.mss() as s:
    for i, m in enumerate(s.monitors):
        print(i, m)
    pm = next(m for m in s.monitors[1:] if m["left"] == 0 and m["top"] == 0)
    print(f"mss primary-monitor grab: {bench(lambda: s.grab(pm)):.1f} ms")

print("\n=== dxcam ===")
try:
    import dxcam
    try:
        print(dxcam.device_info())
        print(dxcam.output_info())
    except Exception as e:
        print("could not read info:", e)
    for dev in range(4):
        for out in (None, 0, 1):
            try:
                cam = dxcam.create(device_idx=dev, output_idx=out, output_color="BGRA")
                f = None
                for _ in range(20):
                    f = cam.grab()
                    if f is not None:
                        break
                    time.sleep(0.03)
                ms = bench(lambda: cam.grab(), 20)
                print(f"gpu{dev} output{out}: OK, frame={None if f is None else f.shape}, grab {ms:.1f} ms")
                cam.release()
                del cam
            except IndexError as e:
                print(f"gpu{dev} output{out}: none ({e})")
            except Exception as e:
                print(f"gpu{dev} output{out}: ERROR {type(e).__name__}: {e}")
except Exception:
    print("dxcam import error:")
    traceback.print_exc()

print("\n=== Window ===")
for w in capture.list_windows():
    if "epic" in w["title"].lower() or "seven" in w["title"].lower():
        hwnd = w["hwnd"]
        l, t, r, b = win32gui.GetWindowRect(hwnd)
        print("Found:", w["title"], (l, t, r, b))
        print("Focused:", win32gui.GetForegroundWindow() == hwnd)
        print("Unoccluded (9 points):", capture._unoccluded(hwnd, l, t, r, b))
        for fx in (0.05, 0.5, 0.95):
            for fy in (0.1, 0.5, 0.95):
                x, y = int(l + (r - l) * fx), int(t + (b - t) * fy)
                h = win32gui.WindowFromPoint((x, y))
                root = win32gui.GetAncestor(h, 2) if h else 0
                if root != hwnd:
                    print(f"  point ({x},{y}) belongs to another window: '{win32gui.GetWindowText(root)}'")
        print(f"printwindow: {bench(lambda: capture._print_window(hwnd, r - l, b - t), 5):.1f} ms")
        with mss.mss() as s:
            vs = s.monitors[0]
            reg = {"left": max(l, vs['left']), "top": max(t, vs['top'])}
            reg["width"] = min(r, vs["left"] + vs["width"]) - reg["left"]
            reg["height"] = min(b, vs["top"] + vs["height"]) - reg["top"]
            print(f"mss window region: {bench(lambda: s.grab(reg)):.1f} ms")
print("\n=== WGC (Windows Graphics Capture) ===")
import wgc  # noqa: E402
print("library available:", wgc.available(), wgc.last_err)
for w in capture.list_windows():
    if "epic" in w["title"].lower() or "seven" in w["title"].lower():
        f = wgc.grab(("w", w["hwnd"]), hwnd=w["hwnd"])
        print("window:", None if f is None else f.shape, wgc.last_err)
        if f is not None:
            n, t0 = 0, time.perf_counter()
            last = f
            while time.perf_counter() - t0 < 2:
                g = wgc.grab(("w", w["hwnd"]), hwnd=w["hwnd"])
                if g is not last:
                    n += 1
                    last = g
                time.sleep(0.002)
            print(f"WGC receives {n / 2:.0f} new frames/sec")
        wgc.stop()
f = wgc.grab(("m", 0), monitor_index=None)
print("primary monitor:", None if f is None else f.shape, wgc.last_err)
wgc.stop()
input("\nDone. Copy everything above and send it back. Press Enter to exit...")
