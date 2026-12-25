"""প্রতি রাতে আগের দিনের রিপোর্ট (সব User) Google Sheet-এ আনে।"""
import json, os, sys, time
from datetime import datetime, timedelta
from urllib.parse import urljoin
from zoneinfo import ZoneInfo

import requests
from bs4 import BeautifulSoup

BASE = "http://122.152.50.54:81/cnf_final/final/cms/admin/"
FORM_URL = BASE + "?app=cnf-DetailsReport&action=_new"
PRINT_URL = BASE + "?app=cnf-DetailsReport&action=_print"
COLUMNS = ["SL", "M.R No", "C&F Name", "AIN", "Importer Name", "BIN",
           "Time", "QTY", "Per Amount", "Amount"]
HEADER = ["Date", "User", "Section"] + COLUMNS[1:]


def log(msg):
    print(msg, flush=True)


def soup_of(response):
    response.raise_for_status()
    return BeautifulSoup(response.content, "lxml")


def login(session, username, password):
    log("লগইন পেজ খোলা হচ্ছে...")
    page = session.get(FORM_URL, timeout=30)
    doc = soup_of(page)
    box = doc.select_one("input[type=password]")
    if box is None:
        sys.exit("লগইন ফর্ম পাওয়া যায়নি (হয়তো সাইটে ঢোকা যাচ্ছে না)")
    form = box.find_parent("form")
    data, user_field = {}, None
    for field in form.select("input[name]"):
        kind = field.get("type", "text").lower()
        if kind == "password":
            data[field["name"]] = password
        elif kind in ("text", "email") and user_field is None:
            user_field = field["name"]
            data[user_field] = username
        elif kind not in ("reset", "button", "checkbox", "radio"):
            data[field["name"]] = field.get("value", "")
    log("লগইন করা হচ্ছে...")
    session.post(urljoin(page.url, form.get("action") or page.url),
                 data=data, timeout=30).raise_for_status()
    log("লগইন রিকোয়েস্ট সম্পন্ন।")


def user_options(doc):
    """select#username থেকে (id_value, label_text) তালিকা ফেরত দেয়।"""
    select = doc.select_one("select#username") or doc.select_one("select[name*=user]")
    if not select:
        return []
    result = []
    for opt in select.select("option"):
        val = (opt.get("value") or "").strip()
        label = " ".join(opt.get_text(" ", strip=True).split())
        if not val or label.lower().startswith("select"):
            continue
        result.append((val, label or val))
    return result


def default_section(doc):
    select = doc.select_one("select#Section") or doc.select_one("select[name*=section]")
    if not select:
        return ""
    selected = select.select_one("option[selected]")
    if selected:
        return " ".join(selected.get_text(" ", strip=True).split())
    for opt in select.select("option"):
        val = (opt.get("value") or "").strip()
        if val and not val.lower().startswith("select"):
            return " ".join(opt.get_text(" ", strip=True).split())
    return ""


def clean(cell):
    return " ".join(cell.get_text(" ", strip=True).split())


def parse_report(doc):
    """রিপোর্টের সারি ফেরত দেয়; টেবিল না পেলে None।"""
    for table in doc.find_all("table"):
        names, rows = None, []
        for tr in table.find_all("tr"):
            if tr.find_parent("table") is not table:
                continue
            cells = [clean(c) for c in tr.find_all(["td", "th"], recursive=False)]
            if "M.R No" in cells:
                names = cells
            elif names and len(cells) == len(names):
                row = dict(zip(names, cells))
                if row.get("M.R No", "").isdigit():
                    rows.append(row)
        if names:
            return rows
    return None


def open_sheet():
    import gspread
    log("Google Sheet-এর সাথে কানেক্ট করা হচ্ছে...")
    client = gspread.service_account_from_dict(
        json.loads(os.environ["GOOGLE_SERVICE_ACCOUNT"]))
    book = client.open_by_key(os.environ["SHEET_ID"])
    try:
        return book.worksheet("Receipts")
    except gspread.WorksheetNotFound:
        sheet = book.add_worksheet("Receipts", rows=1, cols=len(HEADER))
        sheet.append_row(HEADER)
        return sheet


def main():
    yesterday = datetime.now(ZoneInfo("Asia/Dhaka")).date() - timedelta(days=1)
    day = os.environ.get("REPORT_DATE") or yesterday.isoformat()
    log(f"শুরু হচ্ছে! তারিখ: {day}")

    session = requests.Session()
    login(session, os.environ["CNF_USER"], os.environ["CNF_PASS"])

    log("User তালিকা আনা হচ্ছে...")
    form = soup_of(session.get(FORM_URL, timeout=30))
    users = user_options(form)
    section_label = default_section(form)
    if not users:
        sys.exit("User তালিকা পাওয়া যায়নি (লগইন ব্যর্থ হতে পারে!)")
    log(f"পাওয়া গেছে: {len(users)} জন User (Section: {section_label or 'N/A'})")

    sheet = open_sheet()
    seen = {tuple(r[:4]) for r in sheet.get_all_values()[1:]}
    log(f"সিটে আগে থেকেই আছে: {len(seen)} টি সারি")

    total_new, failed = 0, []
    for idx, (user_id, user_label) in enumerate(users, 1):
        try:
            resp = session.get(PRINT_URL, timeout=20, params={
                "app": "cnf-DetailsReport",
                "action": "_print",
                "id": user_id,
                "fdate": day,
                "tdate": day,
            })
            doc = soup_of(resp)
            rows = parse_report(doc)
            if rows is None:
                raise ValueError("রিপোর্ট টেবিল নেই")
        except (requests.RequestException, ValueError) as error:
            failed.append(f"{user_label} (id={user_id}): {error}")
            log(f"[{idx}/{len(users)}] ❌ {user_label} (id={user_id}): {error}")
            continue

        user_rows = []
        for row in rows:
            values = [day, user_label, section_label] + [row.get(c, "") for c in COLUMNS[1:]]
            key = tuple(values[:4])
            if key not in seen:
                seen.add(key)
                user_rows.append(values)

        if user_rows:
            sheet.append_rows(user_rows, value_input_option="RAW")
            total_new += len(user_rows)
            log(f"[{idx}/{len(users)}] ✅ {user_label}: +{len(user_rows)} সারি সেভ হয়েছে (মোট: {total_new})")
        else:
            log(f"[{idx}/{len(users)}] ➖ {user_label}: নতুন সারি নেই")
        time.sleep(0.2)

    log(f"শেষ! {day}: মোট {total_new} টি নতুন সারি, {len(failed)} টি ব্যর্থ")
    if failed:
        log("প্রথম কিছু ব্যর্থতার তালিকা:")
        log("\n".join(failed[:20]))
        sys.exit(1)


if __name__ == "__main__":
    main()
