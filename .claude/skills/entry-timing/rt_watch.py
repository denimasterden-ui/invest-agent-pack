"""Охрана в реальном времени (без LLM): присмотр за кандидатом и позиции — по котировкам TradingView, раз в 10 с.

Сервер: systemd `invest-rt-watch`. Цены — quotes.json (tv_quotes.py, секунды), уровни — rt_watch.json.
Уровни ставятся строгими командами боту в Telegram (их разбирает feedback.py poll, раз в минуту):

  смотрю XYZ                         присмотр по методу дня: карточка (зона у ожидаемого лоя, тейк к закрытию и
                                     хаю, стоп, слом тезиса из сторожа), пересчёт на открытии в 09:35;
                                     «▶ дно» — зона пройдена, цена была под VWAP и вернулась над ним после 10:00,
                                     выше уровня отмены и ниже тейка 1, живой режим не RISK-OFF (иначе «⏸ почти»);
                                     «🪟 окно режима» — live-режим ушёл из RISK-OFF, бумага над VWAP, но не у дна
  смотрю XYZ зона 95-98 слом 90      то же с зоной вручную: «👀 в зоне», «▶ сигнал входа» (отскок), «✗ ниже слома»
  взял XYZ 105C 16.01 x2 @3.20 стоп 97 тейк 104,108 перенос нет
  взял XYZ x100 @100.5 стоп 97 тейк 104  позиция: «⚠ у стопа», «🛑 стоп», «🎯 тейк N», «⏰ 15:30 перенос»;
                                     по ожидаемому ходу дня: «🎯 у ожидаемого хая», «⚠ хай вероятен» (в плюсе, была
                                     над VWAP и ушла под него, плюс размах дня больше обычного или Финусловия live RISK-OFF)
  стоп XYZ 98                               сдвинуть стоп; вход, количество и журнал не меняются
  закрыл XYZ @2.70                        снять позицию (цена выхода — в журнал сделок)
  закрыл XYZ 3 @2.70                      закрыть часть, остаток — на охране
  снять XYZ                                 снять присмотр
  охрана                                    что сейчас на охране
  что по бумагам · что по XYZ               состояние бумаг и сообщения дня (ticker_state), ничего не меняет
  повторы выкл · повторы вкл                пробой, слом, средняя цена и группа по присмотру и позициям (шлёт patterns.py)
  python rt_watch.py list                   то же из командной строки (Пульс через invest-ctl guard)
  python rt_watch.py report [дней] [--send] проверка метода дня по журналу day_watch.jsonl (раз в неделю в TG)

Живой режим: лампы трека Финусловия пересчитываются по котировкам TV с порогами и правилом светофора
(regime.json), с защитой от дребезга (за порог на ≥0.1% и 3 минуты). Смена — сразу в TG. Официальный режим —
светофор; живой — опережающая оценка. Кривая VIX в TV без входа с задержкой — берётся у светофора.

Движок режима (MVP): если задан MVP_CARDS (карточки движка раз в 30 мин), его метка, Score и оси идут в карточку,
сигналы и «охрана»; смена метки — сразу в TG с объяснением (оси, чего ждёт).

Сигналы входа — не позже 30 минут до закрытия; стопы, цели и перенос — до закрытия, потом охрана молчит (кроме крипты).

Стоп, тейки и зона — по цене бумаги. Путы — зеркально (стоп выше, тейк ниже). P/L опциона — оценка Black-Scholes
с IV из цены входа (≈). Решение о сделке за Денисом: сервис только сообщает.
"""
import json
import os
import re
import sys
import time
from datetime import date, datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import ticker_state as ts
from market_days import at_close, is_open, session_day
from ticker_state import WIDE

HERE = Path(__file__).resolve().parent
ET = ZoneInfo("America/New_York")
QUOTES = HERE / "quotes.json"
WATCH = HERE / "rt_watch.json"          # что на охране (пишет feedback.py через handle)
STATE = HERE / "rt_state.json"          # что уже сработало сегодня + лои в зоне; mtime — пульс для health
REGIME = HERE / "regime.json"
JOURNAL = HERE / "day_watch.jsonl"      # журнал метода: карточки, сигналы с ценой, смены режима (live и светофор)
LEVELS = HERE / "levels.json"           # уровни сторожа: слом и триггер тезиса (entry-timing)
MAX_WATCH = 10                          # присмотр — ограниченный перечень
LIVE = {"S&P 500": "^GSPC", "NDX": "^NDX", "VIX": "^VIX", "HYG · кредит": "HYG", "Доллар DXY": "DX-Y.NYB",
        "10-летние UST": "^TNX", "BIZD · частный кредит": "BIZD", "GLD · делевередж": "GLD"}
BAND, HOLD = 0.001, 180
MVP_CARDS = Path(os.environ["MVP_CARDS"]) if os.environ.get("MVP_CARDS") else None
MVP_FRESH = 5400                        # карточка MVP старше 1.5 ч — не показываем
WINDOW = 900                            # окно режима: 15 мин после выхода live-режима из RISK-OFF                 # дребезг ламп: за порог на 0.1% (10y — 0.02 п.п.) и 3 минуты
NEAR = 0.003                            # «у стопа» — ближе 0.3%
BOUNCE = 0.005                          # сигнал входа — отскок от лоя в зоне на 0.5%
FRESH = 120                             # цена старше 2 мин — не судим
NUM = r"\d+(?:\.\d+)?"
TICK = r"[A-Z^][A-Z0-9.=-]{0,11}"   # по-yfinance: AVGO, BTC-USD, DX-Y.NYB, ^VIX

CMD_TAKE = re.compile(
    rf"^взял\s+(?P<t>{TICK})\s+(?:(?P<k>{NUM})(?P<cp>[CP])\s+(?P<exp>\d{{1,2}}\.\d{{1,2}})\s+)?"
    rf"[xх×](?P<q>\d+)\s+@(?P<px>{NUM})\s+стоп\s+(?P<stop>{NUM})"
    rf"(?:\s+тейк\s+(?P<tp>{NUM}(?:\s*[,/]\s*{NUM})*))?(?P<rest>.*)$", re.I)
CMD_SEE = re.compile(rf"^смотрю\s+(?P<t>{TICK})\s+зона\s+(?P<lo>{NUM})\s*[-–]\s*(?P<hi>{NUM})"
                     rf"(?:\s+слом\s+(?P<brk>{NUM}))?\s*$", re.I)
CMD_SEE_DAY = re.compile(rf"^смотрю\s+(?P<t>{TICK})\s*$", re.I)
CMD_STOP = re.compile(rf"^стоп\s+(?P<t>{TICK})\s+(?P<px>{NUM})\s*$", re.I)
CMD_CLOSE = re.compile(rf"^закрыл\s+(?P<t>{TICK})(?:\s+[xх×]?(?P<q>\d+))?(?:\s+@(?P<px>{NUM}))?\s*$", re.I)
CMD_DROP = re.compile(rf"^снять\s+(?P<t>{TICK})\s*$", re.I)
CMD_STATE = re.compile(rf"^что по (?:бумагам|(?P<t>{TICK}))\s*\??$", re.I)
CMD_REPEATS = re.compile(r"^повторы (вкл|выкл)$", re.I)


def jlog(ev, now=None, path=None):
    """Строка в журнал проверки метода. Сбой записи не мешает охране."""
    try:
        with open(path or JOURNAL, "a") as f:
            f.write(json.dumps({"ts": (now or datetime.now(timezone.utc)).isoformat(timespec="seconds"), **ev},
                               ensure_ascii=False) + "\n")
    except OSError:
        pass


def load(path, empty):
    return json.loads(path.read_text()) if path.exists() else empty


def save(path, obj):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=1))
    os.replace(tmp, path)


def expiry(dm, today):
    d, m = (int(x) for x in dm.split("."))
    e = date(today.year, m, d)
    return (e if e >= today else date(today.year + 1, m, d)).isoformat()


def handle(text, now=None, quotes=None, watch_path=None):
    """Строгая команда боту → (ответ, запись в журнал сделок или None). Не команда → None."""
    now = now or datetime.now(timezone.utc)
    watch_path = watch_path or WATCH
    text = " ".join(text.split())
    quotes = quotes if quotes is not None else load(QUOTES, {"quotes": {}})["quotes"]
    w = load(watch_path, {"positions": [], "candidates": []})
    spot = lambda t: (quotes.get(t) or {}).get("price")
    held = lambda t: next((p for p in w["positions"] if p["ticker"] == t), None)
    if text.lower() == "охрана":
        return summary(w, quotes), None
    if m := CMD_STATE.match(text):
        return state_text(w, quotes, now, m["t"] and m["t"].upper()), None
    if m := CMD_REPEATS.match(text):
        w["repeats"] = m[1].lower() == "вкл"
        save(watch_path, w)
        return ("🔔 Повторные сообщения включены" if w["repeats"] else "🔕 Повторные сообщения выключены: стопы, цели и зоны приходят как раньше"), None
    if (m := CMD_SEE.match(text) or CMD_SEE_DAY.match(text)) and m["t"].upper() not in {c["ticker"] for c in w["candidates"]} \
            and len(w["candidates"]) >= MAX_WATCH:
        return f"✗ присмотр ограничен {MAX_WATCH} бумагами — сними лишнюю: снять ТИКЕР", None
    if m := CMD_SEE_DAY.match(text):
        t = m["t"].upper()
        try:
            c, msg = day_card(t, now, spot(t))
        except Exception as e:  # нет данных yfinance/опционов
            return f"✗ {t}: карточку дня не посчитал ({type(e).__name__}) — задай зону вручную: смотрю {t} зона A-B", None
        if c:
            w["candidates"] = [x for x in w["candidates"] if x["ticker"] != t] + [c]
            save(watch_path, w)
            jlog({"type": "card", **c}, now)
        return msg, None
    if m := CMD_SEE.match(text):
        t, lo, hi = m["t"].upper(), float(m["lo"]), float(m["hi"])
        if lo >= hi:
            return "✗ зона: сначала нижняя граница, потом верхняя (340-346)", None
        brk = float(m["brk"]) if m["brk"] else None
        w["candidates"] = [c for c in w["candidates"] if c["ticker"] != t] + [
            {"ticker": t, "lo": lo, "hi": hi, "break": brk, "set": now.isoformat(timespec="minutes")}]
        save(watch_path, w)
        px = spot(t)
        return (f"👀 Присмотр {t}: зона {lo:g}–{hi:g}" + (f", слом {brk:g}" if brk else "")
                + (f" · сейчас {px:g}" if px else " · котировки по тикеру нет — проверь тикер")), None
    if m := CMD_TAKE.match(text):
        t = m["t"].upper()
        kind = {"C": "call", "P": "put"}.get((m["cp"] or "").upper(), "stock")
        px, stop = float(m["px"]), float(m["stop"])
        tps = [float(x) for x in re.split(r"\s*[,/]\s*", m["tp"])] if m["tp"] else []
        if p := held(t):
            return (f"✗ {t} уже на охране: {label(p)} ×{p['qty']} @{p['price']:g}, стоп {p['stop']:g}. Ничего не менял.\n"
                    f"Сдвинуть стоп: стоп {t} ЦЕНА · закрыть часть: закрыл {t} N @ЦЕНА · снять: закрыл {t} @ЦЕНА"), None
        s = spot(t)
        if s is None:                         # бумаги нет в сборщике TV — подписать и попросить повторить
            if t not in w.setdefault("pending", []):
                w["pending"].append(t)
                save(watch_path, w)
            return (f"✗ {t}: котировки TV ещё нет — подписал сборщик, повтори команду через полминуты. "
                    f"Не появится — проверь тикер."), None
        sign = -1 if kind == "put" else 1
        if sign * (s - stop) <= 0 or any(sign * (x - s) <= 0 for x in tps):
            side = "ниже цены, тейки выше" if sign > 0 else "выше цены, тейки ниже"
            return f"✗ {t} {s:g}: стоп должен быть {side} (для {'пута' if kind == 'put' else 'лонга'})", None
        pos = {"ticker": t, "kind": kind, "qty": int(m["q"]), "price": px, "spot": s, "stop": stop, "tps": tps,
               "no_carry": "перенос нет" in (m["rest"] or "").lower(), "set": now.isoformat(timespec="minutes")}
        if kind != "stock":
            pos.update(strike=float(m["k"]), expiry=expiry(m["exp"], now.astimezone(ET).date()))
        card = next((c for c in w["candidates"] if c["ticker"] == t and c.get("method") == "day"
                     and c.get("open_card") and c.get("card_day") == now.astimezone(ET).date().isoformat()), None)
        if card:
            pos["ref"] = {"pc": card["pc"], "move": card["move"], "day": card["card_day"]}
        w["positions"].append(pos)
        w["pending"] = [x for x in w.get("pending", []) if x != t]
        w["candidates"] = [c for c in w["candidates"] if c["ticker"] != t]
        save(watch_path, w)
        trade = {"id": f"{now.astimezone(ET):%Y-%m-%d}-{t}-{label(pos).replace(' ', '')}", "ticker": t, "kind": kind,
                 "qty": pos["qty"], "entry": {"ts": now.astimezone(ET).isoformat(timespec="minutes"), "price": px, "spot": s},
                 **({"strike": pos["strike"], "expiry": pos["expiry"]} if kind != "stock" else {})}
        carry = at_close("15:30", session_day(now.astimezone(ET)))
        return (f"🛡 На охране {t} {label(pos)} ×{pos['qty']} @{px:g} · бумага {s:g} · стоп {stop:g}"
                + (f" · тейк {', '.join(f'{x:g}' for x in tps)}" if tps else "")
                + (f" · {carry} напомню о переносе" if pos["no_carry"] else "")), trade
    if m := CMD_STOP.match(text):
        t, stop, pos = m["t"].upper(), float(m["px"]), held(m["t"].upper())
        if not pos:
            return f"✗ {t}: позиции на охране нет", None
        s, sign = spot(t), -1 if pos["kind"] == "put" else 1
        if s and sign * (s - stop) <= 0:
            return f"✗ {t} {s:g}: стоп должен быть {'ниже' if sign > 0 else 'выше'} цены. Остался {pos['stop']:g}", None
        was, pos["stop"], pos["stop_set"] = pos["stop"], stop, now.isoformat(timespec="seconds")
        save(watch_path, w)
        return (f"🛡 {t} {label(pos)} ×{pos['qty']}: стоп {was:g} → {stop:g}" + (f" · бумага {s:g}" if s else "")
                + f" · вход прежний @{pos['price']:g}"), None
    if m := CMD_CLOSE.match(text):
        t, pos = m["t"].upper(), held(m["t"].upper())
        if not pos:
            return f"✗ {t}: позиции на охране нет", None
        out, n = float(m["px"]) if m["px"] else None, int(m["q"]) if m["q"] else pos["qty"]
        if m["q"] and (not out or n < 1):
            return f"✗ {t}: для части нужна цена и количество от 1: закрыл {t} 1 @ЦЕНА", None
        n = min(n, pos["qty"])
        x = {"ts": now.astimezone(ET).isoformat(timespec="minutes"), "price": out, "spot": spot(t)}
        parts = pos.get("exits", []) + [{**x, "qty": n}]
        gain = lambda xs: f" · P/L {round(sum((e['price'] - pos['price']) * e['qty'] for e in xs) * (1 if pos['kind'] == 'stock' else 100)):+,}$"
        if n < pos["qty"]:
            pos.update(qty=pos["qty"] - n, exits=parts)
            save(watch_path, w)
            return (f"✅ {t}: закрыл {n} из {pos['qty'] + n} @{out:g}{gain(parts[-1:])} · на охране ×{pos['qty']}, "
                    f"стоп {pos['stop']:g}"), {"ticker": t, "exits": parts}
        w["positions"].remove(pos)
        save(watch_path, w)
        if len(parts) == 1:
            return f"✅ Снял с охраны {t}{gain(parts) if out else ''}", {"ticker": t, "exit": x}
        if out:                               # цена выхода сделки — средневзвешенная по частям
            x["price"] = round(sum(e["price"] * e["qty"] for e in parts) / sum(e["qty"] for e in parts), 4)
        return (f"✅ Снял с охраны {t}" + (f"{gain(parts)} за всю позицию" if out else ""),
                {"ticker": t, "exit": x, "exits": parts})
    if m := CMD_DROP.match(text):
        t = m["t"].upper()
        n = len(w["candidates"])
        w["candidates"] = [c for c in w["candidates"] if c["ticker"] != t]
        save(watch_path, w)
        return (f"Присмотр {t} снят" if len(w["candidates"]) < n else f"✗ {t}: присмотра нет"), None
    return None


def thesis_levels(t):
    """Уровни бумаги в стороже (levels.json — их ставит анализ, который вывел бумагу в присмотр: сила бумаг,
    entry-timing и т.п.): отмена входа (invalidation ниже), зона покупки (trigger ниже — «ретест/вход у X»),
    продолжение (trigger выше). → (отмена, покупка, продолжение), каждый (цена, id) или None."""
    lv = [x for x in load(LEVELS, {"levels": []})["levels"] if x.get("ticker") == t and x.get("price")]
    pick = lambda kind, side, f: f(((x["price"], x["id"]) for x in lv if x.get("kind") == kind and x.get("side") == side),
                                   default=None)
    return pick("invalidation", "below", max), pick("trigger", "below", max), pick("trigger", "above", min)


def day_card(t, now, spot, inputs=None):
    """Карточка сделки → (кандидат или None, ответ боту). Метод (на проверке):
    зона входа — от уровня покупки сторожа (trigger ниже цены — «вход у X») вниз до отмены, а нет её в пределах хода — на полхода;
    нет такого уровня — от ожидаемого лоя (закрытие − ход) до полхода вниз. Ожидаемый ход — по ATM-стрэддлу.
    Тейк 1 — середина между верхом зоны и ожидаемым хаем, тейк 2 — ожидаемый хай. Стоп — под низом зоны на ¼ хода."""
    et = now.astimezone(ET)
    day = session_day(et)
    if inputs is None:
        import day_profile as dp
        inputs = dp.inputs(t, datetime(day.year, day.month, day.day, 9, 0, tzinfo=ET) if day != et.date() else et)
    pc, move, iv, hv20, bars, _, src = inputs
    cancel, buy, cont = thesis_levels(t)
    d_lo, d_hi = pc - move, pc + move
    if buy:
        hi, zsrc = buy[0], f"сторож {buy[1]}"
        lo = cancel[0] if cancel and cancel[0] >= hi - move else hi - move / 2
        if hi < d_lo:
            zsrc += ", ниже ожидаемого лоя — сегодня маловероятно"
    else:
        hi, lo, zsrc = pc - move / 2, d_lo, "метод дня"
        if cancel and cancel[0] > lo:
            lo, zsrc = cancel[0], f"метод дня, низ — отмена {cancel[1]}"
    if cancel and cancel[0] >= hi:
        return None, (f"✗ {t}: уровень отмены {cancel[1]} {cancel[0]:g} выше зоны лоя дня ({d_lo:.2f}–{hi:.2f}) — "
                      f"по методу входа нет. Своя зона: смотрю {t} зона A-B")
    stop = lo - move / 4
    tp1 = (hi + d_hi) / 2
    ratio = iv / hv20 if iv and hv20 else None
    cls = ("дорогие — спреды/продажа" if ratio > 1.3 else "дешёвые — покупка допустима" if ratio < 0.9
           else "средние — debit-спред") if ratio else "IV нет"
    c = {"ticker": t, "lo": round(lo, 2), "hi": round(hi, 2), "break": round(stop, 2), "tps": [round(tp1, 2), round(d_hi, 2)],
         "method": "day", "pc": pc, "move": round(move, 2), "cancel": cancel and cancel[0], "cont": cont and cont[0],
         "set": now.isoformat(timespec="minutes"), "card_day": day.isoformat(), "open_card": bool(bars)}
    when = "по первым минутам сессии" if bars else f"на {day:%d.%m} до открытия — пересчитаю в 09:35 ET"
    msg = (f"👀 Присмотр {t} · {when}\n"
           f"Закрытие {pc:.2f}, ожидаемый ход ±{move:.2f} ({move / pc:.1%}, {src}) → лой дня ≈{d_lo:.2f}, хай ≈{d_hi:.2f}\n"
           f"Зона входа {c['lo']:g}–{c['hi']:g} ({zsrc}) · тейк {c['tps'][0]:g} / {c['tps'][1]:g} · стоп {c['break']:g}\n"
           f"Уровни сторожа: отмена {f'{cancel[0]:g} ({cancel[1]})' if cancel else '—'}, продолжение "
           f"{f'{cont[0]:g} ({cont[1]})' if cont else '—'} · опционы: {cls}"
           + (f" · сейчас {spot:g}" if spot else "")
           + (f"\nРежим: {mvp_short(m)} · {m.get('axes', '')}" if (m := mvp_now(now)) else "")
           + "\nМетод на проверке. Решение за тобой.")
    return c, msg


def recompute_cards(now=None, watch_path=None):
    """Пересчёт карточек метода дня на открытии (≥09:35 ET, раз в день). → тексты для TG."""
    now = now or datetime.now(timezone.utc)
    et, watch_path = now.astimezone(ET), watch_path or WATCH
    if not is_open(et.date()) or not ("09:35" <= et.strftime("%H:%M") < at_close("16:00", et.date())):
        return []
    w = load(watch_path, {"positions": [], "candidates": []})
    quotes = load(QUOTES, {"quotes": {}})["quotes"]
    out, changed, today = [], False, et.date().isoformat()
    for i, c in enumerate(w["candidates"]):
        if c.get("method") != "day" or (c.get("card_day") == today and c.get("open_card")):
            continue
        try:
            new, msg = day_card(c["ticker"], now, (quotes.get(c["ticker"]) or {}).get("price"))
        except Exception:
            continue
        if new:
            w["candidates"][i] = new
            out.append("🔁 " + msg)
            jlog({"type": "card", **new}, now)
    for p in w.get("positions", []):
        if (p.get("ref") or {}).get("day") == today:
            continue
        try:
            p["ref"] = day_ref(p["ticker"], et)
        except Exception:
            continue
        changed = True
        r, sign, q = p["ref"], (-1 if p["kind"] == "put" else 1), quotes.get(p["ticker"]) or {}
        jlog({"type": "ref", "ticker": p["ticker"], "side": sign, **r}, now)
        if passed(r, sign, q.get("low"), q.get("high")):
            continue
        out.append(f"🛡 {p['ticker']}: ожидаемый {'хай' if sign > 0 else 'лой'} дня ≈{r['pc'] + sign * r['move']:.2f} "
                   f"(закрытие {r['pc']:.2f} ± {r['move']:.2f}) — скажу у него и при признаках разворота")
    if out or changed:
        save(watch_path, w)
    return out


def passed(r, sign, lo, hi):
    """Ожидаемый экстремум дня уже позади: хай дня выше него (для пута — лой ниже)."""
    x = hi if sign > 0 else lo
    return bool(x) and sign * (x - (r["pc"] + sign * r["move"])) > 0


def day_ref(t, et):
    """Опорный ход дня для позиции: {pc, move, day} — записанный в эту сессию, иначе считаем."""
    import day_profile as dp
    rec = dp.recorded(t, et.date())
    pc, move = (rec["pc"], rec["move"]) if rec else dp.inputs(t, et)[:2]
    return {"pc": pc, "move": round(move, 2), "day": et.date().isoformat()}


def lamp_rule(row):
    """Строка лампы regime.json → (зелёная сторона below/above, порог зелёного, красная сторона, порог красного)."""
    rule = row["rule"]
    g = "below" if "🟢 ниже" in rule else "above"
    red = re.sub(r"\(.*?\)", "", rule.split("🔴", 1)[1]) if "🔴" in rule else ""
    nums = re.findall(r"\d[\d,]*(?:\.\d+)?", red)
    r_at = float(nums[-1].replace(",", "")) if nums else None
    return g, float(row["green_at"]), ("above" if "выше" in red else "below"), r_at


def classify(v, rule):
    g, g_at, r, r_at = rule
    if (v < g_at) if g == "below" else (v > g_at):
        return "on"
    if r_at is not None and ((v > r_at) if r == "above" else (v < r_at)):
        return "off"
    return "wait"


def regime_of(statuses):
    on, off = sum(x == "on" for x in statuses), sum(x == "off" for x in statuses)
    return "RISK-OFF" if off >= 3 else "RISK-ON" if on >= len(statuses) - 2 else "НЕЙТРАЛЬ"


def live_regime(rows, quotes, st, now):
    """Живые лампы Финусловий (меняет st["live"] на месте) → текст смены режима или None."""
    fin = [r for r in rows if r.get("track") == "Финусловия" and r.get("green_at") is not None]
    if not fin:
        return None
    lv = st.setdefault("live", {"lamps": {}})
    moved = []
    for r in fin:
        cur = lv["lamps"].setdefault(r["name"], {"s": r["status"]})
        q = quotes.get(LIVE.get(r["name"], ""), {})
        if not (q.get("t") and now.timestamp() - q["t"] <= FRESH):
            if r["name"] not in LIVE:
                cur["s"] = r["status"]          # лампы без живой цены — как у светофора
            continue
        v, rule = q["price"], lamp_rule(r)
        b = 0.02 / v if r["name"] == "10-летние UST" else BAND
        lo, hi = classify(v * (1 - b), rule), classify(v * (1 + b), rule)
        raw = lo if lo == hi else None           # у самого порога — не решаем
        cur["v"] = v
        if raw is None or raw == cur["s"]:
            cur.pop("cand", None)
            continue
        if cur.get("cand") != raw:
            cur.update(cand=raw, since=now.timestamp())
        elif now.timestamp() - cur["since"] >= HOLD:
            moved.append(f"{r['name']} {v:g} {cur['s']}→{raw}")
            cur["s"] = raw
            cur.pop("cand", None)
    reg = regime_of([lv["lamps"][r["name"]]["s"] for r in fin])
    prev, lv["regime"] = lv.get("regime"), reg
    official = fin[0].get("regime")
    if prev and prev != reg:
        lv["since"] = now.astimezone(ET).strftime("%H:%M")
        return (f"🔄 Финусловия live: {prev} → {reg} ({lv['since']} ET) · светофор: {official}\n"
                + "; ".join(moved) + "\nОпережающая оценка по котировкам TV; официально — следующий прогон светофора.")
    return None


def label(p):
    return "акции" if p["kind"] == "stock" else f"{p['strike']:g}{'C' if p['kind'] == 'call' else 'P'} {p['expiry'][8:10]}.{p['expiry'][5:7]}"


def summary(w, quotes):
    px = lambda t: (quotes.get(t) or {}).get("price")
    lines = [f"🛡 {p['ticker']} {label(p)} ×{p['qty']} · сейчас {px(p['ticker'])} · стоп {p['stop']:g}"
             + (f" · тейк {', '.join(f'{x:g}' for x in p['tps'])}" if p["tps"] else "") for p in w["positions"]]
    lines += [f"👀 {c['ticker']} зона {c['lo']:g}–{c['hi']:g}" + (f" · тейк {c['tps'][0]:g}/{c['tps'][1]:g} · стоп {c['break']:g}"
              if c.get("method") == "day" else "") + f" · сейчас {px(c['ticker'])}" for c in w["candidates"]]
    if (m := mvp_now()):
        lines.append(f"🧭 {mvp_short(m)} · {m.get('axes', '')}")
    live = load(STATE, {}).get("live", {})
    if live.get("regime"):
        lines.append(f"🔄 Финусловия live: {live['regime']}" + (f" (с {live['since']} ET)" if live.get("since") else ""))
    return "\n".join(lines) or "На охране ничего"


def state_text(w, quotes, now, only=None):
    """Ответ чату: группа, бумаги, что сегодня уже ушло в Telegram."""
    import news_queue
    r = ts.read(w, quotes, now)
    names = [x for x in r["tickers"] if only in (None, x["ticker"])]
    if not names:
        return f"✗ {only}: под присмотром нет — смотрю {only}" if only else "Под присмотром ничего, утренний список ещё не посчитан"
    day = r["day"]
    sent = [(datetime.fromisoformat(m["ts"]).astimezone(ET), m) for m in news_queue.sent_rows()]
    sent = [f"  {t:%H:%M} " + m["text"].strip().split("\n")[0] for t, m in sent if m.get("kind") and t.date().isoformat() == day
            and (only in (None, m.get("ticker")) or m["kind"] == "group" and only in m["text"])]
    return "\n".join([*([ts.group_text(r["group"])] if r["group"] and not only and not all(x["old"] for x in names) else []), *map(ts.card, names),
                      *(["Ушло в Telegram (ET):", *sent[-12:]] if sent else []), *([] if w.get("repeats", True) else ["🔕 Повторные сообщения выключены"])])


def option_pnl(p, s, now):
    """P/L позиции при цене бумаги s: акции — точно, опцион — BS с IV из цены входа (≈)."""
    if p["kind"] == "stock":
        return (s - p["price"]) * p["qty"]
    import day_review as dr
    t0 = datetime.fromisoformat(p["set"])
    sig = dr.implied_vol(p["kind"], p["price"], p["spot"], p["strike"], dr.years(t0, p["expiry"]))
    return (dr.bs(p["kind"], s, p["strike"], dr.years(now, p["expiry"]), sig) - p["price"]) * p["qty"] * 100


def mvp_now(now=None, path=None):
    """Последняя карточка движка режима → {label, score, axes, waiting, at} или None (нет/протухла)."""
    path = path or MVP_CARDS
    if not path or not path.exists():
        return None
    now = now or datetime.now(timezone.utc)
    for line in reversed(path.read_text().splitlines()[-50:]):
        try:
            m = json.loads(line).get("mvp")
        except ValueError:
            continue
        if m and m.get("label"):
            if (now - datetime.fromisoformat(m["at"])).total_seconds() > MVP_FRESH:
                return None
            return m
    return None


def mvp_short(m):
    return f"MVP {m['label']} · Score {m['score']:.0f}" if m else ""


def mvp_change(st, now, path=None):
    """Смена метки MVP → текст для TG (с объяснением) или None. Первая увиденная метка не сообщается."""
    m = mvp_now(now, path)
    if not m:
        return None
    prev, st["mvp"] = st.get("mvp"), {"label": m["label"], "score": m["score"]}
    if not prev or prev["label"] == m["label"]:
        return None
    why = "\n".join(f"ждём: {w}" for w in m.get("waiting", [])[:2])
    mods = " · ".join(f"{k} {v:.0f}" for k, v in (m.get("modules") or {}).items())
    return (f"🧭 Режим MVP: {prev['label']} → {m['label']} · Score {prev['score']:.0f} → {m['score']:.0f}\n"
            f"Почему: {m.get('axes', '—')}\nМодули: {mods}" + (f"\n{why}" if why else ""))


def regime_line(st=None):
    live = (st or {}).get("live", {}).get("regime")
    mv = (st or {}).get("mvp")
    tail = f" · MVP {mv['label']} {mv['score']:.0f}" if mv else ""
    if live:
        return f"Финусловия live {live}" + (" — сигнал против режима" if live == "RISK-OFF" else "") + tail
    try:
        rows = load(REGIME, {"rows": []})["rows"]
        r = next(x["regime"] for x in rows if x.get("track") == "Финусловия")
        return f"Финусловия {r}" + (" — сигнал против режима" if r == "RISK-OFF" else "")
    except (StopIteration, KeyError, ValueError):
        return "режим пульта неизвестен"


def vwap(st, t, et):
    """Средняя цена дня из общего состояния (ticker_state); данные старые или их нет — None: стоп и цели без неё работают."""
    try:
        rec = st["_s"]["tickers"][t]
        return None if ts.old(rec, et) else float(rec["vwap"])
    except (KeyError, TypeError, ValueError):
        return None


def bottom(c, s, st, et, fire):
    """Сигнал дна для карточки метода дня (все условия сразу; режим RISK-OFF — «почти»)."""
    t = c["ticker"]
    vw = vwap(st, t, et)
    if vw is None:
        return
    if s < vw:
        st["below"][t] = True
    ok = s > max(c.get("cancel") or 0, c["break"]) and s < c["tps"][0]
    if (ok and s > vw and et.timestamp() - st.get("window", 0) <= WINDOW and f"{t}:bottom" not in st["fired"]
            and st.get("low", {}).get(t) is None):
        fire(f"{t}:window", f"🪟 {t}: окно режима · Финусловия live {st['live']['regime']} · {s:g} над VWAP {vw:.2f}, "
                            f"до зоны {c['lo']:g}–{c['hi']:g} не дошла\nВход по режиму, не по цене — меньший размер · "
                            f"тейк {c['tps'][0]:g} / {c['tps'][1]:g} · стоп {c['break']:g}\nМетод на проверке. Решение за тобой.")
    touched = st["low"].get(t) is not None
    if not (touched and st["below"].get(t) and s > vw and et.strftime("%H:%M") >= "10:00"
            and s > max(c.get("cancel") or 0, c["break"]) and s < c["tps"][0]):
        return
    reg = st.get("live", {}).get("regime")
    vws = f"VWAP {vw:.2f}"
    plan = f"тейк {c['tps'][0]:g} / {c['tps'][1]:g} · стоп {c['break']:g}"
    if reg and reg != "RISK-OFF":
        fire(f"{t}:bottom", f"▶ {t}: дно — вход · {s:g} вернулась над {vws}, лой дня {st['low'][t]:g} в зоне "
                            f"{c['lo']:g}–{c['hi']:g} · Финусловия live {reg}\n{plan}\nМетод на проверке. Решение за тобой.")
    else:
        fire(f"{t}:almost", f"⏸ {t}: почти дно · {s:g} над {vws} после зоны, но Финусловия live {reg or '—'} — "
                            f"жду смены режима\n{plan}")


def top(p, s, sign, head, pl, st, et, fire):
    """Сигналы хая (для пута — лоя) по позиции: у ожидаемого экстремума дня; «хай вероятен» — в плюсе, была над
    VWAP и ушла под него, плюс размах дня больше обычного (used ≥ WIDE) или Финусловия live против позиции."""
    t = p["ticker"]
    if not ("09:30" <= et.strftime("%H:%M") < at_close("16:00", et.date())):
        return
    r = p.get("ref") if (p.get("ref") or {}).get("day") == et.date().isoformat() else None
    q, was = st["_q"][t], st["rng"].get(t, [s, s])       # хай и лой дня — из потока; нет их там — что видели сами
    lo, hi = st["rng"][t] = [min(q.get("low") or was[0], s), max(q.get("high") or was[1], s)]
    used = (hi - lo) / r["move"] if r and r["move"] else None
    word = "хай" if sign > 0 else "лой"
    profit = sign * (s - p["spot"]) > 0
    if r and profit and not passed(r, sign, lo, hi) and sign * (s - (r["pc"] + sign * r["move"])) >= -NEAR * s:
        fire(f"{t}:dayhigh", f"🎯 {head}: у ожидаемого {word[:-1]}я дня {r['pc'] + sign * r['move']:.2f} · {s:g}{pl()}\n"
                             + f"Размах дня {used:.1f}× ожидаемого хода" + (", больше обычного" if used >= WIDE else "")
                             + " — фиксировать часть? Решение за тобой.")
    vw = vwap(st, t, et)
    if vw is None:
        return
    if sign * (s - vw) > 0:
        st["above"][t] = True
    if not (profit and st["above"].get(t) and sign * (s - vw) < 0):
        return
    why = []
    if used is not None and used >= WIDE:
        why.append(f"размах дня больше обычного ({used:.1f}× хода)")
    reg = st.get("live", {}).get("regime")
    if reg == ("RISK-OFF" if sign > 0 else "RISK-ON"):
        why.append(f"Финусловия live {reg}")
    if why:
        fire(f"{t}:top", f"⚠ {head}: {word} вероятен · {s:g} ушла {'под' if sign > 0 else 'над'} VWAP {vw:.2f} · "
                         f"{', '.join(why)}{pl()}\nФиксировать? Метод на проверке. Решение за тобой.")


def evaluate(w, quotes, st, now):
    """Сигналы на сейчас: [(ключ, текст)]. st — {day, fired, low} — меняется на месте."""
    et = now.astimezone(ET)
    day = et.date().isoformat()
    if st.get("day") != day:
        st.update(day=day, fired=[], low={}, below={}, rng={}, above={})
    for k in ("below", "rng", "above", "stops"):
        st.setdefault(k, {})
    st["_q"], st["_s"] = quotes, ts.load()
    out = []

    was = st.get("live", {}).get("regime")
    try:
        msg = live_regime(load(REGIME, {"rows": []})["rows"], quotes, st, now)
    except (KeyError, ValueError, IndexError):
        msg = None
    if msg and is_open(et.date()) and "09:25" <= et.strftime("%H:%M") < at_close("16:00", et.date()):
        out.append((f"live:{now.timestamp():.0f}", msg))
        if was == "RISK-OFF" and st["live"]["regime"] != "RISK-OFF":
            st["window"] = now.timestamp()

    try:
        mmsg = mvp_change(st, now)
    except (OSError, KeyError, ValueError, TypeError):
        mmsg = None
    if mmsg and is_open(et.date()) and "09:25" <= et.strftime("%H:%M") < at_close("16:00", et.date()):
        out.append((f"mvp:{now.timestamp():.0f}", mmsg))

    def fire(key, text):
        if key not in st["fired"]:
            st["fired"].append(key)
            out.append((key, text))

    before = lambda t, hm: t.endswith("-USD") or et.strftime("%H:%M") < at_close(hm, et.date())    # крипта — круглые сутки

    def price(t):
        q = quotes.get(t) or {}
        if not before(t, "16:00"):
            return None
        return q.get("price") if q.get("t") and now.timestamp() - q["t"] <= FRESH else None

    for c in w.get("candidates", []):
        t, s = c["ticker"], price(c["ticker"])
        if s is None:
            continue
        if c.get("break") and s < c["break"]:
            fire(f"{t}:break", f"✗ {t} {s:g} ниже слома {c['break']:g} — тезис под вопросом, вход по плану отменяется?")
            continue
        if not before(t, "15:30"):
            continue
        if s <= c["hi"]:
            st["low"][t] = min(st["low"].get(t, s), s)
            fire(f"{t}:zone", f"👀 {t} {s:g} в зоне входа {c['lo']:g}–{c['hi']:g} · {regime_line(st)}\n"
                              + ("Жду возврата над VWAP после 10:00 при режиме не RISK-OFF — тогда «дно»."
                                 if c.get("method") == "day" else f"Жду отскока от лоя (+{BOUNCE:.1%}) — тогда сигнал."))
        if c.get("method") == "day":
            bottom(c, s, st, et, fire)
            continue
        lo = st["low"].get(t)
        if lo and s >= lo * (1 + BOUNCE) and s <= c["hi"] * (1 + 2 * BOUNCE):
            fire(f"{t}:entry", f"▶ {t}: сигнал входа · {s:g}, отскок от лоя {lo:g} (+{s / lo - 1:.1%}) в зоне "
                               f"{c['lo']:g}–{c['hi']:g} · {regime_line(st)}"
                               + (f" · слом {c['break']:g}" if c.get("break") else "") + "\nРешение за тобой.")
    for p in w.get("positions", []):
        t, s = p["ticker"], price(p["ticker"])
        if s is None:
            continue
        mark = p.get("stop_set") or p["set"]
        if st["stops"].setdefault(t, mark) != mark:      # стоп новый — прежние предупреждения не в счёт
            st["stops"][t] = mark
            st["fired"] = [k for k in st["fired"] if k not in (f"{t}:near", f"{t}:stop")]
        sign = -1 if p["kind"] == "put" else 1
        pl = lambda: f" · P/L {'≈' if p['kind'] != 'stock' else ''}{option_pnl(p, s, now):+,.0f}$"
        head = f"{t} {label(p)} ×{p['qty']}"
        if sign * (s - p["stop"]) <= 0:
            fire(f"{t}:stop", f"🛑 {head}: стоп {p['stop']:g} пройден · {s:g}{pl()}")
        elif sign * (s - p["stop"]) / s <= NEAR:
            fire(f"{t}:near", f"⚠ {head}: у стопа {p['stop']:g} · {s:g} (до стопа {abs(s / p['stop'] - 1):.2%}){pl()}")
        for i, tp in enumerate(p["tps"], 1):
            if sign * (s - tp) >= 0:
                fire(f"{t}:tp{i}", f"🎯 {head}: тейк {i} {tp:g} · {s:g}{pl()}"
                                   + (f"\nСтоп в безубыток ({p['spot']:g})? Решение за тобой: стоп {t} {p['spot']:g}" if i == 1 else ""))
        top(p, s, sign, head, pl, st, et, fire)
        if p.get("no_carry") and at_close("15:30", et.date()) <= et.strftime("%H:%M") < at_close("16:00", et.date()):
            fire(f"{t}:carry", f"⏰ {head}: {at_close("15:30", et.date())} — решение по переносу (ты не переносишь) · {s:g}{pl()}")
    st.pop("_q", None)
    st.pop("_s", None)
    return out


def log_signal(key, text, w, quotes, st, now):
    t, kind = key.split(":", 1)
    if t == "mvp":
        jlog({"type": "mvp", **st.get("mvp", {}), "text": text.split("\n")[0]}, now)
        return
    if t == "live":
        jlog({"type": "live", "regime": st.get("live", {}).get("regime"), "text": text.split("\n")[0]}, now)
        return
    p = next((x for x in w.get("positions", []) if x["ticker"] == t), None)
    jlog({"type": "signal", "ticker": t, "kind": kind, "price": (quotes.get(t) or {}).get("price"),
          "side": (-1 if p and p["kind"] == "put" else 1), "position": bool(p),
          "live": st.get("live", {}).get("regime"), "text": text.split("\n")[0]}, now)


MINUTES = HERE / "quotes"                # минутные снимки сборщика TV (tv_quotes.py)


def fetch_bars(t, day):
    """Сессия за день: {"bars": [(время, макс, мин, цена)], "hi", "lo", "src"}. Сначала минутки TV (макс/мин по тикам,
    хай/лой дня от TV), если бумаги в них нет — 5-минутки yfinance."""
    f = MINUTES / f"{day}.jsonl"
    rows = [json.loads(x) for x in f.read_text().splitlines() if x.strip()] if f.exists() else []
    bars, hl = [], None
    for r in rows:
        ts = datetime.fromisoformat(r["ts"]).astimezone(ET)
        if t not in r["q"] or not ("09:31" <= ts.strftime("%H:%M") <= "16:00"):
            continue
        mh, ml = r.get("m", {}).get(t, [r["q"][t]] * 2)
        bars.append((ts, mh, ml, r["q"][t]))
        hl = r.get("hl", {}).get(t, hl)
    if len(bars) >= 300:                     # почти вся сессия есть
        hi, lo = hl if hl else (max(b[1] for b in bars), min(b[2] for b in bars))
        return {"bars": bars, "hi": hi, "lo": lo, "src": "TV"}
    import tv_bars
    d, src = date.fromisoformat(day), "TV, 5 мин"
    m = tv_bars.load([t], "5", 6000).get(t)
    if m is None or not len(m := m[m.index.date == d]):
        import yfinance as yf
        m, src = yf.Ticker(t).history(start=d, end=date.fromordinal(d.toordinal() + 1), interval="5m"), "yfinance"
        m.index = m.index.tz_convert(ET)
    m = m[(m.index.strftime("%H:%M") >= "09:30") & (m.index.strftime("%H:%M") < "16:00")]
    bars = [(i.to_pydatetime(), float(r.High), float(r.Low), float(r.Close)) for i, r in m.iterrows()]
    return {"bars": bars, "hi": max(b[1] for b in bars), "lo": min(b[2] for b in bars), "src": src} if bars else None


def report(days=14, now=None, path=None, fetch=fetch_bars):
    """Проверка метода дня: попадание ожидаемого хода, зоны, что было после каждого сигнала, опережение live-режима."""
    now = now or datetime.now(timezone.utc)
    since = date.fromordinal(now.astimezone(ET).date().toordinal() - days).isoformat()
    evs = [json.loads(x) for x in (path or JOURNAL).read_text().splitlines() if x.strip()] if (path or JOURNAL).exists() else []
    evs = [e for e in evs if datetime.fromisoformat(e["ts"]).astimezone(ET).date().isoformat() >= since]
    day_of = lambda e: datetime.fromisoformat(e["ts"]).astimezone(ET).date().isoformat()
    bars, cache = {}, {}

    def get(t, d):
        if (t, d) not in cache:
            try:
                cache[(t, d)] = fetch(t, d) or None
            except Exception:
                cache[(t, d)] = None
        return cache[(t, d)]

    cards = {}
    for e in evs:
        if e["type"] == "card":
            cards[(e["card_day"], e["ticker"])] = e                  # последняя карточка дня (после пересчёта)
    L = [f"📒 Проверка метода дня за {days} дн. (с {since}) · метод на проверке"]
    n = inr = zone = stop = 0
    errs, srcs = [], set()
    for (d, t), c in sorted(cards.items()):
        b = get(t, d)
        if not b:
            continue
        hi, lo = b["hi"], b["lo"]
        srcs.add(b["src"])
        n += 1
        inr += lo >= c["pc"] - c["move"] and hi <= c["pc"] + c["move"]
        zone += lo <= c["hi"]
        stop += lo < c["break"]
        errs.append(abs(lo - (c["pc"] - c["move"])) / c["move"])
    if n:
        L.append(f"Карточек {n}: день уложился в ожидаемый ход {inr}/{n} · лой дошёл до зоны {zone}/{n} · "
                 f"ниже стопа {stop}/{n} · ошибка лоя ≈{sum(errs) / n:.2f} хода")
    else:
        L.append("Карточек с данными нет")
    sig = [e for e in evs if e["type"] == "signal" and e.get("price")]
    if sig:
        L.append("Сигналы (цена → до закрытия · лучший ход после · худший ход после, со стороны позиции/входа):")
    agg = {}
    for e in sig:
        b = get(e["ticker"], day_of(e))
        ts = datetime.fromisoformat(e["ts"])
        after = [x for x in (b or {"bars": []})["bars"] if x[0] >= ts]
        srcs.add(b["src"]) if b else None
        if not after:
            continue
        side, px = e.get("side", 1), e["price"]
        # вход/дно — выигрыш, если цена потом росла; хай по позиции — «прав», если потом падала (для пута — зеркально)
        k = -side if e["kind"] in ("top", "dayhigh") else side
        close = k * (after[-1][3] / px - 1)
        best = max(k * (x[1 if k > 0 else 2] / px - 1) for x in after)
        worst = min(k * (x[2 if k > 0 else 1] / px - 1) for x in after)
        agg.setdefault(e["kind"], []).append(close)
        L.append(f"  {day_of(e)} {ts.astimezone(ET):%H:%M} {e['ticker']} {e['kind']} {px:g} → {close:+.1%} · "
                 f"{best:+.1%} · {worst:+.1%} · live {e.get('live') or '—'}")
    for kind, v in sorted(agg.items()):
        L.append(f"  итого {kind}: {len(v)}, в плюс к закрытию {sum(x > 0 for x in v)}/{len(v)}, среднее {sum(v) / len(v):+.1%}")
    offs = [e for e in evs if e["type"] == "official"]
    for e in [x for x in evs if x["type"] == "live"]:
        ts = datetime.fromisoformat(e["ts"])
        nxt = next((o for o in offs if datetime.fromisoformat(o["ts"]) >= ts and o["regime"] == e["regime"]), None)
        lead = f"светофор через {(datetime.fromisoformat(nxt['ts']) - ts).total_seconds() / 60:.0f} мин" if nxt else "светофор не подтвердил"
        L.append(f"  🔄 {ts.astimezone(ET):%d.%m %H:%M} live → {e['regime']} · {lead}")
    if srcs:
        L.append("Данные: " + ", ".join(sorted(srcs)))
    return "\n".join(L)


def run():
    sys.path.insert(0, str(HERE))
    import news_queue
    news_queue.load_env()
    st = load(STATE, {})
    while True:
        now = datetime.now(timezone.utc)
        try:
            w = load(WATCH, {"positions": [], "candidates": []})
            quotes = load(QUOTES, {"quotes": {}})["quotes"]
            for key, text in evaluate(w, quotes, st, now):
                try:
                    t, kind = key.split(":", 1)
                    news_queue.send(text, **({"kind": t} if t in ("live", "mvp") else {"ticker": t, "kind": kind}))
                except Exception:
                    if key in st["fired"]:
                        st["fired"].remove(key)      # не ушло — повторим на следующем круге
                    raise
                print(f"{now:%F %T} {key}", flush=True)
                log_signal(key, text, w, quotes, st, now)
            official = next((r.get("regime") for r in load(REGIME, {"rows": []})["rows"] if r.get("track") == "Финусловия"), None)
            if official and st.get("official") != official:
                if st.get("official"):
                    jlog({"type": "official", "regime": official, "was": st["official"]}, now)
                st["official"] = official
        except Exception as e:  # битый файл, сеть — следующий круг; health видит пульс
            print(f"{now:%F %T} ошибка: {type(e).__name__}: {str(e)[:200]}", flush=True)
        save(STATE, st)
        time.sleep(10)


if __name__ == "__main__":
    if sys.argv[1:2] == ["report"]:
        a = [x for x in sys.argv[2:] if x != "--send"]
        text = report(int(a[0]) if a else 14)
        print(text)
        if "--send" in sys.argv:
            sys.path.insert(0, str(HERE))
            import news_queue
            news_queue.load_env()
            news_queue.send(text)
    elif sys.argv[1:2] == ["list"]:     # что на охране — для Пульса (invest-ctl guard)
        print(summary(load(WATCH, {"positions": [], "candidates": []}), load(QUOTES, {"quotes": {}})["quotes"]))
    else:
        run()
