"""Windows Graphics Capture (WGC) via the windows-capture library.

GPU capture, works on dual-GPU laptops (where DXGI Desktop Duplication reports UNSUPPORTED),
and can capture a window even when it is occluded. Frames are pushed continuously from the
library's own thread; grab() just returns the latest one -> near 0 ms.
"""
import threading
import time

try:
    from windows_capture import WindowsCapture
    _import_err = ""
except Exception as e:  # not installed, or Windows too old
    WindowsCapture = None
    _import_err = f"windows-capture not installed ({type(e).__name__})"

RETRY_SEC = 10
FIRST_FRAME_TIMEOUT = 1.5


class _Session:
    def __init__(self, key, hwnd=None, monitor_index=None):
        self.key = key
        self.lock = threading.Lock()
        self.frame = None
        self.closed = False
        self.stopping = False
        self.control = None
        last = None
        # draw_border=False is only supported on Win11 -> on error fall back to default (Win10 shows a yellow border)
        for border in (False, None):
            try:
                kw = {"cursor_capture": False, "draw_border": border}
                if hwnd:
                    kw["window_hwnd"] = hwnd
                else:
                    kw["monitor_index"] = monitor_index
                cap = WindowsCapture(**kw)
                self._bind(cap)
                self.control = cap.start_free_threaded()
                return
            except Exception as e:
                last = e
        raise last

    def _bind(self, cap):
        @cap.event
        def on_frame_arrived(frame, control):
            if self.stopping:
                control.stop()
                return
            arr = frame.frame_buffer.copy()  # buffer is only valid inside the callback
            with self.lock:
                self.frame = arr

        @cap.event
        def on_closed():
            self.closed = True

    def latest(self):
        with self.lock:
            return self.frame

    def stop(self):
        self.stopping = True
        try:
            if self.control:
                self.control.stop()
        except Exception:
            pass


_cur = None
_fail = {}   # key -> time of failure
last_err = _import_err


def available():
    return WindowsCapture is not None


def grab(key, hwnd=None, monitor_index=None):
    """Return the latest BGRA frame, or None if WGC can't be used for this target."""
    global _cur, last_err
    if WindowsCapture is None:
        return None
    if time.time() - _fail.get(key, 0) < RETRY_SEC:
        return None
    if _cur is None or _cur.key != key or _cur.closed:
        if _cur is not None:
            _cur.stop()
            _cur = None
        try:
            sess = _Session(key, hwnd, monitor_index)
        except Exception as e:
            _fail[key] = time.time()
            last_err = f"WGC: {type(e).__name__}: {e}"[:200]
            return None
        t = time.time()
        while sess.latest() is None and not sess.closed and time.time() - t < FIRST_FRAME_TIMEOUT:
            time.sleep(0.01)
        if sess.latest() is None:
            sess.stop()
            _fail[key] = time.time()
            last_err = "WGC: no frame received"
            return None
        _cur = sess
        last_err = ""
    return _cur.latest()


def stop():
    global _cur
    if _cur is not None:
        _cur.stop()
        _cur = None
