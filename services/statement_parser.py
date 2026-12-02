"""
services/statement_parser.py
----------------------------
Lee tu estado de cuenta (PDF, foto/captura, Excel o CSV) con Claude y
devuelve tus posiciones por cuenta, en la moneda de cada cuenta.

El archivo se procesa en memoria y no se guarda: solo se conservan las
posiciones que tú confirmas.
"""

import base64
from datetime import date
import csv
import io

from config import settings

SYSTEM = """Eres un asistente que extrae posiciones de inversión de estados de cuenta de casas de bolsa
(GBM, Bursanet, Actinver, Kuspit, Revolut, Interactive Brokers, Schwab, etc.).
Responde SOLO con JSON válido, sin texto extra.

Reglas:
- Una entrada en "accounts" por cada cuenta o contrato distinto. Si el mismo documento separa
  una parte en pesos y otra en dólares, son DOS cuentas.
- contract = número de contrato o cuenta tal como aparece (ej. "FCB40403") o "" si no aparece.
  Una persona puede tener varios contratos en la misma casa de bolsa: no los mezcles.
- account_currency = la moneda en que la cuenta reporta su valuación ("MXN" o "USD").
- Acciones, ETFs, FIBRAs y trackers van en "positions".
- RENTA FIJA va en "fixed_income": CETES, Bondes, Udibonos, Bonos M, bonos corporativos, Treasuries,
  pagarés bancarios, reportos, fondos de deuda, depósitos a plazo y cuentas/cajitas que pagan
  rendimiento (Nu, Mercado Pago, Hey, Klar, CETESdirecto, Supertasas, etc.). Agrupa por instrumento.
  type = uno de: "CETES", "bono", "pagaré", "fondo de deuda", "cuenta remunerada", "otro".
  amount = valor actual o saldo invertido según el documento (número). rate = tasa anual en %
  (ej. 10.25) o null. maturity = fecha de vencimiento AAAA-MM-DD o null.
- Lo que no sea ninguna de las dos (cripto, oro, etc.) va en "other_holdings" (nombre y valor).
- Estados de cuenta de bancos o apps de ahorro también valen: su inversión/cajita es renta fija.
- yahoo_symbol (símbolo de Yahoo Finance):
  * Acciones de la BMV: EMISORA + SERIE pegados, sin espacios ni asterisco, + ".MX".
    "WALMEX *" -> "WALMEX.MX"; "GFNORTE O" -> "GFNORTEO.MX"; "FEMSA UBD" -> "FEMSAUBD.MX";
    "AMX B" -> "AMXB.MX"; "CEMEX CPO" -> "CEMEXCPO.MX"; "FUNO 11" -> "FUNO11.MX"; "NAFTRAC ISHRS" -> "NAFTRAC.MX".
  * Valores extranjeros del SIC o de un broker de EE.UU.: el ticker de EE.UU. sin sufijo
    ("AAPL *" -> "AAPL", "VOO *" -> "VOO", "BRK B" -> "BRK-B").
- qty = número de títulos (número, sin comas). avg_cost = costo promedio POR TÍTULO
  (null si no aparece). cost_currency = moneda de ese costo (en GBM y casas mexicanas,
  aunque sea una acción del SIC, normalmente es "MXN").
- market_value = valor de mercado de la posición según el documento (en account_currency) o null.
- cash = efectivo disponible de la cuenta (número) o null.
- as_of = fecha de corte del estado de cuenta (AAAA-MM-DD) o "".
- period = {"start": primer día del periodo, "end": último día} en AAAA-MM-DD.
- summary (resumen del periodo, en account_currency): value_start y value_end = valor total del
  portafolio al inicio y al cierre del periodo; cash_in / cash_out = entradas y salidas de efectivo
  del resumen; securities_in / securities_out = depósitos y retiros de valores. null si no aparece.
- movements = TODOS los movimientos del periodo, uno por renglón, con:
  date (AAAA-MM-DD, la fecha de operación; si el documento solo da día/mes usa el año y mes del
  periodo), type, symbol (yahoo_symbol si aplica, si no ""), qty, price, amount (NETO del renglón,
  número positivo), commission (comisión + IVA), tax (impuesto/ISR del renglón), folio, description.
  type es uno de:
    "deposit" (depósito/abono de efectivo del cliente, SPEI recibido, transferencia de entrada),
    "withdrawal" (retiro de efectivo, transferencia de salida),
    "buy" (compra de acciones), "sell" (venta de acciones),
    "dividend" (dividendo en efectivo), "distribution" (resultado fiscal distribuido de FIBRA),
    "capital_return" (reembolso de capital), "interest" (intereses o rendimiento de renta fija),
    "tax" (retención de ISR o impuesto suelto, ej. "RETENCION ISR", "ISR CEDULAR"),
    "fee" (comisión o cargo suelto), "other".
  NO incluyas "Efectivo Inicial del Mes" ni las compras/vencimientos de REPORTO (son el barrido
  automático del efectivo y se cancelan entre sí).
- monthly_returns = la tabla de RENDIMIENTO del portafolio por mes si existe (usa la columna NETO):
  [{"start": "AAAA-MM-DD", "end": "AAAA-MM-DD", "gain": pesos, "pct": porcentaje}]. Los números
  entre paréntesis son negativos.
- realized_gain_ytd = ganancia o pérdida fiscal REALIZADA ACUMULADA del año (constancia de
  capitales), número (negativo si es pérdida) o null.
- No inventes datos. Si no ves algo, usa null."""

USER = """Extrae las posiciones de este estado de cuenta con este formato exacto:
{"accounts":[{"broker":"GBM","contract":"FCB12345","account_label":"GBM pesos","account_currency":"MXN","as_of":"2026-11-30",
"cash":1234.5,"positions":[{"yahoo_symbol":"AAPL","name":"Apple Inc","qty":3,"avg_cost":4200.5,
"cost_currency":"MXN","market_value":13500.0}],
"fixed_income":[{"name":"CETES 28 días","type":"CETES","amount":50000.0,"currency":"MXN","rate":10.2,
"maturity":"2026-12-28"}],"other_holdings":[{"name":"Bitcoin","value":5000}],
"period":{"start":"2026-11-01","end":"2026-11-30"},
"summary":{"value_start":15000.0,"value_end":15300.0,"cash_in":500.0,"cash_out":0.0,"securities_in":0,"securities_out":0},
"movements":[{"date":"2026-11-03","type":"deposit","symbol":"","qty":0,"price":0,"amount":500.0,"commission":0,"tax":0,
"folio":"123","description":"Depósito SPEI"},{"date":"2026-11-05","type":"buy","symbol":"AAPL","qty":1,"price":4200.0,
"amount":4207.8,"commission":7.8,"tax":0,"folio":"456","description":"Compra de acciones"}],
"monthly_returns":[{"start":"2026-11-01","end":"2026-11-30","gain":120.5,"pct":0.81}],
"realized_gain_ytd":-0.67}],
"notes":"cualquier duda en una frase"}"""

IMAGE_TYPES = {"jpg": "image/jpeg", "jpeg": "image/jpeg", "png": "image/png", "webp": "image/webp",
               "gif": "image/gif"}


class StatementError(Exception):
    pass


def _ext(filename: str) -> str:
    return (filename.rsplit(".", 1)[-1] if "." in filename else "").lower()


def _decrypt_pdf(data: bytes, password: str | None) -> bytes:
    """Deja el PDF limpio para la API de Claude:
    - quita lo que venga antes de "%PDF-" (GBM agrega etiquetas internas como ^{doc_title = ...}
      al inicio; los visores lo ignoran pero la API lo rechaza como PDF inválido),
    - si tiene contraseña, la quita, y lo vuelve a escribir para reparar la tabla de referencias."""
    start = data.find(b"%PDF-", 0, 4096)
    dirty = start > 0
    if dirty:
        data = data[start:]
    try:
        import logging
        from pypdf import PdfReader
        logging.getLogger("pypdf").setLevel(logging.ERROR)
    except Exception:
        return data          # sin pypdf: se intenta tal cual
    try:
        reader = PdfReader(io.BytesIO(data))
    except Exception:
        return data
    if not reader.is_encrypted:
        return _rewrite(reader, data) if dirty else data
    if not password:
        raise StatementError("PASSWORD")
    if not reader.decrypt(password):
        raise StatementError("BADPASSWORD")
    return _rewrite(reader, data)


def _rewrite(reader, fallback: bytes) -> bytes:
    try:
        from pypdf import PdfWriter
        writer = PdfWriter()
        for page in reader.pages:
            writer.add_page(page)
        out = io.BytesIO()
        writer.write(out)
        return out.getvalue()
    except Exception:
        return fallback


def pdf_text(data: bytes, password: str | None = None, limit: int = 80000) -> str:
    """Texto del PDF (respaldo si la API no acepta el archivo)."""
    try:
        import logging
        from pypdf import PdfReader
        logging.getLogger("pypdf").setLevel(logging.ERROR)
        reader = PdfReader(io.BytesIO(_decrypt_pdf(data, password)))
        parts = [f"--- Página {i + 1} ---\n{pg.extract_text() or ''}" for i, pg in enumerate(reader.pages[:60])]
        return "\n".join(parts)[:limit]
    except StatementError:
        raise
    except Exception:
        return ""


def _table_to_text(data: bytes, filename: str) -> str:
    ext = _ext(filename)
    if ext in ("xlsx", "xlsm"):
        try:
            from openpyxl import load_workbook
        except Exception:
            raise StatementError("Para leer Excel instala openpyxl, o mándamelo en PDF o captura.")
        wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        parts = []
        for ws in wb.worksheets[:6]:
            buf = io.StringIO()
            w = csv.writer(buf)
            for i, row in enumerate(ws.iter_rows(values_only=True)):
                if i > 400:
                    break
                if any(c is not None for c in row):
                    w.writerow(["" if c is None else c for c in row])
            parts.append(f"## Hoja: {ws.title}\n{buf.getvalue()}")
        return "\n".join(parts)[:60000]
    for enc in ("utf-8-sig", "latin-1"):
        try:
            return data.decode(enc)[:60000]
        except Exception:
            continue
    raise StatementError("No pude leer el archivo de texto.")


def build_blocks(data: bytes, filename: str, mime: str = "", password: str | None = None) -> list:
    """Arma el contenido para Claude según el tipo de archivo."""
    ext = _ext(filename)
    mime = (mime or "").lower()
    if ext == "pdf" or mime == "application/pdf":
        data = _decrypt_pdf(data, password)
        return [{"type": "document",
                 "source": {"type": "base64", "media_type": "application/pdf",
                            "data": base64.b64encode(data).decode()}},
                {"type": "text", "text": USER}]
    if ext in IMAGE_TYPES or mime.startswith("image/"):
        media = IMAGE_TYPES.get(ext) or (mime if mime in IMAGE_TYPES.values() else "image/jpeg")
        data, media = shrink_image(data, media)
        return [{"type": "image",
                 "source": {"type": "base64", "media_type": media, "data": base64.b64encode(data).decode()}},
                {"type": "text", "text": USER}]
    if ext in ("xlsx", "xlsm", "csv", "txt", "tsv"):
        return [{"type": "text", "text": f"Contenido del archivo {filename}:\n\n{_table_to_text(data, filename)}"},
                {"type": "text", "text": USER}]
    raise StatementError("Ese tipo de archivo no lo leo. Mándame PDF, foto/captura, Excel o CSV.")


MAX_IMAGE_EDGE = 1568     # px: suficiente para leer un estado de cuenta; más grande cuesta más tokens


def shrink_image(data: bytes, media: str, max_edge: int = MAX_IMAGE_EDGE) -> tuple[bytes, str]:
    """Reduce la captura si mide más de max_edge px del lado largo. Los modelos 5.x aceptan
    imágenes más grandes y las cobran en proporción: una foto de celular costaría ~2.5x más."""
    try:
        from PIL import Image
        img = Image.open(io.BytesIO(data))
        if max(img.size) <= max_edge:
            return data, media
        img.thumbnail((max_edge, max_edge), Image.LANCZOS)
        out = io.BytesIO()
        if img.mode in ("RGBA", "LA", "P"):
            img.save(out, format="PNG", optimize=True)
            return out.getvalue(), "image/png"
        img.convert("RGB").save(out, format="JPEG", quality=90)
        return out.getvalue(), "image/jpeg"
    except Exception:
        return data, media


def ai_error_text(err: str) -> str:
    """Traduce el error de la API de Claude a algo que se pueda arreglar."""
    e = err.lower()
    if "authentication_error" in e or "401" in e or "invalid x-api-key" in e or "bearer" in e:
        return ("Claude rechazó la clave de la IA (error 401). En el servidor, en /opt/nova/.env, "
                "ANTHROPIC_API_KEY debe ser una clave que empiece con sk-ant-api03- (se crea en "
                "console.anthropic.com → API Keys). Luego: cd /opt/nova && docker compose up -d --force-recreate")
    if "credit balance" in e or "billing" in e:
        return "Tu cuenta de Anthropic no tiene saldo. Recarga en console.anthropic.com → Billing y vuelve a mandarlo."
    if "permission_error" in e or "403" in e:
        return "La clave de la IA no tiene permiso para usar el modelo. Revisa la clave en console.anthropic.com."
    if "overloaded" in e or "529" in e or "rate_limit" in e or "429" in e:
        return "Claude está saturado en este momento. Vuelve a mandarlo en un par de minutos."
    if ("too large" in e or "413" in e or "too long" in e or "exceed" in e or "pages" in e
            or "maximum" in e):
        return ("El PDF es demasiado grande para leerlo de una vez (máx. ~100 páginas / 32 MB). Mándame solo "
                "las páginas del resumen de posiciones, o capturas de pantalla.")
    if "not_found" in e or "404" in e:
        return f"El modelo de IA configurado no existe ({settings.AI_MODEL}). Revisa AI_MODEL en el .env."
    if "timeout" in e or "connection" in e:
        return "No pude conectarme con Claude (red). Intenta de nuevo en un momento."
    return f"Error de la IA: {err[:200]}"


def parse_statement(brain, data: bytes, filename: str, mime: str = "", password: str | None = None) -> dict:
    if not brain or not brain.is_ready():
        raise StatementError("Necesito la IA (ANTHROPIC_API_KEY) para leer estados de cuenta.")
    if len(data) > 30 * 1024 * 1024:
        raise StatementError("El archivo pesa más de 30 MB.")
    blocks = build_blocks(data, filename, mime, password)
    result = brain.complete_json_blocks(SYSTEM, blocks, max_tokens=12000)
    err = getattr(brain, "last_call_error", "")
    is_pdf = _ext(filename) == "pdf" or (mime or "").lower() == "application/pdf"
    if err and is_pdf and "pdf" in err.lower():
        # La API no aceptó el PDF: le mando el texto extraído.
        text = pdf_text(data, password)
        if len(text.strip()) > 200:
            blocks = [{"type": "text", "text": f"Texto extraído del PDF {filename}:\n\n{text}"},
                      {"type": "text", "text": USER}]
            result = brain.complete_json_blocks(SYSTEM, blocks, max_tokens=12000)
            err = getattr(brain, "last_call_error", "")
    if err:
        raise StatementError(ai_error_text(err))
    if not isinstance(result, dict) or not isinstance(result.get("accounts"), list):
        if getattr(brain, "last_stop_reason", "") == "max_tokens":
            raise StatementError("El estado de cuenta trae tantas posiciones que la respuesta se cortó. "
                                 "Mándamelo en partes (capturas o páginas sueltas de la sección de posiciones).")
        raise StatementError("No logré leer posiciones en ese documento. ¿Es el estado de cuenta "
                             "de tu casa de bolsa? Prueba con el PDF original o una captura más clara.")
    clean = []
    for a in result["accounts"]:
        if not isinstance(a, dict):
            continue
        pos = []
        for p in a.get("positions") or []:
            try:
                sym = str(p.get("yahoo_symbol") or "").strip().upper().replace(" ", "")
                qty = float(p.get("qty"))
            except (TypeError, ValueError):
                continue
            if not sym or qty <= 0:
                continue
            cost = p.get("avg_cost")
            try:
                cost = float(cost) if cost is not None else 0.0
            except (TypeError, ValueError):
                cost = 0.0
            pos.append({"symbol": sym, "name": str(p.get("name") or "")[:60], "qty": qty,
                        "avg_cost": cost,
                        "cost_currency": str(p.get("cost_currency") or a.get("account_currency") or "MXN").upper()[:3],
                        "market_value": p.get("market_value")})
        cur = str(a.get("account_currency") or "MXN").upper()[:3]
        if cur not in ("MXN", "USD", "EUR"):
            cur = "MXN"
        try:
            cash = float(a["cash"]) if a.get("cash") is not None else None
        except (TypeError, ValueError):
            cash = None
        label = str(a.get("account_label") or a.get("broker") or "Cuenta").strip()[:40]
        contract = "".join(ch for ch in str(a.get("contract") or "") if ch.isalnum())
        if len(contract) >= 4:
            # Varios contratos en la misma casa de bolsa: cada uno es su propia cuenta.
            base = str(a.get("broker") or label).strip()[:25]
            label = f"{base} {contract[-4:]}" + (" USD" if cur == "USD" else "")
        fixed = []
        for f in a.get("fixed_income") or []:
            if not isinstance(f, dict):
                continue
            try:
                amount = float(str(f.get("amount")).replace(",", "").replace("$", ""))
            except (TypeError, ValueError):
                continue
            if amount <= 0:
                continue
            try:
                rate = float(str(f["rate"]).replace("%", "")) if f.get("rate") not in (None, "") else None
            except (TypeError, ValueError):
                rate = None
            fixed.append({"name": str(f.get("name") or "Renta fija")[:50], "type": str(f.get("type") or "")[:30],
                          "amount": amount, "rate": rate, "maturity": str(f.get("maturity") or "")[:10],
                          "currency": str(f.get("currency") or cur).upper()[:3]})
        period = a.get("period") if isinstance(a.get("period"), dict) else {}
        summ = a.get("summary") if isinstance(a.get("summary"), dict) else {}
        clean.append({"label": label, "broker": str(a.get("broker") or "")[:30], "currency": cur,
                      "as_of": str(a.get("as_of") or "")[:10], "cash": cash, "positions": pos,
                      "fixed_income": fixed,
                      "other": [o for o in (a.get("other_holdings") or []) if isinstance(o, dict)][:10],
                      "period": {"start": _iso(period.get("start")), "end": _iso(period.get("end"))},
                      "summary": {k: num(summ.get(k)) for k in ("value_start", "value_end", "cash_in", "cash_out",
                                                                "securities_in", "securities_out")},
                      "movements": clean_movements(a.get("movements"), cur),
                      "monthly_returns": clean_monthly(a.get("monthly_returns")),
                      "realized_gain_ytd": num(a.get("realized_gain_ytd"))})
    if not any(a["positions"] or a["fixed_income"] or a["movements"] or a["summary"].get("value_end")
               for a in clean):
        raise StatementError("No encontré acciones, ETFs ni inversiones de renta fija en ese documento.")
    return {"accounts": clean, "notes": str(result.get("notes") or "")[:200]}


MOV_TYPES = ("deposit", "withdrawal", "buy", "sell", "dividend", "distribution", "capital_return",
             "interest", "tax", "fee", "other")
MOV_LABEL = {"deposit": "depósito", "withdrawal": "retiro", "buy": "compra", "sell": "venta",
             "dividend": "dividendo", "distribution": "distribución FIBRA", "capital_return": "reembolso de capital",
             "interest": "interés", "tax": "impuesto", "fee": "comisión", "other": "otro"}


MOV_PLURAL = {"deposit": "depósitos", "withdrawal": "retiros", "buy": "compras", "sell": "ventas",
              "dividend": "dividendos", "distribution": "distribuciones FIBRA",
              "capital_return": "reembolsos de capital", "interest": "intereses", "tax": "impuestos",
              "fee": "comisiones", "other": "otros"}


def num(x) -> float | None:
    """'1,234.50' -> 1234.5 ; '(10.40)' -> -10.4 ; None/'' -> None"""
    if x is None or isinstance(x, bool):
        return None
    if isinstance(x, (int, float)):
        return float(x)
    t = str(x).strip().replace("$", "").replace(",", "").replace("%", "")
    neg = t.startswith("(") and t.endswith(")")
    t = t.strip("()").strip()
    try:
        v = float(t)
    except ValueError:
        return None
    return -abs(v) if neg else v


def _iso(x) -> str:
    t = str(x or "").strip()[:10]
    try:
        date.fromisoformat(t)
        return t
    except ValueError:
        return ""


def _sym(x) -> str:
    return str(x or "").strip().upper().replace(" ", "")


def clean_movements(items, cur: str) -> list[dict]:
    out = []
    for m in items or []:
        if not isinstance(m, dict):
            continue
        t = str(m.get("type") or "").strip().lower()
        t = t if t in MOV_TYPES else "other"
        d = _iso(m.get("date"))
        amount = num(m.get("amount"))
        if not d or amount is None:
            continue
        desc = str(m.get("description") or "")[:90]
        if "reporto" in desc.lower() or "efectivo inicial" in desc.lower():
            continue
        amount = abs(amount)
        if amount == 0 and t not in ("buy", "sell"):
            continue
        out.append({"date": d, "type": t, "symbol": _sym(m.get("symbol")), "qty": abs(num(m.get("qty")) or 0.0),
                    "price": abs(num(m.get("price")) or 0.0), "amount": amount,
                    "commission": abs(num(m.get("commission")) or 0.0), "tax": abs(num(m.get("tax")) or 0.0),
                    "folio": str(m.get("folio") or "")[:24], "description": desc, "currency": cur})
    return out


def clean_monthly(items) -> list[dict]:
    out = []
    for r in items or []:
        if not isinstance(r, dict):
            continue
        s, e, pct = _iso(r.get("start")), _iso(r.get("end")), num(r.get("pct"))
        if not s or not e or pct is None or abs(pct) > 200:
            continue
        out.append({"start": s, "end": e, "gain": num(r.get("gain")), "pct": pct})
    return out


def summary_text(parsed: dict) -> str:
    """Resumen para que confirmes antes de guardar."""
    t = ["📄 Esto encontré en tu estado de cuenta:"]
    for a in parsed["accounts"]:
        cur = a["currency"]
        t.append(f"\n🏦 {a['label']} — en {'dólares' if cur == 'USD' else 'pesos'}"
                 + (f" (corte {a['as_of']})" if a["as_of"] else ""))
        if a["positions"]:
            lines = [f"{'Símbolo':<11}{'Cant':>8}{'Costo prom':>13}"]
            for p in a["positions"]:
                qty = f"{p['qty']:,.0f}" if p["qty"] == int(p["qty"]) else f"{p['qty']:,.4g}"
                cost = f"{p['avg_cost']:,.2f} {p['cost_currency']}" if p["avg_cost"] else "—"
                flag = " ⚠" if p.get("unverified") else ""
                lines.append(f"{p['symbol'][:10]:<11}{qty:>8}{cost:>13}{flag}")
            t.append("```\n" + "\n".join(lines) + "\n```")
        if a.get("fixed_income"):
            t.append("Renta fija:")
            for f in a["fixed_income"]:
                extra = ", ".join(x for x in (f"{f['rate']:g}% anual" if f.get("rate") else "",
                                              f"vence {f['maturity']}" if f.get("maturity") else "") if x)
                t.append(f"• {f['name']}: {f['amount']:,.2f} {f['currency']}" + (f" ({extra})" if extra else ""))
        if a["cash"]:
            t.append(f"Efectivo: {a['cash']:,.2f} {cur}")
        if a["other"]:
            t.append("Otros (no se incluyen): " + ", ".join(str(o.get("name", "?")) for o in a["other"]))
        movs = a.get("movements") or []
        if movs:
            counts: dict[str, int] = {}
            for m in movs:
                counts[m["type"]] = counts.get(m["type"], 0) + 1
            t.append(f"Movimientos: {len(movs)} (" + ", ".join(
                f"{n} {MOV_LABEL[k] if n == 1 else MOV_PLURAL[k]}"
                for k, n in counts.items()) + ")")
        if a.get("monthly_returns"):
            t.append(f"Rendimiento mensual: {len(a['monthly_returns'])} mes(es) de la tabla del estado")
    if any(p.get("unverified") for a in parsed["accounts"] for p in a["positions"]):
        t.append("⚠ = no pude confirmar ese símbolo en Yahoo; revisa que sea correcto.")
    if parsed.get("notes"):
        t.append(f"Nota: {parsed['notes']}")
    t.append("\nSi lo guardo, actualizo estas cuentas (acciones y renta fija) con este corte y registro los "
             "movimientos para tu rendimiento real (/rendimiento). Si es un estado más viejo que el último que "
             "tengo, solo guardo sus movimientos.")
    return "\n".join(t)
