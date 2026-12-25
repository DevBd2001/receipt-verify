"""প্রতি রাতে আগের দিনের রিপোর্ট (সব User x সব Section) Google Sheet-এ আনে।"""
import json, os, sys, time
from datetime import datetime, timedelta
from urllib.parse import urljoin
from zoneinfo import ZoneInfo

import requests
from bs4 import BeautifulSoup

BASE = "http://122.152.50.54:81/cnf_final/final/cms/admin/"
FORM_URL = BASE + "?app=cnf-DetailsReport&action=_new"
REPORT_URL = BASE + "?app=cnf-DetailsReport&action=_pass"
COLUMNS = ["SL", "M.R No", "C&F Name", "AIN", "Importer Name", "BIN",
           "Time", "QTY", "Per Amount", "Amount"]
HEADER = ["Date", "User", "Section"] + COLUMNS[1:]


def soup_of(response):
    response.raise_for_status()
    return BeautifulSoup(response.content, "lxml")


def login(session, username, password):
    page = session.get(FORM_URL, timeout=60)
    doc = soup_of(page)
    box = doc.select_one("input[type=password]")
    if box is None:
        sys.exit("লগইন ফর্ম পাওয়া যায়নি")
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
    session.post(urljoin(page.url, form.get("action") or page.url),
                 data=data, timeout=60).raise_for_status()


def options(doc, select_id):
    found = [o.get("value", "") for o in doc.select(f"select#{select_id} option")]
    return [v for v in found if v and not v.startswith("Select")]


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

    session = requests.Session()
    login(session, os.environ["CNF_USER"], os.environ["CNF_PASS"])
    form = soup_of(session.get(FORM_URL, timeout=60))
    users, sections = options(form, "username"), options(form, "Section")
    if not users or not sections:
        sys.exit("User/Section তালিকা পাওয়া যায়নি (লগইন ব্যর্থ?)")

    sheet = open_sheet()
    seen = {tuple(r[:4]) for r in sheet.get_all_values()[1:]}
    new_rows, failed = [], []
    for user in users:
        for section in sections:
            try:
                doc = soup_of(session.post(REPORT_URL, timeout=90, data={
                    "data[fdate]": day, "data[tdate]": day,
                    "data[username]": user, "data[Section]": section}))
                rows = parse_report(doc)
                if rows is None:
                    raise ValueError("রিপোর্ট টেবিল নেই")
            except (requests.RequestException, ValueError) as error:
                failed.append(f"{user} / {section}: {error}")
                continue
            for row in rows:
                values = [day, user, section] + [row.get(c, "") for c in COLUMNS[1:]]
                key = tuple(values[:4])
                if key not in seen:
                    seen.add(key)
                    new_rows.append(values)
            time.sleep(0.5)

    if new_rows:
        sheet.append_rows(new_rows, value_input_option="RAW")
    print(f"{day}: {len(new_rows)} টি নতুন সারি, {len(failed)} টি ব্যর্থ")
    if failed:
        print("\n".join(failed[:30]))
        sys.exit(1)


if __name__ == "__main__":
    main()
