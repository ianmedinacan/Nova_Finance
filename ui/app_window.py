"""
ui/app_window.py
----------------
Nova, un ORBE flotante que vive en una esquina de tu pantalla.

  - Flota suavemente (la animación ocurre dentro de su lienzo: la ventana
    no se mueve, así que casi no gasta CPU) y te sigue con la mirada.
  - Su COLOR y su CARA muestran cómo va tu lista de acciones hoy:
        verde y sonriente = arriba · azul = plana · rojo y serio = abajo.
  - Cuando llega una alerta, su aro late. En horas silenciosas o con
    "no molestar" se duerme (ojos cerrados) y guarda los avisos.
  - Clic = chat · clic derecho = menú · arrástralo a donde quieras
    (recuerda la posición).
  - Se esconde si pones algo en pantalla completa.
"""

import ctypes
import json
import math
import queue
import random
import time
import tkinter as tk
from collections import deque

import customtkinter as ctk

from config import settings

ctk.set_appearance_mode("dark")
ctk.set_default_color_theme("blue")

try:
    ctk.deactivate_automatic_dpi_awareness()
    ctk.set_window_scaling(1.0)
    ctk.set_widget_scaling(1.0)
except Exception:
    pass

TRANSPARENT_KEY = "#0b0b1a"

# Colores del orbe
ORB_NEUTRAL = "#5ad1ff"
ORB_UP = "#3ddc84"
ORB_DOWN = "#ff5a6e"
ORB_FACE = "#0c2a38"
ORB_SHADOW = "#1c2230"

COMIC_INK = "#1f2937"
BUBBLE_BOT = "#ffffff"
BUBBLE_ALERT = "#ffd9d9"
BUBBLE_MARKET = "#dff3ff"
BUBBLE_INFO = "#fff6cf"

FRAME_MS = 40          # ~25 cuadros/s para el flotado
MAX_CHAT_ROWS = 120
_UI_STATE = settings.DATA_DIR / "ui_state.json"


def _hex(c: str) -> tuple[int, int, int]:
    c = c.lstrip("#")
    return int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16)


def blend(a: str, b: str, t: float) -> str:
    """Mezcla dos colores (t=0 -> a, t=1 -> b)."""
    t = max(0.0, min(1.0, t))
    ra, ga, ba = _hex(a)
    rb, gb, bb = _hex(b)
    return "#%02x%02x%02x" % (round(ra + (rb - ra) * t), round(ga + (gb - ga) * t), round(ba + (bb - ba) * t))


def mood_color(avg: float | None) -> str:
    """Color del orbe según el promedio del día de tu lista."""
    if avg is None or abs(avg) < 0.15:
        return ORB_NEUTRAL
    target = ORB_UP if avg > 0 else ORB_DOWN
    return blend(ORB_NEUTRAL, target, 0.45 + 0.55 * min(1.0, abs(avg) / 1.5))

# ======================================================================
#   Win32 (todo protegido: si falla, se usa Tk normal)
# ======================================================================
try:
    from ctypes import wintypes
    _user32 = ctypes.windll.user32

    class _MONITORINFO(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT),
                    ("rcWork", wintypes.RECT), ("dwFlags", wintypes.DWORD)]
except Exception:          # no es Windows
    _user32 = None

_SWP_FLAGS = 0x0001 | 0x0004 | 0x0010   # NOSIZE | NOZORDER | NOACTIVATE


def _hwnd_of(widget) -> int:
    try:
        return _user32.GetParent(widget.winfo_id()) or widget.winfo_id()
    except Exception:
        return 0


def _make_tool_window(widget):
    """Que la ventana NO aparezca en la barra de tareas ni en Alt+Tab."""
    if not _user32:
        return
    try:
        hwnd = _hwnd_of(widget)
        style = _user32.GetWindowLongW(hwnd, -20)
        style = (style | 0x00000080) & ~0x00040000      # TOOLWINDOW, sin APPWINDOW
        _user32.SetWindowLongW(hwnd, -20, style)
    except Exception:
        pass


# ======================================================================
#   Bocadillo cómic (ventana propia)
# ======================================================================
class _Bubble(tk.Toplevel):
    MAX_W = 240

    def __init__(self, master, on_click=None):
        super().__init__(master)
        self.withdraw()
        self.overrideredirect(True)
        self.attributes("-topmost", True)
        try:
            self.wm_attributes("-transparentcolor", TRANSPARENT_KEY)
        except Exception:
            pass
        self.configure(bg=TRANSPARENT_KEY)
        self._font = ("Comic Sans MS", 10, "bold")
        self.canvas = tk.Canvas(self, bg=TRANSPARENT_KEY, highlightthickness=0, bd=0)
        self.canvas.pack()
        self.canvas.bind("<Button-1>", lambda e: on_click and on_click())
        self.visible = False
        self.after(300, lambda: _make_tool_window(self))

    def show(self, text: str, color: str, anchor_x: int, bottom_y: int, bounds: tuple):
        c = self.canvas
        c.delete("all")
        pad, tail = 12, 12
        t = c.create_text(pad, pad, text=text, anchor="nw", width=self.MAX_W - 2 * pad,
                          font=self._font, fill="#111827", justify="left")
        x1, y1, x2, y2 = c.bbox(t)
        w = max(70, x2 - x1 + 2 * pad)
        h = y2 - y1 + 2 * pad
        r = 14
        pts = [r, 2, w - r, 2, w - 2, 2, w - 2, r, w - 2, h - r, w - 2, h, w - r, h,
               r, h, 2, h, 2, h - r, 2, r, 2, 2]
        body = c.create_polygon(pts, smooth=True, fill=color, outline=COMIC_INK, width=3)
        left, top, right, _ = bounds
        win_w, win_h = w + 4, h + tail + 4
        x = min(max(anchor_x - win_w // 2, left + 2), right - win_w - 2)
        y = max(top, bottom_y - win_h)
        tx = min(max(anchor_x - x, 22), w - 22)        # la colita apunta al robot
        c.create_polygon(tx - 9, h - 1, tx + 9, h - 1, tx, h + tail, fill=color, outline="")
        c.create_line(tx - 9, h, tx, h + tail, tx + 9, h, fill=COMIC_INK, width=3)
        c.tag_lower(body)
        c.configure(width=win_w, height=win_h)
        self.geometry(f"{win_w}x{win_h}+{x}+{y}")
        if not self.visible:
            self.deiconify()
            self.attributes("-topmost", True)
            self.visible = True

    def hide(self):
        if self.visible:
            self.withdraw()
            self.visible = False


# ======================================================================
#   Chat (ventana propia)
# ======================================================================
class _Chat(tk.Toplevel):
    _PLACEHOLDER = "Escríbeme o usa /ayuda …"

    def __init__(self, master, on_send, on_minimize, on_dnd_toggle):
        super().__init__(master)
        self.withdraw()
        self.overrideredirect(True)
        self.attributes("-topmost", True)
        self.configure(bg="#0f172a")
        self._on_send = on_send
        self.visible = False

        self._ui_font = ctk.CTkFont(family="Segoe UI", size=14)
        self._ui_font_b = ctk.CTkFont(family="Segoe UI", size=14, weight="bold")
        self._code_font = ctk.CTkFont(family="Consolas", size=11)

        panel = ctk.CTkFrame(self, corner_radius=18, fg_color="#0f172a",
                             border_width=1, border_color="#1e293b")
        panel.pack(fill="both", expand=True)

        head = ctk.CTkFrame(panel, height=42, corner_radius=14, fg_color="#1e293b")
        head.pack(fill="x", padx=8, pady=(8, 4))
        title = ctk.CTkLabel(head, text=f"🤖 {settings.ASSISTANT_NAME}", font=self._ui_font_b,
                             text_color="#f1f5f9")
        title.pack(side="left", padx=14, pady=6)
        for w in (head, title):
            w.bind("<Button-1>", self._press)
            w.bind("<B1-Motion>", self._drag)
        ctk.CTkButton(head, text="—", width=28, height=28, corner_radius=14,
                      fg_color="transparent", text_color="#94a3b8", hover_color="#334155",
                      command=on_minimize).pack(side="right", padx=(0, 8))
        self._dnd_btn = ctk.CTkButton(head, text="🔔", width=28, height=28, corner_radius=14,
                                      fg_color="transparent", text_color="#94a3b8",
                                      hover_color="#334155", command=on_dnd_toggle)
        self._dnd_btn.pack(side="right", padx=2)

        self._msgs = ctk.CTkScrollableFrame(panel, fg_color="#0f172a", corner_radius=0)
        self._msgs.pack(fill="both", expand=True, padx=6, pady=2)
        self._rows: deque = deque()

        self._status = ctk.CTkLabel(panel, text="", anchor="w",
                                    font=ctk.CTkFont(family="Segoe UI", size=11),
                                    text_color="#64748b")
        self._status.pack(fill="x", padx=16)

        bar = ctk.CTkFrame(panel, fg_color="transparent")
        bar.pack(fill="x", padx=10, pady=(2, 12))
        self._entry = ctk.CTkTextbox(bar, height=54, font=self._ui_font, corner_radius=14,
                                     fg_color="#1e293b", text_color="#ffffff", wrap="word")
        self._entry.pack(side="left", fill="x", expand=True)
        self._entry.bind("<Return>", self._on_return)
        self._entry.bind("<FocusIn>", self._focus_in)
        self._entry.bind("<FocusOut>", self._focus_out)
        self.bind("<Escape>", lambda e: on_minimize())
        ctk.CTkButton(bar, text="➤", width=44, height=54, corner_radius=14,
                      fg_color="#2563eb", hover_color="#1d4ed8",
                      command=self._send).pack(side="left", padx=(8, 0))
        self._placeholder = True
        self._show_placeholder()
        self.after(300, lambda: _make_tool_window(self))

    # ---- ventana
    def _press(self, e):
        self._ox, self._oy = e.x_root - self.winfo_x(), e.y_root - self.winfo_y()

    def _drag(self, e):
        self.geometry(f"+{e.x_root - self._ox}+{e.y_root - self._oy}")

    def open_at(self, x, y, w, h):
        self.geometry(f"{w}x{h}+{x}+{y}")
        self.deiconify()
        self.attributes("-topmost", True)
        self.visible = True
        self.after(60, self._scroll_bottom)
        self.after(120, self._grab_focus)

    def _grab_focus(self):
        try:
            self.focus_force()
            self._entry.focus_set()
        except Exception:
            pass

    def close(self):
        self.withdraw()
        self.visible = False

    def set_dnd(self, on: bool):
        if getattr(self, "_dnd_shown", None) != on:
            self._dnd_shown = on
            self._dnd_btn.configure(text="🔕" if on else "🔔")

    def set_status(self, text: str):
        self._status.configure(text=text)

    # ---- entrada
    def _show_placeholder(self):
        self._placeholder = True
        self._entry.delete("1.0", "end")
        self._entry.insert("1.0", self._PLACEHOLDER)
        self._entry.configure(text_color="#94a3b8")

    def _focus_in(self, _=None):
        if self._placeholder:
            self._placeholder = False
            self._entry.delete("1.0", "end")
            self._entry.configure(text_color="#ffffff")

    def _focus_out(self, _=None):
        if not self._entry.get("1.0", "end").strip():
            self._show_placeholder()

    def _on_return(self, event):
        if event.state & 0x0001:      # Shift+Enter = salto de línea
            return
        self._send()
        return "break"

    def _send(self):
        if self._placeholder:
            return
        text = self._entry.get("1.0", "end").strip()
        if not text:
            return
        self._entry.delete("1.0", "end")
        self.add(text, "user")
        self._on_send(text)

    # ---- mensajes
    @staticmethod
    def _segments(text: str):
        segs = []
        for i, part in enumerate(text.split("```")):
            if i % 2 == 1:
                lines = part.split("\n")
                if lines and lines[0].strip() and len(lines[0].split()) == 1 and len(lines) > 1:
                    part = "\n".join(lines[1:])
                segs.append(("code", part.strip("\n")))
            else:
                segs.append(("text", part))
        return segs

    def add(self, text: str, who: str):
        row = ctk.CTkFrame(self._msgs, fg_color="transparent")
        row.pack(fill="x", pady=4, padx=2)
        colors = {"user": "#2563eb", "bot": "#334155", "notice": "#1e293b"}
        box = ctk.CTkFrame(row, corner_radius=14, fg_color=colors.get(who, "#334155"))
        first = True
        for kind, content in self._segments(text):
            if kind == "code":
                if not content.strip():
                    continue
                cb = ctk.CTkFrame(box, fg_color="#0b1220", corner_radius=8,
                                  border_width=1, border_color="#1e293b")
                cb.pack(fill="x", padx=8, pady=6)
                ctk.CTkLabel(cb, text=content, font=self._code_font, text_color="#9ef0c0",
                             justify="left", anchor="w", wraplength=520).pack(fill="x", padx=8, pady=6)
            else:
                t = content.strip()
                if not t:
                    continue
                ctk.CTkLabel(box, text=t, font=self._ui_font,
                             text_color="#cbd5e1" if who == "notice" else "#ffffff",
                             justify="left", anchor="w", wraplength=460).pack(
                                 anchor="w", padx=12, pady=(8 if first else 3, 3))
            first = False
        box.pack(side="right" if who == "user" else "left", padx=6)
        self._rows.append(row)
        while len(self._rows) > MAX_CHAT_ROWS:      # que no se vuelva lento
            self._rows.popleft().destroy()
        if self.visible:
            self.after(40, self._scroll_bottom)

    def _scroll_bottom(self):
        try:
            self._msgs._parent_canvas.yview_moveto(1.0)
        except Exception:
            pass



# ======================================================================
#   Orbe
# ======================================================================
class AssistantWindow(ctk.CTk):
    def __init__(self, on_send_text=None, on_greet=None, on_close=None, on_mic_click=None):
        super().__init__()
        self._on_greet = on_greet
        self._on_send_text = on_send_text
        self._on_close = on_close
        self._q: "queue.SimpleQueue" = queue.SimpleQueue()

        self.title(settings.ASSISTANT_NAME)
        self.overrideredirect(True)
        self.attributes("-topmost", True)
        try:
            self.wm_attributes("-transparentcolor", TRANSPARENT_KEY)
        except Exception:
            pass
        self.configure(fg_color=TRANSPARENT_KEY)

        # Geometría
        self.D = max(36, settings.ORB_SIZE)
        self.HALO = 9
        self.BOB = 4
        self.W = self.D + 2 * self.HALO + 4
        self.H = self.W + self.BOB * 2 + 10
        self.cx = self.W / 2
        self.cy = self.HALO + 2 + self.D / 2 + self.BOB

        # Estado
        self._mood_avg: float | None = None
        self._mood_text = ""
        self._color = ORB_NEUTRAL
        self._hover = False
        self._sleeping = False
        self._pulse_until = 0.0
        self._pulse_color = "#ffffff"
        self._bob_y = 0.0
        self._eye_dx = self._eye_dy = 0.0
        self._t0 = time.perf_counter()
        self._next_blink = time.perf_counter() + random.uniform(3, 7)
        self._blinking = False
        self._dragging = False
        self._moved = False
        self._hidden_fs = False
        self._dnd_until = 0.0
        self._inbox = 0
        self._inbox_announced = 0
        self._bubble_q: deque = deque(maxlen=6)
        self._bubble_job = None
        self._bubble_cooldown = 0.0
        self._salutes = ["¡Hola!", "¡Aquí sigo!", f"¡Soy {settings.ASSISTANT_NAME}!"]

        self.canvas = tk.Canvas(self, width=self.W, height=self.H, bg=TRANSPARENT_KEY,
                                highlightthickness=0, bd=0)
        self.canvas.pack()
        self.bot_canvas = self.canvas          # compatibilidad
        c = self.canvas
        c.bind("<Button-1>", self._press)
        c.bind("<B1-Motion>", self._drag)
        c.bind("<ButtonRelease-1>", self._release)
        c.bind("<Button-3>", self._context_menu)
        c.bind("<Enter>", lambda e: self._set_hover(True))
        c.bind("<Leave>", lambda e: self._set_hover(False))
        self._build_orb()

        self.bubble = _Bubble(self, on_click=self._bubble_clicked)
        self.chat = _Chat(self, on_send=self._chat_send, on_minimize=self.collapse,
                          on_dnd_toggle=self._toggle_dnd)
        self._menu = tk.Menu(self, tearoff=0)

        self._setup_bounds()
        self._x, self._y = self._initial_position()
        self.geometry(f"{self.W}x{self.H}+{self._x}+{self._y}")

        self.after(FRAME_MS, self._tick)
        self.after(50, self._drain)
        self.after(400, lambda: _make_tool_window(self))
        self.after(1500, self._watch_screen)
        self.after(200, self._look_at_pointer)
        if settings.GREET_INTERVAL_MIN > 0:
            self.after(15000, self._greet)

    # ==================================================================
    #   Cola segura entre hilos
    # ==================================================================
    def post(self, fn, *args):
        self._q.put((fn, args))

    def _drain(self):
        try:
            for _ in range(50):
                fn, args = self._q.get_nowait()
                try:
                    fn(*args)
                except Exception as e:
                    print(f"[UI] {e}")
        except queue.Empty:
            pass
        try:
            self.after(50, self._drain)
        except tk.TclError:
            pass

    # ==================================================================
    #   Posición
    # ==================================================================
    def _setup_bounds(self):
        try:
            rect = wintypes.RECT()
            _user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(rect), 0)
            wl, wt, wr, wb = rect.left, rect.top, rect.right, rect.bottom
        except Exception:
            wl, wt = 0, 0
            wr = self.winfo_screenwidth()
            wb = self.winfo_screenheight() - 48
        self._work = (wl, wt, wr, wb)

    def _corner_position(self):
        wl, wt, wr, wb = self._work
        corner = settings.WINDOW_CORNER
        x = wl + 12 if "left" in corner else wr - self.W - 12
        y = wt + 12 if "top" in corner else wb - self.H - 6
        return int(x), int(y)

    def _initial_position(self):
        try:
            st = json.loads(_UI_STATE.read_text(encoding="utf-8"))
            x, y = int(st["x"]), int(st["y"])
            sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
            if -self.W // 2 < x < sw - self.W // 2 and 0 <= y < sh - self.H // 2:
                return x, y
        except Exception:
            pass
        return self._corner_position()

    def _save_position(self):
        try:
            _UI_STATE.write_text(json.dumps({"x": self._x, "y": self._y}), encoding="utf-8")
        except Exception:
            pass

    def to_corner(self):
        self._x, self._y = self._corner_position()
        self.geometry(f"+{self._x}+{self._y}")
        self._save_position()

    # ==================================================================
    #   Dibujo (una sola vez; luego solo se mueve y se recolorea)
    # ==================================================================
    def _build_orb(self):
        c = self.canvas
        c.delete("all")
        cx, cy, r = self.cx, self.cy, self.D / 2
        sh_y = self.H - 7
        c.create_oval(cx - r * 0.55, sh_y - 3, cx + r * 0.55, sh_y + 3, fill=ORB_SHADOW,
                      outline="", tags=("shadow",))
        F = "float"
        hr = r + self.HALO - 2
        c.create_oval(cx - hr, cy - hr, cx + hr, cy + hr, outline=TRANSPARENT_KEY, width=2,
                      tags=(F, "halo"))
        c.create_oval(cx - r, cy - r, cx + r, cy + r, fill=ORB_NEUTRAL, outline="", tags=(F, "body"))
        c.create_arc(cx - r, cy - r, cx + r, cy + r, start=200, extent=140, style="chord",
                     fill=blend(ORB_NEUTRAL, "#000000", 0.18), outline="", tags=(F, "shade"))
        c.create_oval(cx - r * 0.62, cy - r * 0.70, cx - r * 0.12, cy - r * 0.30,
                      fill=blend(ORB_NEUTRAL, "#ffffff", 0.55), outline="", tags=(F, "hl"))
        c.create_oval(cx - r * 0.50, cy - r * 0.60, cx - r * 0.34, cy - r * 0.44,
                      fill="#ffffff", outline="", tags=(F, "hl2"))
        c.create_oval(cx - r, cy - r, cx + r, cy + r, outline=blend(ORB_NEUTRAL, "#000000", 0.35),
                      width=2, tags=(F, "rim"))
        # Cara (se redibuja al cambiar de ánimo, pero son 3 figuras)
        self._draw_face()

    def _face_coords(self):
        cx, cy, r = self.cx, self.cy + self._bob_y, self.D / 2
        ex = r * 0.30
        ey = cy - r * 0.02
        return cx, cy, r, ex, ey

    def _draw_face(self):
        c = self.canvas
        c.delete("face")
        cx, cy, r, ex, ey = self._face_coords()
        dx, dy = self._eye_dx, self._eye_dy
        er = max(3.0, r * 0.12)
        tags = ("float", "face")
        if self._sleeping or self._blinking:
            for sx in (-1, 1):
                x = cx + sx * ex + dx
                c.create_line(x - er, ey + dy, x + er, ey + dy, fill=ORB_FACE, width=3,
                              capstyle="round", tags=tags)
        else:
            for sx in (-1, 1):
                x = cx + sx * ex + dx
                c.create_oval(x - er, ey - er * 1.15 + dy, x + er, ey + er * 1.15 + dy,
                              fill=ORB_FACE, outline="", tags=tags)
                c.create_oval(x - er * 0.15, ey - er * 0.8 + dy, x + er * 0.45, ey - er * 0.2 + dy,
                              fill="#ffffff", outline="", tags=tags)
        # Boca según ánimo
        my = cy + r * 0.38 + dy * 0.5
        mw = r * 0.32
        avg = self._mood_avg
        if self._sleeping:
            c.create_oval(cx - 3 + dx * 0.5, my - 3, cx + 3 + dx * 0.5, my + 3, outline=ORB_FACE,
                          width=2, tags=tags)
        elif avg is not None and avg > 0.25:
            c.create_arc(cx - mw, my - mw * 0.9, cx + mw, my + mw * 0.5, start=200, extent=140,
                         style="arc", outline=ORB_FACE, width=3, tags=tags)
        elif avg is not None and avg < -0.25:
            c.create_arc(cx - mw * 0.8, my, cx + mw * 0.8, my + mw * 1.2, start=25, extent=130,
                         style="arc", outline=ORB_FACE, width=3, tags=tags)
        else:
            c.create_line(cx - mw * 0.6, my + 1, cx + mw * 0.6, my + 1, fill=ORB_FACE, width=3,
                          capstyle="round", tags=tags)

    def _apply_color(self):
        base = mood_color(self._mood_avg)
        if self._sleeping:
            base = blend(base, "#30384a", 0.45)
        if self._hover:
            base = blend(base, "#ffffff", 0.15)
        self._color = base
        c = self.canvas
        c.itemconfigure("body", fill=base)
        c.itemconfigure("shade", fill=blend(base, "#000000", 0.18))
        c.itemconfigure("hl", fill=blend(base, "#ffffff", 0.55))
        c.itemconfigure("rim", outline=blend(base, "#000000", 0.35))
        if time.perf_counter() > self._pulse_until:
            c.itemconfigure("halo", outline=TRANSPARENT_KEY, width=2)   # invisible sin alerta

    def _set_hover(self, on: bool):
        self._hover = on
        self._apply_color()

    # ==================================================================
    #   Animación
    # ==================================================================
    def _tick(self):
        try:
            now = time.perf_counter()
            if not self._hidden_fs:
                # Flotado: seno suave (periodo 3.2 s). Se mueve el dibujo, no la ventana.
                amp = 1.5 if self._sleeping else self.BOB
                target = amp * math.sin((now - self._t0) * 2 * math.pi / 3.2)
                dy = target - self._bob_y
                if abs(dy) >= 0.25:
                    self.canvas.move("float", 0, dy)
                    self._bob_y = target
                    # La sombra se achica cuando el orbe sube.
                    k = 0.55 - 0.06 * (-target / self.BOB)
                    r = self.D / 2
                    sh_y = self.H - 7
                    self.canvas.coords("shadow", self.cx - r * k, sh_y - 3, self.cx + r * k, sh_y + 3)
                # Latido del aro cuando hay alerta.
                if now < self._pulse_until:
                    phase = (math.sin(now * 2 * math.pi / 0.9) + 1) / 2
                    self.canvas.itemconfigure("halo", outline=blend(self._color, self._pulse_color, phase),
                                              width=2 + 2 * phase)
                elif self._pulse_until:
                    self._pulse_until = 0.0
                    self._apply_color()
                # Parpadeo.
                if now > self._next_blink and not self._sleeping:
                    self._blinking = True
                    self._draw_face()
                    self.after(140, self._end_blink)
                    self._next_blink = now + random.uniform(3, 8)
                # Dormido en no molestar / horas silenciosas.
                sleeping = self.dnd_active()
                if sleeping != self._sleeping:
                    self._sleeping = sleeping
                    self._apply_color()
                    self._draw_face()
            self._check_inbox()
            self.after(FRAME_MS if not self._hidden_fs else 300, self._tick)
        except tk.TclError:
            return

    def _end_blink(self):
        self._blinking = False
        self._draw_face()

    def _look_at_pointer(self):
        """Los ojos siguen al puntero (un poquito)."""
        try:
            if not self._hidden_fs and not self._sleeping:
                px, py = self.winfo_pointerxy()
                ox = self._x + self.cx
                oy = self._y + self.cy
                ang = math.atan2(py - oy, px - ox)
                dist = min(1.0, math.hypot(px - ox, py - oy) / 300)
                lim = self.D * 0.07
                ndx, ndy = math.cos(ang) * lim * dist, math.sin(ang) * lim * dist * 0.7
                if abs(ndx - self._eye_dx) > 0.6 or abs(ndy - self._eye_dy) > 0.6:
                    self._eye_dx, self._eye_dy = ndx, ndy
                    self._draw_face()
            self.after(180, self._look_at_pointer)
        except tk.TclError:
            return

    def pulse(self, color: str = "#ffffff", seconds: float = 6):
        self._pulse_color = color
        self._pulse_until = time.perf_counter() + seconds

    # ==================================================================
    #   Ánimo del mercado
    # ==================================================================
    def set_mood(self, state: dict):
        """state = {"avg": +0.8, "n": 5, "items": [...], "open": bool}"""
        if not settings.ORB_MOOD:
            return
        avg = state.get("avg") if state else None
        changed = (avg is None) != (self._mood_avg is None) or (
            avg is not None and abs(avg - (self._mood_avg or 0)) > 0.02)
        self._mood_avg = avg
        if avg is not None:
            when = "hoy" if state.get("open") else "último cierre"
            self._mood_text = f"Tu lista {when}: {avg:+.2f}% ({state.get('n', 0)} acciones)"
        if changed:
            self._apply_color()
            self._draw_face()

    # ==================================================================
    #   Pantalla completa / no molestar
    # ==================================================================
    def _foreground_fullscreen(self) -> bool:
        if not _user32:
            return False
        try:
            fg = _user32.GetForegroundWindow()
            own = {_hwnd_of(self), _hwnd_of(self.chat), _hwnd_of(self.bubble)}
            if not fg or fg in own:
                return False
            buf = ctypes.create_unicode_buffer(64)
            _user32.GetClassNameW(fg, buf, 64)
            if buf.value in ("Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd"):
                return False
            mon = _user32.MonitorFromWindow(fg, 2)
            if mon != _user32.MonitorFromWindow(_hwnd_of(self), 2):
                return False
            mi = _MONITORINFO()
            mi.cbSize = ctypes.sizeof(_MONITORINFO)
            _user32.GetMonitorInfoW(mon, ctypes.byref(mi))
            r = wintypes.RECT()
            _user32.GetWindowRect(fg, ctypes.byref(r))
            m = mi.rcMonitor
            return r.left <= m.left and r.top <= m.top and r.right >= m.right and r.bottom >= m.bottom
        except Exception:
            return False

    def _watch_screen(self):
        try:
            if settings.HIDE_ON_FULLSCREEN and not self.chat.visible:
                fs = self._foreground_fullscreen()
                if fs and not self._hidden_fs:
                    self._hidden_fs = True
                    self.bubble.hide()
                    self.withdraw()
                elif not fs and self._hidden_fs:
                    self._hidden_fs = False
                    self.deiconify()
                    self.attributes("-topmost", True)
                    self.geometry(f"+{self._x}+{self._y}")
            self.chat.set_dnd(self.dnd_active())
            self.after(1500, self._watch_screen)
        except tk.TclError:
            return

    def in_quiet_hours(self) -> bool:
        return settings.in_quiet_hours()

    def dnd_active(self) -> bool:
        return time.time() < self._dnd_until or self.in_quiet_hours()

    def set_dnd(self, minutes: float):
        self._dnd_until = time.time() + minutes * 60 if minutes > 0 else 0.0
        if minutes > 0:
            self.bubble.hide()
            self._bubble_q.clear()
        self.chat.set_dnd(self.dnd_active())

    def _toggle_dnd(self):
        if time.time() < self._dnd_until:
            self.set_dnd(0)
            self.chat.add("🔔 Avisos activados.", "notice")
        else:
            self.set_dnd(60)
            self.chat.add("🔕 No molestar durante 60 minutos. (Los avisos se guardan aquí.)", "notice")

    def _check_inbox(self):
        if (self._inbox > self._inbox_announced and not self.dnd_active()
                and not self._hidden_fs and not self.chat.visible and not self.bubble.visible):
            n = self._inbox
            self._inbox_announced = n
            self._bubble_q.append((f"📬 Tienes {n} aviso{'s' if n > 1 else ''} guardado"
                                   f"{'s' if n > 1 else ''}. Tócame para verlos.", BUBBLE_INFO, None))
            self._next_bubble()

    # ==================================================================
    #   Bocadillos
    # ==================================================================
    def show_bubble(self, text: str, color: str = BUBBLE_BOT, ms: int | None = None):
        self._bubble_q.append((text, color, ms))
        if not self.bubble.visible:
            self._next_bubble()

    def _next_bubble(self):
        if self.bubble.visible or not self._bubble_q or self.chat.visible or self._hidden_fs:
            return
        wait = self._bubble_cooldown - time.time()
        if wait > 0:
            self.after(int(wait * 1000) + 50, self._next_bubble)
            return
        text, color, ms = self._bubble_q.popleft()
        if len(text) > 220:
            text = text[:200].rstrip() + "…\n(tócame para ver todo)"
        ms = ms or int(min(12000, max(4000, 3000 + 45 * len(text))))
        ax = int(self._x + self.cx)
        top = int(self._y + self.HALO)
        self.bubble.show(text, color, ax, top, self._work)
        if self._bubble_job:
            self.after_cancel(self._bubble_job)
        self._bubble_job = self.after(ms, self._hide_bubble)

    def _hide_bubble(self):
        self._bubble_job = None
        self.bubble.hide()
        self._bubble_cooldown = time.time() + 1.2
        if self._bubble_q:
            self.after(1300, self._next_bubble)

    def _bubble_clicked(self):
        self._hide_bubble()
        self.expand()

    def _greet(self):
        try:
            if not self.bubble.visible and not self.chat.visible and not self.dnd_active():
                salute = random.choice(self._salutes)
                self.show_bubble(salute, BUBBLE_BOT, 3500)
                if self._on_greet:
                    self._on_greet(salute)
            self.after(max(1, settings.GREET_INTERVAL_MIN) * 60 * 1000, self._greet)
        except tk.TclError:
            return

    # ==================================================================
    #   Interacción
    # ==================================================================
    def _press(self, e):
        self._press_x, self._press_y = e.x_root, e.y_root
        self._off_x, self._off_y = e.x, e.y
        self._moved = False
        self._dragging = True

    def _drag(self, e):
        if abs(e.x_root - self._press_x) > 4 or abs(e.y_root - self._press_y) > 4:
            self._moved = True
        if self._moved:
            self._x, self._y = e.x_root - self._off_x, e.y_root - self._off_y
            self.geometry(f"+{self._x}+{self._y}")
            self.bubble.hide()

    def _release(self, e):
        self._dragging = False
        if self._moved:
            self._save_position()
            return
        if self.bubble.visible:
            self._hide_bubble()
            self.expand()
        elif self.chat.visible:
            self.collapse()
        else:
            self.expand()

    def _context_menu(self, e):
        m = self._menu
        m.delete(0, "end")
        if self._mood_text:
            m.add_command(label=self._mood_text, state="disabled")
            m.add_separator()
        m.add_command(label="💬 Abrir chat", command=self.expand)
        m.add_command(label="📈 Noticias de mercado", command=lambda: self._menu_cmd("/mercado"))
        m.add_command(label="💹 Cómo van mis acciones", command=lambda: self._menu_cmd("/cotizar"))
        m.add_separator()
        if time.time() < self._dnd_until:
            m.add_command(label="🔔 Reactivar avisos", command=lambda: self.set_dnd(0))
        else:
            m.add_command(label="🔕 No molestar 1 hora", command=lambda: self.set_dnd(60))
            m.add_command(label="🔕 No molestar 3 horas", command=lambda: self.set_dnd(180))
        m.add_command(label="📍 Volver a la esquina", command=self.to_corner)
        m.add_separator()
        m.add_command(label="✖ Cerrar asistente", command=self._request_close)
        try:
            m.tk_popup(e.x_root, e.y_root)
        finally:
            m.grab_release()

    def _menu_cmd(self, cmd: str):
        self.expand()
        self.chat.add(cmd, "user")
        self._chat_send(cmd)

    def toggle_still(self, still=None):
        """Compatibilidad: el orbe ya no camina."""

    def _request_close(self):
        if self._on_close:
            self._on_close()
        else:
            self.destroy()

    # ==================================================================
    #   Chat
    # ==================================================================
    _CLOSE_WORDS = {"cierrate", "ciérrate", "cierra", "ciérrala", "cerrar",
                    "apagate", "apágate", "adios", "adiós", "close", "exit"}

    def _chat_send(self, text: str):
        if text.lower().strip(" .!¡¿?") in self._CLOSE_WORDS:
            self.chat.add("¡Hasta luego!", "bot")
            self.after(800, self._request_close)
            return
        self.chat.set_status("escribiendo…")
        if self._on_send_text:
            self._on_send_text(text)

    def expand(self):
        """Abre el chat junto al orbe."""
        if self._bubble_job:
            self.after_cancel(self._bubble_job)
            self._bubble_job = None
        self.bubble.hide()
        self._bubble_q.clear()
        wl, wt, wr, wb = self._work
        w = min(560, wr - wl - 16)
        h = min(600, wb - wt - 40)
        orb_left = self._x + self.W / 2 < (wl + wr) / 2
        above = self._y - 8 - (wt + 8)          # espacio libre arriba del orbe
        below = wb - 8 - (self._y + self.H + 8)  # espacio libre abajo
        if above >= 380:                          # arriba del orbe
            h = min(h, above)
            y = self._y - 8 - h
            x = self._x if orb_left else self._x + self.W - w
        elif below >= 380:                        # abajo del orbe
            h = min(h, below)
            y = self._y + self.H + 8
            x = self._x if orb_left else self._x + self.W - w
        else:                                     # a un lado del orbe
            y = wb - 8 - h
            x = self._x + self.W + 8 if orb_left else self._x - w - 8
        x = int(min(max(x, wl + 8), wr - w - 8))
        y = int(min(max(y, wt + 8), wb - h - 8))
        self.chat.open_at(x, y, int(w), int(h))
        self._inbox = self._inbox_announced = 0

    def collapse(self):
        self.chat.close()

    # ==================================================================
    #   API pública (segura desde cualquier hilo)
    # ==================================================================
    def add_message(self, sender: str, text: str):
        who = "user" if sender.startswith("Tú") else "bot"
        self.post(self.chat.add, text, who)

    def set_status(self, text: str):
        self.post(self.chat.set_status, text)

    def mic_finished(self):
        pass

    def notify(self, text: str, kind: str = "info", important: bool = False, chat_text: str = ""):
        self.post(self._notify, text, kind, important, chat_text)

    def _notify(self, text, kind, important, chat_text):
        color = {"alert": BUBBLE_ALERT, "market": BUBBLE_MARKET, "info": BUBBLE_INFO}.get(kind, BUBBLE_BOT)
        self.chat.add(chat_text or text, "notice")
        if kind in ("market", "alert"):
            self.pulse("#ffffff" if kind == "market" else ORB_DOWN, 8 if kind == "market" else 5)
        if self.chat.visible:
            return
        if (self.dnd_active() or self._hidden_fs) and not important:
            self._inbox += 1
            return
        self.show_bubble(text, color)
