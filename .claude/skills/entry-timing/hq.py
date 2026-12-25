"""Штаб (платформа v3, этап 0): макро → гипотезы → стратегия → команды ВХОД / ВЫХОД / ПЕРЕСЧЁТ.

Читает пульт (regime.json, пишет market_regime.py --json) и закрытия своих тикеров, правила — hq.json.
Ничего не исполняет: команда — это сигнал Денису. Проект — reports/2026-12-13-platform-design.md.

Запуск:  "$INVEST_PY" .claude/skills/entry-timing/hq.py [--regime PATH]
Черновики вердиктов по лампам (после события с cards в hq.json; цвет ставит только Денис):
  hq.py due                 # JSON: прошедшие события и их карточки без черновика — для задачи «Вердикт»
  hq.py draft FILE          # записать черновики [{event, lamp, status, facts, verdict, news}] и напечатать сообщение
  hq.py apply EVENT [LAMP]  # после «да» Дениса: перенести черновик в ai_revenue.json / capex_signals.json
Позиции (Денис отмечает вход) — ~/.cache/invest-regime/positions.json:
  [{"ticker": "AVGO", "strategy": "strong", "instrument": "спред 350/400", "expiry": "2027-01-15"}]
"""
import json
import os
import re
import sys
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np
import yfinance as yf

from market_regime import ET, session_closed

HERE = Path(__file__).parent
CONFIG = HERE / "hq.json"
DRAFTS = HERE / "verdict_drafts.json"
# Префикс имени лампы → файл ручных вердиктов, список, поле-имя, цвет по status.
CARDS = {"Доход ИИ · ": ("ai_revenue.json", "items", "name", {"wave": "🟢", "miss": "🔴"}),
         "Ф2·гайд · ": ("capex_signals.json", "companies", "ticker", {"hold": "🟢", "cut": "🔴"}),
         "Ф2·2007 · событие · ": ("capex_signals.json", "credit", "name", {"ok": "🟢", "hit": "🔴"})}
STATUSES = {"items": {"wave", "miss", "wait"}, "companies": {"hold", "cut", "wait"}, "credit": {"ok", "hit", "watch"}}
REGIME = Path(os.environ.get("HQ_REGIME", Path(__file__).with_name("regime.json")))
CACHE = Path.home() / ".cache" / "invest-regime"
POSITIONS, STATE, JOURNAL = CACHE / "positions.json", CACHE / "hq_state.json", CACHE / "hq_journal.jsonl"
OPS = {">": lambda a, b: a > b, "<": lambda a, b: a < b}


def tickers(node):
    """Все тикеры, которые нужны условиям и корзинам конфига."""
    if isinstance(node, dict):
        own = [node["ticker"]] if "ticker" in node else list(node.get("ratio", []))
        return own + [t for v in node.values() for t in tickers(v)]
    return [t for v in node for t in tickers(v)] if isinstance(node, list) else []


def closes(d, closed):
    """Закрытия, ставшие окончательными: пока сессия идёт, сегодняшний бар — не закрытие."""
    s = d.Close.dropna()
    return s if closed or s.index[-1].date() < datetime.now(ET).date() else s.iloc[:-1]


class Ctx:
    """Всё, что видит прогон: лампы пульта, цены, серии прогонов (для runs)."""
    def __init__(self, rows, prices, closed, streak):
        self.lamps = {r["name"]: r["status"] for r in rows}
        self.regime = {r["track"]: r.get("regime") for r in rows}
        self.prices, self.closed, self.streak, self.seen = prices, closed, streak, {}

    def value(self, c):
        if "ratio" in c:
            a, b = (self.series(t, c) for t in c["ratio"])
            return float(a.iloc[-1] / b.iloc[-1])
        return float(self.series(c["ticker"], c).iloc[-1])

    def series(self, t, c):
        return self.prices[t].Close.dropna() if c.get("basis") == "live" else closes(self.prices[t], self.closed)

    def ok(self, c):
        """(выполнено, подпись). runs: N — держится N прогонов подряд (гистерезис)."""
        label = c["label"] if "label" in c else None
        if "any" in c:
            raw = any(self.ok(x)[0] for x in c["any"])
        elif "fact" in c:
            raw = bool(c["fact"])
        elif "lamp" in c:
            want = c["is"] if isinstance(c["is"], list) else [c["is"]]
            name = c["lamp"]
            st = [s for k, s in self.lamps.items() if (k.startswith(name[:-1]) if name.endswith("*") else k == name)]
            raw = any(s in want for s in st)
        elif "track_regime" in c:
            raw = self.regime.get(c["track_regime"]) == c["is"]
        elif "entry" in c:
            raw = self.regime.get("Вход: лопаты") in c["entry"]
        else:
            v = self.value(c)
            ref = c.get("value")
            if "set" in c:   # уровень вписан в день set: дивиденды после него опускают цену без движения рынка
                div = self.prices[c["ticker"]].get("Dividends")
                paid = 0 if div is None else float(div[div.index.strftime("%Y-%m-%d") > c["set"]].sum())
                if paid:
                    ref = round(ref - paid, 2)
                    label = f"{label} (с дивидендом {ref:.2f})"
            if "ref" in c:
                t = c["ticker"]
                ref = float(closes(self.prices[t], self.closed).rolling(int(c["ref"][2:])).mean().iloc[-1])
            raw = OPS[c["op"]](v, ref)
        if c.get("runs", 1) > 1:
            n = self.streak.get(c["label"], 0) + 1 if raw else 0
            self.seen[c["label"]] = n
            return n >= c["runs"], label
        return raw, label


def stage(h, ctx, reached):
    """Стадия сценария: последняя по порядку, где выполнено need условий из when (по умолчанию все).
    after — стадия, которая уже была в прошлых прогонах (дно «Пилы» считается только после ретеста)."""
    cur = None
    for s in h.get("stages", []):
        got = sum(ctx.ok(c)[0] for c in s["when"])
        if got >= s.get("need", len(s["when"])) and s.get("after", s["name"]) in (*reached, s["name"]):
            cur = s["name"]
    return cur


def judge(h, ctx, reached=()):
    """Статус гипотезы: отменена / подтверждена / k из n; стадия — если у гипотезы есть stages."""
    fr = [ctx.ok(c) for c in h["for"]]
    ag = [ctx.ok(c) for c in h.get("against", [])]
    k, n = sum(ok for ok, _ in fr), len(fr)
    cancel = [lab for ok, lab in ag if ok]
    status = "отменена" if cancel else "подтверждена" if k == n else f"{k}/{n}"
    return {"id": h["id"], "name": h["name"], "prob": h["prob"], "group": h.get("group"), "k": k, "n": n,
            "status": status, "stage": stage(h, ctx, reached), "yes": [lab for ok, lab in fr if ok], "no": [lab for ok, lab in fr if not ok], "cancel": cancel}


def budget(cfg, ctx):
    for r in cfg["rules"]:
        if all(ctx.ok(c)[0] for c in r["when"]):
            return r["name"], r["why"]


def trading_days_left(expiry, today):
    return int(np.busday_count(today, expiry))


def guard_positions(path, cfg, have):
    """Позиции с охраны (команда боту «взял …», rt_watch.json) — в штаб. Стратегия — та, в чьей корзине тикер;
    тикер вне корзин виден в строке «Позиции», но ВЫХОД по нему штаб не считает."""
    if not path.exists():
        return []
    out = []
    for p in json.loads(path.read_text()).get("positions", []):
        if p["ticker"] in have:
            continue
        s = next((s["id"] for s in cfg["strategies"] if p["ticker"] in s["basket"]), None)
        inst = "акции" if p["kind"] == "stock" else f"{p['strike']:g}{'C' if p['kind'] == 'call' else 'P'}"
        out.append({"ticker": p["ticker"], "strategy": s, "instrument": f"{inst} ×{p['qty']}", "expiry": p.get("expiry"),
                    "from": "охрана"})
    return out


def run(cfg, rows, prices, positions, state, now, closed):
    ctx = Ctx(rows, prices, closed, state.get("streak", {}))
    bud, why = budget(cfg["budget"], ctx)
    levels = cfg["budget"]["levels"]
    reached = state.get("reached", {})
    based = {s["basis"] for s in cfg["strategies"]}   # на гипотезу опирается стратегия — остаётся и после срока
    hyps = {h["id"]: judge(h, ctx, reached.get(h["id"], [])) for h in cfg["hypotheses"]
            if h["id"] in based or h.get("until", "9999") >= now.date().isoformat()}
    groups = {}
    for h in hyps.values():
        if h["group"] and h["status"] != "отменена":
            groups.setdefault(h["group"], []).append(h)
    leaders = {g: max(hs, key=lambda h: (h["k"] / h["n"], h["prob"]))["id"] for g, hs in groups.items()}

    want, prelim, kept = {}, [], set()   # want: ключ команды → текст (активные сейчас)
    lock_now = ctx.regime.get("Вход: лопаты")
    for s in cfg["strategies"]:
        basis = hyps[s["basis"]]
        lock_open = lock_now in s["open_lock"]
        allowed = levels.index(bud) >= levels.index(s["min_budget"]) and lock_open and basis["status"] != "отменена"
        held = {p["ticker"]: p for p in positions if p.get("strategy") == s["id"]}
        for t, lv in s["basket"].items():
            c = float(closes(prices[t], closed).iloc[-1])
            live = float(prices[t].Close.dropna().iloc[-1])
            if t not in held:
                if allowed and c > lv["trigger"] and live <= lv["trigger"] and not closed:   # 22.12: «ВХОД MRVL» по вчерашним 174.90 при живых 158.56
                    prelim.append(f"{t}: вчера закрылась выше триггера {lv['trigger']:g}, сейчас {live:.2f} — ниже, входа нет")
                    if f"ВХОД|{t}" in state.get("active", []):
                        kept.add(f"ВХОД|{t}")               # вернётся выше — ту же команду не повторять
                elif allowed and c > lv["trigger"]:
                    want[f"ВХОД|{t}"] = (f"ВХОД {t} · «{s['name']}»: закрытие {c:.2f} > триггер {lv['trigger']:g} · "
                                         f"бюджет {bud} → {cfg['budget']['instrument'][bud]} · слом {lv['fail']:g}")
                elif allowed and live > lv["trigger"] and not closed:
                    prelim.append(f"{t} {live:.2f} выше триггера {lv['trigger']:g} внутри дня — ВХОД решит закрытие")
                continue
            p = held[t]
            n = state.get("streak", {}).get(f"{s['id']}: замок закрыт", 0) + 1 if not lock_open else 0
            ctx.seen[f"{s['id']}: замок закрыт"] = n
            reasons = []
            if c < lv["fail"]:
                reasons.append(f"слом: закрытие {c:.2f} < {lv['fail']:g}")
            if n >= 2:
                reasons.append(f"замок закрыт 2 прогона ({lock_now})")
            if basis["status"] == "отменена":
                reasons.append(f"гипотеза «{basis['name']}» отменена: {', '.join(basis['cancel'])}")
            if p.get("expiry") and trading_days_left(p["expiry"], now.date()) <= s["time_stop_days"]:
                reasons.append(f"срок: до экспирации {p['expiry']} ≤ {s['time_stop_days']} торг. дней")
            if levels.index(bud) < levels.index(s["min_budget"]):
                reasons.append(f"бюджет риска {bud}: {why}")
            if reasons:
                want[f"ВЫХОД|{t}"] = f"ВЫХОД {t} ({p.get('instrument', 'позиция')}) · " + " · ".join(reasons)

    for e in cfg["events"]:
        at = datetime.fromisoformat(e["at"]).replace(tzinfo=ET)
        if now >= at + timedelta(minutes=30) and e["id"] not in state.get("recalc", []):
            exp = " · ".join(f"{hyps[k]['name'] if k in hyps else k}: {v}" for k, v in e["expects"].items())
            cards = f" · черновик: {', '.join(e['cards'])}" if e.get("cards") else ""
            want[f"ПЕРЕСЧЁТ|{e['id']}"] = f"ПЕРЕСЧЁТ · {e['label']} вышел" + (f" — сверить: {exp}" if exp else "") + cards

    active = set(state.get("active", []))
    commands = [txt for key, txt in want.items() if key not in active]   # новая команда — один раз за эпизод
    changes = [f"Маршрут: лидер {hyps[state['leaders'][g]]['name']} → {hyps[l]['name']}"
               for g, l in leaders.items() if state.get("leaders", {}).get(g) not in (None, l)]
    changes += [f"{h['name']}: {state['hyps'][i]} → {h['status']}" for i, h in hyps.items()
                if state.get("hyps", {}).get(i) not in (None, h["status"]) and "отменена" in (state["hyps"][i], h["status"])]
    changes += [f"{h['name']}: стадия {state['stages'][i] or '—'} → {h['stage'] or '—'}" for i, h in hyps.items()
                if i in state.get("stages", {}) and state["stages"][i] != h["stage"]]
    upcoming = [e for e in cfg["events"] if datetime.fromisoformat(e["at"]).replace(tzinfo=ET) > now]
    new_state = {"active": sorted(set(want) | kept), "leaders": leaders, "hyps": {i: h["status"] for i, h in hyps.items()},
                 "stages": {i: h["stage"] for i, h in hyps.items()},
                 "reached": {i: sorted(set(reached.get(i, [])) | {h["stage"]} - {None}) for i, h in hyps.items()
                             if reached.get(i) or h["stage"]},
                 "streak": ctx.seen, "budget": bud, "ts": now.isoformat(timespec="minutes"),
                 "recalc": sorted(set(state.get("recalc", [])) | {k.split("|")[1] for k in want if k.startswith("ПЕРЕСЧЁТ")})}
    return {"budget": bud, "why": why, "hyps": hyps, "leaders": leaders, "commands": commands, "changes": changes,
            "prelim": prelim, "next": upcoming[0] if upcoming else None, "state": new_state,
            "regime": ctx.regime, "positions": positions}


def board(r, now):
    fin = r["regime"].get("Финусловия") or "—"
    lines = [f"Штаб {now:%d.%m %H:%M} ET",
             f"Макро: финусловия {fin} · замок {r['regime'].get('Вход: лопаты') or '—'} · бюджет: {r['budget']} ({r['why']})"]
    if r["commands"]:
        lines += ["КОМАНДЫ:"] + [f"  ▶ {c}" for c in r["commands"]]
    lines += [f"  ⏳ {p}" for p in r["prelim"]]
    lines.append("Гипотезы:")
    for h in r["hyps"].values():
        lead = " ← лидер" if r["leaders"].get(h["group"]) == h["id"] else ""
        detail = f"против: {', '.join(h['cancel'])}" if h["cancel"] else f"нет: {', '.join(h['no']) or '—'}"
        st = f" · стадия: {h['stage']}" if h["stage"] else ""
        lines.append(f"  {h['name']} · {h['prob']}% · {h['status']}{lead}{st} · {detail}")
    if r["changes"]:
        lines += ["Смены:"] + [f"  • {c}" for c in r["changes"]]
    lines.append(f"Позиции: {', '.join(p['ticker'] for p in r['positions']) or 'нет'}")
    if r["next"]:
        lines.append(f"Следующий пересчёт: {r['next']['label']} {r['next']['at'].replace('T', ' ')} ET")
    return "\n".join(lines)


def find_card(lamp, d):
    """Лампа пульта → (путь, весь файл, карточка, список). Нет такой — KeyError."""
    pre = next(p for p in CARDS if lamp.startswith(p))
    fname, lst, key, _ = CARDS[pre]
    data = json.loads((d / fname).read_text())
    item = next((c for c in data[lst] if c[key] == lamp[len(pre):]), None)
    if item is None:
        raise KeyError(lamp)
    return d / fname, data, item, lst


def color(lamp, status):
    return CARDS[next(p for p in CARDS if lamp.startswith(p))][3].get(status, "🟡")


def due(cfg, drafts, now, d):
    """Прошедшие события (+30 мин, как ПЕРЕСЧЁТ) и их карточки, по которым ещё нет черновика."""
    out = []
    for e in cfg["events"]:
        if now < datetime.fromisoformat(e["at"]).replace(tzinfo=ET) + timedelta(minutes=30):
            continue
        cards = []
        for lamp in e.get("cards", []):
            if f"{e['id']}|{lamp}" not in drafts:
                c = find_card(lamp, d)[2]
                cards.append({"lamp": lamp, "what": c["what"], "status": c.get("status"), "verdict": c.get("verdict"),
                              "news": c.get("news", [])[-3:]})
        if cards:
            out.append({"event": e["id"], "label": e["label"], "at": e["at"], "cards": cards})
    return out


def add_drafts(drafts, new, now, d):
    """Проверить и записать черновики; статус — из словаря своего файла, у новости обязателен источник."""
    for x in new:
        lst = find_card(x["lamp"], d)[3]
        if x["status"] not in STATUSES[lst]:
            raise ValueError(f"{x['lamp']}: статус {x['status']} не из {sorted(STATUSES[lst])}")
        if not x["news"].get("source"):
            raise ValueError(f"{x['lamp']}: у новости нет источника")
        drafts[f"{x['event']}|{x['lamp']}"] = {**x, "created": now.isoformat(timespec="minutes"), "applied": None}


def apply(drafts, event, lamp, today, d):
    """Перенести неприменённые черновики события (или одной лампы) в файлы вердиктов."""
    done = []
    for k, x in drafts.items():
        if x["event"] != event or x["applied"] or x.get("rejected") or (lamp and x["lamp"] != lamp):
            continue
        path, data, item, _ = find_card(x["lamp"], d)
        item["status"], item["verdict"] = x["status"], x["verdict"]
        item.setdefault("news", []).append(x["news"])
        if x.get("next_event"):
            item["next_event"] = x["next_event"]
        data["updated"] = today.isoformat()
        path.write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n")
        x["applied"] = today.isoformat()
        done.append(k)
    return done


def load_cfg():
    """hq.json + календарь макро-данных из фида (econ_calendar.py): ручное событие в ту же минуту главнее."""
    from econ_calendar import events
    cfg = json.loads(CONFIG.read_text())
    cfg["events"] = events(cfg["events"])
    return cfg


def draft_text(drafts, event, d):
    """Одно сообщение в Telegram: черновики события на подтверждение."""
    xs = [x for x in drafts.values() if x["event"] == event and not x["applied"] and not x.get("rejected")]
    label = next(e["label"] for e in load_cfg()["events"] if e["id"] == event)
    lines = [f"📝 Черновик вердикта · {label}"]
    for x in xs:
        was = find_card(x["lamp"], d)[2].get("status")
        lines += ["", f"{x['lamp']}: {color(x['lamp'], was)} → {color(x['lamp'], x['status'])} ({x['status']})",
                  f"факты: {x['facts']}", f"вердикт: {x['verdict']}",
                  f"новость: ({x['news']['tone']}) {x['news']['text']}", f"источник: {x['news']['source']}"]
    lines += ["", f"Цвет ставишь ты, напиши в чате торговли: «да {event}» — применить всё, «да {event} <лампа>» — одну, «нет {event}» — отклонить. Молчание — не применяю.",
              "", "Решение за тобой, я не советник."]
    return "\n".join(lines)


def waiting(drafts, now, hours=24):
    """Черновики без решения дольше hours: [{event, lamps, hours}] — напоминание в Итоге дня."""
    out = {}
    for x in drafts.values():
        age = (now - datetime.fromisoformat(x["created"])).total_seconds() / 3600
        if not x["applied"] and not x.get("rejected") and age >= hours:
            e = out.setdefault(x["event"], {"event": x["event"], "lamps": [], "hours": round(age)})
            e["lamps"].append(x["lamp"])
    return list(out.values())


def answer(text, now=None, d=HERE, path=None):
    """Ответ Дениса боту «да <событие> [лампа]» / «нет <событие> [лампа]» → что сделано; не такая команда → None.
    Событие — только из черновиков: «да, посмотри AVGO» остаётся обычным сообщением."""
    path = path or DRAFTS
    m = re.match(r"^(да|нет)\s+([a-z0-9][a-z0-9-]+)(?:\s+(.+))?$", " ".join(text.split()), re.I)
    drafts = json.loads(path.read_text()) if path.exists() else {}
    if not m or m[2].lower() not in {x["event"] for x in drafts.values()}:
        return None
    now, event = now or datetime.now(ET), m[2].lower()
    open_ = [x for x in drafts.values() if x["event"] == event and not x["applied"] and not x.get("rejected")
             and (not m[3] or m[3].lower() in x["lamp"].lower())]
    if not open_:
        return f"По {event} нечего решать: черновиков без ответа нет" + (f" (лампа «{m[3]}» не найдена)" if m[3] else "")
    lines = []
    for x in open_:
        was = color(x["lamp"], find_card(x["lamp"], d)[2].get("status"))
        if m[1].lower() == "да":
            apply(drafts, event, x["lamp"], now.date(), d)
            lines.append(f"✓ {x['lamp']}: {was} → {color(x['lamp'], x['status'])} · {x['verdict']}")
        else:
            x["rejected"] = now.date().isoformat()
            lines.append(f"✗ {x['lamp']}: черновик отклонён, остаётся {was}")
    path.write_text(json.dumps(drafts, ensure_ascii=False, indent=1) + "\n")
    return "\n".join(lines)


def drafts_cli(argv):
    drafts = json.loads(DRAFTS.read_text()) if DRAFTS.exists() else {}
    now = datetime.now(ET)
    if argv[0] == "due":
        print(json.dumps(due(load_cfg(), drafts, now, HERE), ensure_ascii=False, indent=1))
        return
    if argv[0] == "waiting":
        print(json.dumps(waiting(drafts, now), ensure_ascii=False, indent=1))
        return
    if argv[0] == "draft":
        new = json.loads(Path(argv[1]).read_text())
        add_drafts(drafts, new, now, HERE)
        for ev in dict.fromkeys(x["event"] for x in new):
            print(draft_text(drafts, ev, HERE))
    else:
        print("применено:", ", ".join(apply(drafts, argv[1], argv[2] if len(argv) > 2 else None, now.date(), HERE)) or "нечего")
    DRAFTS.write_text(json.dumps(drafts, ensure_ascii=False, indent=1) + "\n")


def main():
    if len(sys.argv) > 1 and sys.argv[1] in ("due", "draft", "apply", "waiting"):
        return drafts_cli(sys.argv[1:])
    cfg = load_cfg()
    rpath = Path(sys.argv[sys.argv.index("--regime") + 1]) if "--regime" in sys.argv else REGIME
    rows = json.loads(rpath.read_text())["rows"]
    ts = sorted(set(tickers(cfg["hypotheses"]) + tickers(cfg["budget"])
                    + [t for s in cfg["strategies"] for t in s["basket"]]))
    prices = {t: yf.Ticker(t).history(period="6mo") for t in ts}
    for t in ts:   # Yahoo иногда рвёт соединение — один повтор
        if prices[t].empty:
            prices[t] = yf.Ticker(t).history(period="6mo")
    import tv_bars
    from tv_quotes import overlay
    tv_bars.swap(prices, 126)      # дневки TradingView; Yahoo — резерв (24.12)
    overlay(prices)   # последняя цена из TradingView: пустая дневная свеча Yahoo (15.12) и лаг
    positions = json.loads(POSITIONS.read_text()) if POSITIONS.exists() else []
    positions += guard_positions(HERE / "rt_watch.json", cfg, {p["ticker"] for p in positions})
    state = json.loads(STATE.read_text()) if STATE.exists() else {}
    now = datetime.now(ET)
    r = run(cfg, rows, prices, positions, state, now, session_closed())
    text = board(r, now)
    print(text)
    CACHE.mkdir(parents=True, exist_ok=True)
    STATE.write_text(json.dumps(r["state"], ensure_ascii=False))
    with JOURNAL.open("a") as f:
        f.write(json.dumps({"ts": r["state"]["ts"], "budget": r["budget"], "commands": r["commands"], "changes": r["changes"],
                            "hyps": {i: {k: h[k] for k in ("status", "stage", "k", "n", "prob", "yes")} for i, h in r["hyps"].items()},
                            "leaders": r["leaders"]}, ensure_ascii=False) + "\n")
    outbox = os.environ.get("TG_OUTBOX")
    if outbox:
        head = "🔔 КОМАНДЫ штаба" if r["commands"] else "Штаб — без команд"
        Path(outbox).mkdir(parents=True, exist_ok=True)
        (Path(outbox) / f"{now:%Y%m%dT%H%M}-2-hq.txt").write_text(f"{head}\n{text}")


if __name__ == "__main__":
    main()
