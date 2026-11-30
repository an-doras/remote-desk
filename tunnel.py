"""Run a Cloudflare Quick Tunnel automatically and grab the https://xxx.trycloudflare.com link."""
import os
import re
import shutil
import subprocess
import threading
import urllib.request

from config import app_dir

DOWNLOAD_URL = ("https://github.com/cloudflare/cloudflared/releases/latest/download/"
                "cloudflared-windows-amd64.exe")
URL_RE = re.compile(r"https://(?!api\.)[a-z0-9-]+\.trycloudflare\.com")
NO_WINDOW = 0x08000000  # CREATE_NO_WINDOW: don't pop up a console window


class Tunnel:
    def __init__(self, log):
        self.log = log
        self.proc = None
        self.url = ""
        self.status = "off"
        self._lock = threading.Lock()

    # ---------------- find / download cloudflared ----------------
    def _exe(self):
        local = os.path.join(app_dir(), "cloudflared.exe")
        if os.path.isfile(local):
            return local
        return shutil.which("cloudflared")

    def _download(self):
        dst = os.path.join(app_dir(), "cloudflared.exe")
        tmp = dst + ".part"
        self.status = "downloading cloudflared..."
        self.log("cloudflared not found, downloading (~60MB, first run only)...")
        with urllib.request.urlopen(DOWNLOAD_URL, timeout=30) as r, open(tmp, "wb") as f:
            total = int(r.headers.get("Content-Length") or 0)
            done, last = 0, -1
            while True:
                chunk = r.read(1 << 20)
                if not chunk:
                    break
                f.write(chunk)
                done += len(chunk)
                if total:
                    pct = done * 100 // total
                    if pct // 20 != last:
                        last = pct // 20
                        self.status = f"downloading cloudflared {pct}%"
                        self.log(f"Downloading cloudflared: {pct}%")
        os.replace(tmp, dst)
        self.log("cloudflared downloaded.")
        return dst

    # ---------------- run / stop ----------------
    def start(self, port):
        threading.Thread(target=self._run, args=(port,), daemon=True).start()

    def _run(self, port):
        with self._lock:
            if self.proc and self.proc.poll() is None:
                return
            self.url = ""
            try:
                exe = self._exe() or self._download()
            except Exception as e:
                self.status = "cloudflared download failed"
                self.log(f"cloudflared download failed: {e}")
                return
            self.status = "creating link..."
            try:
                self.proc = subprocess.Popen(
                    [exe, "tunnel", "--no-autoupdate", "--url", f"http://localhost:{port}"],
                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                    text=True, encoding="utf-8", errors="replace", creationflags=NO_WINDOW)
            except Exception as e:
                self.status = "cloudflared run failed"
                self.log(f"cloudflared run failed: {e}")
                return
        proc = self.proc
        for line in proc.stdout:
            if not self.url:
                m = URL_RE.search(line)
                if m:
                    self.url = m.group(0)
                    self.status = "running"
                    self.log("Internet link: " + self.url)
            if "ERR" in line and "failed" in line.lower():
                self.log("cloudflared: " + line.strip()[:160])
        if self.proc is proc:
            self.url = ""
            self.status = "stopped"
            self.log("Tunnel stopped.")

    def stop(self):
        p = self.proc
        self.proc = None
        self.url = ""
        self.status = "off"
        if p and p.poll() is None:
            try:
                p.terminate()
                p.wait(timeout=5)
            except Exception:
                try:
                    p.kill()
                except Exception:
                    pass
