"""Дилеры, площадки, оптовики в amoCRM (по просьбе пользователя 30.11.2026).
1) Поле «Тип клиента»: + значение «Дилер / площадка / оптовик».
2) Воронка «Партнёры» — только с флагом --pipeline (пользователь 01.12.2026: пока не нужна).
3) Общий тег «Партнёр» (один фильтр для всех) + тег типа «Оптовик», «Площадка», «Дилер», «Перекупщик» на сделку и её контакты + тип клиента в сделке —
   только для подтверждённых: data/dealers_confirmed.json (назвал руководитель) и data/dealers_decisions.json
   (решения из Google Таблицы кандидатов). Оба файла не в git.
Запуск: python3 amo_analytics/amo_dealers.py — только показать план; --apply — применить.
Повторный запуск безопасен: уже сделанное пропускается; теги добавляются (tags_to_add), чужие теги не стираются."""
import json, os, sys
sys.path.insert(0, os.path.dirname(__file__))
from export import Amo

APPLY = "--apply" in sys.argv
PIPELINE = "--pipeline" in sys.argv
COMMON = "Партнёр"
ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
FIELD, VALUE = "Тип клиента", "Дилер / площадка / оптовик"
PIPE = "Партнёры"
STAGES = [("Найден партнёр", 10, "#98cbff"), ("Условия отправлены", 20, "#fffeb2"), ("Обсуждаем", 30, "#ffce5a"),
          ("Пробная партия", 40, "#ffc8c8"), ("Работаем", 142, None), ("Отказ", 143, None)]
TAGS = {"Оптовик", "Площадка", "Дилер", "Перекупщик"}


class AmoW(Amo):
    def send(self, method, path, body):
        if not APPLY:
            print("   [проверка]", method, path); return None
        for attempt in range(6):
            r = self.s.request(method, self.base + path, json=body, timeout=60)
            if r.status_code == 429 or r.status_code >= 500:
                __import__("time").sleep(2 ** attempt); continue
            if r.status_code >= 400:
                print("   ОШИБКА", r.status_code, r.text[:600]); return None
            __import__("time").sleep(0.2)
            return r.json() if r.text else {}


def decisions():
    d = {}
    for name in ("dealers_confirmed.json", "dealers_decisions.json"):
        p = os.path.join(ROOT, "data", name)
        if os.path.exists(p):
            for k, v in json.load(open(p)).items():
                tag = next((t for t in TAGS if t.lower() in v.lower()), None)
                if tag:
                    d[int(k)] = tag
    return d


def main():
    a = AmoW("gres16", "proxy-injected")
    print("1. Поле «Тип клиента»")
    f = next((x for x in a.paginate("/leads/custom_fields", "custom_fields") if x["name"] == FIELD), None)
    if not f:
        sys.exit("   поле «Тип клиента» не найдено — сначала amo_setup.py")
    enums = f.get("enums") or []
    enum = next((e for e in enums if e["value"] == VALUE), None)
    if enum:
        print(f"   значение «{VALUE}» уже есть")
    else:
        print(f"   сейчас: {', '.join(e['value'] for e in enums)}; + «{VALUE}»")
        body = {"enums": [{"id": e["id"], "value": e["value"], "sort": e["sort"]} for e in enums] +
                         [{"value": VALUE, "sort": max([e["sort"] for e in enums] or [0]) + 10}]}
        r = a.send("PATCH", f"/leads/custom_fields/{f['id']}", body)
        if r:
            enum = next((e for e in r.get("enums", []) if e["value"] == VALUE), None)

    print(f"2. Воронка «{PIPE}»")
    pipes = a.get("/leads/pipelines")["_embedded"]["pipelines"]
    if not PIPELINE:
        print("   пропускаю (нужен флаг --pipeline)")
    elif any(p["name"] == PIPE for p in pipes):
        print("   уже есть")
    else:
        st = []
        for n, s, c in STAGES:
            d = {"name": n, "sort": s} if s < 100 else {"id": s, "name": n}
            if c: d["color"] = c
            st.append(d)
        print("   + " + " → ".join(n for n, _, _ in STAGES))
        a.send("POST", "/leads/pipelines", [{"name": PIPE, "is_main": False, "is_unsorted_on": False,
                                             "sort": 100 + len(pipes), "_embedded": {"statuses": st}}])

    print("3. Теги и тип клиента")
    dec = decisions()
    if not dec:
        print("   подтверждённых нет"); return
    upd_leads, upd_contacts = [], {}
    for lid, tag in sorted(dec.items()):
        l = a.get(f"/leads/{lid}", {"with": "contacts"})
        if not l:
            print(f"   сделка {lid} не найдена"); continue
        have = {t["name"] for t in l.get("_embedded", {}).get("tags", [])}
        cur = next((c for c in l.get("custom_fields_values") or [] if c.get("field_name") == FIELD), None)
        body = {"id": lid}
        add = [t for t in (COMMON, tag) if t not in have]
        if add:
            body["tags_to_add"] = [{"name": t} for t in add]
        if not cur and enum:
            body["custom_fields_values"] = [{"field_id": f["id"], "values": [{"enum_id": enum["id"]}]}]
        elif not cur:
            body["_type"] = "будет задан после создания значения"
        if len(body) > 1:
            upd_leads.append(body)
        for c in l.get("_embedded", {}).get("contacts", []):
            upd_contacts.setdefault(c["id"], set()).update({COMMON, tag})
        print(f"   сделка {lid}: теги «{COMMON}», «{tag}»{' (уже есть)' if {COMMON, tag} <= have else ''}"
              f"{'; тип клиента уже: ' + cur['values'][0]['value'] if cur else '; тип клиента → «' + VALUE + '»'}"
              f"; контактов: {len(l.get('_embedded', {}).get('contacts', []))}")
    for b in upd_leads:
        b.pop("_type", None)
    upd_leads = [b for b in upd_leads if len(b) > 1]
    for i in range(0, len(upd_leads), 50):
        a.send("PATCH", "/leads", upd_leads[i:i + 50])
    cb = [{"id": cid, "tags_to_add": [{"name": t} for t in sorted(tags)]} for cid, tags in upd_contacts.items()]
    print(f"   итого: сделок к изменению {len(upd_leads)}, контактов {len(cb)}")
    for i in range(0, len(cb), 50):
        a.send("PATCH", "/contacts", cb[i:i + 50])
    print("Готово." if APPLY else "Это проверка. Для применения: --apply")


if __name__ == "__main__":
    main()
