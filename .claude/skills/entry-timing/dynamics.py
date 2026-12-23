"""Динамика режима и сценариев: сейчас против вчерашнего закрытия и против недели назад (без сети, без LLM).

  python dynamics.py            # блок для Пульса
  python dynamics.py card       # JSON для Сводки и Итога дня
  python dynamics.py since 2    # «что изменилось, пока тебя не было» — против закрытия N сессий назад

Источники — журналы контура: history.jsonl (лампы), hq_journal.jsonl (сценарии штаба), cards.jsonl движка
(MVP_CARDS), OAS из дискового кэша FRED рядом с ним. DYNAMICS_SEED — JSON со списками условий для слотов,
записанных до того, как журналы начали их хранить. Процент сценария — доля условий, не вероятность.
"""
import csv
import json
import os
import re
import sys
from datetime import date
from pathlib import Path

from fear_signal import scale
from market_days import at_close

CACHE = Path.home() / ".cache" / "invest-regime"
CARDS = Path(os.environ.get("MVP_CARDS", "/opt/regime-engine/state/cards.jsonl"))
SEED = Path(os.environ.get("DYNAMICS_SEED", CACHE / "dynamics_seed.json"))
CONFIRM = 3          # смена режима движка — только если держится 3 слота подряд
MAX_FLIPS = 4
MIN_CONF = 70        # слот движка без данных в сравнение не идёт
# лампа пульта, подпись, что считать (pct — %, bp — ×100, pt — пункты), куда лучше, шум день / неделя.
# Шум = 0.5σ изменения за 1 и 5 дней, 2024–12.2026 (то же правило, что у порогов движка).
METRICS = [("S&P 500", "S&P 500", "pct", 1, .50, 1.03), ("VIX", "VIX", "pt", -1, 1.0, 1.9),
           ("OAS", "Спред HY", "bp", -1, 3.5, 8.3), ("10-летние UST", "Ставка 10y", "bp", -1, 2.6, 5.7),
           ("Доллар DXY", "Доллар", "pct", -1, .20, .43),
           ("Ф2·2000 · RSP сильнее SPY (10 дн.)", "Ширина (RSP−SPY, 10 дн.)", "pp", 1, .37, .80),
           ("SMH", "Чипы SMH", "pct", 1, 1.3, 2.6)]
UNIT = {"pct": "%", "bp": " бп", "pt": "", "pp": " пп"}
ROWS = {"Рост/рефляция": "Рост", "Disinflation Rally": "Дизинфляция", "Inflation Trading": "Инфляция",
        "Recession-сигнатура": "Рецессия"}
IND = {"SPX": "S&P", "QQQ": "QQQ", "2Y": "ставка 2y", "10Y": "ставка 10y", "HY": "спред HY", "IWM_SPY": "малые компании",
       "VIX": "VIX", "DEF_CYC": "защитные секторы", "COPPER": "медь", "OIL": "нефть"}
# метки движка простыми словами
PLAIN = {"Growth Scare": "испуг за рост", "Рост/рефляция": "рост", "Disinflation Rally": "ралли на снижении инфляции",
         "Inflation Trading": "давит инфляция", "Recession-сигнатура": "как в рецессию", "Без импульса": "без направления",
         "Смешанно": "смешанно", "Normal": "напряжения нет", "Watch": "напряжение повышено"}
ASK = re.compile(r"^что изменилось(?:\s+за\s+(?:(\d+)\s*(?:дн\w*|день|дня)|(неделю)))?\s*\??$", re.I)


def jsonl(p):
    return [json.loads(x) for x in Path(p).read_text().splitlines() if x.strip()] if Path(p).exists() else []


def confirmed(labels, n=CONFIRM):
    """[(ts, метка)] → [(ts, метка)] подтверждённых смен: новая метка держится n слотов подряд."""
    out, run, prev = [], 0, None
    for ts, lab in labels:
        run = run + 1 if lab == prev else 1
        prev = lab
        if (not out) or (lab != out[-1][1] and run >= n):
            out.append((ts, lab))
    return out


def load():
    """Слоты по времени: {ts, regimes, entry, lamps, oas, hyps, leaders, commands, label, rows}."""
    seed = json.loads(SEED.read_text()) if SEED.exists() else {}
    cards = {r["key"][5:]: r["mvp"] for r in jsonl(CARDS) if r["kind"] == "card" and r["key"].startswith("slot:")}
    hq = {r["ts"][:16]: r for r in jsonl(CACHE / "hq_journal.jsonl")}
    f = CARDS.with_name("fred-BAMLH0A0HYM2.csv")
    oas = [(d, float(v)) for d, v in list(csv.reader(f.open()))[1:] if v not in ("", ".")] if f.exists() else []
    out = []
    for r in jsonl(CACHE / "history.jsonl"):
        ts = r["ts"][:16]
        key = ts.replace("-", "").replace(":", "")
        m, h = cards.get(key) or {}, hq.get(ts) or {}
        good = (m.get("confidence") or 0) >= MIN_CONF
        hyps = {i: {**x, "yes": x.get("yes", ((seed.get("hyps") or {}).get(ts) or {}).get(i))}
                for i, x in (h.get("hyps") or {}).items()}
        known = [x for x in oas if x[0] < ts[:10]]      # публикуется на следующий день: сегодняшнего ещё нет
        out.append({"ts": ts, "regimes": r["regimes"], "entry": (r.get("entry") or {}).get("state"),
                    "lamps": {k: v["value"] for k, v in r["lamps"].items()} | ({"OAS": known[-1][1]} if known else {}),
                    "oas_day": known[-1][0] if known else None, "hyps": hyps, "leaders": h.get("leaders") or {},
                    "commands": h.get("commands") or [], "label": m.get("label") if good else None,
                    "rows": (m.get("rows") or (seed.get("rows") or {}).get(key)) if good or key in (seed.get("rows") or {}) else None})
    return out


def back(slots, n):
    """Индекс последнего слота n-й сессии назад (0 — нет столько истории)."""
    days = sorted({s["ts"][:10] for s in slots})
    if len(days) <= n:
        return None
    return max(i for i, s in enumerate(slots) if s["ts"][:10] == days[-1 - n])


def delta(kind, a, b):
    return (b / a - 1) * 100 if kind == "pct" else (b - a) * 100 if kind == "bp" else b - a


def move(m, a, b, week):
    """(текст изменения, +1 лучше / −1 хуже / 0 в пределах шума)."""
    d = delta(m[2], a, b)
    if abs(d) < m[5 if week else 4]:
        return "=", 0
    side = m[3] if d > 0 else -m[3]
    return f"{d:+.{0 if m[2] == 'bp' else 1}f}{UNIT[m[2]]} {'🟢' if side > 0 else '🔴'}", side


def last(slots, i, field):
    """Последнее непустое поле не позже слота i в пределах той же сессии."""
    for s in reversed(slots[:i + 1]):
        if s["ts"][:10] != slots[i]["ts"][:10]:
            return None
        if s[field]:
            return s[field]


def plain(label):
    return ", ".join(PLAIN.get(p, p) for p in label.split(" · "))


def breadth(slots, j):
    """Расширяется ли рост: индекс против средней бумаги (RSP−SPY) с опорного слота; в пределах шума — None."""
    a, b = slots[j]["lamps"], slots[-1]["lamps"]
    m, w = METRICS[0], next(m for m in METRICS if m[2] == "pp")
    if not all(x.get(k[0]) is not None for x in (a, b) for k in (m, w)):
        return None
    up, wide = move(m, a[m[0]], b[m[0]], True)[1], move(w, a[w[0]], b[w[0]], True)[1]
    return {(1, 1): "Рост расширяется: индекс растёт, средняя бумага его обгоняет",
            (1, -1): "Рост сужается: индекс растёт, средняя бумага отстаёт",
            (-1, 1): "Падают лидеры: средняя бумага держится лучше индекса",
            (-1, -1): "Падение широкое: средняя бумага хуже индекса"}.get((up, wide))


def pct(x):
    return f"{x[0]}/{x[1]} ({round(100 * x[0] / x[1])}%)"


def flips(new, old, names=None):
    """Что включилось и что ушло между двумя списками условий."""
    if new is None or old is None:
        return ""
    new, old = ([re.sub(r" \(с дивидендом.*?\)", "", x) for x in xs] for xs in (new, old))
    def nm(xs):
        return ", ".join((names or {}).get(x, x) for x in xs[:MAX_FLIPS]) + (f" и ещё {len(xs) - MAX_FLIPS}" if len(xs) > MAX_FLIPS else "")

    on, off = [x for x in new if x not in old], [x for x in old if x not in new]
    return (f" · добавилось: {nm(on)}" if on else "") + (f" · ушло: {nm(off)}" if off else "")


def trend(now, refs):
    """«было 8/10 неделю назад, 3/10 вчера» — только там, где число другое."""
    was = [f"{name} {r[0]}/{r[1]}" for name, r in refs if r and (r[0], r[1]) != (now[0], now[1])]
    old = next((r for _, r in reversed(refs) if r), None)
    arrow = "" if old is None else "↑ " if now[0] / now[1] > old[0] / old[1] else "↓ " if now[0] / now[1] < old[0] / old[1] else ""
    return arrow + pct(now) + (f" · было: {', '.join(was)}" if was else " · без изменений" if old else "")


def compare(slots, refs, cfg=None):
    """Строки сравнения последнего слота с опорными: refs = [(подпись, индекс), …] от ближней к дальней."""
    i, cur, out, refs = len(slots) - 1, slots[-1], [], [r for r in refs if r[1] is not None]
    score = {name: {1: [], -1: []} for name, _ in refs}
    lines = []
    for m in METRICS:
        v = cur["lamps"].get(m[0])
        if v is None:
            continue
        parts = []
        for name, j in refs:
            a = slots[j]["lamps"].get(m[0])
            if a is None:
                continue
            txt, side = move(m, a, v, name != "день")
            parts.append(f"{name} {txt}")
            if side:
                score[name][side].append(m[1].split(" (")[0])
        shown = f"{v:,.0f}" if m[0] == "S&P 500" else f"{v:+.1f}{UNIT[m[2]]}" if m[2] == "pp" else f"{v:.2f}"
        note = f" (на {cur['oas_day'][8:]}.{cur['oas_day'][5:7]})" if m[0] == "OAS" else ""
        lines.append(f"{m[1]} {shown}{note} · " + " · ".join(parts))
    for name, _ in refs:
        g, b = score[name][1], score[name][-1]
        out.append(f"За {name}: лучше {len(g)}, хуже {len(b)} из {len(lines)}" + (f" — хуже: {', '.join(b)}" if b else ""))
    if refs and (b := breadth(slots, refs[-1][1])):
        out.append(b)
    out += lines

    rows = last(slots, i, "rows")
    if rows:
        out += ["", "На что похожи последние 10 дней (доля признаков, не вероятность):"]
        for lab, name in ROWS.items():
            old = [(n, (last(slots, j, "rows") or {}).get(lab)) for n, j in refs]
            far = next((r for _, r in reversed(old) if r), None)
            out.append(f"{name} {trend(rows[lab], old)}{flips(rows[lab][2], far[2] if far else None, IND)}")

    names = {h["id"]: h for h in (cfg or {}).get("hypotheses", [])}
    live = [(k, h) for k, h in cur["hyps"].items() if names.get(k, {}).get("until", "9999") >= cur["ts"][:10]
            and not (h["status"] == "отменена" and all((slots[j]["hyps"].get(k) or h)["status"] == "отменена" for _, j in refs))]
    if live:
        out += ["", "Сценарии штаба (доля условий, не вероятность):"]
        lead = set(cur["leaders"].values())
        for k, h in sorted(live, key=lambda x: (x[0] not in lead, -x[1]["k"] / x[1]["n"])):
            old = [(n, slots[j]["hyps"].get(k)) for n, j in refs]
            far = next((r for _, r in reversed(old) if r), None)
            t = trend((h["k"], h["n"]), [(n, r and (r["k"], r["n"])) for n, r in old])
            out.append(f"{names.get(k, {}).get('name', k)}{' ← лидер' if k in lead else ''}{' · ОТМЕНЁН' if h['status'] == 'отменена' else ''} "
                       f"{t}{flips(h['yes'], far['yes'] if far else None)}")
    return out


def regime_line(slots):
    """Режим движка — подтверждённый; сырая метка рядом, если уже другая."""
    raw = [(s["ts"], s["label"]) for s in slots if s["label"]]
    if not raw:
        return None
    ts, lab = confirmed(raw)[-1]
    run = next((k for k, (_, x) in enumerate(reversed(raw)) if x != raw[-1][1]), len(raw))
    tail = "" if raw[-1][1] == lab else f" · пробует «{plain(raw[-1][1])}», {run} из {CONFIRM} подтверждений"
    stale = "" if slots[-1]["label"] else " · сейчас движок без данных"
    return f"Движок: {plain(lab)} (с {ts[8:10]}.{ts[5:7]} {ts[11:]} ET){tail}{stale}"


def events(slots, j, cfg=None):
    """Смены между слотом j и последним: режимы, лопаты, лидер маршрута, команды штаба."""
    out, st = [], lambda ts: f"{ts[8:10]}.{ts[5:7]} {ts[11:]}"
    names = {h["id"]: h["name"] for h in (cfg or {}).get("hypotheses", [])}
    for a, b in zip(slots[j:], slots[j + 1:]):
        out += [(b["ts"], f"{t} {a['regimes'].get(t)} → {v}") for t, v in b["regimes"].items() if a["regimes"].get(t) != v]
        if a["entry"] != b["entry"]:
            out.append((b["ts"], f"Лопаты: {a['entry']} → {b['entry']}"))
        for g, l in b["leaders"].items():
            if g in a["leaders"] and a["leaders"][g] != l:
                out.append((b["ts"], f"Лидер: {names.get(a['leaders'][g], a['leaders'][g])} → {names.get(l, l)}"))
        out += [(b["ts"], c.split(" · ")[0]) for c in b["commands"]]
    chg = confirmed([(s["ts"], s["label"]) for s in slots if s["label"]])
    out += [(b[0], f"Движок: {plain(a[1])} → {plain(b[1])}") for a, b in zip(chg, chg[1:]) if b[0] > slots[j]["ts"]]
    return [f"• {st(ts)} {t}" for ts, t in sorted(out)]


def config():
    p = Path(__file__).with_name("hq.json")
    return json.loads(p.read_text()) if p.exists() else {}


def arrow(now, old):
    a, b = now[0] / now[1], old[0] / old[1] if old else None
    return "" if b is None else "↑" if a > b else "↓" if a < b else "="


def short(slots, cfg):
    """Короткий вид для получасовых слотов: итоги, ширина и по строке на картину и сценарии (стрелка — к неделе)."""
    d1, w = back(slots, 1), back(slots, 5)
    j = d1 if w is None else w
    if j is None:
        return []
    full = compare(slots, [("день", d1), ("неделю", w)], cfg)
    out = [x for x in full if x.startswith("За ") or x == breadth(slots, j)]
    now, old = last(slots, len(slots) - 1, "rows"), last(slots, j, "rows") or {}
    if now:
        out.append("10 дней похожи на (доля признаков): " + " · ".join(
            f"{n.lower()} {round(100 * now[k][0] / now[k][1])}% {arrow(now[k], old.get(k))}".strip() for k, n in ROWS.items()))
    names, cur = {h["id"]: h for h in cfg.get("hypotheses", [])}, slots[-1]
    live = [(k, h) for k, h in cur["hyps"].items()
            if names.get(k, {}).get("until", "9999") >= cur["ts"][:10] and h["status"] != "отменена"]
    if live:
        was = slots[d1]["hyps"] if d1 is not None else {}      # маршруты живут неделю — стрелка к вчерашнему дню
        out.append("Сценарии (доля условий, к вчера): " + " · ".join(
            f"{names.get(k, {}).get('name', k)} {h['k']}/{h['n']} {arrow((h['k'], h['n']), was.get(k) and (was[k]['k'], was[k]['n']))}".strip()
            + (" ← лидер" if k in cur["leaders"].values() else "") for k, h in live))
    return out


def full_slot(ts):
    """Полный вид — на открытии, в середине дня и на закрытии (в короткий день — на его закрытии)."""
    return ts[11:16] in ("09:37", "12:37") or ts[11:13] == at_close("16:00", date.fromisoformat(ts[:10]))[:2] and ts[14:16] == "07"


def block(slots, cfg):
    head = regime_line(slots)
    body = compare(slots, [("день", back(slots, 1)), ("неделю", back(slots, 5))], cfg) if full_slot(slots[-1]["ts"]) else short(slots, cfg)
    return "\n".join(([head] if head else []) + body)


def since(slots, n, cfg):
    j = back(slots, n)
    if j is None:
        return f"Журнал короче: {n} сессий назад записей нет."
    ts, now = slots[j]["ts"], slots[-1]["ts"]
    name = {1: "день", 5: "неделю"}.get(n, f"{n} сесс.")
    ev = events(slots, j, cfg)
    return "\n".join([f"🕰 Что изменилось с {ts[8:10]}.{ts[5:7]} {ts[11:]} ET (сейчас — слот {now[8:10]}.{now[5:7]} {now[11:]} ET)", "",
                      *([regime_line(slots)] if regime_line(slots) else []), *compare(slots, [(name, j)], cfg),
                      "", "Что произошло:", *(ev[-15:] or ["• смен не было"]), "", "Решение за тобой, я не советник."])


def card(slots, cfg):
    """Режим и сценарии для Сводки и Итога дня: JSON без жаргона — страх, показатели, ширина, сценарии с горизонтом."""
    cur, refs = slots[-1], [("день", back(slots, 1)), ("неделю", back(slots, 5))]
    refs = [(n, j) for n, j in refs if j is not None]
    was = lambda f: {f"{n} назад": f(slots[j]) for n, j in refs}
    vix = lambda s: s["lamps"].get("VIX")
    calm = lambda s: round(scale(vix(s))) if vix(s) else None
    rows = []
    for m in METRICS:
        if (v := cur["lamps"].get(m[0])) is None:
            continue
        ch = {}
        for n, j in refs:
            if (a := slots[j]["lamps"].get(m[0])) is not None:
                txt, side = move(m, a, v, n != "день")
                ch[f"за {n}"] = "почти без изменений" if not side else f"{txt[:-2]}, {'лучше' if side > 0 else 'хуже'}"
        rows.append({"name": m[1], "now": round(v, 2), **ch})
    names, scen = {h["id"]: h for h in (cfg or {}).get("hypotheses", [])}, []
    for k, h in cur["hyps"].items():
        c = names.get(k)
        if not c or c.get("until", "9999") < cur["ts"][:10]:
            continue
        yes = h["yes"]
        clean = lambda x: re.sub(r" \(с дивидендом.*?\)", "", x)
        scen.append({"name": c["name"], "means": c.get("text"), "until": c.get("until"), "met": f"{h['k']}/{h['n']}", "cancelled": h["status"] == "отменена",
                     "leader": k in cur["leaders"].values(), "was": was(lambda s: (lambda x: x and f"{x['k']}/{x['n']}")(s["hyps"].get(k))),
                     "missing": None if yes is None else [x["label"] for x in c["for"] if x["label"] not in {clean(y) for y in yes}]})
    j = refs[-1][1] if refs else None
    now10 = last(slots, len(slots) - 1, "rows") or {}
    return {"asof": cur["ts"], "calm_scale": {"now": calm(cur), **was(calm), "note": "0 — паника, 100 — спокойствие; ниже 45 начинается страх"},
            "metrics": rows, "breadth_week": breadth(slots, j) if j is not None else None,
            "looks_like_last_10_days": {n: {"now": f"{now10[k][0]}/{now10[k][1]}", **was(lambda s, k=k: (lambda r: r and f"{r[k][0]}/{r[k][1]}")(last(slots, slots.index(s), "rows")))}
                                        for k, n in ROWS.items() if k in now10}, "scenarios": scen}


def ask(text):
    """Команда боту «что изменилось [за N дней | за неделю]» → ответ; не она → None."""
    m = ASK.match(" ".join(text.split()))
    if not m:
        return None
    return since(load(), 5 if m[2] else int(m[1] or 2), config())


if __name__ == "__main__":
    s, c = load(), config()
    if sys.argv[1:2] == ["card"]:
        print(json.dumps(card(s, c), ensure_ascii=False, indent=1))
        sys.exit(0)
    print(since(s, int(sys.argv[2]) if len(sys.argv) > 2 else 2, c) if sys.argv[1:2] == ["since"] else block(s, c))
