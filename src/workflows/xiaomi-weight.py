"""
Pobiera pomiary z wagi Xiaomi S400 (Xiaomi Home) przez SmartScaleConnect
i dopisuje nowe pomiary do bazy Notion "Waga (Xiaomi)".

Wymagane zmienne środowiskowe:
  XIAOMI_USERNAME, XIAOMI_PASSWORD - konto Xiaomi (hasło bez spacji)
  NOTION_TOKEN, NOTION_WEIGHT_DB_ID
Opcjonalne:
  XIAOMI_REGION (domyślnie "de" = Europa), XIAOMI_SCALE_MODEL (domyślnie S400 EU),
  XIAOMI_USER (np. "Mateusz" - tylko pomiary tego użytkownika wagi),
  XIAOMI_DAYS_BACK (domyślnie 30), SCALECONNECT_BIN (domyślnie ./scaleconnect)
"""
import csv
import io
import json
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone

import pytz
from dotenv import load_dotenv
from notion_client import Client

LOCAL_TZ = pytz.timezone("Europe/Warsaw")

# kolumna CSV -> (nazwa właściwości w Notion, typ)
FIELDS = {
    "Weight": "Waga (kg)",
    "BMI": "BMI",
    "BodyFat": "Tkanka tłuszczowa (%)",
    "BodyWater": "Woda (%)",
    "MuscleMass": "Mięśnie (kg)",
    "SkeletalMuscleMass": "Mięśnie szkieletowe (kg)",
    "BoneMass": "Masa kostna (kg)",
    "VisceralFat": "Tłuszcz trzewny",
    "MetabolicAge": "Wiek metaboliczny",
    "BasalMetabolism": "Przemiana materii (kcal)",
    "HeartRate": "Tętno",
}


def fetch_weights():
    user = os.environ["XIAOMI_USERNAME"].strip()
    password = os.environ["XIAOMI_PASSWORD"].strip()
    region = os.getenv("XIAOMI_REGION", "").strip() or "de"
    model = os.getenv("XIAOMI_SCALE_MODEL", "").strip() or "yunmai.scales.ms104"
    if " " in password:
        raise ValueError("Hasło Xiaomi nie może zawierać spacji (ograniczenie SmartScaleConnect).")

    # Token po zweryfikowanym logowaniu (userId:passToken z ciasteczek account.xiaomi.com)
    # - omija prośbę Xiaomi o kod SMS/e-mail przy logowaniu z serwera.
    import re
    token = re.sub(r"\s+", "", os.getenv("XIAOMI_TOKEN", ""))
    if token:
        # akceptuj też formy "userId=123;passToken=V1:..." itp.
        m_uid = re.search(r"userId[=:]\"?(\d+)", token)
        m_pt = re.search(r"passToken[=:]\"?([^;\"]+)", token)
        if m_uid and m_pt:
            uid, ptoken = m_uid.group(1), m_pt.group(1)
        else:
            uid, _, ptoken = token.partition(":")
            ptoken = ptoken.strip('"')
        if not uid.isdigit() or not ptoken:
            first = uid[:2] + "…" if uid else "(pusto)"
            raise ValueError(
                "XIAOMI_TOKEN ma złą postać. Oczekiwane: cyfryUserId:passToken. "
                f"Pierwsza część przed ':' zaczyna się od '{first}' (długość {len(uid)}), "
                "a powinna być samymi cyframi userId. "
                "Jeśli zaczyna się od 'V1', brakuje userId na początku.")
        token = f"{uid}:{ptoken}"
        with open("scaleconnect.json", "w") as f:
            json.dump({f"xiaomi:{user}": token}, f)
        print("Używam zapisanego tokenu Xiaomi (XIAOMI_TOKEN).")

    config = {"sync_xiaomi": {"from": f"xiaomihome {user} {password} {region} {model}", "to": "csv stdout"}}
    binary = os.getenv("SCALECONNECT_BIN", "./scaleconnect")
    result = subprocess.run([binary, "-c", json.dumps(config)], capture_output=True, text=True, timeout=300)
    out = result.stdout
    # wszystko przed nagłówkiem CSV to logi narzędzia
    start = out.find("Date,Weight,")
    if start < 0:
        print("SmartScaleConnect nie zwrócił danych.")
        print("stderr:", result.stderr[-2000:].replace(password, "***"))
        print("stdout:", out[-2000:].replace(password, "***"))
        if token:
            print("Token Xiaomi nie zadziałał (mógł wygasnąć) - pobierz nowy z przeglądarki.")
        diagnose_login(user, password)
        sys.exit(1)
    rows = list(csv.DictReader(io.StringIO(out[start:])))
    print(f"Pobrano {len(rows)} pomiarów z Xiaomi Home.")
    return rows


def diagnose_login(user, password):
    """Powtarza logowanie do konta Xiaomi i wypisuje powód odmowy (bez sekretów)."""
    import hashlib
    import httpx

    try:
        with httpx.Client(timeout=30, follow_redirects=False) as http:
            r1 = http.get("https://account.xiaomi.com/pass/serviceLogin?_json=true&sid=xiaomiio")
            d1 = json.loads(r1.text.replace("&&&START&&&", ""))
            form = {
                "_json": "true",
                "hash": hashlib.md5(password.encode()).hexdigest().upper(),
                "sid": d1.get("sid", "xiaomiio"),
                "callback": d1.get("callback", ""),
                "_sign": d1.get("_sign", ""),
                "qs": d1.get("qs", ""),
                "user": user,
            }
            r2 = http.post("https://account.xiaomi.com/pass/serviceLoginAuth2", data=form,
                           cookies={"deviceId": "garmintonotion01"})
            d2 = json.loads(r2.text.replace("&&&START&&&", ""))
    except Exception as e:
        print(f"DIAGNOZA: nie udało się sprawdzić logowania ({type(e).__name__}).")
        return

    code = d2.get("code")
    print("DIAGNOZA Xiaomi:",
          f"code={code}",
          f"result={d2.get('result')}",
          f"securityStatus={d2.get('securityStatus')}",
          f"captcha={'tak' if d2.get('captchaUrl') else 'nie'}",
          f"weryfikacja={'tak' if d2.get('notificationUrl') else 'nie'}",
          f"location={'jest' if d2.get('location') else 'brak'}",
          f"opis={d2.get('desc') or d2.get('description')}")
    if code == 70016:
        print("=> Xiaomi: zły login lub hasło.")
    elif d2.get("captchaUrl"):
        print("=> Xiaomi wymaga CAPTCHA przy logowaniu z serwera.")
    elif d2.get("notificationUrl") or d2.get("securityStatus"):
        print("=> Xiaomi wymaga dodatkowej weryfikacji (kod SMS/e-mail) dla tego logowania.")


def to_number(value):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return round(number, 2) if number else None


def parse_local(date_str):
    naive = datetime.strptime(date_str.strip(), "%Y-%m-%d %H:%M:%S")
    return LOCAL_TZ.localize(naive)


def minute_key(dt):
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M")


def existing_keys(notion, database_id, since):
    keys, cursor = set(), None
    while True:
        query = {
            "database_id": database_id,
            "filter": {"property": "Date", "date": {"on_or_after": since.isoformat()}},
            "page_size": 100,
        }
        if cursor:
            query["start_cursor"] = cursor
        response = notion.databases.query(**query)
        for page in response["results"]:
            date = page["properties"].get("Date", {}).get("date")
            if date and date.get("start"):
                keys.add(minute_key(datetime.fromisoformat(date["start"].replace("Z", "+00:00"))))
        if not response.get("has_more"):
            return keys
        cursor = response["next_cursor"]


def main():
    load_dotenv()
    if not os.getenv("XIAOMI_USERNAME") or not os.getenv("XIAOMI_PASSWORD"):
        print("Brak sekretów XIAOMI_USERNAME / XIAOMI_PASSWORD - pomijam wagę Xiaomi.")
        return
    database_id = os.environ["NOTION_WEIGHT_DB_ID"]
    notion = Client(auth=os.environ["NOTION_TOKEN"])

    only_user = os.getenv("XIAOMI_USER", "").strip()
    days_back = int(os.getenv("XIAOMI_DAYS_BACK", "") or 30)
    since = datetime.now(LOCAL_TZ) - timedelta(days=days_back)

    rows = fetch_weights()
    known = existing_keys(notion, database_id, since)
    added = 0
    for row in rows:
        if only_user and row.get("User", "").strip() not in ("", only_user):
            continue
        weight = to_number(row.get("Weight"))
        if not weight:
            continue
        measured_at = parse_local(row["Date"])
        if measured_at < since or minute_key(measured_at) in known:
            continue

        properties = {
            "Pomiar": {"title": [{"text": {"content": measured_at.strftime("%d.%m.%Y %H:%M")}}]},
            "Date": {"date": {"start": measured_at.isoformat()}},
            "Użytkownik": {"rich_text": [{"text": {"content": row.get("User", "") or ""}}]},
        }
        for column, name in FIELDS.items():
            properties[name] = {"number": to_number(row.get(column))}

        notion.pages.create(parent={"database_id": database_id}, properties=properties, icon={"emoji": "⚖️"})
        known.add(minute_key(measured_at))
        added += 1
        print(f"Dodano pomiar {measured_at:%Y-%m-%d %H:%M}: {weight} kg")

    print(f"Gotowe. Nowych pomiarów: {added}.")


if __name__ == "__main__":
    main()
