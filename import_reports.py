"""প্রতি রাতে শুধু "nur"-এর গতকালের রিপোর্ট (সব Section) Google Sheet-এ আনে।"""
import json, os, sys, time
from datetime import datetime, timedelta
from urllib.parse import urljoin
from zoneinfo import ZoneInfo

import requests
from bs4 import BeautifulSoup

BASE = os.environ["CNF_BASE"]  # পোর্টালের URL এখন Secret থেকে আসছে, কোডে লেখা নেই
FORM_URL = BASE + "?app=cnf-DetailsReport&action=_new"
PRINT_URL = BASE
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
    page = session.get(FORM_URL, timeout=60)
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
                 data=data, timeout=60).raise_for_status()
    log("লগইন রিকোয়েস্ট সম্পন্ন।")


def select_options(doc, select_id, name_hint):
    """<select> থেকে (value, label) তালিকা ফেরত দেয়।"""
    select = doc.select_one(f"select#{select_id}") or doc.select_one(f"select[name*={name_hint}]")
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
            elif names and len(cells) >= 2:
                mr_idx = names.index("M.R No") if "M.R No" in names else 1
                mr_no = cells[mr_idx] if mr_idx < len(cells) else ""
                if mr_no.isdigit():
                    row = {
                        col: (cells[i] if i < len(cells) else "")
                        for i, col in enumerate(names)
                    }
                    rows.append(row)
        if names:
            return rows
    return None


def fetch_report_with_retry(session, params, retries=2, timeout=60):
    last_error = None
    for attempt in range(retries + 1):
        try:
            resp = session.get(PRINT_URL, timeout=timeout, params=params)
            doc = soup_of(resp)
            rows = parse_report(doc)
            if rows is None:
                raise ValueError("রিপোর্ট টেবিল নেই")
            return rows
        except (requests.RequestException, ValueError) as error:
            last_error = error
            if attempt < retries:
                time.sleep(1.5 * (attempt + 1))
    raise last_error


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

    # ONLY_USERS workflow ফাইলের env: অংশে ম্যানুয়ালি সেট করতে হবে (যেমন: ONLY_USERS: nur)
    only_users = {
        u.strip().lower()
        for u in os.environ.get("ONLY_USERS", "").split(",")
        if u.strip()
    }

    log(f"শুরু হচ্ছে! তারিখ: {day}" + (f", স্কোপ: {', '.join(only_users)}" if only_users else ""))

    session = requests.Session()
    login(session, os.environ["CNF_USER"], os.environ["CNF_PASS"])

    log("User এবং Section তালিকা আনা হচ্ছে...")
    form = soup_of(session.get(FORM_URL, timeout=60))
    users = select_options(form, "username", "user")
    sections = select_options(form, "Section", "section")
    if not users or not sections:
        sys.exit("User/Section তালিকা পাওয়া যায়নি (লগইন ব্যর্থ হতে পারে!)")

    if only_users:
        users = [(uid, lbl) for uid, lbl in users if lbl.lower() in only_users or uid.lower() in only_users]
        if not users:
            sys.exit(f"ONLY_USERS ({', '.join(only_users)}) dropdown-এ পাওয়া যায়নি")

    log(f"পাওয়া গেছে: {len(users)} জন User, {len(sections)} টি Section")

    sheet = open_sheet()
    seen = {tuple(r[:4]) for r in sheet.get_all_values()[1:]}
    log(f"সিটে আগে থেকেই আছে: {len(seen)} টি সারি")

    total_new, failed = 0, []
    for u_idx, (user_id, user_label) in enumerate(users, 1):
        user_rows = []
        for sec_val, sec_label in sections:
            params = {
                "app": "cnf-DetailsReport",
                "action": "_print",
                "id": user_id,
                "fdate": day,
                "tdate": day,
                "username": user_label,
                "Section": sec_val,
            }
            try:
                rows = fetch_report_with_retry(session, params, retries=2, timeout=60)
            except (requests.RequestException, ValueError) as error:
                msg = f"{user_label} / {sec_label} (id={user_id}): {error}"
                failed.append(msg)
                log(f"[{u_idx}/{len(users)}] ❌ {msg}")
                continue

            for row in rows:
                values = [day, user_label, sec_label] + [row.get(c, "") for c in COLUMNS[1:]]
                key = tuple(values[:4])
                if key not in seen:
                    seen.add(key)
                    user_rows.append(values)
            time.sleep(0.15)

        if user_rows:
            sheet.append_rows(user_rows, value_input_option="RAW")
            total_new += len(user_rows)
            log(f"[{u_idx}/{len(users)}] ✅ {user_label}: +{len(user_rows)} সারি সেভ হয়েছে (মোট: {total_new})")
        else:
            log(f"[{u_idx}/{len(users)}] ➖ {user_label}: নতুন সারি নেই")

    log(f"শেষ! {day}: মোট {total_new} টি নতুন সারি, {len(failed)} টি ব্যর্থ")
    if failed:
        log("প্রথম কিছু ব্যর্থতার তালিকা:")
        log("\n".join(failed[:20]))
        sys.exit(1)


if __name__ == "__main__":
    main()
