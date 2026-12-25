"""Пульт разворота: светофор по двум трекам (финусловия и ИИ) + сигнал, если что-то сменило цвет.

Запуск:  "$INVEST_PY" .claude/skills/entry-timing/market_regime.py [--json PATH]
Состояние прошлого прогона — ~/.cache/invest-regime/state.json.
Строки "CHANGED:" в выводе = лампа, режим трека или событие календаря.
--json PATH пишет {rows, meta} для панели «Пульт разворота» на claude.ai.
"""
import json
import os
import sys
import urllib.parse
import urllib.request
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import yfinance as yf

from market_days import at_close, is_open
from tv_quotes import overlay as tv_overlay

ET = ZoneInfo("America/New_York")

# Именованные уровни из разбора 18.11.2026 — пересматривать при смене структуры.
LEVELS = {
    "spx_low": 6882.7,      # минимум 20.11 (лой дня; до 16.12 стоял 7285.8 от 18.11 — устарел, лампа горела зря)
    "spx_up": 7515.6,       # максимум 16.11
    "ndx_low": 24910.5,     # минимум 20.11 (лой дня; до 16.12 стоял 26580.9 от 17.11)
    "sox_low": 8997.4,      # минимум 5.11 — «высший минимум» лидеров
    "smh_low": 445.32,      # минимум 17.11
    "nvda_low": 148.80,     # минимум 12.11
    "mu_low": 666.88,       # минимум 17.11
    "dram_low": 37.05,      # минимум 17.11
    "nbis_low": 100.80,     # минимум 18.11
    "crwv_low": 46.63,      # минимум 18.11
    "ant_ipo": 83.0,        # цена IPO Anthropic 18.11 — тест открытости рынка капитала для ИИ
}

# Календарь событий (дата по ET, подпись). Предупреждение: за ≤5 дней и в сам день — по разу.
EVENTS = [
    ("2026-11-19", "аукцион кредитов на ДЦ $500M (neocloud-финансирование)"),
    ("2026-11-25", "PCE за октябрь + ВВП Q3 (2-я оценка), 8:30 ET / 16:30 МСК"),
    ("2026-11-27", "короткая сессия до 13:00 ET + экспирация твоей серии 27.11"),
    ("2026-12-04", "Nonfarm payrolls за ноябрь, 8:30 ET — последний перед FOMC"),
    ("2026-12-08", "разлок SPCX (~798M акций)"),
    ("2026-12-09", "FOMC: решение 14:00 ET / 22:00 МСК + dot plot (рынок ждёт +25, Уоллер за +50) — развилка конца Ф1"),
    ("2026-12-10", "CPI за ноябрь, 8:30 ET + ~ORCL FQ2 (капекс FY27 $90–95B держат?) + ~TSMC продажи за ноябрь"),
    ("2026-12-17", "отчёт MU (~, сверить дату) — за день до экспирации 18.12"),
    ("2026-12-23", "PCE за ноябрь + ВВП Q3 (3-я оценка)"),
    ("2027-01-15", "~TSMC Q4 + гайд 2027 по ИИ — первый жёсткий сигнал Ф2 (капекс)"),
    ("2027-01-28", "~MSFT/META/GOOGL/AMZN Q4: капекс-гайды 2027 — развилка Ф2 гипотезы (даты сверить)"),
]

STATE = Path.home() / ".cache" / "invest-regime" / "state.json"
JOURNAL = STATE.parent / "journal.md"   # строка на каждый прогон
HISTORY = STATE.parent / "history.jsonl"  # все лампы с цифрами на каждый прогон — для статистики
T = ["^GSPC", "^NDX", "^VIX", "^VIX9D", "^VIX3M", "HYG", "DX-Y.NYB", "^TNX",
     "^SOX", "SMH", "SPY", "NVDA", "MU", "DRAM", "NBIS", "CRWV", "ANT",
     "BIZD", "GLD", "RSP", "IWD", "IWF", "KRE", "ORCL", "APLD", "OWL", "LQD"]
FIN, AI, HYP = "Финусловия", "ИИ-трек", "Гипотеза"
# Гипотеза 20.11.2026 «двухфазный разбор капекса»: Ф1 — принудительный делевередж переполненных
# трейдов (ИИ + золото) до ~середины декабря, кончается отскоком лидеров; Ф2 (янв–апр 2027) решают
# капекс-гайды гиперскейлеров на 2027: путь 2000 (ротация в стоимость) / капекс держится / 2007 (кредит).
HYG_YEAR_LOW, HYG_LOW_SET = 75.5, "2026-12-17"   # годовой минимум HYG — растяжка ветки 2007; дивиденды после даты вычитаются
# Капекс-гайды и новости компаний — ведутся вручную после отчётов (фундаментальная половина ветки «капекс держится»).
# status: hold = держат/растят (🟢), cut = режут (🔴), иначе ждём (🟡). Цвет — только по официальным цифрам/гайдам,
# новости до отчёта меняют лишь подпись (тон + / − / 0). При правке — scp на сервер рядом со скриптом.
CAPEX_FILE = Path(__file__).with_name("capex_signals.json")
# Кредит стройки ИИ (разбор «Mark to Swap» 28.11.2026): CDS гарантов (ORCL 316 б.п., CRWV 1 145) не видны в HYG/CDX.
# Котировок CDS нет → прокси: корзина плательщиков/кредиторов стройки + HY против IG. События — вручную в CAPEX_FILE["credit"].
BUILD_CREDIT = ["ORCL", "CRWV", "APLD", "OWL"]
# Стратегия 10.12.2026 «лопаты»: бумаги с накоплением (call-screen) берём на пробое, но только когда открыт
# макро-замок — гайд капекса подтвердил ИЛИ финусловия ослабли. Триггеры пробоя — как *-trigger в levels.json.
# Трек живёт отдельно от regimes/lamps в history.jsonl: их читает MVP-движок (эксперимент до 17.12).
ENTRY = "Вход: лопаты"
# Тезис 10.12.2026: рынок развернёт не капекс поставщиков, а новый доход от ИИ у платящих и финансирование не в долг.
# Вердикты ведутся вручную после отчётов: status wave = новая волна (🟢), miss = разочарование (🔴), иначе ждём (🟡).
REV = "Доход ИИ"
REVENUE_FILE = Path(__file__).with_name("ai_revenue.json")
SIDE = (ENTRY, REV)   # треки вне regimes/lamps истории (их читает MVP)
SHOVELS = {"MRVL": 165.8, "COHR": 276.8, "VRT": 188.0, "DELL": 360.7, "AVGO": 346.1}
T += [t for t in SHOVELS if t not in T]


# Гистерезис ламп (Ретро 15.12: SOX 8 смен за день — шум в Пульсе): смена цвета лампы попадает в «смены» только
# после REGIME_CONFIRM прогонов подряд с новым цветом. 1 = без гистерезиса (как было). Режимы треков, вход и
# сами лампы в regime.json/history не задерживаются — только строки смен ламп. Сервер: REGIME_CONFIRM=2 с 16.12.
CONFIRM = int(os.environ.get("REGIME_CONFIRM", "1"))


def confirm_lights(prev, pending, cur, n=None):
    """prev — подтверждённые цвета, pending — {лампа: [кандидат, раз подряд]}, cur — цвета прогона.
    -> (подтверждённые, pending, [(лампа, было, стало)])."""
    n = n or CONFIRM
    out, wait, flips = {}, {}, []
    for name, st in cur.items():
        old = prev.get(name)
        if old in (None, st):
            out[name] = st
            continue
        k = pending[name][1] + 1 if pending.get(name, [None])[0] == st else 1
        if k >= n:
            out[name] = st
            flips.append((name, old, st))
        else:
            out[name], wait[name] = old, [st, k]
    return out, wait, flips


def verdict(colors):
    """Цвета ламп трека → его режим."""
    return "RISK-OFF" if colors.count("off") >= 3 else "RISK-ON" if colors.count("on") >= len(colors) - 2 else "НЕЙТРАЛЬ"


def count_moves(rows, prev_raw, pending, track):
    """Счёт трека сменился — какие лампы его сдвинули: «ИИ-трек 8→9: SOX 🟢 (ещё не подтверждена)» (Ретро 21.12).
    prev_raw — цвета прошлого прогона без гистерезиса; нет их или счёт прежний — None."""
    rs = [r for r in rows if r["track"] == track]
    if not prev_raw or any(r["name"] not in prev_raw for r in rs):
        return None
    was, now = sum(prev_raw[r["name"]] == "on" for r in rs), sum(r["status"] == "on" for r in rs)
    if was == now:
        return None
    icon = {"off": "🔴", "wait": "🟡", "on": "🟢"}
    moved = [f"{r['name']} {icon[r['status']]}" + (" (ещё не подтверждена)" if r["name"] in pending else "")
             for r in rs if (prev_raw[r["name"]] == "on") != (r["status"] == "on")]
    return f"{track} {was}→{now}: {', '.join(moved)}"


def hyp_line(by):
    """Строка гипотезы со счётчиками по цветам ламп {имя: on/wait/off}. Подаются подтверждённые цвета
    (confirm_lights) — иначе счётчик опережает строку смены лампы на прогон (Ретро 17.12, roadmap 2.2б)."""
    n_on = lambda pfx, st="on": sum(s == st for k, s in by.items() if k.startswith(pfx))
    capex = (by["SMH сильнее SPY (10 дн.)"] == "on") + (by["ANT против IPO"] == "on")
    p1 = n_on("Ф1 конец")
    return (f"{'Фаза 1 закончилась → ждём Ф2' if p1 == 3 else 'Фаза 1 (делевередж), признаков конца'} {p1}/3"
            f", пик паники {'ДА' if by['Ф1 пик паники (ранний)'] == 'on' else 'нет'}"
            f" · Ф2: путь 2000 {n_on('Ф2·2000')}/2, капекс держится {capex}/2 (SMH>SPY, ANT>IPO; гайды — вручную),"
            f" 2007 растяжек сработало {n_on('Ф2·2007', 'off')}/{sum(k.startswith('Ф2·2007') for k in by)}"
            f" · гайды: держат {n_on('Ф2·гайд')}, режут {n_on('Ф2·гайд', 'off')}, ждём {n_on('Ф2·гайд', 'wait')}")


def lamp(track, name, value, fmt, green_dir, green_at, red_if, rule):
    """green_dir: 'above' — зелёный выше green_at, 'below' — ниже."""
    green = value > green_at if green_dir == "above" else value < green_at
    status = "on" if green else "off" if red_if else "wait"
    to_green = 0.0 if green else round((green_at / value - 1) * 100, 2)
    return {"track": track, "name": name, "value": round(value, 4), "shown": fmt.format(value),
            "status": status, "green_at": round(green_at, 4), "to_green_pct": to_green, "gap_unit": "%", "rule": rule}


def check(name, value, shown, ok, bad, rule, track=HYP):
    """Лампа гипотезы: 🟢 условие выполнено, 🔴 противоположное, 🟡 между."""
    return {"track": track, "name": name, "value": round(value, 4), "shown": shown,
            "status": "on" if ok else "off" if bad else "wait", "green_at": 0, "to_green_pct": 0.0,
            "gap_unit": "", "rule": rule}


def session_closed():
    """Дневной бар окончательный: биржа закрыта или после 16:30 ET (VIX-индексы закрываются в 16:15 + задержка Yahoo)."""
    now = datetime.now(ET)
    return not is_open(now.date()) or now.strftime("%H:%M") >= at_close("16:30", now.date())


def capex_rows():
    """Лампы «Ф2·гайд · TICKER» из capex_signals.json; нет файла — нет ламп."""
    if not CAPEX_FILE.exists():
        return []
    out = []
    for c in json.loads(CAPEX_FILE.read_text())["companies"]:
        ev = c["next_event"]
        shown = c.get("verdict") or f"ждём {'~' if ev.get('approx') else ''}{ev['date'][8:10]}.{ev['date'][5:7]} {ev['label']}"
        if c.get("news"):
            n = max(c["news"], key=lambda x: x["date"])
            shown += f" · {n['date'][8:10]}.{n['date'][5:7]} ({n['tone']}) {n['text']}"
        st = {"hold": "on", "cut": "off"}.get(c.get("status"), "wait")
        out.append({"track": HYP, "name": f"Ф2·гайд · {c['ticker']}", "value": 0, "shown": shown, "status": st,
                    "green_at": 0, "to_green_pct": 0.0, "gap_unit": "", "rule": c["what"]})
    return out


def revenue_rows():
    """Лампы «Доход ИИ · …» из ai_revenue.json; нет файла — нет ламп."""
    if not REVENUE_FILE.exists():
        return []
    out = []
    for c in json.loads(REVENUE_FILE.read_text())["items"]:
        ev = c.get("next_event")
        shown = c.get("verdict") or (f"ждём {'~' if ev.get('approx') else ''}{ev['date'][8:10]}.{ev['date'][5:7]} {ev['label']}"
                                     if ev else "ждём")
        if c.get("news"):
            n = max(c["news"], key=lambda x: x["date"])
            shown += f" · {n['date'][8:10]}.{n['date'][5:7]} ({n['tone']}) {n['text']}"
        st = {"wave": "on", "miss": "off"}.get(c.get("status"), "wait")
        out.append({"track": REV, "name": f"{REV} · {c['name']}", "value": 0, "shown": shown, "status": st,
                    "green_at": 0, "to_green_pct": 0.0, "gap_unit": "", "rule": c["what"]})
    return out


def credit_rows():
    """Событийные лампы «Ф2·2007 · событие · …» из CAPEX_FILE["credit"]: status hit → 🔴, ok → 🟢, иначе 🟡."""
    if not CAPEX_FILE.exists():
        return []
    out = []
    for c in json.loads(CAPEX_FILE.read_text()).get("credit", []):
        shown = c.get("verdict") or "не случилось"
        if c.get("news"):
            n = max(c["news"], key=lambda x: x["date"])
            shown += f" · {n['date'][8:10]}.{n['date'][5:7]} ({n['tone']}) {n['text']}"
        st = {"ok": "on", "hit": "off"}.get(c.get("status"), "wait")
        out.append({"track": HYP, "name": f"Ф2·2007 · событие · {c['name']}", "value": 0, "shown": shown, "status": st,
                    "green_at": 0, "to_green_pct": 0.0, "gap_unit": "", "rule": c["what"]})
    return out


def lower_peak(curve):
    """Паника волнами (20.11 → 25.11): после первой волны ≥1.30 и отката ≥0.15 повтор слабее 1.30
    и откат от него ≥0.10 → 🟢; повтор снова ≥1.30 → 🔴; иначе 🟡. По закрытиям, окно 15 сессий."""
    c = curve.iloc[-15:]
    v = [float(x) for x in c]
    d = lambda i: f"{c.index[i]:%d.%m}"
    start = next((i for i, x in enumerate(v) if x >= 1.30), None)
    if start is None:
        return "wait", f"первой волны ≥1.30 нет (макс. {max(v):.2f})"
    peak, trough = start, None
    for i in range(start, len(v)):
        if v[i] > v[peak]:
            peak = i
        elif v[i] <= v[peak] - 0.15:
            trough = i
            break
    if trough is None:
        return "wait", f"волна {v[peak]:.2f} ({d(peak)}), отката ≥0.15 ещё нет"
    if trough == len(v) - 1:
        return "wait", f"волна {v[peak]:.2f} ({d(peak)}) → откат {v[trough]:.2f} ({d(trough)}) · повтора нет"
    rs = max(range(trough + 1, len(v)), key=lambda i: v[i])        # повторная волна
    low = min(range(trough, rs), key=lambda i: v[i])               # дно между волнами
    if v[rs] - v[low] < 0.05:   # кривая просто продолжает снижаться — это не повтор
        low = min(range(trough, len(v)), key=lambda i: v[i])
        return "wait", f"волна {v[peak]:.2f} ({d(peak)}) → откат до {v[low]:.2f} ({d(low)}) · повтора нет"
    trough = low
    text = (f"волна {v[peak]:.2f} ({d(peak)}) → откат {v[trough]:.2f} ({d(trough)})"
            f" → повтор {v[rs]:.2f} ({d(rs)}), сейчас {v[-1]:.2f}")
    if v[rs] >= 1.30:
        return "off", text
    return ("on" if rs < len(v) - 1 and v[-1] <= v[rs] - 0.10 else "wait"), text


def main():
    d = {t: yf.Ticker(t).history(period="1y").dropna(subset=["Close"]) for t in T}
    for t in T:  # свежий листинг (ANT): Yahoo отдаёт только 1d/5d
        if d[t].empty:
            d[t] = yf.Ticker(t).history(period="5d").dropna(subset=["Close"])
    import tv_bars
    fresh = tv_bars.swap(d, 252)      # дневки TradingView; Yahoo — резерв (24.12)
    if len(fresh) < len(T):
        print(f"дневки из резерва Yahoo: {', '.join(t for t in T if t not in fresh)}", file=sys.stderr)
    tv = tv_overlay(d)   # последняя цена из TradingView (пустая дневная свеча Yahoo, лаг)
    if tv:
        print(f"TV: последняя цена от TradingView — {len(tv)} тикеров", file=sys.stderr)
    last = {t: float(d[t].Close.iloc[-1]) for t in T}
    # Устаревшие VIX9D/VIX3M: Yahoo (23.11) отдал VIX9D пятничным значением с сегодняшней датой → ложная кривая 1.62
    # и ложный «пик волны». Признак: бар не сегодняшний или close == вчерашний при VIX ±5%+. Тогда кривая — по прошлому дню.
    vix_day, vix_move = d["^VIX"].index[-1].date(), abs(last["^VIX"] / float(d["^VIX"].Close.iloc[-2]) - 1)
    stale = lambda t: d[t].index[-1].date() != vix_day or (
        float(d[t].Close.iloc[-1]) == float(d[t].Close.iloc[-2]) and vix_move > 0.05)
    curve_stale = stale("^VIX9D") or stale("^VIX3M")
    if curve_stale:
        for t in ("^VIX9D", "^VIX3M"):
            if d[t].index[-1].date() == vix_day:
                d[t] = d[t].iloc[:-1]
            last[t] = float(d[t].Close.iloc[-1])
    ma = lambda t, n: float(d[t].Close.rolling(n).mean().iloc[-1])
    lo20 = lambda t: float(d[t].Low.iloc[-21:-1].min())   # минимум 20 дней без сегодня
    hi20 = lambda t: float(d[t].High.iloc[-21:-1].max())
    div = d["HYG"].get("Dividends")   # 18.12: −$0.421 дивиденда опустили цену без движения рынка (Ретро 21.12)
    hyg_low = HYG_YEAR_LOW - (0 if div is None else float(div[div.index.strftime("%Y-%m-%d") > HYG_LOW_SET].sum()))
    r10 = lambda t: last[t] / float(d[t].Close.iloc[-11]) - 1
    L = LEVELS

    v9v3 = last["^VIX9D"] / last["^VIX3M"]
    rel = (r10("SMH") - r10("SPY")) * 100
    rows = [
        lamp(FIN, "S&P 500", last["^GSPC"], "{:,.0f}", "above", L["spx_up"], last["^GSPC"] < L["spx_low"],
             f"🟢 выше {L['spx_up']:,.0f} (макс. 16.11) · 🔴 ниже {L['spx_low']:,.0f} (мин. 20.11)"),
        lamp(FIN, "NDX", last["^NDX"], "{:,.0f}", "above", ma("^NDX", 200), last["^NDX"] < L["ndx_low"],
             f"🟢 выше 200д · 🔴 ниже {L['ndx_low']:,.0f} (мин. 20.11)"),
        lamp(FIN, "VIX", last["^VIX"], "{:.1f}", "below", 20, last["^VIX"] > 28, "🟢 ниже 20 · 🔴 выше 28"),
        lamp(FIN, "Кривая VIX 9д/3м", v9v3, "{:.2f}", "below", 0.95, v9v3 > 1.10,
             "🟢 ниже 0.95 (норма) · 🔴 выше 1.10 (паника)"),
        lamp(FIN, "HYG · кредит", last["HYG"], "{:.2f}", "above", ma("HYG", 50), last["HYG"] < lo20("HYG"),
             f"🟢 выше 50д · 🔴 ниже 20д-минимума {lo20('HYG'):.2f}"),
        lamp(FIN, "Доллар DXY", last["DX-Y.NYB"], "{:.2f}", "below", ma("DX-Y.NYB", 50),
             last["DX-Y.NYB"] > hi20("DX-Y.NYB"), f"🟢 ниже 50д · 🔴 выше 20д-максимума {hi20('DX-Y.NYB'):.2f}"),
        lamp(FIN, "10-летние UST", last["^TNX"], "{:.2f}%", "below", 4.90, last["^TNX"] > 5.15,
             "🟢 ниже 4.90% · 🔴 выше 5.15%"),
        lamp(FIN, "BIZD · частный кредит", last["BIZD"], "{:.2f}", "above", ma("BIZD", 50),
             last["BIZD"] < lo20("BIZD"), f"🟢 выше 50д · 🔴 ниже 20д-минимума {lo20('BIZD'):.2f}"),
        lamp(FIN, "GLD · делевередж", last["GLD"], "${:.2f}", "above", ma("GLD", 20), last["GLD"] < lo20("GLD"),
             f"🟢 выше 20д (распродажа выигрышей кончилась) · 🔴 ниже 20д-минимума {lo20('GLD'):.2f}"),
        lamp(AI, "SOX · лидеры", last["^SOX"], "{:,.0f}", "above", ma("^SOX", 50), last["^SOX"] < L["sox_low"],
             f"🟢 выше 50д · 🔴 ниже {L['sox_low']:,.0f} (высший минимум 5.11)"),
        lamp(AI, "SMH", last["SMH"], "${:.2f}", "above", ma("SMH", 20), last["SMH"] < L["smh_low"],
             f"🟢 выше 20д · 🔴 ниже ${L['smh_low']}"),
        {**lamp(AI, "SMH сильнее SPY (10 дн.)", rel + 100, "", "above", 100, rel < -5,
                "🟢 SMH обгоняет рынок · 🔴 отстаёт больше чем на 5 п.п."),
         "value": round(rel, 2), "green_at": 0, "gap_unit": "п.п.", "shown": f"{rel:+.1f} п.п.", "to_green_pct": 0.0 if rel > 0 else round(-rel, 2)},
        lamp(AI, "NVDA", last["NVDA"], "${:.2f}", "above", ma("NVDA", 20), last["NVDA"] < L["nvda_low"],
             f"🟢 выше 20д · 🔴 ниже ${L['nvda_low']} (мин. 12.11)"),
        lamp(AI, "MU", last["MU"], "${:.2f}", "above", ma("MU", 20), last["MU"] < L["mu_low"],
             f"🟢 выше 20д · 🔴 ниже ${L['mu_low']}"),
        lamp(AI, "DRAM", last["DRAM"], "${:.2f}", "above", ma("DRAM", 20), last["DRAM"] < L["dram_low"],
             f"🟢 выше 20д · 🔴 ниже ${L['dram_low']}"),
        lamp(AI, "NBIS", last["NBIS"], "${:.2f}", "above", ma("NBIS", 20), last["NBIS"] < L["nbis_low"],
             f"🟢 выше 20д · 🔴 ниже ${L['nbis_low']}"),
        lamp(AI, "CRWV", last["CRWV"], "${:.2f}", "above", ma("CRWV", 20), last["CRWV"] < L["crwv_low"],
             f"🟢 выше 20д · 🔴 ниже ${L['crwv_low']}"),
        lamp(AI, "ANT против IPO", last["ANT"], "${:.2f}", "above", L["ant_ipo"], last["ANT"] < L["ant_ipo"],
             f"🟢 выше цены IPO ${L['ant_ipo']:.0f} — рынок капитала для ИИ открыт · 🔴 ниже — аппетит насыщен"),
    ]
    r3 = lambda t: last[t] / float(d[t].Close.iloc[-4]) - 1
    relp = lambda a, b: (r10(a) - r10(b)) * 100
    dd60 = lambda t: (last[t] / float(d[t].Close.iloc[-60:].max()) - 1) * 100
    # GLD: сколько последних сессий подряд без нового 10д-минимума + дата/значение последнего нового минимума.
    gl = d["GLD"].Low
    new_low = [i for i in range(len(gl) - 13, len(gl)) if float(gl.iloc[i]) <= float(gl.iloc[i - 10:i].min())]
    gld_streak = len(gl) - 1 - new_low[-1] if new_low else 13
    gld_last_low = f"посл. новый минимум {float(gl.iloc[new_low[-1]]):.2f} ({gl.index[new_low[-1]]:%d.%m})" if new_low else "новых минимумов 13 сессий нет"
    rsp, iwd, bk = relp("RSP", "SPY"), relp("IWD", "IWF"), min(dd60("BIZD"), dd60("KRE"))
    # Корзина кредита стройки: среднее из нормированных на 60 сессий назад закрытий; HY против IG — HYG/LQD.
    bc = sum(d[t].Close.iloc[-61:] / float(d[t].Close.iloc[-61]) for t in BUILD_CREDIT).dropna() / len(BUILD_CREDIT)
    hl = (d["HYG"].Close / d["LQD"].Close).dropna()
    above_lo = lambda x: (float(x.iloc[-1]) > float(x.rolling(20).mean().iloc[-1]), float(x.iloc[-1]) < float(x.iloc[-21:-1].min()))
    # Пик паники (опережающий): кривая VIX в этой волне (7 сессий) была ≥1.30 и откатилась на ≥0.15.
    # Бэктест 2018–2026 (12 сигналов): SMH +20д медиана +6.6%, в плюсе 83%, на ~5 сессий раньше «кривая <1.0».
    # Мягкий вариант (≥1.10/−0.10 + капит-день/разворот VIX) — медиана −0.5%, отброшен; капит-день — справкой.
    # Цвет — только по закрытиям (как в бэктесте): пока сессия не закрыта, сегодняшний бар — «предварительно».
    # 23.11 внутри дня лампа мигнула 🟢 (9:50) → 🟡 (10:09) — отсюда правило.
    curve = (d["^VIX9D"].Close / d["^VIX3M"].Close).dropna()
    live_max = max(float(curve.iloc[-7:].max()), v9v3)
    live_rolled = live_max >= 1.30 and v9v3 <= live_max - 0.15
    done = curve if session_closed() else curve[curve.index.date < datetime.now(ET).date()]
    c_last, cmax = float(done.iloc[-1]), float(done.iloc[-7:].max())
    deep, rolled = cmax >= 1.30, cmax >= 1.30 and c_last <= cmax - 0.15
    intraday = "" if len(done) == len(curve) else (
        f" · внутри дня {v9v3:.2f}" + (" — предварительно 🟢, цвет по закрытию" if live_rolled and not rolled else ""))
    sm, vx = d["SMH"], d["^VIX"]
    capit = any(sm.Volume.iloc[i] > 2 * sm.Volume.iloc[i - 20:i].mean() and sm.Close.iloc[i] / sm.Close.iloc[i - 1] - 1 <= -0.03
                for i in range(-3, 0))
    vrev = any(vx.High.iloc[i] >= vx.High.iloc[i - 20:i].max() and vx.Close.iloc[i] < vx.Open.iloc[i] for i in range(-3, 0))
    rows += [
        check("Ф1 пик паники (ранний)", c_last, f"по закрытию {c_last:.2f} ({done.index[-1]:%d.%m}), макс. волны {cmax:.2f} ({done.iloc[-7:].idxmax():%d.%m}){intraday}"
              f"{' · капит-день SMH' if capit else ''}{' · разворот VIX' if vrev else ''}",
              rolled, not deep, "По закрытиям: 🟢 пик волны ≥1.30 и откат ≥0.15 · 🟡 пик ≥1.30, отката ещё нет · "
              "🔴 паника не дошла до 1.30 (слабые пики дают слабые отскоки)"),
        check("Ф1 пик паники ниже прошлого", c_last, lower_peak(done)[1] + (intraday and f" · внутри дня {v9v3:.2f}"),
              lower_peak(done)[0] == "on", lower_peak(done)[0] == "off",
              "По закрытиям, 15 сессий: 🟢 после волны ≥1.30 и отката ≥0.15 повтор не дошёл до 1.30 и откатился на ≥0.10 · "
              "🟡 повтора нет или он ещё идёт · 🔴 повтор снова ≥1.30 — паника не слабеет"),
        check("Ф1 конец · кривая VIX < 1.0", v9v3, f"{v9v3:.2f} (бар {d['^VIX9D'].index[-1]:%d.%m})", v9v3 < 1.0, v9v3 > 1.10,
              "🟢 ниже 1.0 — паника ушла из ближних сроков · 🔴 выше 1.10"),
        check("Ф1 конец · GLD перестал падать", last["GLD"],
              f"{min(gld_streak, 3)} из 3 сессий без нового 10д-минимума · {gld_last_low} · сейчас ${last['GLD']:.2f}",
              gld_streak >= 3, gld_streak < 3,
              "🟢 3 сессии подряд без нового 10д-минимума · 🔴 новый 10д-минимум был в последних 3 сессиях"),
        check("Ф1 конец · RSP и SPY растут вместе (3 дн.)", r3("SPY") * 100, f"от закрытия {d['SPY'].index[-4]:%d.%m}: SPY {r3('SPY'):+.1%}, RSP {r3('RSP'):+.1%}",
              r3("SPY") > 0 and r3("RSP") > 0, r3("SPY") < 0 and r3("RSP") < 0, "🟢 оба в плюсе · 🔴 оба в минусе"),
        check("Ф2·2000 · RSP сильнее SPY (10 дн.)", rsp, f"{rsp:+.1f} п.п.", rsp > 1, rsp < -1,
              "🟢 равные веса обгоняют (ротация) >1 п.п. · 🔴 лидеры снова ведут"),
        check("Ф2·2000 · стоимость IWD сильнее роста IWF (10 дн.)", iwd, f"{iwd:+.1f} п.п.", iwd > 1, iwd < -1,
              "🟢 стоимость обгоняет >1 п.п. · 🔴 рост обгоняет"),
        check("Ф2·2007 · HYG над годовым минимумом", last["HYG"], f"{last['HYG']:.2f}", last["HYG"] > hyg_low + 0.5,
              last["HYG"] < hyg_low, f"🟢 выше {hyg_low + 0.5:.2f} · 🔴 ниже {hyg_low:.2f} — кредитный хвост"),
        check("Ф2·2007 · BIZD/KRE просадка от 60д-макс.", bk, f"{bk:.1f}%", bk > -5, bk < -10,
              "🟢 мельче −5% · 🔴 глубже −10% — частный кредит/банки ломаются"),
        check("Ф2·2007 · кредит стройки (ORCL/CRWV/APLD/OWL)", float(bc.iloc[-1]),
              f"{float(bc.iloc[-1]) - 1:+.1%} за 60 сес. · 20д-мин. {float(bc.iloc[-21:-1].min()) - 1:+.1%} · "
              + ", ".join(f"{t} {r10(t):+.0%}" for t in BUILD_CREDIT) + " (10 дн.)",
              *above_lo(bc), "Прокси CDS гарантов (Mark to Swap): 🟢 корзина выше 20д · 🔴 ниже 20д-минимума — стройку переоценивают"),
        check("Ф2·2007 · HY против IG (HYG/LQD)", float(hl.iloc[-1]), f"{float(hl.iloc[-1]):.4f} · 20д-мин. {float(hl.iloc[-21:-1].min()):.4f}",
              *above_lo(hl), "🟢 HY не хуже IG (выше 20д) · 🔴 ниже 20д-минимума — спред HY расширяется"),
    ]
    rows += capex_rows() + credit_rows() + revenue_rows()
    # Трек «Вход: лопаты»: макро-замок (финусловия ИЛИ гайд) + пробой хотя бы одной бумаги.
    fx = [(last["DX-Y.NYB"] < hi20("DX-Y.NYB"), f"DXY {last['DX-Y.NYB']:.2f} {'<' if last['DX-Y.NYB'] < hi20('DX-Y.NYB') else '≥'} {hi20('DX-Y.NYB'):.2f}"),
          (last["^TNX"] < 4.90, f"10y {last['^TNX']:.2f}% {'<' if last['^TNX'] < 4.90 else '≥'} 4.90%"),
          (v9v3 < 1.0, f"кривая VIX {v9v3:.2f} {'<' if v9v3 < 1.0 else '≥'} 1.0")]
    n_fx = sum(ok for ok, _ in fx)
    comp = json.loads(CAPEX_FILE.read_text())["companies"] if CAPEX_FILE.exists() else []
    holds = [c["ticker"] for c in comp if c.get("status") == "hold"]
    cuts = [c["ticker"] for c in comp if c.get("status") == "cut"]
    smh_on = next(r for r in rows if r["name"] == "SMH")["status"] == "on"   # сектор отреагировал на гайды
    guide_on = bool(holds) and not cuts and smh_on
    waves = [r["name"].split(" · ", 1)[1] for r in rows if r["track"] == REV and r["status"] == "on"]
    misses = [r["name"].split(" · ", 1)[1] for r in rows if r["track"] == REV and r["status"] == "off"]
    rev_on = bool(waves) and not misses and smh_on
    above = [t for t, p in SHOVELS.items() if last[t] > p]
    above20 = sum(last[t] > ma(t, 20) for t in SHOVELS)
    rows += [
        check("Финусловия ослабли (DXY · 10y · кривая VIX)", n_fx, f"{n_fx}/3: " + " · ".join(s for _, s in fx),
              n_fx == 3, n_fx <= 1, "🟢 все три: DXY ниже 20д-максимума, 10y ниже 4.90%, кривая VIX 9д/3м ниже 1.0 · "
              "🟡 два из трёх · 🔴 выполнено ≤1", ENTRY),
        check("Гайд капекса подтвердил", len(holds) - len(cuts),
              f"держат {', '.join(holds) or '—'} · режут {', '.join(cuts) or '—'} · реакция SMH "
              f"{'✓' if smh_on else '✗'} ${last['SMH']:.2f} к 20д ${ma('SMH', 20):.2f}",
              guide_on, bool(cuts), "Вердикты Ф2·гайд + реакция сектора: 🟢 есть «держат», нет «режут» и SMH выше 20д "
              "(гайд сломал настроение) · 🟡 гайды есть, рынок не развернулся · 🔴 кто-то режет", ENTRY),
        check("Доход ИИ подтвердил", len(waves) - len(misses),
              f"волна {', '.join(waves) or '—'} · разочарование {', '.join(misses) or '—'} · реакция SMH {'✓' if smh_on else '✗'}",
              rev_on, bool(misses), "Трек «Доход ИИ» + реакция сектора: 🟢 есть новая волна, нет разочарований и SMH выше 20д · "
              "🟡 ждём или рынок не развернулся · 🔴 у кого-то разочарование", ENTRY),
        check("Пробой бумаг (MRVL/COHR/VRT/DELL/AVGO)", len(above),
              f"выше триггера {len(above)}/{len(SHOVELS)}{': ' + ', '.join(above) if above else ''} · выше 20д {above20}/{len(SHOVELS)} · "
              + ", ".join(f"{t} {last[t]:.1f}/{p:g}" for t, p in SHOVELS.items()),
              bool(above), not above and above20 < len(SHOVELS) / 2,
              "🟢 хотя бы одна выше своего триггера пробоя (внутри дня — предварительно, вход по закрытию в стороже) · "
              "🟡 пробоев нет, большинство выше 20д · 🔴 пробоев нет, большинство ниже 20д", ENTRY),
    ]
    macro = n_fx == 3 or guide_on or rev_on
    n_rev = sum(r["track"] == REV for r in rows)
    rev_line = f"{REV}: волна {len(waves)}/{n_rev}{': ' + ', '.join(waves) if waves else ''}, разочарований {len(misses)}"
    entry = "ОТКРЫТ" if macro and above else "ЗАМОК ОТКРЫТ, ждём пробоя" if macro else "ЖДЁМ"
    entry_line = (f"{ENTRY}: {entry} — финусловия {n_fx}/3 · гайд {'+' + ','.join(holds) if holds else '—'}"
                  f"{' −' + ','.join(cuts) if cuts else ''}{' (SMH ✗ — рынок не развернулся)' if holds and not smh_on else ''} · доход {'+' + ','.join(waves) if waves else '—'}{' −' + ','.join(misses) if misses else ''} · пробоев {len(above)}/{len(SHOVELS)}")
    if curve_stale:
        for r in rows:
            if "кривая" in r["name"].lower() or "пик паники" in r["name"]:
                r["shown"] += f" ⏸ VIX9D/3M устарели — по {d['^VIX9D'].index[-1]:%d.%m}"
    prev = json.loads(STATE.read_text()) if STATE.exists() else {}
    lights, pending, flips = confirm_lights(prev.get("lights", {}), prev.get("pending", {}),
                                            {r["name"]: r["status"] for r in rows})
    hyp = hyp_line(lights)   # счётчики — из подтверждённых цветов, как строки смен (Ретро 17.12)

    # Вывод и счёт темы ИИ — по подтверждённым цветам: 24.12 одна неподтверждённая NBIS развернула заголовок за полчаса.
    color = lambda r: lights[r["name"]] if r["track"] == AI else r["status"]

    regimes = {t: verdict([color(r) for r in rows if r["track"] == t]) for t in (FIN, AI)}
    icon = {"off": "🔴", "wait": "🟡", "on": "🟢"}
    now_et = datetime.now(ET)
    for track in (FIN, AI):
        rs = [r for r in rows if r["track"] == track]
        print(f"{track}: {regimes[track]} — включилось {sum(color(r) == 'on' for r in rs)}/{len(rs)}")
        for r in rs:
            gap = "" if r["status"] == "on" else f" | до 🟢 {r['to_green_pct']:+.1f}%"
            print(f"  {icon[r['status']]} {r['name']}: {r['shown']}{gap}")
    print(f"{HYP}: {hyp}")
    for r in rows:
        if r["track"] == HYP:
            print(f"  {icon[r['status']]} {r['name']}: {r['shown']}")
    print(rev_line)
    for r in rows:
        if r["track"] == REV:
            print(f"  {icon[r['status']]} {r['name']}: {r['shown']}")
    print(entry_line)
    for r in rows:
        if r["track"] == ENTRY:
            print(f"  {icon[r['status']]} {r['name']}: {r['shown']}")

    changed = []
    warned = set(prev.get("warned", []))
    for ds, label in EVENTS:
        days = (date.fromisoformat(ds) - now_et.date()).days
        if 0 <= days <= 7:
            print(f"  📅 {ds} (через {days} дн.): {label}")
        for key, hit in ((f"{ds}|5d", 1 <= days <= 5), (f"{ds}|day", days == 0)):
            if hit and key not in warned:
                changed.append(f"событие {'СЕГОДНЯ' if days == 0 else f'через {days} дн.'} — {label}")
                warned.add(key)
    for track, reg in regimes.items():
        if prev.get("regimes", {}).get(track) not in (None, reg):
            why = [f"{r['name']} {icon[old]} → {icon[st]}" for r in rows for name, old, st in flips if r["track"] == track == AI and r["name"] == name]
            changed.append(f"{track} {prev['regimes'][track]} → {reg}" + (f": {', '.join(why)}" if why else ""))
    if prev.get("entry") not in (None, entry):
        changed.append(f"{ENTRY} {prev['entry']} → {entry}")
    changed += [f"{name} {icon.get(old, old)} → {icon[st]}" for name, old, st in flips]
    for c in changed:
        print(f"CHANGED: {c}")
    STATE.parent.mkdir(parents=True, exist_ok=True)
    STATE.write_text(json.dumps({"regimes": regimes, "entry": entry, "lights": lights, "pending": pending, "warned": sorted(warned),
                                 "raw": {r["name"]: r["status"] for r in rows},
                                 "ts": now_et.isoformat()}, ensure_ascii=False))
    counts = " | ".join(f"{t} {regimes[t]} {sum(color(r) == 'on' for r in rows if r['track'] == t)}/"
                        f"{sum(r['track'] == t for r in rows)}" for t in (FIN, AI)) + f"\n{HYP}: {hyp}\n{rev_line}\n{entry_line}"
    if m := count_moves(rows, prev.get("raw"), pending, FIN):
        counts += "\nСчёт: " + m
    if early := [f"{r['name']} {icon[r['status']]}" for r in rows if r["track"] == AI and r["name"] in pending]:
        counts += f"\nПредупреждение: {AI} — {', '.join(early)}, ещё не подтверждено, вывод прежний"
    with JOURNAL.open("a") as f:
        f.write(f"- {now_et:%Y-%m-%d %H:%M} ET | {counts}" + "".join(f"\n  - {c}" for c in changed) + "\n")
    with HISTORY.open("a") as f:
        f.write(json.dumps({"ts": now_et.isoformat(timespec="minutes"), "regimes": regimes, "changed": changed,
                            "lamps": {r["name"]: {"value": r["value"], "status": r["status"]} for r in rows if r["track"] not in SIDE},
                            "entry": {"state": entry, "lamps": {r["name"]: {"value": r["value"], "status": r["status"]}
                                                                for r in rows if r["track"] in SIDE}}},
                           ensure_ascii=False) + "\n")
    # Пуш в Telegram при смене цвета — только если заданы TG_BOT_TOKEN и TG_CHAT_ID (на сервере).
    # TG_OUTBOX (сервер): отчёт ложится в ящик — его забирает «Пульс» Claude одним сообщением с новостями,
    # а если за 20 мин не забрал — досылает news_queue.py flush. Без ящика — прямой пуш, как раньше.
    token, chat = os.environ.get("TG_BOT_TOKEN"), os.environ.get("TG_CHAT_ID")
    outbox = os.environ.get("TG_OUTBOX")
    if changed:
        text = f"🔔 Режим рынка {now_et:%H:%M} ET — смены\n{counts}\n" + "\n".join(f"• {c}" for c in changed)
    else:
        text = f"✓ Режим рынка {now_et:%H:%M} ET — без смен\n{counts}"
    if outbox:
        Path(outbox).mkdir(parents=True, exist_ok=True)
        (Path(outbox) / f"{now_et:%Y%m%dT%H%M}-1-regime.txt").write_text(text)
        print(f"ящик: режим ({len(changed)} смен)")
    elif token and chat:
        try:
            urllib.request.urlopen(f"https://api.telegram.org/bot{token}/sendMessage",
                                   urllib.parse.urlencode({"chat_id": chat, "text": text,
                                                           "disable_notification": "false" if changed else "true"}).encode(),
                                   timeout=15)
            print(f"TG: отправлено ({len(changed)} смен)")
        except Exception as e:
            print(f"TG: ошибка {type(e).__name__} {getattr(e, 'code', '')}")

    if "--json" in sys.argv:
        stamp = now_et.strftime("%Y-%m-%d %H:%M ET")
        for r in rows:
            r["regime"] = entry if r["track"] == ENTRY else rev_line if r["track"] == REV else regimes.get(r["track"], hyp)
            r["as_of"] = stamp
        meta = [{"label": "Данные", "value": f"yfinance, {stamp}; дневные свечи + последняя цена"},
                {"label": "market_regime.py", "value": Path(__file__).read_text(), "type": "code", "lang": "python"}]
        Path(sys.argv[sys.argv.index("--json") + 1]).write_text(
            json.dumps({"rows": rows, "meta": meta}, ensure_ascii=False))


if __name__ == "__main__":
    main()
