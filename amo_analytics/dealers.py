"""Дилеры, площадки и оптовики: кандидаты для тега «Дилер» и воронки «Партнёры».

Ищет по ключевым словам в названиях сделок, заметках, расшифровках amoCRM и Telphin, переписке Telegram
(диалог сопоставляется со сделкой по имени контакта). Подтверждённые оптовики (назвал руководитель) — по ID
сделок в data/dealers_confirmed.json (в git не попадает, там фамилии).
Результат: data/dealers_candidates.xlsx (ссылки на карточки, балл, слова, фрагмент без телефонов и почты) —
загружается в Google Таблицу для ручной проверки. Персональные данные в git не попадают.
Запуск: python3 amo_analytics/dealers.py"""
import bisect, collections, datetime as dt, json, os, re, sqlite3

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font
from openpyxl.worksheet.datavalidation import DataValidation

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
DB = os.path.join(ROOT, "data", "amo.sqlite")
CONF = os.path.join(ROOT, "data", "dealers_confirmed.json")
OUT = os.path.join(ROOT, "data", "dealers_candidates.xlsx")
URL = "https://gres16.amocrm.ru/leads/detail/{}"
WON = (142, 65899094, 65738822, 90231690, 90231694)

# (метка, регулярное выражение, вес). Сильные признаки — 3, средние — 2, слабые — 1.
KEYS = [
    ("опт", r"\bопт\b|оптом|оптов", 3),
    ("перекуп / перепродажа", r"перекуп|перепрода|для перепродаж|на продажу|для продажи", 3),
    ("под реализацию", r"под реализац|на реализац", 3),
    ("дилерство", r"дилерств|стать дилер|дилерск|ваш(?:им|ем)? дилер|дилером", 3),
    ("несколько машин", r"\b([2-9]|\d{2})\s*(?:машин|экскаватор|погрузчик|единиц[ыа]? техники|шт\w*\s+(?:R|Р|HT|экск|погр))|несколько машин|партию техники", 3),
    ("постоянный клиент", r"постоянн(?:ик|ый клиент)", 2),
    ("площадка", r"(?<!строй)(?<!строительн[ао]й )площадк", 2),
    ("свой инвойс", r"сво(?:й|его|ему|им) инвойс", 1),
    ("дилер (упоминание)", r"дилер", 1),
]
RX = [(n, re.compile(p, re.I), w) for n, p, w in KEYS]
NOISE = re.compile(r"разгруз|выгруз|погрузк|парков|под стройку|строительн", re.I)  # «площадка» для разгрузки — не дилер
MASK = [(re.compile(r"\+?\d[\d\s\-()]{8,}\d"), "[телефон]"), (re.compile(r"\S+@\S+"), "[почта]")]


NAMES = set()  # слова из имён контактов — маскируем во фрагментах


def clean(s, n=220):
    s = re.sub(r"\s+", " ", s or "")
    s = " ".join("[имя]" if w[:1].isupper() and w.strip(".,:;!?()«»").lower() in NAMES else w for w in s.split(" "))
    s = re.sub(r"\b[А-ЯЁ][а-яё]+(?:ов|ев|ёв|ин|ын|ский|цкий|ова|ева|ина|ская)\b", "[имя]", s)  # фамилии
    s = re.sub(r"(\[имя\][ ,]*)+", "[имя] ", s)
    for rx, r in MASK:
        s = rx.sub(r, s)
    return s[:n]


def main():
    db = sqlite3.connect(DB)
    for (name,) in db.execute("SELECT name FROM contacts WHERE name IS NOT NULL"):
        NAMES.update(w.lower() for w in re.findall(r"[А-ЯЁA-Z][а-яёa-z]{2,}", name))
    NAMES.add("ленур")
    NAMES.difference_update({"ооо", "москва", "спб", "санкт", "петербург", "компания", "клиент", "контакт", "рипа", "кубота"})
    leads = {i: (n or "", s, c, p) for i, n, s, c, p in db.execute("SELECT id,name,status_id,created_at,price FROM leads")}
    texts = collections.defaultdict(list)  # lead_id -> [(источник, текст)]
    for i, (n, *_ ) in leads.items():
        texts[i].append(("название сделки", n))
    for lid, t in db.execute("SELECT lead_id,text FROM lead_notes WHERE text IS NOT NULL AND note_type NOT IN ('call_in','call_out')"):
        texts[lid].append(("заметка", t))
    for lid, t in db.execute("SELECT lead_id,text FROM transcripts"):
        texts[lid].append(("звонок amoCRM", t or ""))
    calls = sorted(db.execute("SELECT c.ts,c.file,c.dur FROM tel_calls c JOIN tel_transcripts t USING(file)").fetchall())
    tss, tx = [c[0] for c in calls], dict(db.execute("SELECT file,text FROM tel_transcripts"))
    for lid, ca, p in db.execute("SELECT lead_id,created_at,params FROM lead_notes WHERE note_type IN ('call_in','call_out')"):
        d = json.loads(p).get("duration") or 0
        i = bisect.bisect_left(tss, ca - d - 30)
        while i < len(calls) and calls[i][0] <= ca - d + 30:
            ts, f, du = calls[i]
            if abs(du - d) <= 3 and abs(ca - ts - du) <= 15:
                texts[lid].append(("звонок Telphin", tx[f]))
            i += 1
    # Telegram: диалог → сделки контакта с тем же именем (только однозначные совпадения)
    by_name = collections.defaultdict(set)
    for cid, name in db.execute("SELECT id,name FROM contacts"):
        if name and len(name) > 5:
            by_name[name.strip().lower()].add(cid)
    lead_by_contact = collections.defaultdict(set)
    for i, c in db.execute("SELECT id,contact_ids FROM leads"):
        for x in json.loads(c or "[]"):
            lead_by_contact[x.get("id") if isinstance(x, dict) else x].add(i)
    tg = collections.defaultdict(list)
    company = ("K-truck", "Сергей Шульга", "K-TRUCK - доставка из Китая 🇨🇳")  # сообщения компании не считаем
    clients = {c for (c,) in db.execute("SELECT chat FROM tg_dialogs WHERE client=1")}
    for chat, cname, t in db.execute(f"SELECT chat,chat_name,text FROM tg_messages WHERE text IS NOT NULL AND sender NOT IN {company}"):
        if chat not in clients:
            continue
        tg[(chat, (cname or "").strip().lower())].append(t)
    tg_unlinked = 0
    for (chat, cname), msgs in tg.items():
        joined = " ".join(msgs)
        if not any(rx.search(joined) for _, rx, w in RX if w >= 2):
            continue
        cids = by_name.get(cname, set())
        lids = set().union(*(lead_by_contact[c] for c in cids)) if len(cids) == 1 else set()
        if not lids:
            tg_unlinked += 1
        for lid in lids:
            texts[lid].append(("Telegram", joined))

    conf = {}
    if os.path.exists(CONF):
        conf = {int(k): v for k, v in json.load(open(CONF)).items()}
    rows = []
    for lid, items in texts.items():
        found, snip, src = collections.OrderedDict(), "", set()
        for source, t in items:
            for name, rx, w in RX:
                for m in rx.finditer(t or ""):
                    ctx = t[max(0, m.start() - 90):m.end() + 110]
                    if name == "площадка" and NOISE.search(ctx):
                        continue
                    if name not in found:
                        found[name] = w
                        src.add(source)
                        if not snip or w >= 3 and found.get("_snipw", 0) < 3:
                            snip, found["_snipw"] = f"{source}: …{clean(ctx)}…", w
        found.pop("_snipw", None)
        score = sum(found.values())
        if lid in conf or score >= 2:
            n, s, c, p = leads.get(lid, ("", None, None, None))
            rows.append((lid, conf.get(lid, ""), score, ", ".join(found), ", ".join(sorted(src)), s, c, p, snip))
    rows.sort(key=lambda r: (r[1] == "", -r[2], -(r[6] or 0)))

    st = dict(db.execute("SELECT id,name FROM statuses"))
    wb = Workbook(); ws = wb.active; ws.title = "Кандидаты"
    ws.append(["Проверьте кандидатов: в колонке «Решение» выберите «Дилер», «Площадка», «Оптовик», «Перекупщик» или «Нет». "
               "Тег и тип клиента в amoCRM ставятся только на отмеченных."])
    ws.append([])
    ws.append(["№", "Сделка в amoCRM", "Подтверждено", "Балл", "Признаки", "Где найдено", "Статус сделки", "Создана", "Бюджет, ₽",
               "Фрагмент", "Решение", "Комментарий"])
    for k, (lid, cf, score, keys, src, s, c, p, snip) in enumerate(rows, 1):
        created = dt.datetime.fromtimestamp(c, dt.UTC).strftime("%d.%m.%Y") if c else ""
        status = "куплено" if s in WON else "закрыто" if s == 143 else st.get(s, "открыта")
        ws.append([k, URL.format(lid), cf, score, keys, src, status, created, p or "", snip, "Оптовик" if cf else "", ""])
    last = ws.max_row
    for c in ws[3]:
        c.font = Font(bold=True)
    for col, w in zip("ABCDEFGHIJKL", [5, 44, 22, 6, 30, 22, 14, 11, 11, 80, 14, 30]):
        ws.column_dimensions[col].width = w
    for row in ws.iter_rows(min_row=4, max_row=last):
        for c in row:
            c.alignment = Alignment(wrap_text=True, vertical="top")
    dv = DataValidation(type="list", formula1='"Дилер,Площадка,Оптовик,Перекупщик,Нет"', allow_blank=True)
    ws.add_data_validation(dv); dv.add(f"K4:K{last}")
    ws.freeze_panes = "C4"; ws.auto_filter.ref = f"A3:L{last}"
    i = wb.create_sheet("Как искали")
    for line in [["Признак", "Вес", "Слова"]] + [[n, w, p] for n, p, w in KEYS] + [
        [], ["Балл = сумма весов найденных признаков; в список попадают сделки с баллом от 2 и подтверждённые руководителем."],
        ["«Площадка» не учитывается рядом со словами «разгрузка», «выгрузка», «погрузка», «парковка», «стройка»; «стройплощадка» — тоже."],
        ["«Дилер (упоминание)» — часто клиент говорит об официальном дилере-конкуренте, поэтому вес 1."],
        [f"Диалогов Telegram с признаками без однозначной сделки: {tg_unlinked} — их нужно сопоставить вручную."]]:
        i.append(line)
    i.column_dimensions["A"].width = 28; i.column_dimensions["C"].width = 90
    wb.save(OUT)
    cnt = collections.Counter(r[2] >= 3 for r in rows)
    print(f"{OUT}: {len(rows)} сделок (подтверждено {sum(1 for r in rows if r[1])}, балл ≥3: {cnt[True]}), Telegram без сделки: {tg_unlinked}")


if __name__ == "__main__":
    main()
