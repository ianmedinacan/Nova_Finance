import os, sys, io, subprocess, json
from types import SimpleNamespace as NS
os.environ.update({"ANTHROPIC_API_KEY": "", "TELEGRAM_BOT_TOKEN": "123:ABC", "TELEGRAM_ALLOWED_CHAT_IDS": "111", "QUIET_HOURS": "off"})
sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1]))
PY = sys.executable
ROOT = str(__import__("pathlib").Path(__file__).resolve().parents[1])

def settings_with(env):
    code = ("import sys; sys.path.insert(0, '%s'); from config import settings as s; import json; "
            "print(json.dumps([s.AI_MODEL, s.AI_MODEL_FAST, s.AI_EFFORT, s.AI_EFFORT_FAST, s.MODEL_UPGRADES]))" % ROOT)
    e = {k: v for k, v in os.environ.items() if not k.startswith("AI_")}
    e.update(env)
    out = subprocess.run([PY, "-c", code], env=e, capture_output=True, text=True, cwd="/tmp")
    return json.loads(out.stdout.strip().splitlines()[-1])

# ---- modelos por defecto y migración del .env viejo
assert settings_with({})[:4] == ["claude-sonnet-5-5", "claude-haiku-5-5", "medium", "low"]
m = settings_with({"AI_MODEL": "claude-sonnet-4-6", "AI_MODEL_FAST": "claude-haiku-4-5-20251001"})
assert m[:2] == ["claude-sonnet-5-5", "claude-haiku-5-5"] and len(m[4]) == 2, m
assert settings_with({"AI_MODEL": "claude-sonnet-4-6", "AI_KEEP_MODELS": "true"})[0] == "claude-sonnet-4-6"
assert settings_with({"AI_MODEL": "claude-opus-5-5", "AI_EFFORT": "altísimo"})[:3:2] == ["claude-opus-5-5", "medium"]
print("ajustes ok")

from core import ai_brain
from services import ai_usage
from config import settings
ai_brain.TRACKER = ai_usage.UsageTracker(path=__import__("pathlib").Path("/tmp/u_modelos.json"))
mo = ai_brain.model_options
assert mo("claude-haiku-5-5", "low") == {"thinking": {"type": "disabled"}, "output_config": {"effort": "low"}}
assert mo("claude-sonnet-5-5", "medium") == {"thinking": {"type": "between_tools"}, "output_config": {"effort": "medium"}}
assert mo("claude-opus-5-5", "low") == {"output_config": {"effort": "low"}}
assert mo("claude-sonnet-4-6", "low") == {} and mo("claude-sonnet-5-5", "xhigh")["output_config"]["effort"] == "medium"
print("opciones ok")

class Msgs:
    def __init__(self): self.calls = []; self.reject = set()
    def create(self, **kw):
        self.calls.append(kw)
        eb = kw.get("extra_body", {})
        if kw["model"] in self.reject and "thinking" in eb:
            raise RuntimeError("Error code: 400 - thinking.type: unsupported value for this model")
        text = '{"ok": true}' if "json" in str(kw.get("system", "")) else "hola"
        return NS(content=[NS(type="thinking", thinking="", signature="x"), NS(type="text", text=text)],
                  stop_reason="end_turn", usage=NS(input_tokens=100, output_tokens=20))
b = ai_brain.AIBrain({})
b._client = NS(messages=Msgs())
# chat: sonnet 5.5, between_tools, medium, instrucciones en caché
assert b.chat("hola") == "hola"
kw = b._client.messages.calls[-1]
assert kw["model"] == "claude-sonnet-5-5" and kw["extra_body"]["thinking"] == {"type": "between_tools"}
assert kw["extra_body"]["output_config"] == {"effort": "medium"}
assert kw["system"][0]["cache_control"] == {"type": "ephemeral"} and "temperature" not in kw
# historial guarda los bloques de razonamiento tal cual (requisito de la API)
assert any(getattr(c, "type", "") == "thinking" for m in b._history if m["role"] == "assistant" for c in m["content"])
# rápido: haiku 5.5 sin razonamiento y esfuerzo bajo
b.complete_json("responde json", "x", fast=True)
kw = b._client.messages.calls[-1]
assert kw["model"] == "claude-haiku-5-5" and kw["extra_body"] == {"thinking": {"type": "disabled"}, "output_config": {"effort": "low"}}
# estados de cuenta: modelo principal
b.complete_json_blocks("json", [{"type": "text", "text": "x"}])
assert b._client.messages.calls[-1]["model"] == "claude-sonnet-5-5"
# si un modelo rechaza las opciones, se reintenta sin ellas y se recuerda
b._client.messages.reject.add("claude-haiku-5-5")
assert b.complete("s", "u", fast=True) == "hola"
assert "extra_body" not in b._client.messages.calls[-1] and b._opts_ok["claude-haiku-5-5"] is False
n = len(b._client.messages.calls); b.complete("s", "u", fast=True)
assert len(b._client.messages.calls) == n + 1          # ya no lo intenta con opciones
print("cerebro ok")

# ---- capturas grandes se reducen
from PIL import Image
from services import statement_parser as sp
buf = io.BytesIO(); Image.new("RGB", (3000, 4000), "white").save(buf, "JPEG"); big = buf.getvalue()
small, media = sp.shrink_image(big, "image/jpeg")
assert max(Image.open(io.BytesIO(small)).size) == 1568 and media == "image/jpeg"
buf = io.BytesIO(); Image.new("RGBA", (800, 600)).save(buf, "PNG"); png = buf.getvalue()
assert sp.shrink_image(png, "image/png") == (png, "image/png")
blk = sp.build_blocks(big, "captura.jpg", "image/jpeg")[0]
import base64; assert max(Image.open(io.BytesIO(base64.b64decode(blk["source"]["data"]))).size) == 1568
assert sp.shrink_image(b"no es imagen", "image/jpeg") == (b"no es imagen", "image/jpeg")
print("imágenes ok")
print("\nMODELOS OK")
