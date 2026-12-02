import json
import sys
import tempfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

PROJ = Path(str(__import__("pathlib").Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(PROJ))

from services import market_data as md
from services import rss
from services import market_news as mn
from services import weekly_report as wr
from services.watchlist import Watchlist, name_terms


def make_chart(symbol, start: date, closes, gmtoffset=-21600, price=None, name="Apple Inc."):
    ts, o, h, l, c, v = [], [], [], [], [], []
    d = start
    for cl in closes:
        while d.weekday() >= 5:
            d += timedelta(days=1)
        t = int(datetime(d.year, d.month, d.day, 14, 30, tzinfo=timezone.utc).timestamp())
        ts.append(t); o.append(cl - 1); h.append(cl + 2); l.append(cl - 2); c.append(cl); v.append(1000)
        d += timedelta(days=1)
    return {"chart": {"result": [{"meta": {"symbol": symbol, "currency": "USD", "gmtoffset": gmtoffset,
                                           "regularMarketPrice": price or closes[-1], "shortName": name,
                                           "regularMarketTime": ts[-1]},
                                  "timestamp": ts,
                                  "indicators": {"quote": [{"open": o, "high": h, "low": l, "close": c, "volume": v}]}}],
                      "error": None}}


def test_parse_and_week():
    data = make_chart("AAPL", date(2026, 11, 16), [100, 101, 102, 103, 104, 105, 106, 107, 108, 110, 111])
    # inyecta un None
    data["chart"]["result"][0]["indicators"]["quote"][0]["close"][3] = None
    h = md.parse_yahoo_chart(data, "AAPL")
    assert h.name == "Apple Inc." and h.currency == "USD"
    assert len(h.bars) == 10, len(h.bars)
    assert h.bars[0].d == date(2026, 11, 16)
    st = md.week_stats(h.bars, date(2026, 11, 23))
    assert st["prev_close"] == 104, st
    assert st["close"] == 110 and st["first_day"] == date(2026, 11, 23)
    assert abs(st["change_pct"] - (110 / 104 - 1) * 100) < 1e-9
    assert md.sparkline([1, 2, 3, 4]) == "▁▃▅█", md.sparkline([1, 2, 3, 4])
    try:
        md.parse_yahoo_chart({"chart": {"result": None, "error": {"description": "No data found"}}})
        raise AssertionError("debió fallar")
    except md.MarketDataError as e:
        assert "No data" in str(e)
    print("parse/week ok")


def test_due():
    st = {}
    mon_930 = datetime(2026, 11, 30, 9, 30)
    assert wr.due_kind(datetime(2026, 11, 30, 9, 0), st, (9, 30), (16, 0)) is None
    assert wr.due_kind(mon_930, st, (9, 30), (16, 0)) == "lunes"
    assert wr.due_kind(datetime(2026, 12, 1, 8, 0), st, (9, 30), (16, 0)) == "lunes"   # martes = recuperación
    assert wr.due_kind(datetime(2026, 12, 2, 8, 0), st, (9, 30), (16, 0)) is None     # miércoles no
    st = {"lunes": wr.iso_week(date(2026, 11, 30))}
    assert wr.due_kind(mon_930, st, (9, 30), (16, 0)) is None
    assert wr.due_kind(datetime(2026, 12, 4, 15, 59), st, (9, 30), (16, 0)) is None
    assert wr.due_kind(datetime(2026, 12, 4, 16, 0), st, (9, 30), (16, 0)) == "viernes"
    assert wr.due_kind(datetime(2026, 12, 6, 20, 0), st, (9, 30), (16, 0)) == "viernes"  # domingo
    st["viernes"] = wr.iso_week(date(2026, 12, 4))
    assert wr.due_kind(datetime(2026, 12, 6, 20, 0), st, (9, 30), (16, 0)) is None
    print("due ok")


def test_scoring():
    terms = {"AAPL": name_terms("AAPL", "Apple Inc."), "WALMEX.MX": name_terms("WALMEX.MX", "Walmart de México, S.A.B. de C.V."),
             "META": name_terms("META", "Meta Platforms, Inc.")}
    assert "WALMEX" in terms["WALMEX.MX"] and "Walmart" in terms["WALMEX.MX"], terms
    assert mn.watch_hits("Apple supera expectativas en resultados", terms) == ["AAPL"]
    assert mn.watch_hits("Walmart de México reporta ventas", terms) == ["WALMEX.MX"]
    assert mn.watch_hits("La meta de inflación de Banxico", terms) == []      # 'meta' minúscula no es META
    assert "META" in mn.watch_hits("META cae 5% tras multa en Europa", terms)
    s1 = mn.keyword_score("Fed recorta tasas de interés por sorpresa; Wall Street se dispara")
    s2 = mn.keyword_score("5 consejos para ahorrar en diciembre")
    assert s1 >= 8 and s2 <= 0, (s1, s2)
    assert mn.score_to_impact(s1) == 5
    print("scoring ok", s1, s2)


GN_XML = """<?xml version="1.0"?><rss version="2.0"><channel><title>bolsa - Google News</title>
<item><title>Banxico recorta tasa de interés a 6.5% - El Economista</title><link>https://ex.com/1</link>
<pubDate>{now}</pubDate><source url="https://eleconomista.com.mx">El Economista</source></item>
<item><title>Banxico recorta la tasa de interés a 6.5% - Expansión</title><link>https://ex.com/2</link>
<pubDate>{now}</pubDate><source url="https://expansion.mx">Expansión</source></item>
<item><title>Apple presenta resultados: ganancias superan estimaciones - Reuters</title><link>https://ex.com/3</link>
<pubDate>{now}</pubDate></item>
<item><title>Receta de pozole para la cena - Cocina</title><link>https://ex.com/4</link><pubDate>{now}</pubDate></item>
</channel></rss>"""


class FakeResp:
    def __init__(self, content, status=200):
        self.content = content.encode(); self.status_code = status


class StubBrain:
    def __init__(self):
        self.calls = 0
    def is_ready(self):
        return True
    def complete_json(self, system, user, max_tokens=1500):
        self.calls += 1
        lines = [l for l in user.splitlines() if l[:1].isdigit() and ". " in l]
        out = []
        for l in lines:
            i = int(l.split(".")[0])
            imp = 5 if ("Banxico" in l or "Fed" in l) else (4 if "Apple" in l else 1)
            out.append({"i": i, "impacto": imp, "activos": ["IPC"] if "Banxico" in l else [],
                        "direccion": "alcista", "porque": "Menor tasa abarata el crédito"})
        return out
    def complete(self, system, user, max_tokens=800, fast=True):
        return "• **Vigilar** la decisión de Banxico\n• Resultados de Apple"


def test_rss_and_news(tmp):
    from email.utils import format_datetime
    now = format_datetime(datetime.now(timezone.utc))
    import requests
    orig = requests.get
    requests.get = lambda url, **kw: FakeResp(GN_XML.format(now=now)) if "google" in url else FakeResp("", 404)
    try:
        items = rss.fetch_feed(rss.google_news_url("bolsa"))
        assert len(items) == 4 and items[0].source == "El Economista", [(i.title, i.source) for i in items]
        assert items[0].title.startswith("Banxico recorta") and " - " not in items[0].title
        assert rss.similar(items[0].title, items[1].title)

        mn._LOG_PATH = tmp / "market_news.json"
        wl = Watchlist(path=tmp / "wl.json", seed=["AAPL"])
        wl.set_name("AAPL", "Apple Inc.")
        alerts = []
        brain = StubBrain()
        svc = mn.MarketNewsService(wl, brain=brain, on_alert=lambda its: alerts.append(its))
        rated = svc.scan(alert=True)          # primer arranque: silencioso
        assert alerts == [], alerts
        titles = [r.title for r in rated]
        assert any("Banxico" in t for t in titles) and any("Apple" in t for t in titles), titles
        assert not any("pozole" in t for t in titles)
        assert sum("Banxico" in t for t in titles) == 1, "duplicado no filtrado"
        apple = [r for r in rated if "Apple" in r.title][0]
        assert apple.watch_hits == ["AAPL"] and apple.impact == 4
        # Segunda pasada con nota nueva -> alerta
        svc2 = mn.MarketNewsService(wl, brain=brain, on_alert=lambda its: alerts.append(its))
        new_xml = GN_XML.replace("Banxico recorta tasa de interés a 6.5%", "Fed sube aranceles y tasas, Wall Street se desploma").replace(
            "Banxico recorta la tasa de interés a 6.5%", "OPEP recorta producción de petróleo")
        requests.get = lambda url, **kw: FakeResp(new_xml.format(now=now)) if "google" in url else FakeResp("", 404)
        svc2.scan(alert=True)
        assert len(alerts) == 1, alerts
        print("alert:", [a.title for a in alerts[0]])
        print(mn.format_item(alerts[0][0], with_link=True))
        print("rss/news ok; recent:", len(svc2.recent(hours=24, min_impact=3)))
        return svc2, wl
    finally:
        requests.get = orig


class FakeMarket:
    def __init__(self, today):
        self.today = today
    def history(self, symbol, range_="1mo", ttl=60):
        # dos semanas + hoy
        start = wr.monday_of(self.today) - timedelta(days=14)
        n = (self.today - start).days
        closes, d, v = [], start, 100.0 + (hash(symbol) % 50)
        while d <= self.today:
            if d.weekday() < 5:
                v *= 1.01 if symbol != "WALMEX.MX" else 0.99
                closes.append(round(v, 2))
            d += timedelta(days=1)
        if symbol == "BAD":
            raise md.MarketDataError("símbolo no encontrado")
        return md.parse_yahoo_chart(make_chart(symbol, start, closes, name=f"{symbol} Corp"), symbol)


def test_report(svc, wl, tmp):
    wr._STATE_PATH = tmp / "state.json"
    wl.add("WALMEX.MX", "Walmart de México")
    wl.add("BAD", "")
    import services.weekly_report as W
    from config import settings
    settings.REPORTS_DIR = tmp
    for today, kind in ((date(2026, 11, 30), "lunes"), (date(2026, 12, 4), "viernes")):
        rep = W.WeeklyReporter(wl, FakeMarket(today), svc, brain=StubBrain())
        svc.ticker_headlines = lambda s, n="", hours=96, limit=2: [i for i in svc.recent(hours=999, min_impact=1, symbols=[s], limit=limit)]
        r = rep.build(kind, datetime.combine(today, datetime.min.time()).replace(hour=16))
        print("=" * 60); print(r.text); print("path:", r.path, "ok_count", r.ok_count, "errors", r.errors)
        assert r.ok_count == 2 and "BAD" in r.text
        assert "**" not in r.text
        Path(r.path).exists()
        assert "<table" in r.html
    print("report ok")


def test_trim():
    from core.ai_brain import AIBrain
    from config import settings
    settings.AI_HISTORY_TURNS = 3
    b = AIBrain({})
    h = []
    for i in range(6):
        h += [{"role": "user", "content": f"q{i}"}, {"role": "assistant", "content": [1]},
              {"role": "user", "content": [{"type": "tool_result"}]}, {"role": "assistant", "content": [2]}]
    b._history = h
    b._trim_history()
    assert b._history[0] == {"role": "user", "content": "q4"}, b._history[0]
    print("trim ok", len(b._history))


if __name__ == "__main__":
    tmp = Path(tempfile.mkdtemp())
    test_parse_and_week()
    test_due()
    test_scoring()
    svc, wl = test_rss_and_news(tmp)
    test_report(svc, wl, tmp)
    test_trim()
    print("\nALL OK")
