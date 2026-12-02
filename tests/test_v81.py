import os, sys
os.environ.update({"ANTHROPIC_API_KEY": "", "TELEGRAM_BOT_TOKEN": "123:ABC", "TELEGRAM_ALLOWED_CHAT_IDS": "111", "QUIET_HOURS": "off"})
sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1]))
from services import statement_parser as sp
from core.ai_brain import AIBrain

class B:
    def __init__(self, err="", stop="end_turn", result=None):
        self.last_call_error, self.last_stop_reason, self.result = err, stop, result
    def is_ready(self): return True
    def complete_json_blocks(self, system, blocks, max_tokens=4000):
        assert max_tokens >= 12000
        return self.result
pdf = b"%PDF-1.4 hola"
cases = [("Error code: 401 - {'type': 'error', 'error': {'type': 'authentication_error', 'message': 'Invalid bearer token'}}", "sk-ant-api03"),
         ("Error code: 400 - Your credit balance is too low to access the Anthropic API", "saldo"),
         ("Error code: 529 - overloaded_error", "saturado"),
         ("Error code: 400 - A maximum of 100 PDF pages may be provided", "demasiado grande"),
         ("Error code: 404 - not_found_error model: claude-x", "no existe")]
for err, expect in cases:
    try:
        sp.parse_statement(B(err), pdf, "a.pdf", "application/pdf"); raise SystemExit("no falló")
    except sp.StatementError as e:
        assert expect in str(e), (expect, str(e)); print("✓", str(e)[:90])
try:
    sp.parse_statement(B(stop="max_tokens", result=None), pdf, "a.pdf"); raise SystemExit("no falló")
except sp.StatementError as e:
    assert "se cortó" in str(e); print("✓", str(e)[:90])
# AIBrain.complete guarda el error real
b = AIBrain({})
b.is_ready = lambda: True
class C:
    class messages:
        @staticmethod
        def create(**k): raise RuntimeError("Error code: 401 - authentication_error Invalid bearer token")
b._client = C()
assert b.complete("s", "u", fast=False) == "" and "401" in b.last_call_error
print("V8.1 OK")
