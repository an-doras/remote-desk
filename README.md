# Remote Desk

Control a Windows PC from any browser — nothing to install on the viewer side. A small host app
captures a monitor or a single window, serves a password-protected web page, and (optionally)
exposes it over the internet through a Cloudflare Quick Tunnel. The person connecting just opens a
link, types the password, and controls the machine with mouse, keyboard and touch.

> Made by AnDora

---

## Features

- **Browser-only viewer** — nothing to install on the controlling device (phone, tablet, laptop).
- **GPU capture** via Windows Graphics Capture (WGC); falls back to DXGI (`dxcam`), then
  `mss` / `PrintWindow`. Works on dual-GPU laptops where DXGI reports `UNSUPPORTED`.
- **Share a whole monitor or a single window** (a window is captured even when occluded).
- **Low-latency streaming** — tile diff (only changed regions sent) + JPEG via libjpeg-turbo,
  capture/encode pipelined with network send, absolute-deadline pacing.
- **Adjustable FPS (1–60), JPEG quality, and max width.**
- **Fine-grained permissions** — mouse, keyboard, send-text, switch-source; uncheck all three
  input permissions for view-only.
- **Password protection** — PBKDF2-hashed, 5-attempt lockout, 12h session tokens.
- **Touch support** — tap = click, drag = move, hold = press-and-hold, two fingers = right click.
- **Fullscreen** viewer with keyboard lock (captures Win/Alt+Tab/Esc on Chrome/Edge).
- **Auto internet link** — Cloudflare Quick Tunnel starts automatically, link shown with
  Copy button + QR code. No router port-forwarding needed.
- **Autostart** — start on app launch and/or run at Windows startup (minimized).
- **Live stats** on the viewer bar — ping, fps, decode/capture/encode/send times, bandwidth,
  active capture backend.
- **`diag.py`** — a standalone capture diagnostics script (lists monitors, GPUs, window state).

---

## Requirements

- Windows 10 / 11
- Python 3.10+ (3.13 supported) to run from source, or use the packaged `.exe`
- A modern browser on the viewer device (Chrome/Edge recommended for fullscreen + keyboard lock)

---

## Quick start (from source)

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe app.py
```

In the app:

1. Type an **access password** (min 8 chars) and click **Set password**.
2. Pick **Monitor** or **Single window** as the display source.
3. (Optional) adjust FPS / quality / max width and the viewer permissions.
4. Click **Start server**. The internet **Link** appears after a few seconds.
5. Send the link + password to the other person (use **Copy** or **QR**).

On the same Wi-Fi you can also use the LAN link `http://<local-ip>:8765`.

---

## Build a standalone .exe

```powershell
build_exe.bat
```

Output: `dist\RemoteDesk.exe` (+ `cloudflared.exe`). Copy the whole `dist` folder to another
machine — no Python required.

> Antivirus note: PyInstaller one-file exes are sometimes flagged by Windows Defender. Allow it or
> add an exclusion.

---

## Performance tips

Watch the viewer stats bar and read the value in parentheses after `capture`:

| Shows                       | Meaning                                              |
|-----------------------------|------------------------------------------------------|
| `wgc`, a few ms             | GPU capture active — raise FPS                        |
| `dxgi`                      | DXGI Desktop Duplication path                         |
| `mss` / `printwindow`       | Slow CPU capture — the window may be occluded         |
| `[GPU capture error: ...]`  | GPU capture unavailable; run `diag.py` for details    |

If bandwidth is the bottleneck (high `send` ms), lower **Max width** to 1280 and **Quality** to ~45.

Run the diagnostics if capture is slow:

```powershell
.\.venv\Scripts\python.exe diag.py
```

---

## How it works

```
 Viewer browser  ──HTTP/WebSocket──►  Cloudflare Tunnel  ──►  app (aiohttp server)
     ▲   │                                                      │
     │   └── mouse/keyboard/touch (JSON) ──────────────────────►│ input injection (pynput)
     └────── JPEG tiles (binary frames) ◄──────────────────────┘ capture (WGC/DXGI) + diff/encode
```

- `app.py` — Tkinter host GUI (password, source, FPS/quality, permissions, link, QR, autostart, log).
- `server.py` — aiohttp server: login, WebSocket, capture→encode→send loop, stats. Supports up to
  `max_clients` viewers.
- `capture.py` — screen/window capture: WGC → DXGI → `mss`/`PrintWindow`.
- `wgc.py` — Windows Graphics Capture wrapper (push-based, latest-frame).
- `diff.py` — tile diff + JPEG encoding, motion/idle quality adjustment.
- `input_ctl.py` — mouse/keyboard injection from browser `KeyboardEvent.code`.
- `tunnel.py` — downloads/runs `cloudflared`, parses the public URL.
- `config.py` — settings + password hashing (`config.json`).
- `diag.py` — capture diagnostics.
- `web/index.html` — the entire viewer page (login + canvas + input + fullscreen + stats).

---

## Limitations

- The Quick Tunnel URL changes every time the app restarts (free Cloudflare, no account). A fixed
  domain requires your own domain on Cloudflare.
- JPEG-over-WebSocket is fine for desktop/office use and casual gaming, but a motion-heavy game
  still uses significant bandwidth (a few MB/s) and won't match a dedicated H.264 tool.
- The host machine must stay awake and online for remote access.
- Ctrl+Alt+Del, the UAC/secure desktop, and admin-level windows require running the app as
  Administrator (and are limited by Windows regardless).

---

## Disclaimer

Remote-control software. Use it only on machines you own or are explicitly authorized to access.
