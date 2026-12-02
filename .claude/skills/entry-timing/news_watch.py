"""Детектор новостей для проактивного агента — без LLM.

Опрашивает Google News RSS по списку наблюдения (news_watch.json) и ленты первоисточников,
отсеивает шум, склеивает дубли одного сюжета, ведёт журнал со своим временем первого
появления (pubDate ленты ненадёжен — ставит время обновления). Интерпретация — не здесь:
её делает окно (premarket_window.md) поверх выжимки.

  python news_watch.py                 # опрос: новые сюжеты в журнал, печать новых
  python news_watch.py --when 3d       # опрос с глубиной 3 дня (понедельник — выходные)
  python news_watch.py --digest 18     # выжимка сюжетов за 18 часов, markdown
  python news_watch.py --push          # опрос + пуш срочного в Telegram (TG_BOT_TOKEN/TG_CHAT_ID)
  python news_watch.py --when 1h --part 0/2 --push   # сервер: половина запросов за час, раз в 30 мин

Состояние: ~/.cache/invest-news/ (stories.json, journal.jsonl).
"""
import email.utils
import json
import math
import os
import re
import sys
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).parent
WATCH = HERE / "news_watch.json"
CACHE = Path.home() / ".cache" / "invest-news"
STORIES = CACHE / "stories.json"
JOURNAL = CACHE / "journal.jsonl"
KEEP_DAYS = 4
SAME_STORY = 0.5  # Jaccard по словам заголовка — перепечатка одной статьи
SAME_STORY_CROSS = 0.8  # между разными бумагами — строже: шаблоны «X bonds offering…» не склеивать
EVENT_HOURS = 12  # одно событие: та же бумага, в пределах 12 ч, ≥2 общих отличительных слова
EVENT_SHARED = 2
MIN_WIDE = 4      # пол порога срочного; у шумных бумаг порог выше — от их фона
BURST = 3         # срочно = охват ≥ BURST × p75 размера сюжетов этой бумаги
BURST_TOPIC = 2   # у темы (пошлины, данные, Fed) весь поток про один предмет — фон выше, множитель мягче
TOPICS = set()    # ключи-темы из news_watch.json; заполняет poll
# Слова критериев наших карточек (капекс, кредит стройки, управление, спрос/цены): такие сюжеты
# СМИ подхватывают узко, но для нас они срочные уже при TRIGGER_WIDE независимых источниках.
TRIGGERS = re.compile(
    r"\bbonds?\b|\bnotes\b|\bloan|\bdebt\b|offering|\bcredit\b|moody|s&p global|fitch|downgrad|"
    r"rating outlook|guidance|\bguide|outlook|capex|capital expenditure|capital spending|backlog|sold out|"
    r"receivable|\bceo\b|resign|reinstat|dram price|hbm price|memory price|lease|leaseback|"
    r"fully funded|cancel|delay", re.I)
TRIGGER_WIDE = 2

# Шум: котировочные страницы, листиклы, общие обзоры дня.
NOISE = re.compile(
    r"stock price, news, quote|live price|interactive stock chart|price history|"
    r"stock market today|will .* open up or down|\$1,000 invested|should you buy|"
    r"prediction|is it time to buy|top \d+ .*stocks|stocks to buy|buy now\?|buying opportunity|"
    r"history says|here's my|should you (invest|buy)|trending stock|millionaire|forecast:|i.d buy|smart money|billionaire|could soar|"
    r"opened (up|down) by|price target (maintained|lowered|raised) .* by .* to \$\d+ from",
    re.I)
STOP = set("the a an and or of to in on for with as at by from is are be its it this that after "
           "over new says said stock stocks shares".split())
# Слова, общие для любых финансовых заголовков: по ним событие не опознать.
GENERIC = set("ai artificial intelligence market markets report reports news ceo company companies inc corp "
              "billion million trillion year years today week weeks amid could would will may might big top first "
              "data center centers chip chips tech technology investors investor wall street price prices deal "
              "plan plans bets bet sees amid why what how here more than about into up down high low record "
              "analyst analysts rating rates rate us u.s. global".split())
NAMES = set()  # слова имён из запросов (в кавычках) — общие для всех сюжетов бумаги; заполняет poll


def fetch(url, timeout=15):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", errors="ignore")


def _tag(block, name):
    m = re.search(rf"<{name}[^>]*>(.*?)</{name}>", block, re.S)
    if not m:
        return ""
    s = re.sub(r"<!\[CDATA\[(.*?)\]\]>", r"\1", m.group(1), flags=re.S)
    return (s.replace("&amp;", "&").replace("&#39;", "'").replace("&quot;", '"')
             .replace("&lt;", "<").replace("&gt;", ">").strip())


def parse(xml, feed_source=""):
    items = []
    for block in re.findall(r"<item>(.*?)</item>", xml, re.S):
        title, source = _tag(block, "title"), _tag(block, "source") or feed_source
        if source and title.endswith(" - " + source):
            title = title[: -len(source) - 3]
        pub = _tag(block, "pubDate")
        try:
            published = email.utils.parsedate_to_datetime(pub).astimezone(timezone.utc) if pub else None
        except (TypeError, ValueError):
            published = None
        items.append({"title": title, "source": source, "link": _tag(block, "link"), "published": published})
    return items


def words(title):
    return {w for w in re.findall(r"[a-z0-9$%.]+", title.lower()) if len(w) > 2 and w not in STOP}


def distinct(ws):
    """Отличительные слова заголовка: без общих финансовых, имён бумаг и голых годов."""
    out = set()
    for w in ws:
        w = w.strip("$.")
        m = re.fullmatch(r"(\d+(?:\.\d+)?)(b|bn|m|mn|k|t)?", w)  # $4.3B и 4.3 billion — одно число
        w = m.group(1) if m else w
        if w and w not in GENERIC and w not in NAMES and not re.fullmatch(r"20\d\d|19\d\d", w):
            out.add(w)
    return out


def names_from(watch):
    return {w.lower() for group in ("tickers", "topics") for qs in watch[group].values()
            for q in qs for phrase in re.findall(r'"([^"]+)"', q) for w in phrase.split()}


def jaccard(a, b):
    return len(a & b) / len(a | b) if a and b else 0.0


def google_url(query, when):
    q = urllib.parse.quote(f"{query} when:{when}")
    return f"https://news.google.com/rss/search?q={q}&hl=en-US&gl=US&ceid=US:en"


def load_stories(now):
    if not STORIES.exists():
        return []
    cutoff = now - timedelta(days=KEEP_DAYS)
    return [s for s in json.loads(STORIES.read_text()) if datetime.fromisoformat(s["last_seen"]) >= cutoff]


def merge(stories, key, item, now, primary=False, join_only=False):
    """Кладёт пункт в существующий сюжет или открывает новый. Возвращает сюжет, если он новый.
    join_only: пункт только подтверждает уже открытый сюжет (заголовок без якоря бумаги), новый не открывает."""
    if NOISE.search(item["title"]):
        return None
    w = words(item["title"])
    d = distinct(w)
    pub = item["published"].isoformat() if item["published"] else None
    at = item["published"] or now
    for s in stories:
        same = jaccard(w, set(s["words"])) >= (SAME_STORY if key in s["keys"] else SAME_STORY_CROSS)
        if not same and key in s["keys"]:
            t0 = datetime.fromisoformat(s["published"] or s["first_seen"])
            same = (abs((at - t0).total_seconds()) <= EVENT_HOURS * 3600
                    and len(d & distinct(s["words"])) >= EVENT_SHARED)
        if same:
            if key not in s["keys"]:
                s["keys"].append(key)
            if item["source"] and item["source"] not in s["sources"]:
                s["sources"].append(item["source"])
                if len(s["links"]) < 3:
                    s["links"].append(item["link"])
            s["primary"] = s["primary"] or primary
            if pub and (not s["published"] or pub < s["published"]):
                s["published"] = pub
            s["last_seen"] = now.isoformat()
            return None
    if join_only:
        return None
    s = {"title": item["title"], "words": sorted(w), "keys": [key], "sources": [item["source"]] if item["source"] else [],
         "links": [item["link"]], "primary": primary, "published": pub,
         "first_seen": now.isoformat(), "last_seen": now.isoformat()}
    stories.append(s)
    return s


def anchors(queries):
    """Якоря бумаги — фразы в кавычках и голые слова её запросов (кроме OR/stock/shares).
    В узком окне (when:2h) Google матчит тело статьи: без якоря в заголовке сюжет не про бумагу."""
    out = []
    for q in queries:
        out += [p.lower() for p in re.findall(r'"([^"]+)"', q)]
        out += [w.lower() for w in re.sub(r'"[^"]*"', " ", q).split() if w.lower() not in ("or", "and", "stock", "shares")]
    return list(dict.fromkeys(out))


def poll(when="1d", now=None, fetcher=fetch, part=(0, 1)):
    """part=(k, n): опросить только k-ю из n частей запросов Google (ротация — меньше запросов за прогон)."""
    now = now or datetime.now(timezone.utc)
    watch = json.loads(WATCH.read_text())
    NAMES.clear()
    NAMES.update(names_from(watch))
    TOPICS.clear()
    TOPICS.update(watch["topics"])
    stories = load_stories(now)
    new, errors = [], []
    jobs = [(k, google_url(q, when), False, "") for group in ("tickers", "topics")
            for k, qs in watch[group].items() for q in qs]
    jobs = jobs[part[0]::part[1]]
    jobs += [(k, url, True, "первоисточник") for k, url in watch.get("primary", {}).items()]
    n = int(when[:-1])
    horizon = now - (timedelta(hours=n) if when.endswith("h") else timedelta(days=n))
    anchor = {k: anchors(qs) for k, qs in watch["tickers"].items()}
    for key, url, primary, src in jobs:
        try:
            items = parse(fetcher(url), src)
        except Exception as e:  # сеть/лента легла — не валим весь опрос, но говорим
            errors.append(f"{key}: {type(e).__name__}")
            continue
        # Заголовок без якоря бумаги (when:2h матчит тело статьи) не открывает сюжет, но может подтвердить
        # уже открытый — так засчитывается контрагент («Blackstone покупает ДЦ» к сделке Amazon).
        tagged = [(it, not primary and key in anchor and not any(re.search(rf"\b{re.escape(a)}\b", it["title"].lower())
                                                                  for a in anchor[key])) for it in items]
        for it, loose in sorted(tagged, key=lambda x: x[1]):
            if it["published"] and it["published"] < horizon:
                continue
            s = merge(stories, key, it, now, primary, join_only=loose)
            if s:
                new.append(s)
    CACHE.mkdir(parents=True, exist_ok=True)
    STORIES.write_text(json.dumps(stories, ensure_ascii=False))
    with JOURNAL.open("a") as f:
        for s in new:
            f.write(json.dumps({k: s[k] for k in ("first_seen", "published", "keys", "title", "sources", "primary")},
                               ensure_ascii=False) + "\n")
    return new, errors


def digest(hours, now=None, per_key=6):
    """Markdown: сюжеты за N часов по ключам; первоисточник и широта охвата — выше."""
    now = now or datetime.now(timezone.utc)
    cutoff = now - timedelta(hours=hours)
    picked = [s for s in load_stories(now)
              if datetime.fromisoformat(s["published"] or s["first_seen"]) >= cutoff]
    by_key = {}
    for s in picked:
        by_key.setdefault(s["keys"][0], []).append(s)
    out = [f"# Лента за {hours} ч (до {now:%Y-%m-%d %H:%M} UTC): {len(picked)} сюжетов"]
    rank = lambda s: (not s["primary"], -len(s["sources"]))  # noqa: E731
    for key in sorted(by_key, key=lambda k: min(rank(s) for s in by_key[k])):
        out.append(f"\n## {key}")
        for s in sorted(by_key[key], key=rank)[:per_key]:
            when = s["published"] or s["first_seen"]
            mark = " · **первоисточник**" if s["primary"] else ""
            also = f" · также: {', '.join(k for k in s['keys'][1:])}" if len(s["keys"]) > 1 else ""
            out.append(f"- {when[5:16].replace('T', ' ')} UTC · {len(s['sources'])} ист.{mark}{also} — "
                       f"{s['title']} ({', '.join(s['sources'][:3])}) {s['links'][0]}")
    return "\n".join(out)


def independent(s):
    return len([x for x in s["sources"] if x != "первоисточник"])


def threshold(stories, key, floor=MIN_WIDE, burst=None):
    """Порог срочного для бумаги: всплеск над её фоном (p75 охвата её сюжетов), не ниже пола."""
    burst = burst or (BURST_TOPIC if key in TOPICS else BURST)
    sizes = sorted(independent(s) for s in stories if s["keys"][0] == key)
    if not sizes:
        return floor
    p75 = sizes[int(0.75 * (len(sizes) - 1))]
    return max(floor, math.ceil(burst * p75))


def urgent(stories, now, wide=None, fresh_hours=12):
    """Сюжеты для срочного пуша: охват независимыми СМИ (первоисточник не в счёт — newsroom-ленты
    шлют пачки PR) выше порога бумаги. wide — фиксированный порог вместо адаптивного.
    Свежие, ещё не отправленные. Помечает их как отправленные."""
    cutoff = now - timedelta(hours=fresh_hours)
    out = []
    for s in stories:
        n = independent(s)
        need = wide if wide is not None else threshold(stories, s["keys"][0])
        if wide is None and TRIGGERS.search(s["title"]):
            need = min(need, TRIGGER_WIDE)
        if s.get("pushed") or n < need:
            continue
        if datetime.fromisoformat(s["published"] or s["first_seen"]) < cutoff:
            continue
        s["pushed"] = now.isoformat()
        s["loud"] = n >= 2 * need  # со звуком — только явный всплеск; остальное приходит тихо
        out.append(s)
    return out


def push(stories):
    token, chat = os.environ.get("TG_BOT_TOKEN"), os.environ.get("TG_CHAT_ID")
    if not (token and chat and stories):
        return
    lines = [f"{'📌 ' if s['primary'] else ''}[{'/'.join(s['keys'])}] {s['title']} — {len(s['sources'])} ист.\n{s['links'][0]}"
             for s in sorted(stories, key=lambda s: (not s["primary"], -len(s["sources"])))]
    text = "📰 Лента: важное по списку наблюдения\n\n" + "\n\n".join(lines) + "\n\nРазбор — в премаркетном окне или по запросу."
    urllib.request.urlopen(f"https://api.telegram.org/bot{token}/sendMessage",
                           urllib.parse.urlencode({"chat_id": chat, "text": text[:4000],
                                                   "disable_web_page_preview": "true",
                                                   "disable_notification": "false" if any(s.get("loud") for s in stories)
                                                   else "true"}).encode(), timeout=15)
    print(f"TG: отправлено {len(stories)}")


def main(argv):
    if "--digest" in argv:
        print(digest(float(argv[argv.index("--digest") + 1])))
        return 0
    when = argv[argv.index("--when") + 1] if "--when" in argv else "1d"
    part = (0, 1)
    if "--part" in argv:  # «k/n»
        k, n = argv[argv.index("--part") + 1].split("/")
        part = (int(k), int(n))
    new, errors = poll(when, part=part)
    print(f"новых сюжетов: {len(new)}" + (f" · ошибки лент: {', '.join(errors)}" if errors else ""))
    for s in sorted(new, key=lambda s: (not s["primary"], -len(s["sources"])))[:20]:
        print(f"- [{'/'.join(s['keys'])}] {s['title']} ({len(s['sources'])} ист.)")
    # --queue: срочное только помечается в очередь (публикует Claude через news_queue.py, когда Денис онлайн);
    # --push: старый прямой пуш английских заголовков в Telegram.
    if "--push" in argv or "--queue" in argv:
        now = datetime.now(timezone.utc)
        stories = load_stories(now)
        hot = urgent(stories, now)
        STORIES.write_text(json.dumps(stories, ensure_ascii=False))
        print(f"срочных: {len(hot)}" + (" → в очередь" if "--queue" in argv else ""))
        if "--push" in argv:
            push(hot)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
