import ctypes
import ctypes.wintypes as wt
import os
import queue
import threading
import time
import tkinter as tk
from tkinter import ttk, messagebox

if os.name != "nt":
    raise SystemExit("This application is for Windows only.")

user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32

WH_MOUSE_LL = 14
WM_LBUTTONUP = 0x0202
WM_LBUTTONDOWN = 0x0201
WM_MOUSEMOVE = 0x0200
WM_LBUTTONDBLCLK = 0x0203
WM_QUIT = 0x0012
GA_ROOT = 2

class POINT(ctypes.Structure):
    _fields_ = [("x", wt.LONG), ("y", wt.LONG)]

class MSLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [("pt", POINT), ("mouseData", wt.DWORD),
                ("flags", wt.DWORD), ("time", wt.DWORD),
                ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong))]

EnumWindowsProc = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)

def enum_windows():
    found = []
    def callback(hwnd, _):
        if not user32.IsWindowVisible(hwnd):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return True
        title = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, title, length + 1)
        pid = wt.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        path = ""
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
        if handle:
            size = wt.DWORD(32768)
            buf = ctypes.create_unicode_buffer(size.value)
            if kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
                path = buf.value
            kernel32.CloseHandle(handle)
        low = path.lower().replace("/", "\\")
        if "\\appdata\\roaming\\" in low and (
            "telegram" in low or "\\tg" in low or "zimbabwe" in low or "col+ng" in low
        ):
            found.append({"hwnd": int(hwnd), "pid": pid.value,
                          "title": title.value, "path": path})
        return True
    user32.EnumWindows(EnumWindowsProc(callback), 0)
    return found

def client_size(hwnd):
    rect = wt.RECT()
    if not user32.GetClientRect(hwnd, ctypes.byref(rect)):
        return None
    w, h = rect.right - rect.left, rect.bottom - rect.top
    return (w, h) if w > 0 and h > 0 else None

def pack_point(x, y):
    return (y << 16) | (x & 0xffff)

class App:
    def __init__(self, root):
        self.root = root
        self.root.title("Telegram Click-Only Control Center")
        self.root.geometry("900x650")
        self.root.minsize(780, 560)
        self.windows = []
        self.main_hwnd = None
        self.slave_vars = {}
        self.events = queue.Queue()
        self.hook_thread = None
        self.hook_thread_id = None
        self.hook = None
        self.armed = False
        self.pending = None
        self.last_click = None

        head = ttk.Frame(root, padding=12)
        head.pack(fill="x")
        ttk.Label(head, text="Telegram Click-Only Control Center",
                  font=("Segoe UI", 16, "bold")).pack(anchor="w")
        ttk.Label(head, text="Read-only window discovery • Click-only • No Telegram data/session access",
                  foreground="#555").pack(anchor="w", pady=(3, 0))

        warn = tk.Label(root,
            text="সতর্কতা: একই জায়গায় ক্লিক করলে অন্য অ্যাকাউন্টে ভিন্ন বাটন/চ্যাটে কাজ হতে পারে। "
                 "Test Mode-এ কোনো ক্লিক পাঠানো হয় না। Live Sync চালু করলে ভুল ক্লিকে মেসেজ/অ্যাকশন হতে পারে।",
            bg="#fff0d6", fg="#713d00", wraplength=850, justify="left", padx=10, pady=9)
        warn.pack(fill="x", padx=12, pady=(0, 8))

        body = ttk.Frame(root, padding=(12, 0, 12, 8))
        body.pack(fill="both", expand=True)
        left = ttk.Frame(body)
        left.pack(side="left", fill="both", expand=True)
        right = ttk.Frame(body, width=270)
        right.pack(side="right", fill="y", padx=(14, 0))

        ttk.Label(left, text="Detected Telegram windows", font=("Segoe UI", 11, "bold")).pack(anchor="w")
        columns = ("folder", "pid", "title", "exe")
        self.tree = ttk.Treeview(left, columns=columns, show="headings", height=15, selectmode="browse")
        for col, label, width in [
            ("folder", "Folder", 90), ("pid", "PID", 65),
            ("title", "Window / account title", 220), ("exe", "Executable", 230)
        ]:
            self.tree.heading(col, text=label)
            self.tree.column(col, width=width, anchor="w")
        self.tree.pack(fill="both", expand=True, pady=6)
        ttk.Button(left, text="Refresh windows", command=self.refresh).pack(anchor="w")
        ttk.Button(left, text="Set selected as MAIN", command=self.set_main).pack(anchor="w", pady=(6, 0))

        ttk.Label(right, text="MAIN / SLAVES", font=("Segoe UI", 11, "bold")).pack(anchor="w")
        self.main_label = ttk.Label(right, text="MAIN: not selected", wraplength=250)
        self.main_label.pack(anchor="w", pady=(6, 10))
        ttk.Label(right, text="Select which instances may receive clicks:").pack(anchor="w")
        self.slave_box = ttk.Frame(right)
        self.slave_box.pack(fill="x", pady=5)

        ttk.Separator(right).pack(fill="x", pady=10)
        ttk.Label(right, text="Sync controls", font=("Segoe UI", 11, "bold")).pack(anchor="w")
        self.mode = tk.StringVar(value="test")
        ttk.Radiobutton(right, text="Test Mode (no clicks sent)", variable=self.mode,
                        value="test", command=self.stop_sync).pack(anchor="w", pady=3)
        ttk.Radiobutton(right, text="Live Sync (send click events)", variable=self.mode,
                        value="live", command=self.live_warning).pack(anchor="w", pady=3)
        self.arm_btn = ttk.Button(right, text="ARM click sync", command=self.arm)
        self.arm_btn.pack(fill="x", pady=(8, 4))
        self.stop_btn = ttk.Button(right, text="EMERGENCY STOP", command=self.stop_sync)
        self.stop_btn.pack(fill="x")
        ttk.Label(right, text="Only left mouse clicks are considered.\nNo typing, keyboard, clipboard or scrolling is synced.",
                  wraplength=250, foreground="#555").pack(anchor="w", pady=10)

        self.status = tk.StringVar(value="Status: Test Mode — safe preview only.")
        ttk.Label(root, textvariable=self.status, relief="sunken", anchor="w", padding=7).pack(fill="x", side="bottom")
        self.refresh()
        self.root.after(100, self.process_events)
        self.root.protocol("WM_DELETE_WINDOW", self.close)

    def refresh(self):
        old_main = self.main_hwnd
        self.windows = enum_windows()
        for item in self.tree.get_children():
            self.tree.delete(item)
        for w in self.windows:
            folder = os.path.basename(os.path.dirname(w["path"])) or "?"
            exe = os.path.basename(w["path"])
            self.tree.insert("", "end", iid=str(w["hwnd"]),
                             values=(folder, w["pid"], w["title"], exe))
        self.rebuild_slaves()
        if old_main and any(w["hwnd"] == old_main for w in self.windows):
            self.main_hwnd = old_main
        elif self.main_hwnd and not any(w["hwnd"] == self.main_hwnd for w in self.windows):
            self.main_hwnd = None
        self.update_main_label()
        self.status.set(f"Status: Found {len(self.windows)} candidate window(s).")

    def rebuild_slaves(self):
        for child in self.slave_box.winfo_children():
            child.destroy()
        current = {int(k): v.get() for k, v in self.slave_vars.items()}
        self.slave_vars = {}
        for w in self.windows:
            if w["hwnd"] == self.main_hwnd:
                continue
            folder = os.path.basename(os.path.dirname(w["path"]))
            var = tk.BooleanVar(value=current.get(w["hwnd"], True))
            self.slave_vars[w["hwnd"]] = var
            ttk.Checkbutton(self.slave_box,
                text=f'{folder} — {w["title"][:24]}', variable=var).pack(anchor="w")

    def set_main(self):
        sel = self.tree.selection()
        if not sel:
            messagebox.showinfo("Select MAIN", "আগে তালিকা থেকে MAIN Telegram window নির্বাচন করো।")
            return
        self.stop_sync()
        self.main_hwnd = int(sel[0])
        self.rebuild_slaves()
        self.update_main_label()
        self.status.set("Status: MAIN selected. Test Mode is active.")

    def update_main_label(self):
        w = next((x for x in self.windows if x["hwnd"] == self.main_hwnd), None)
        if w:
            self.main_label.config(text=f'MAIN: {os.path.basename(os.path.dirname(w["path"]))} | PID {w["pid"]} | {w["title"]}')
        else:
            self.main_label.config(text="MAIN: not selected")

    def live_warning(self):
        self.stop_sync()
        if self.mode.get() == "live":
            ok = messagebox.askyesno("Live Sync warning",
                "Live Sync ঝুঁকিপূর্ণ। MAIN-এর একটি ক্লিক SLAVE-এ একই normalized position-এ পাঠানো হবে। "
                "অন্য layout/chat থাকলে ভুল action হতে পারে। প্রতিটি captured click পাঠানোর আগে আলাদা confirmation থাকবে। "
                "তুমি কি Live Sync mode নির্বাচন করতে চাও?")
            if not ok:
                self.mode.set("test")
        self.status.set("Status: Live mode selected but NOT armed." if self.mode.get()=="live"
                        else "Status: Test Mode — no clicks sent.")

    def arm(self):
        if not self.main_hwnd or not user32.IsWindow(self.main_hwnd):
            messagebox.showerror("MAIN missing", "আগে MAIN window নির্বাচন/Refresh করো।")
            return
        if not any(v.get() for v in self.slave_vars.values()):
            messagebox.showinfo("No SLAVEs", "অন্তত একটি SLAVE নির্বাচন করো।")
            return
        if self.mode.get() == "live":
            if not messagebox.askyesno("Confirm LIVE SYNC",
                "শেষ নিশ্চিতকরণ: এখন থেকে MAIN window-এর বাম-ক্লিক ধরা হবে। "
                "প্রতিটি ক্লিক পাঠানোর আগে confirmation আসবে। ভুল action-এর ঝুঁকি আছে। চালু করবে?"):
                return
            if not self.start_hook():
                messagebox.showerror("Hook failed", "Mouse hook চালু করা যায়নি।")
                return
            self.armed = True
            self.status.set("Status: LIVE ARMED — প্রতিটি click পাঠানোর আগে confirmation আসবে.")
        else:
            if not self.start_hook():
                messagebox.showerror("Hook failed", "Mouse hook চালু করা যায়নি।")
                return
            self.armed = True
            self.status.set("Status: TEST ARMED — MAIN click শুধু coordinate preview করবে; কোনো click পাঠাবে না.")

    def start_hook(self):
        if self.hook_thread and self.hook_thread.is_alive():
            return True
        ready = threading.Event()
        def worker():
            self.hook_thread_id = kernel32.GetCurrentThreadId()
            HOOKPROC = ctypes.WINFUNCTYPE(wt.LRESULT, ctypes.c_int, wt.WPARAM, wt.LPARAM)
            def callback(nCode, wParam, lParam):
                if nCode >= 0 and wParam == WM_LBUTTONUP and self.armed:
                    data = ctypes.cast(lParam, ctypes.POINTER(MSLLHOOKSTRUCT)).contents
                    hwnd = user32.WindowFromPoint(data.pt)
                    root_hwnd = user32.GetAncestor(hwnd, GA_ROOT)
                    if int(root_hwnd) == self.main_hwnd:
                        self.events.put((data.pt.x, data.pt.y))
                return user32.CallNextHookEx(self.hook, nCode, wParam, lParam)
            self._hook_callback = HOOKPROC(callback)
            self.hook = user32.SetWindowsHookExW(WH_MOUSE_LL, self._hook_callback,
                                                  kernel32.GetModuleHandleW(None), 0)
            ready.set()
            if not self.hook:
                return
            msg = wt.MSG()
            while user32.GetMessageW(ctypes.byref(msg), 0, 0, 0) > 0:
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
            user32.UnhookWindowsHookEx(self.hook)
            self.hook = None
        self.hook_thread = threading.Thread(target=worker, daemon=True)
        self.hook_thread.start()
        ready.wait(2)
        return bool(self.hook)

    def stop_sync(self):
        self.armed = False
        if self.hook_thread_id:
            user32.PostThreadMessageW(self.hook_thread_id, WM_QUIT, 0, 0)
        self.mode.set("test")
        self.status.set("Status: EMERGENCY STOP / Test Mode — no clicks are being sent.")

    def process_events(self):
        try:
            while True:
                x, y = self.events.get_nowait()
                self.handle_click(x, y)
        except queue.Empty:
            pass
        self.root.after(80, self.process_events)

    def handle_click(self, sx, sy):
        if not self.armed or not self.main_hwnd or not user32.IsWindow(self.main_hwnd):
            return
        pt = POINT(sx, sy)
        user32.ScreenToClient(self.main_hwnd, ctypes.byref(pt))
        size = client_size(self.main_hwnd)
        if not size:
            return
        w, h = size
        if pt.x < 0 or pt.y < 0 or pt.x >= w or pt.y >= h:
            return
        nx, ny = pt.x / w, pt.y / h
        targets = [hwnd for hwnd, var in self.slave_vars.items()
                   if var.get() and user32.IsWindow(hwnd)]
        summary = f"MAIN client coordinate: ({pt.x}, {pt.y}) of ({w}, {h})\\nNormalized: ({nx:.4f}, {ny:.4f})\\nSLAVE target count: {len(targets)}"
        self.status.set("Captured MAIN click — " + summary.replace("\\n", " | "))
        if self.mode.get() != "live":
            return
        if not targets:
            return
        if not messagebox.askyesno("Confirm this click",
            summary + "\\n\\nএই click কি নির্বাচিত SLAVE window-গুলোতে পাঠাবে? "
            "ভুল জায়গায় click হতে পারে।"):
            return
        sent = 0
        for hwnd in targets:
            sw = client_size(hwnd)
            if not sw:
                continue
            tx = max(0, min(sw[0]-1, int(nx * sw[0])))
            ty = max(0, min(sw[1]-1, int(ny * sw[1])))
            lp = pack_point(tx, ty)
            user32.PostMessageW(hwnd, WM_LBUTTONDOWN, 1, lp)
            user32.PostMessageW(hwnd, WM_LBUTTONUP, 0, lp)
            sent += 1
        self.status.set(f"Status: click event posted to {sent} SLAVE(s). Check each Telegram window manually.")

    def close(self):
        self.stop_sync()
        self.root.after(150, self.root.destroy)

if __name__ == "__main__":
    root = tk.Tk()
    App(root)
    root.mainloop()
