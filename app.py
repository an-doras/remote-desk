"""Remote Desk - app that runs on the machine being controlled (host)."""
import glob
import os
import sys


def _fix_tcl_path():
    """In a venv (especially Python 3.13) tkinter often can't find Tcl/Tk -> point it at the base install."""
    base = os.path.join(sys.base_prefix, "tcl")
    for env, pattern, marker in (("TCL_LIBRARY", "tcl[89]*", "init.tcl"),
                                 ("TK_LIBRARY", "tk[89]*", "tk.tcl")):
        if os.environ.get(env):
            continue
        found = [p for p in sorted(glob.glob(os.path.join(base, pattern)))
                 if os.path.isfile(os.path.join(p, marker))]
        if found:
            os.environ[env] = found[-1]


_fix_tcl_path()

import queue  # noqa: E402
import socket
import time
import tkinter as tk
from tkinter import messagebox, ttk

import capture

capture.set_dpi_aware()  # must be called before creating the Tk window

try:  # Windows default timer is ~15.6ms -> sleep rounds up, FPS stuck ~20. Set it to 1ms.
    import ctypes
    ctypes.windll.winmm.timeBeginPeriod(1)
except Exception:
    pass

from config import Settings  # noqa: E402
from server import RemoteServer  # noqa: E402
from tunnel import Tunnel  # noqa: E402

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"


def _startup_cmd():
    if getattr(sys, "frozen", False):
        return f'"{sys.executable}" --minimized'
    pyw = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
    exe = pyw if os.path.isfile(pyw) else sys.executable
    return f'"{exe}" "{os.path.abspath(__file__)}" --minimized'


def get_startup():
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            winreg.QueryValueEx(k, "RemoteDesk")
            return True
    except Exception:
        return False


def set_startup(on):
    import winreg
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
        if on:
            winreg.SetValueEx(k, "RemoteDesk", 0, winreg.REG_SZ, _startup_cmd())
        else:
            try:
                winreg.DeleteValue(k, "RemoteDesk")
            except FileNotFoundError:
                pass


def local_ip():
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return "127.0.0.1"


class App:
    def __init__(self, root):
        self.root = root
        self.s = Settings()
        self.srv = RemoteServer(self.s)
        self.tunnel = Tunnel(self.srv.log)
        self.monitors, self.windows = [], []
        root.title("Remote Desk - Host")
        root.geometry("600x860")
        root.minsize(560, 700)
        self._build()
        self._refresh_sources()
        self._poll()
        root.protocol("WM_DELETE_WINDOW", self._on_close)
        if "--minimized" in sys.argv:
            root.iconify()
        if self.s.get("auto_start") and self.s.has_password():
            root.after(600, self._toggle)

    # ---------------- UI ----------------
    def _build(self):
        pad = {"padx": 8, "pady": 4}
        main = ttk.Frame(self.root, padding=8)
        main.pack(fill="both", expand=True)

        # Security
        f = ttk.LabelFrame(main, text="Access password")
        f.pack(fill="x", **pad)
        self.pw = ttk.Entry(f, show="•", width=28)
        self.pw.grid(row=0, column=0, **pad)
        ttk.Button(f, text="Set password", command=self._set_pw).grid(row=0, column=1, **pad)
        self.show_pw = tk.BooleanVar(value=False)
        ttk.Checkbutton(f, text="Show", variable=self.show_pw,
                        command=lambda: self.pw.config(show="" if self.show_pw.get() else "•")
                        ).grid(row=0, column=2, **pad)
        self.pw_status = ttk.Label(f)
        self.pw_status.grid(row=1, column=0, columnspan=2, sticky="w", padx=8)
        self._update_pw_status()

        # Server
        f = ttk.LabelFrame(main, text="Server")
        f.pack(fill="x", **pad)
        ttk.Label(f, text="Port:").grid(row=0, column=0, sticky="e", **pad)
        self.port = ttk.Entry(f, width=8)
        self.port.insert(0, str(self.s.get("port")))
        self.port.grid(row=0, column=1, sticky="w", **pad)
        ttk.Label(f, text="Max viewers:").grid(row=0, column=2, sticky="e", **pad)
        self.maxc = ttk.Spinbox(f, from_=1, to=5, width=4)
        self.maxc.set(self.s.get("max_clients"))
        self.maxc.grid(row=0, column=3, sticky="w", **pad)
        self.btn = ttk.Button(f, text="▶ Start server", command=self._toggle)
        self.btn.grid(row=0, column=4, **pad)
        self.url = ttk.Label(f, text="", foreground="#1a5fd0")
        self.url.grid(row=1, column=0, columnspan=5, sticky="w", padx=8, pady=(0, 2))

        opts = ttk.Frame(f)
        opts.grid(row=2, column=0, columnspan=5, sticky="w", padx=4)
        self.v_tunnel = tk.BooleanVar(value=self.s.get("auto_tunnel") is not False)
        self.v_tunnel.trace_add("write", lambda *a: self._on_tunnel_opt())
        ttk.Checkbutton(opts, text="Create internet link", variable=self.v_tunnel).pack(side="left", padx=4)
        self.v_auto = tk.BooleanVar(value=bool(self.s.get("auto_start")))
        self.v_auto.trace_add("write", lambda *a: self.s.set("auto_start", self.v_auto.get()))
        ttk.Checkbutton(opts, text="Start on app launch", variable=self.v_auto).pack(side="left", padx=4)
        self.v_boot = tk.BooleanVar(value=get_startup())
        ttk.Checkbutton(opts, text="Run at Windows startup", variable=self.v_boot,
                        command=self._on_boot_opt).pack(side="left", padx=4)

        net = ttk.Frame(f)
        net.grid(row=3, column=0, columnspan=5, sticky="we", padx=8, pady=(4, 8))
        ttk.Label(net, text="Link:").pack(side="left")
        self.pub = tk.StringVar(value="")
        e = ttk.Entry(net, textvariable=self.pub, state="readonly", width=44, font=("Segoe UI", 10, "bold"))
        e.pack(side="left", padx=4, fill="x", expand=True)
        ttk.Button(net, text="Copy", width=6, command=self._copy_link).pack(side="left", padx=2)
        ttk.Button(net, text="QR", width=4, command=self._show_qr).pack(side="left", padx=2)

        # Display source
        f = ttk.LabelFrame(main, text="What the viewer sees")
        f.pack(fill="x", **pad)
        src = self.s.get("source")
        self.src_type = tk.StringVar(value=src.get("type", "monitor"))
        ttk.Radiobutton(f, text="Monitor", variable=self.src_type, value="monitor",
                        command=self._apply_source).grid(row=0, column=0, sticky="w", **pad)
        self.mon_cb = ttk.Combobox(f, state="readonly", width=40)
        self.mon_cb.grid(row=0, column=1, columnspan=2, sticky="we", **pad)
        self.mon_cb.bind("<<ComboboxSelected>>", lambda e: (self.src_type.set("monitor"), self._apply_source()))
        ttk.Radiobutton(f, text="Single window", variable=self.src_type, value="window",
                        command=self._apply_source).grid(row=1, column=0, sticky="w", **pad)
        self.win_cb = ttk.Combobox(f, state="readonly", width=40)
        self.win_cb.grid(row=1, column=1, sticky="we", **pad)
        self.win_cb.bind("<<ComboboxSelected>>", lambda e: (self.src_type.set("window"), self._apply_source()))
        ttk.Button(f, text="⟳", width=3, command=self._refresh_sources).grid(row=1, column=2, **pad)

        ttk.Label(f, text="FPS:").grid(row=2, column=0, sticky="e", **pad)
        self.fps = tk.IntVar(value=self.s.get("fps"))
        tk.Scale(f, from_=1, to=60, orient="horizontal", variable=self.fps, length=200,
                 command=lambda v: self.s.set("fps", int(float(v)))).grid(row=2, column=1, sticky="w")
        ttk.Label(f, text="Quality:").grid(row=3, column=0, sticky="e", **pad)
        self.q = tk.IntVar(value=self.s.get("quality"))
        tk.Scale(f, from_=20, to=95, orient="horizontal", variable=self.q, length=200,
                 command=lambda v: self.s.set("quality", int(float(v)))).grid(row=3, column=1, sticky="w")
        ttk.Label(f, text="Max width:").grid(row=4, column=0, sticky="e", **pad)
        self.mw = ttk.Combobox(f, state="readonly", width=10,
                               values=["960", "1280", "1600", "1920", "Native"])
        mw = int(self.s.get("max_width") or 0)
        self.mw.set(str(mw) if mw else "Native")
        self.mw.bind("<<ComboboxSelected>>", lambda e: self.s.set(
            "max_width", 0 if self.mw.get() == "Native" else int(self.mw.get())))
        self.mw.grid(row=4, column=1, sticky="w", **pad)

        # Permissions
        f = ttk.LabelFrame(main, text="Viewer is allowed to")
        f.pack(fill="x", **pad)
        perms = [("perm_mouse", "Control the mouse"), ("perm_keyboard", "Use the keyboard"),
                 ("perm_text", "Send text"), ("perm_switch_source", "Switch monitor/window")]
        self.perm_vars = {}
        for i, (k, label) in enumerate(perms):
            v = tk.BooleanVar(value=bool(self.s.get(k)))
            v.trace_add("write", lambda *a, k=k, v=v: self.s.set(k, v.get()))
            ttk.Checkbutton(f, text=label, variable=v).grid(row=i // 2, column=i % 2, sticky="w", **pad)
            self.perm_vars[k] = v
        ttk.Label(f, text="Uncheck mouse + keyboard + text = view-only mode.",
                  foreground="#777").grid(row=2, column=0, columnspan=2, sticky="w", padx=8)

        # Clients
        f = ttk.LabelFrame(main, text="Connected")
        f.pack(fill="x", **pad)
        self.cl = tk.Listbox(f, height=3)
        self.cl.pack(side="left", fill="x", expand=True, padx=8, pady=6)
        ttk.Button(f, text="Kick", command=self._kick).pack(side="left", padx=8)

        # Log
        f = ttk.LabelFrame(main, text="Log")
        f.pack(fill="both", expand=True, **pad)
        self.logbox = tk.Text(f, height=8, state="disabled", font=("Consolas", 9))
        self.logbox.pack(fill="both", expand=True, padx=6, pady=6)

    # ---------------- handlers ----------------
    def _update_pw_status(self):
        if self.s.has_password():
            self.pw_status.config(text="✔ Password set", foreground="green")
        else:
            self.pw_status.config(text="✘ No password - set one before starting the server", foreground="red")

    def _set_pw(self):
        pw = self.pw.get().strip()
        if any(ord(c) > 127 for c in pw):
            messagebox.showwarning("Password", "Password contains accented characters: " + pw +
                                   "\nLikely an IME (Unikey/EVKey). Turn off the IME (E mode) and type it again.")
            return
        if len(pw) < 8:
            messagebox.showwarning("Password", "Password must be at least 8 characters.")
            return
        self.s.set_password(pw)
        self.pw.delete(0, "end")
        self.srv.revoke_all()
        self._update_pw_status()
        self._log(f"Password changed ({len(pw)} chars), all old sessions revoked.")

    def _refresh_sources(self):
        try:
            self.monitors = capture.list_monitors()
            self.windows = capture.list_windows()
        except Exception as e:
            self._log(f"Error listing sources: {e}")
            return
        self.mon_cb["values"] = [m["label"] for m in self.monitors]
        self.win_cb["values"] = [w["title"][:80] for w in self.windows]
        src = self.s.get("source")
        if src.get("type") == "monitor":
            idx = int(src.get("index", 1))
            self.mon_cb.current(idx if idx < len(self.monitors) else 0)
        else:
            self.mon_cb.current(1 if len(self.monitors) > 1 else 0)
            titles = [w["title"] for w in self.windows]
            if src.get("title") in titles:
                self.win_cb.current(titles.index(src["title"]))
            else:
                self.win_cb.set(src.get("title", "")[:80] + "  (not found)")

    def _apply_source(self):
        if self.src_type.get() == "monitor":
            i = self.mon_cb.current()
            if i < 0:
                return
            src = {"type": "monitor", "index": self.monitors[i]["index"]}
        else:
            i = self.win_cb.current()
            if i < 0 or i >= len(self.windows):
                return
            w = self.windows[i]
            src = {"type": "window", "hwnd": w["hwnd"], "title": w["title"]}
        self.s.set("source", src)
        self._log("Display source: " + (self.mon_cb.get() if src["type"] == "monitor" else src["title"]))

    # ---------------- internet link ----------------
    def _on_tunnel_opt(self):
        on = self.v_tunnel.get()
        self.s.set("auto_tunnel", on)
        if on and self.srv.running:
            self.tunnel.start(self.s.get("port"))
        elif not on:
            self.tunnel.stop()

    def _on_boot_opt(self):
        try:
            set_startup(self.v_boot.get())
            self._log(("Enabled" if self.v_boot.get() else "Disabled") + " run at Windows startup.")
        except Exception as e:
            messagebox.showerror("Run at Windows startup", str(e))
            self.v_boot.set(get_startup())

    def _link(self):
        if self.tunnel.url:
            return self.tunnel.url
        return ""

    def _copy_link(self):
        link = self._link() or f"http://{local_ip()}:{self.s.get('port')}"
        self.root.clipboard_clear()
        self.root.clipboard_append(link)
        self._log("Copied: " + link)

    def _show_qr(self):
        link = self._link() or f"http://{local_ip()}:{self.s.get('port')}"
        try:
            import qrcode
            from PIL import ImageTk
        except Exception:
            messagebox.showinfo("QR", "qrcode library missing. Run: pip install qrcode")
            return
        q = qrcode.make(link, box_size=8, border=2)
        img = (q.get_image() if hasattr(q, "get_image") else q._img).convert("RGB")
        top = tk.Toplevel(self.root)
        top.title("Scan to open")
        photo = ImageTk.PhotoImage(img)
        lbl = tk.Label(top, image=photo)
        lbl.image = photo
        lbl.pack(padx=10, pady=10)
        ttk.Label(top, text=link).pack(pady=(0, 10))

    def _toggle(self):
        if self.srv.running:
            self._tunnel_wanted = False
            self.tunnel.stop()
            self.srv.stop()
            return
        if not self.s.has_password():
            messagebox.showwarning("No password", "Set a password first.")
            return
        try:
            port = int(self.port.get())
            assert 1 <= port <= 65535
        except Exception:
            messagebox.showerror("Port", "Invalid port.")
            return
        self.s.set("port", port)
        self.s.set("max_clients", int(self.maxc.get()))
        self.srv.start()
        self._tunnel_wanted = True

    def _kick(self):
        sel = self.cl.curselection()
        if sel:
            cid = self.cl.get(sel[0]).split()[0].lstrip("#")
            self.srv.kick(cid)

    def _log(self, msg):
        self.logbox.config(state="normal")
        self.logbox.insert("end", msg + "\n")
        self.logbox.see("end")
        self.logbox.config(state="disabled")

    def _poll(self):
        while True:
            try:
                self._log(self.srv.logs.get_nowait())
            except queue.Empty:
                break
        if self.srv.running and getattr(self, "_tunnel_wanted", False):
            self._tunnel_wanted = False
            if self.v_tunnel.get():
                self.tunnel.start(self.s.get("port"))
        if self.srv.running:
            if not self.v_tunnel.get():
                self.pub.set("(internet link off - LAN only)")
            elif self.tunnel.url:
                self.pub.set(self.tunnel.url)
            else:
                self.pub.set("⏳ " + self.tunnel.status)
        else:
            self.pub.set("")
            if self.tunnel.proc:
                self.tunnel.stop()
        if self.srv.running:
            self.btn.config(text="■ Stop server")
            p = self.s.get("port")
            self.url.config(text=f"LAN: http://{local_ip()}:{p}    |    This PC: http://localhost:{p}")
        else:
            self.btn.config(text="▶ Start server")
            self.url.config(text="Server is off")
        items = [f"#{cid}  {ip}  since {time.strftime('%H:%M:%S', time.localtime(t))}"
                 for cid, ip, t in self.srv.clients_snapshot()]
        if list(self.cl.get(0, "end")) != items:
            self.cl.delete(0, "end")
            for it in items:
                self.cl.insert("end", it)
        self.root.after(700, self._poll)

    def _on_close(self):
        self.tunnel.stop()
        if self.srv.running:
            self.srv.stop()
        self.root.destroy()


if __name__ == "__main__":
    root = tk.Tk()
    App(root)
    root.mainloop()
