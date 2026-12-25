"""Слои рынка: деньги → тема ИИ → индекс → бумага (без LLM). У каждого слоя — состояние, почему и какой уровень его изменит.

  python layers.py [--asof 2026-12-23] [--text]      # посчитать: JSON или готовый текст; бумаги — watchlist.json
  python layers.py save      # cron после закрытия: посчитать, сохранить и дописать в журнал
  python layers.py show      # последний сохранённый расчёт — для Сводки и Итога дня

Состояние описывает, что есть, и ничего не обещает: различает ли оно будущее, показывает журнал и проверка на истории.
Всё считается по дневкам целыми рядами, поэтому сегодня, повтор и история — один и тот же код.
Объём бумаги делится на медиану по крупным бумагам: перед праздниками он падает у всех, и это не «продавцы закончились».
"""
import json
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from focus import ETF
from market_days import last_session
from market_picture import EDGE, WIN, third

HERE = Path(__file__).resolve().parent
CACHE = Path.home() / ".cache" / "invest-regime"
SAVED, LOG, FRED = CACHE / "layers.json", CACHE / "layers_log.jsonl", CACHE / "fred_liquidity.csv"
WEEK, NOISE = 5, .5             # срок голосования и порог шума в σ недельных изменений
BROAD = ("AAPL MSFT NVDA AMZN GOOGL META AVGO JPM LLY V MA UNH XOM COST WMT PG JNJ HD ORCL BAC ABBV KO NFLX CVX CRM AMD TMO PEP LIN MCD CSCO ACN "
         "ABT WFC ADBE TXN QCOM DHR INTU GE CAT AMAT VZ PFE IBM CMCSA DIS PM NEE UNP RTX LOW SPGI HON GS AMGN T COP BKNG MS AXP ISRG SYK BLK ELV "
         "PGR LMT MDT TJX SCHW MU LRCX ADI GILD C VRTX REGN CB BSX MDLZ DE ADP MO SO DUK CL ITW KLAC INTC USB NKE SBUX F GM UPS FDX BA MMM EMR "
         "ETN PLD AMT EQIX CI CVS MCK HCA SLB EOG OXY FCX NEM").split()
MONEY = [("credit", "кредит (HYG к IEI)", +1), ("vix", "страх (VIX)", -1), ("y10", "ставка 10y", -1), ("usd", "доллар (DXY)", -1)]
MACRO = {"vix": "^VIX", "y10": "^TNX", "usd": "DX-Y.NYB"}
BASE = ["^GSPC", "SPY", "SMH", "HYG", "IEI", *MACRO.values()]


def vote(s, sign, days=WEEK, pct=True):
    """Голос ряда за days сессий: +1 лучше, −1 хуже, 0 в пределах шума; рядом изменение, значение days назад и порог шума."""
    ref = s.shift(days)
    chg = s / ref - 1 if pct else s - ref
    lim = NOISE * chg.rolling(250, min_periods=60).std()
    return pd.DataFrame({"now": s, "ref": ref, "chg": chg, "lim": lim, "side": np.sign(chg) * (chg.abs() > lim) * sign})


def money(px):
    """Слой 1. Три голоса из четырёх в одну сторону — деньги добавляют или забирают."""
    v = {"credit": vote(px["HYG"] / px["IEI"], +1), **{k: vote(px[t], -1, pct=k == "usd") for k, t in MACRO.items()}}
    side = pd.DataFrame({k: x.side for k, x in v.items()})
    up, dn = (side > 0).sum(axis=1), (side < 0).sum(axis=1)
    return pd.Series(np.select([up >= 3, dn >= 3], ["добавляют", "забирают"], "нейтрально"), px.index), v


def above(px, names, n):
    """Доля бумаг (0–1) выше своей n-дневной средней; бумаги без истории не считаются."""
    c = px[[t for t in names if t in px]]
    m = c.rolling(n).mean()
    ok = c.notna() & m.notna()
    return (c > m).where(ok).mean(axis=1), ok.sum(axis=1)


def theme(px, names):
    """Слой 2. Чипы к S&P за 10 сессий и доля бумаг темы выше 20-дневной: согласны — деньги идут или уходят, спорят — стоят."""
    rel = vote(px["SMH"] / px["SPY"], +1, 10)
    share, n = above(px, names, 20)
    st = np.select([(rel.side > 0) & (share >= .6), (rel.side < 0) & (share <= .4)], ["идут", "уходят"], "стоят")
    return pd.Series(st, px.index), rel, share, n


def index(px):
    """Слой 3. Место в диапазоне 25 сессий и поведение за неделю."""
    c = px["^GSPC"]
    hi, lo = c.rolling(WIN).max(), c.rolling(WIN).min()
    pos, day = (c - lo) / (hi - lo), c.pct_change().rolling(20).std() * c
    top5, bot5 = c.rolling(WEEK).max(), c.rolling(WEEK).min()
    ph, pl = hi.shift(), lo.shift()
    calm = (top5 - bot5) <= 2.5 * day
    st = np.select([c > ph, c < pl, (top5 >= hi - EDGE * (hi - lo)) & (top5 - c > 1.5 * day), (bot5 <= lo + EDGE * (hi - lo)) & (c - bot5 > 1.5 * day), calm],
                   ["вышел вверх", "вышел вниз", "отбит от верха", "отскочил от низа", "держит"], "в движении")
    st = np.where((st == "отскочил от низа") & (pos >= 1 - EDGE), "поднялся к верху", np.where((st == "отбит от верха") & (pos <= EDGE), "упал к низу", st))
    return pd.DataFrame({"state": st, "pos": pos, "top": hi, "bottom": lo, "prev_top": ph, "prev_bottom": pl, "day": day}, px.index)


def stocks(o, h, l, c, v, broad):
    """Слой 4. Состояние каждой бумаги: таблица состояний и числа, из которых оно получено."""
    rng = h.rolling(5).max() / l.rolling(5).min() - 1
    quiet = rng < .8 * rng.rolling(120, min_periods=40).median().shift(5)
    raw = v.rolling(5).mean() / v.shift(5).rolling(20).mean()
    vol = raw.div(raw[[t for t in broad if t in raw]].median(axis=1), axis=0)
    dd, low5 = c / h.rolling(40, min_periods=20).max() - 1, l.rolling(5).min()
    nolow = low5 > l.shift(5).rolling(15).min()
    wk = c / c.shift(5) - 1
    st = pd.DataFrame("пауза", c.index, c.columns)
    st = st.mask((wk <= -.04) & (vol >= 1.3) & ~nolow, "продажи на объёме")
    st = st.mask((dd > -.03) & quiet, "держит у верха")
    still = wk.abs() <= .5 * c.pct_change(fill_method=None).rolling(60, min_periods=20).std() * 5 ** .5     # уже выросла — это не удержание
    st = st.mask((dd <= -.07) & quiet & nolow & still, "держит после падения, объём обычный")
    st = st.mask((dd <= -.07) & quiet & nolow & still & (vol < .8), "накопление?")
    return st.where(c.notna()), {"dd": dd, "vol": vol, "wk": wk, "low5": low5, "high5": h.rolling(5).max()}


def reading(m, t, i, pos):
    """Одна фраза по верхним трём слоям; нет согласия — так и сказать."""
    up, dn, low = i in ("вышел вверх", "поднялся к верху"), i in ("вышел вниз", "отбит от верха", "упал к низу"), pos <= 1 / 3
    if m == "забирают" and dn:
        return "деньги уходят, индекс это подтверждает — откат поддержан верхними слоями"
    if low and i in ("держит", "отскочил от низа"):
        return "индекс удержался у низа — смотреть, кто копит, и сигнал страха"
    if m == "добавляют" and t == "идут" and not dn:
        return "деньги добавляют и идут в тему — рост поддержан"
    if t == "идут" and not dn and m != "добавляют":
        return "тянет одна тема, новых денег в рынке не видно — рост держится на ней"
    if m == "добавляют" and not dn:
        return "денег больше, но тема их не получает — рост ищет других лидеров"
    if (up or i == "держит") and pos >= 2 / 3:
        return "индекс держится у верха без новых денег и без темы — ждём, кто сдвинется первым"
    if dn:
        return "индекс слабее, чем верхние слои — откат ими пока не подтверждён"
    return "слои спорят — общего вывода нет"


# После таких дней S&P за 20 сессий шёл сверх обычного, п.: 2010–19 и 2020–26, дней (reports/layers-2026-12-24/check.py)
PAST = {"индекс держится у верха без новых денег и без темы — ждём, кто сдвинется первым": (-.19, 646, -.64, 418),
        "тянет одна тема, новых денег в рынке не видно — рост держится на ней": (-.33, 606, -.07, 431),
        "индекс слабее, чем верхние слои — откат ими пока не подтверждён": (.60, 307, .26, 210),
        "индекс удержался у низа — смотреть, кто копит, и сигнал страха": (1.15, 218, 1.24, 159),
        "деньги уходят, индекс это подтверждает — откат поддержан верхними слоями": (-.36, 115, -.24, 110),
        "денег больше, но тема их не получает — рост ищет других лидеров": (-.42, 123, .91, 78),
        "деньги добавляют и идут в тему — рост поддержан": (.20, 71, 1.20, 78),
        "слои спорят — общего вывода нет": (.04, 406, -.38, 247)}


def history(say):
    a, n, b, m = PAST[say]
    side = "лучше" if a > .3 and b > .3 else "немного лучше" if a > 0 and b > 0 else "немного хуже" if a < 0 and b < 0 else "то лучше, то хуже"
    return (f"На истории после таких дней S&P за месяц шёл {side} обычного: {a:+.1f} п. в 2010–2019 и {b:+.1f} п. в 2020–2026 "
            f"({n} и {m} дней).")


def bad_reports(c, earn, day, keep=20):
    """«Не ловить падение»: отчёт хуже ожиданий и реакция хуже −2 обычных дней, держится keep сессий. earn — {тикер: [(дата реакции, сюрприз %)]}."""
    r, out = c.pct_change(fill_method=None), {}
    sg = r.rolling(60, min_periods=30).std().shift()
    for t, rows in earn.items():
        for d, s in rows if t in c else []:
            k = c.index.searchsorted(pd.Timestamp(d))
            if k < len(c) and s < 0 and 0 <= c.index.searchsorted(day) - k < keep and r[t].iloc[k] < -2 * sg[t].iloc[k]:
                out[t] = f"отчёт {c.index[k]:%d.%m} хуже ожиданий на {abs(s):.0f}%, упала на {abs(r[t].iloc[k]) * 100:.0f}%"
    return out


def earnings(tickers):
    """Прошедшие отчёты из Yahoo: {тикер: [(день реакции, сюрприз %)]}; после закрытия — реакция на следующий день."""
    from concurrent.futures import ThreadPoolExecutor

    import yfinance as yf

    def one(t):
        try:
            d = yf.Ticker(t).get_earnings_dates(limit=8)
        except Exception:      # Yahoo не ответил по бумаге — пометки просто не будет
            d = None
        return t, [] if d is None else [((ts + pd.Timedelta(days=int(ts.hour >= 12))).date(), float(s)) for ts, s in d["Surprise(%)"].dropna().items()]
    with ThreadPoolExecutor(6) as p:
        return dict(p.map(one, tickers))


def f(x, n=0):
    return f"{x:,.{n}f}".replace(",", " ")


def liquidity():
    """Недельные данные FRED, $ млрд: активы ФРС, счёт Минфина, обратное РЕПО. Не ответил — прошлая загрузка; нет и её — None."""
    import urllib.request
    from concurrent.futures import ThreadPoolExecutor

    def one(s):
        with urllib.request.urlopen(f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={s}", timeout=20) as r:
            return pd.read_csv(r, index_col=0, parse_dates=True, na_values=".").iloc[:, 0].dropna()
    try:
        with ThreadPoolExecutor(3) as p:
            a, t, q = p.map(one, ("WALCL", "WDTGAL", "RRPONTSYD"))
        out = {"assets": a / 1e3, "tga": t / 1e3, "rrp": q}
        d = pd.DataFrame({k: v.reindex(out["assets"].index, method="ffill", limit=5) for k, v in out.items()}).dropna()
        CACHE.mkdir(parents=True, exist_ok=True)
        d.to_csv(FRED)
        return d
    except (OSError, ValueError) as e:
        print(f"FRED: {type(e).__name__} — беру прошлую загрузку", file=sys.stderr)
        return pd.read_csv(FRED, index_col=0, parse_dates=True) if FRED.exists() else None


def liquidity_line(d, day):
    """Чистая ликвидность ФРС = активы − счёт Минфина − обратное РЕПО. Пояснение без голоса: на истории связь слабая
    (reports/liquidity-2026-12-24). Данные среды выходят в четверг вечером — раньше пятницы их не показываем."""
    if d is None or (d := d[d.index + pd.Timedelta(days=2) <= day]).shape[0] < 60 or (day - d.index[-1]).days > 21:
        return None
    net = d.assets - d.tga - d.rrp
    part = d.iloc[-1] - d.iloc[-5]
    chg, lim = net.iloc[-1] - net.iloc[-5], NOISE * net.diff(4).tail(156).std()
    s = lambda x: f"{x:+.0f}".replace("-", "−")
    word = "почти без изменений" if abs(chg) <= lim else "выросла" if chg > 0 else "упала"
    return {"date": str(d.index[-1].date()), "net_bln": round(net.iloc[-1]), "chg_4w": round(chg), "chg_13w": round(net.iloc[-1] - net.iloc[-14]), "word": word,
            "text": f"Ликвидность ФРС: ${f(net.iloc[-1])} млрд, за 4 недели {s(chg)} млрд — {word} (активы ФРС {s(part.assets)}, счёт Минфина {s(-part.tga)}, "
                    f"обратное РЕПО {s(-part.rrp)}); данные на {d.index[-1]:%d.%m}, на состояние слоя не влияет"}


def card(bars, names, asof=None, earn=None, liq=None):
    """bars — {'Open': таблица, …, 'Volume'}; names — {'theme': [...], 'watch': [...]}; earn — earnings(); liq — liquidity()."""
    b = {k: (x[x.index <= pd.Timestamp(asof)] if asof else x) for k, x in bars.items()}
    px = b["Close"][b["Close"]["^GSPC"].notna()]
    b = {k: x.reindex(px.index) for k, x in b.items()}
    fill = px.copy()
    fill[list(BASE)] = fill[list(BASE)].ffill(limit=3)
    day, out = px.index[-1], []
    ms, mv = money(fill)
    why, flip = [], []
    for k, name, sign in MONEY:
        r = mv[k].iloc[-1]
        word = {1: "лучше", -1: "хуже", 0: "в пределах шума"}[int(r.side) if r.side == r.side else 0]
        chg = {"credit": f"{r.chg * 100:+.1f}%", "vix": f"{f(r.ref, 1)} → {f(r.now, 1)}", "y10": f"{r.ref:.2f} → {r.now:.2f}%", "usd": f"{f(r.ref, 1)} → {f(r.now, 1)}"}[k]
        why.append(f"{name}: {chg} — {word}")
        if k != "credit" and r.lim == r.lim:
            ref = mv[k].now.iloc[-WEEK]                     # с этим значением сравнит следующая сессия
            bad_at, good_at = (ref * (1 + r.lim), ref * (1 - r.lim)) if k == "usd" else (ref + r.lim, ref - r.lim)
            n = 2 if k == "y10" else 1
            flip.append(f"{name.split(' (')[0]}: выше {f(bad_at, n)} — минус, ниже {f(good_at, n)} — плюс")
    side = [int(mv[k].side.iloc[-1]) if mv[k].side.iloc[-1] == mv[k].side.iloc[-1] else 0 for k, *_ in MONEY]
    up, dn = side.count(1), side.count(-1)
    out.append({"layer": "Деньги", "state": ms.iloc[-1], "why": why, "means": f"за неделю в плюс {up}, в минус {dn} из 4 — " + {
        "добавляют": "условия для риска улучшаются почти везде", "забирают": "условия для риска ухудшаются почти везде",
        "нейтрально": "общего притока нет, показатели тянут в разные стороны" if up and dn else "общего сдвига нет"}[ms.iloc[-1]], "changes": [f"на следующей сессии {x}" if not i else x for i, x in enumerate(flip)] + ["состояние меняют три голоса из четырёх"]})

    if x := liquidity_line(liq, day):
        out[0]["liquidity"] = x

    ts, rel, share, n = theme(fill, names["theme"])
    over = lambda t, k: (fill[t].iloc[-1] / fill[t].iloc[-1 - k] - 1) * 100
    terms = {n: {"SMH": round(over("SMH", k), 1), "S&P 500": round(over("^GSPC", k), 1)} for n, k in (("день", 1), ("неделя", WEEK), ("10 дней", 10))}
    wk = terms["неделя"]["SMH"] - terms["неделя"]["S&P 500"]
    r, c20 = rel.iloc[-1], fill["SMH"].rolling(20).mean().iloc[-1]
    sh, was = share.iloc[-1], share.iloc[-1 - WEEK]
    out.append({"layer": "Тема ИИ", "state": ts.iloc[-1], "terms": terms,
                "week": f"за неделю чипы {'обогнали рынок' if wk > 1 else 'отстали от рынка' if wk < -1 else 'идут вровень с рынком'}: "
                        f"SMH {terms['неделя']['SMH']:+.1f}%, S&P {terms['неделя']['S&P 500']:+.1f}%",
                "means": "за 10 дней: " + {"идут": "чипы обгоняют рынок, и растёт большинство бумаг темы", "уходят": "чипы отстают, и большинство бумаг темы ниже средней"}.get(
                    ts.iloc[-1], "бумаг темы растёт много, но чипы рынок заметно не обгоняют: отскок вместе со всеми, а не приток в тему" if sh >= .6
                    else "растёт меньше половины темы, хотя чипы держатся: тянут единицы" if sh <= .4 else "тема разделилась примерно пополам"),
                "why": [f"чипы к S&P за 10 дней: {r.chg * 100:+.1f} п. — {'сильнее' if r.side > 0 else 'слабее' if r.side < 0 else 'в пределах шума'}",
                        f"выше своей 20-дневной {round(sh * n.iloc[-1])} из {n.iloc[-1]} бумаг темы ({sh:.0%}), неделю назад {was:.0%}"],
                "changes": [f"SMH ниже 20-дневной {f(c20, 0)} (сейчас {f(fill['SMH'].iloc[-1], 0)}) — тема теряет опору" if fill["SMH"].iloc[-1] > c20
                            else f"SMH выше 20-дневной {f(c20, 0)} (сейчас {f(fill['SMH'].iloc[-1], 0)}) — тема возвращается",
                            "«идут» — чипы сильнее S&P и ≥60% бумаг выше средней; «уходят» — слабее и ≤40%"]})

    ix = index(fill)
    r, big, nb = ix.iloc[-1], *above(px, BROAD, 50)
    now, mid = px["^GSPC"].iloc[-1], (r.prev_top + r.prev_bottom) / 2          # границы без последней сессии — те же, что в market_picture
    lv = [(f"закрытие выше {f(r.prev_top)} — выход вверх" if now <= r.prev_top else f"возврат ниже {f(r.prev_top)} — ложный выход"),
          f"ниже середины {f(mid)} — шаг назад", (f"ниже {f(r.prev_bottom)} — выход вниз" if now >= r.prev_bottom else f"возврат выше {f(r.prev_bottom)} — ложный выход вниз")]
    out.append({"layer": "Индекс", "state": f"{third(r.pos)}, {r.state}",
                "means": {"вышел вверх": "диапазон пройден вверх, проверка — удержится ли закрытие над ним", "вышел вниз": "диапазон пройден вниз",
                          "держит": "граница не пройдена, но и продаж от неё нет" if r.pos >= 2 / 3 or r.pos <= 1 / 3 else "стоит в середине, границы далеко",
                          "отбит от верха": "у верха нашлись продавцы", "упал к низу": "за неделю прошёл диапазон сверху вниз",
                          "отскочил от низа": "у низа нашлись покупатели, до верха ещё не дошёл",
                          "поднялся к верху": "за неделю прошёл диапазон снизу вверх"}.get(r.state, "ходит внутри диапазона широкими движениями"),
                "why": [f"S&P {f(now)}: {'выше' if now > r.prev_top else 'ниже' if now < r.prev_bottom else f'{(now - r.prev_bottom) / (r.prev_top - r.prev_bottom):.0%}'} диапазона {f(r.prev_bottom)}–{f(r.prev_top)}", f"обычный дневной ход около {f(r.day)} пунктов",
                        f"крупных бумаг выше 50-дневной {big.iloc[-1]:.0%}, неделю назад {big.iloc[-1 - WEEK]:.0%}"
                        + (" — массовая распродажа, после таких дней отскок был сильнее обычного" if big.iloc[-1] < .2 else "")],
                "changes": lv})

    st, x = stocks(*(b[k] for k in ("Open", "High", "Low", "Close", "Volume")), BROAD)
    groups, bad = {}, bad_reports(b["Close"], earn or {}, day)
    for t in names["watch"]:
        if t not in st or t in ETF or not isinstance(s := st[t].iloc[-1], str):
            continue
        p = {k: float(v[t].iloc[-1]) for k, v in x.items()}
        item = {"ticker": t, "price": round(float(px[t].iloc[-1]), 2), "from_high_pct": round(p["dd"] * 100, 1), "week_pct": round(p["wk"] * 100, 1),
                "volume": round(p["vol"], 2), "broken_below": round(p["low5"], 2), "out_above": round(p["high5"], 2)}
        if t in bad:
            groups.setdefault("не ловить падение", []).append({**item, "why": bad[t]})
        else:
            groups.setdefault(s, []).append(item)
    say = reading(ms.iloc[-1], ts.iloc[-1], r.state, r.pos)
    return {"asof": str(day.date()), "layers": out, "reading": say, "history": history(say),
            "stocks": {k: sorted(v, key=lambda i: i["volume"]) for k, v in groups.items() if k != "пауза"}, "paused": len(groups.get("пауза", []))}


def text(d):
    out = [f"СЛОИ · {d['asof'][8:]}.{d['asof'][5:7]}", f"Вывод: {d['reading']}.", d["history"]]
    for i, l in enumerate(d["layers"], 1):
        out += ["", f"{i}. {l['layer']} — {l['state']}: {l['means']}", *(f"   • {w}" for w in l["why"]), *([f"   • {l['liquidity']['text']}"] if "liquidity" in l else []), f"   Изменит: {'; '.join(l['changes'])}"]
    out += ["", "4. Бумаги"]
    for s in ("накопление?", "держит после падения, объём обычный", "продажи на объёме", "не ловить падение", "держит у верха"):
        for x in d["stocks"].get(s, [])[:5]:
            out.append(f"   • {x['ticker']} {x['price']:g} — {s}: от максимума {x['from_high_pct']:+.0f}%, за неделю {x['week_pct']:+.1f}%, объём ×{x['volume']:.1f} к рынку"
                       + (f"; {x['why']}" if x.get("why") else "") + f". Сломано ниже {x['broken_below']:g}, выход выше {x['out_above']:g}")
    return "\n".join(out + [f"   Остальные {d['paused']} — без признаков."])


def load(tickers, n=420):
    """Дневки: TradingView, чего нет — Yahoo. {'Open': таблица, …}."""
    import tv_bars
    got = tv_bars.load(tickers, "1D", n)
    got = {t: x.set_axis(pd.DatetimeIndex(x.index.date)) for t, x in got.items()}
    if miss := [t for t in tickers if t not in got]:
        import yfinance as yf
        d = yf.download(miss, period="2y", progress=False, auto_adjust=False, group_by="ticker")
        got.update({t: d[t].dropna(subset=["Close"]) for t in miss if t in d.columns.get_level_values(0)})
    return {k: pd.DataFrame({t: x[k] for t, x in got.items() if len(x)}).sort_index() for k in ("Open", "High", "Low", "Close", "Volume")}


def names():
    g = json.loads((HERE / "watchlist.json").read_text())["groups"]
    ai = [t for k, v in g.items() if k.startswith("ИИ") for t in v if t not in ETF]
    return {"theme": ai, "watch": list(dict.fromkeys(t for v in g.values() for t in v if t not in ETF and t.isalpha()))}


def saved():
    return json.loads(SAVED.read_text()) if SAVED.exists() else {}


def compute(asof=None):
    nm = names()
    return card(load(list(dict.fromkeys([*BASE, *BROAD, *nm["theme"], *nm["watch"]]))), nm, asof, earnings(nm["watch"]), liquidity())


def save(now, calc=compute):
    day = last_session(now).isoformat()
    if saved().get("asof") == day:
        return f"{day}: уже посчитано"
    d = calc(day)
    if d["asof"] != day:
        raise SystemExit(f"свечи S&P только до {d['asof']}, нужна сессия {day}")
    CACHE.mkdir(parents=True, exist_ok=True)
    SAVED.write_text(json.dumps(d, ensure_ascii=False, indent=1))
    with LOG.open("a") as fh:
        fh.write(json.dumps({"day": day, "reading": d["reading"], **{x["layer"]: x["state"] for x in d["layers"]},
                             "liquidity": next((x["liquidity"] for x in d["layers"] if "liquidity" in x), None),
                             "stocks": {k: [x["ticker"] for x in v] for k, v in d["stocks"].items()}}, ensure_ascii=False) + "\n")
    return f"{day}: {d['reading']}"


if __name__ == "__main__":
    now = datetime.now(ZoneInfo("America/New_York"))
    if sys.argv[1:2] == ["save"]:
        print(save(now))
        sys.exit(0)
    if sys.argv[1:2] == ["show"]:
        d, day = saved(), last_session(now).isoformat()
        print(json.dumps({**d, "stale": None if d.get("asof") == day else f"расчёт за {d.get('asof')}, а последняя сессия {day}"}, ensure_ascii=False, indent=1))
        sys.exit(0)
    asof = sys.argv[sys.argv.index("--asof") + 1] if "--asof" in sys.argv else None
    d = compute(asof)
    print(text(d) if "--text" in sys.argv else json.dumps(d, ensure_ascii=False, indent=1))
