"""
services/telegram_bot.py
------------------------
Cliente mínimo de Telegram (Bot API por HTTPS, sin librerías extra).

  - Recibe tus mensajes con "long polling" (no necesita abrir puertos).
  - Solo responde a los chats en TELEGRAM_ALLOWED_CHAT_IDS. Cualquier otra
    persona que encuentre el bot recibe su ID y nada más.
  - Convierte los bloques ``` en <pre> para que las tablas se vean alineadas.
  - Parte los mensajes largos (Telegram acepta máx. 4096 caracteres).
"""

import html
import re
import json
import os
import queue
import threading
import time

import requests

API = "https://api.telegram.org/bot{token}/{method}"
MAX_LEN = 3900


_LINK = re.compile(r"\[([^\]\n]{1,300})\]\((https?://[^\s)]+)\)")
_BOLD = re.compile(r"\*\*([^*\n]{1,300})\*\*")


def _inline(text: str) -> str:
    """Escapa el texto y convierte [texto](url) en link y **texto** en negritas."""
    out, pos = [], 0
    for m in _LINK.finditer(text):
        out.append(_bold(text[pos:m.start()]))
        out.append(f'<a href="{html.escape(m.group(2), quote=True)}">{html.escape(m.group(1))}</a>')
        pos = m.end()
    out.append(_bold(text[pos:]))
    return "".join(out)


def _bold(text: str) -> str:
    out, pos = [], 0
    for m in _BOLD.finditer(text):
        out.append(html.escape(text[pos:m.start()]))
        out.append(f"<b>{html.escape(m.group(1))}</b>")
        pos = m.end()
    out.append(html.escape(text[pos:]))
    return "".join(out)


def to_html(text: str) -> str:
    """Texto del bot -> HTML de Telegram (``` -> <pre>; [texto](url) -> link; **x** -> negritas)."""
    parts = text.split("```")
    out = []
    for i, part in enumerate(parts):
        if i % 2 == 1:
            lines = part.split("\n")
            if lines and lines[0].strip() and len(lines[0].split()) == 1 and len(lines) > 1:
                part = "\n".join(lines[1:])
            out.append(f"<pre>{html.escape(part.strip(chr(10)))}</pre>")
        else:
            out.append(_inline(part))
    return "".join(out).strip()


def split_message(text: str, limit: int = MAX_LEN) -> list[str]:
    """Parte por párrafos sin cortar bloques ```."""
    if len(text) <= limit:
        return [text]
    chunks, cur = [], ""
    for para in text.split("\n\n"):
        piece = para + "\n\n"
        if len(cur) + len(piece) > limit and cur:
            chunks.append(cur.rstrip())
            cur = ""
        while len(piece) > limit:
            chunks.append(piece[:limit])
            piece = piece[limit:]
        cur += piece
    if cur.strip():
        chunks.append(cur.rstrip())
    # Si un corte dejó un ``` sin cerrar, ciérralo y reábrelo.
    fixed, carry = [], False
    for c in chunks:
        if carry:
            c = "```\n" + c
        carry = c.count("```") % 2 == 1
        fixed.append(c + ("\n```" if carry else ""))
    return fixed


class TelegramBot:
    def __init__(self, token: str, allowed_ids: list[int], on_text, on_callback=None, on_file=None):
        """on_text(chat_id, text) -> str | (str, buttons) | None
        on_callback(chat_id, data) -> str|None   (texto del aviso emergente)
        on_file(chat_id, data: bytes, filename, mime, caption) -> str | (str, buttons) | None"""
        self.token = token
        self.allowed = set(allowed_ids)
        self.on_text = on_text
        self.on_callback = on_callback
        self.on_file = on_file
        self._s = requests.Session()
        self._stop = threading.Event()
        self._offset = 0
        self._jobs: "queue.Queue" = queue.Queue()

    # ------------------------------------------------------------ API
    def _call(self, method: str, http_timeout: float = 30, **params):
        url = API.format(token=self.token, method=method)
        files = params.pop("_files", None)
        if files:
            r = self._s.post(url, data=params, files=files, timeout=http_timeout)
        else:
            r = self._s.post(url, json=params, timeout=http_timeout)
        data = r.json()
        if not data.get("ok"):
            raise RuntimeError(f"Telegram {method}: {data.get('description')}")
        return data.get("result")

    def send(self, text: str, chat_id: int | None = None, silent: bool = False,
             buttons: list[list[tuple[str, str]]] | None = None):
        """Envía a un chat (o a todos los permitidos). buttons = [[(texto, callback_data)]]"""
        targets = [chat_id] if chat_id else list(self.allowed)
        chunks = split_message(text)
        for cid in targets:
            for i, chunk in enumerate(chunks):
                params = {"chat_id": cid, "text": to_html(chunk) or "…", "parse_mode": "HTML",
                          "disable_web_page_preview": True, "disable_notification": silent}
                if buttons and i == len(chunks) - 1:
                    params["reply_markup"] = {"inline_keyboard": [
                        [{"text": t, "callback_data": d[:64]} for t, d in row] for row in buttons]}
                try:
                    self._call("sendMessage", **params)
                except Exception as e:
                    # Si el HTML falló por algo raro, manda texto plano.
                    print(f"[Telegram] {e}")
                    params.pop("parse_mode", None)
                    params["text"] = chunk
                    try:
                        self._call("sendMessage", **params)
                    except Exception as e2:
                        print(f"[Telegram] {e2}")

    def send_document(self, path: str, caption: str = "", chat_id: int | None = None,
                      silent: bool = True):
        targets = [chat_id] if chat_id else list(self.allowed)
        for cid in targets:
            try:
                with open(path, "rb") as fh:
                    self._call("sendDocument", http_timeout=60, chat_id=cid, caption=caption[:1000],
                               disable_notification=json.dumps(silent),
                               _files={"document": (os.path.basename(path), fh,
                                                    "application/zip" if path.endswith(".zip") else "text/html")})
            except Exception as e:
                print(f"[Telegram] documento: {e}")

    def send_photo(self, path: str, caption: str = "", chat_id: int | None = None, silent: bool = False):
        targets = [chat_id] if chat_id else list(self.allowed)
        for cid in targets:
            try:
                with open(path, "rb") as fh:
                    self._call("sendPhoto", http_timeout=60, chat_id=cid, caption=caption[:1000],
                               disable_notification=json.dumps(silent),
                               _files={"photo": ("grafica.png", fh, "image/png")})
            except Exception as e:
                print(f"[Telegram] foto: {e}")

    def download(self, file_id: str) -> bytes:
        """Descarga un archivo que te mandaron (máx. 20 MB por límite de Telegram)."""
        info = self._call("getFile", file_id=file_id)
        url = f"https://api.telegram.org/file/bot{self.token}/{info['file_path']}"
        r = self._s.get(url, timeout=60)
        r.raise_for_status()
        return r.content

    def typing(self, chat_id: int):
        try:
            self._call("sendChatAction", http_timeout=10, chat_id=chat_id, action="typing")
        except Exception:
            pass

    def set_commands(self, commands: list[tuple[str, str]]):
        try:
            self._call("setMyCommands", commands=[{"command": c, "description": d} for c, d in commands])
        except Exception as e:
            print(f"[Telegram] setMyCommands: {e}")

    # ------------------------------------------------------------ ciclo
    def start(self):
        threading.Thread(target=self._poll_loop, daemon=True, name="tg-poll").start()
        threading.Thread(target=self._worker, daemon=True, name="tg-worker").start()

    def stop(self):
        self._stop.set()
        self._jobs.put(None)

    def _poll_loop(self):
        backoff = 2
        while not self._stop.is_set():
            try:
                updates = self._call("getUpdates", http_timeout=65, offset=self._offset,
                                     timeout=50, allowed_updates=["message", "callback_query"])
                backoff = 2
                for u in updates or []:
                    self._offset = max(self._offset, u["update_id"] + 1)
                    self._handle_update(u)
            except Exception as e:
                print(f"[Telegram] polling: {e}")
                self._stop.wait(backoff)
                backoff = min(60, backoff * 2)

    def _handle_update(self, u: dict):
        if "callback_query" in u:
            cq = u["callback_query"]
            cid = cq.get("message", {}).get("chat", {}).get("id")
            if cid in self.allowed and self.on_callback:
                self._jobs.put(("cb", cid, cq.get("data", ""), cq["id"]))
            return
        msg = u.get("message") or {}
        cid = msg.get("chat", {}).get("id")
        text = (msg.get("text") or "").strip()
        file_info = None
        if msg.get("document"):
            d = msg["document"]
            file_info = {"file_id": d["file_id"], "name": d.get("file_name") or "archivo",
                         "mime": d.get("mime_type") or "", "size": d.get("file_size") or 0}
        elif msg.get("photo"):
            ph = msg["photo"][-1]                     # la de mayor resolución
            file_info = {"file_id": ph["file_id"], "name": "foto.jpg", "mime": "image/jpeg",
                         "size": ph.get("file_size") or 0}
        if file_info:
            file_info["caption"] = (msg.get("caption") or "").strip()
            text = text or "(archivo)"
        if not cid or not text:
            return
        if cid not in self.allowed:
            # Nadie más puede usar tu bot (ni gastar tu clave de Claude).
            try:
                self._call("sendMessage", chat_id=cid,
                           text=(f"Hola 👋 Este bot es privado.\nTu chat ID es: {cid}\n"
                                 "Si eres el dueño, ponlo en TELEGRAM_ALLOWED_CHAT_IDS del .env "
                                 "del servidor y reinícialo."))
            except Exception:
                pass
            print(f"[Telegram] mensaje de chat no autorizado: {cid}")
            return
        if file_info:
            self._jobs.put(("file", cid, file_info, None))
        else:
            self._jobs.put(("msg", cid, text, None))

    def _worker(self):
        """Atiende los mensajes en orden, uno a la vez."""
        while True:
            job = self._jobs.get()
            if job is None:
                return
            kind, cid, data, extra = job
            try:
                if kind == "cb":
                    note = self.on_callback(cid, data) if self.on_callback else None
                    self._call("answerCallbackQuery", callback_query_id=extra, text=(note or "")[:190])
                    continue
                self.typing(cid)
                if kind == "file":
                    if not self.on_file:
                        reply = "Por ahora no proceso archivos."
                    elif data.get("size", 0) > 20 * 1024 * 1024:
                        reply = "Ese archivo pesa más de 20 MB (límite de Telegram para bots)."
                    else:
                        content = self.download(data["file_id"])
                        self.typing(cid)
                        reply = self.on_file(cid, content, data["name"], data["mime"], data["caption"])
                else:
                    reply = self.on_text(cid, data)
                if isinstance(reply, tuple):
                    self.send(reply[0], chat_id=cid, buttons=reply[1])
                elif reply:
                    self.send(reply, chat_id=cid)
            except Exception as e:
                print(f"[Telegram] {e}")
                try:
                    self.send(f"Algo falló: {e}", chat_id=cid)
                except Exception:
                    pass
            time.sleep(0.05)
