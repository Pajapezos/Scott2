import csv
import os
import random
import re
import sys
import time

import requests
from bs4 import BeautifulSoup

COVERAGE_URL = "https://www.wcrb.org/coverage-lookup/"
OUTPUT_CSV   = os.path.join(os.path.dirname(__file__), "output2020_2.csv")

INPUT_CSV = '/home/paja/PycharmProjects/Scott2/novi/EXP Mode Details v2_2.csv'

def load_companies():
    seen, companies = set(), []
    with open(INPUT_CSV, encoding="utf-8") as f:
        for row in csv.DictReader(f):
            name = row['Company Name'].strip()
            if name and name not in seen:
                seen.add(name)
                companies.append(name)
    return companies

# (column_name, date)  — order matches CSV header
LOOKUPS = [
    # ("Carrier Current", "02/11/2026"),
    # ("Carrier 2025",    "02/11/2025"),
    # ("Carrier 2024",    "02/11/2024"),
    ("Carrier 2023",    "02/11/2023"),
    ("Carrier 2022",    "02/11/2022"),
    ("Carrier 2021",    "02/11/2021"),
    ("Carrier 2020",    "02/11/2020"),
]

FIELDNAMES = [
    "Company Name", "Company Address",
    "Carrier Current",
    "Carrier 2025", "Carrier 2024", "Carrier 2023",
    "Carrier 2022", "Carrier 2021", "Carrier 2020",
]

HEADERS = {
    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,image/apng,*/*;q=0.8,application/signed-exchange;v=b3;q=0.7",
    "Accept-Language": "en-US,en;q=0.9",
    "Accept-Encoding": "gzip, deflate, br",
    "Cache-Control": "max-age=0",
    "Content-Type": "application/x-www-form-urlencoded",
    "Origin": "https://www.wcrb.org",
    "Referer": COVERAGE_URL,
    "Sec-Ch-Ua": '"Chromium";v="124", "Google Chrome";v="124", "Not-A.Brand";v="99"',
    "Sec-Ch-Ua-Mobile": "?0",
    "Sec-Ch-Ua-Platform": '"Linux"',
    "Sec-Fetch-Dest": "document",
    "Sec-Fetch-Mode": "navigate",
    "Sec-Fetch-Site": "same-origin",
    "Sec-Fetch-User": "?1",
    "Upgrade-Insecure-Requests": "1",
}


def extract_fields(html, label):
    soup = BeautifulSoup(html, "html.parser")

    def f(name):
        el = soup.find("input", {"name": name})
        return el["value"] if el and el.get("value") is not None else ""

    m = re.search(r'"challengeScript"\s*:\s*"~(\d+)"', html)
    nobot = str(~int(m.group(1))) if m else ""

    btns = [i.get("name", "") for i in soup.find_all("input", type="submit")]
    print(f"  [{label}] nobot={'OK:' + nobot if nobot else '*** NOT FOUND ***'}"
          f"  viewstate={'OK' if f('__VIEWSTATE') else '*** MISSING ***'}"
          f"  buttons={btns}")
    return {
        "__EVENTTARGET": "",
        "__EVENTARGUMENT": "",
        "__VIEWSTATE": f("__VIEWSTATE"),
        "__VIEWSTATEGENERATOR": f("__VIEWSTATEGENERATOR"),
        "__EVENTVALIDATION": f("__EVENTVALIDATION"),
        "ctl00$body$notBot$notBot_NoBotExtender_ClientState": nobot,
    }, soup


def init_session():
    s = requests.Session()
    s.headers.update(HEADERS)

    r1 = s.get(COVERAGE_URL)
    f1, _ = extract_fields(r1.text, "GET")
    time.sleep(1)


    r3 = s.post(COVERAGE_URL, data={**f1, "ctl00$body$btnOverviewNewSearch": "New Search"})
    f3, _ = extract_fields(r3.text, "new-search")


    r2 = s.post(COVERAGE_URL, data={**f3, "ctl00$body$btnDisclaimerAccept": "Accept"})
    f2, soup3 = extract_fields(r2.text, "disclaimer")
    time.sleep(1)

    if not soup3.find("input", {"name": "ctl00$body$txtEmplName_name"}):
        raise RuntimeError("Search form not found after init")

    return s, f2


def search_one(s, fields, company, date):
    """Submit one search. Returns (carrier, address)."""
    time.sleep(1)
    r = s.post(COVERAGE_URL, data={
        **fields,
        "ctl00$body$txtCoverageDate": date,
        "ctl00$body$txtEmplName_name": company,
        "ctl00$body$txtEmplName_zip": "",
        "ctl00$body$btnEmployerSearch": "Name Search >>",
        "ctl00$body$txtEmplStreet": "",
        "ctl00$body$txtEmplCity": "",
        "ctl00$body$txtEmplZip": "",
    })
    _, soup = extract_fields(r.text, f"search-{date}")

    on_results_page = bool(
        soup.find("input", {"name": "ctl00$body$btnBackToSearch"}) or
        soup.find(id="ctl00_body_dgResult")
    )
    no_results_msg = "No results matching" in r.text
    was_processed = on_results_page or no_results_msg
    # print(f"  was_processed={was_processed}  on_results={on_results_page}  no_results_msg={no_results_msg}")

    if not was_processed:
        raise RuntimeError("rejected")

    table = soup.find(id="ctl00_body_dgResult")
    if not table:
        return "", ""

    name_upper = company.upper()
    for tr in table.find_all("tr"):
        td = tr.find("td")
        if not td:
            continue
        link = td.find("a", title=lambda t: t and "Insurance" in t)
        if not link or link.get_text(strip=True).upper() != name_upper:
            continue

        div = td.find("div", id=re.compile(r"^div_\d+"))
        carrier = ""
        div_lines = set()
        if div:
            lines = [l.strip() for l in div.get_text("\n").splitlines() if l.strip()]
            div_lines = set(lines)
            lines = [l for l in lines if "Insurance Company Information" not in l]
            carrier = lines[0] if lines else ""

        all_lines = [l.strip() for l in td.get_text("\n").splitlines() if l.strip()]
        addr_parts = [l for l in all_lines if l.upper() != name_upper and l not in div_lines]
        address = f"{addr_parts[0]}, {addr_parts[1]}" if len(addr_parts) >= 2 else (addr_parts[0] if addr_parts else "")
        return carrier, address

    return "", ""


RESUME_FROM = "LARKMAN CONSTRUCTION INC"  # set to "" to process all


def main():
    companies = load_companies()
    if RESUME_FROM:
        try:
            start = next(i for i, c in enumerate(companies) if c == RESUME_FROM)
            print(f"Resuming from index {start}: {RESUME_FROM!r}\n")
            companies = companies[start:]
        except StopIteration:
            print(f"WARNING: RESUME_FROM company not found, starting from beginning.\n")

    for company in companies:
        print(f"Company: {company!r}\n")

        row = {"Company Name": company, "Company Address": ""}

        for col, date in LOOKUPS:
            print(f"\n--- {col} ({date}) ---")
            carrier, address = "", ""
            for attempt in range(4):
                try:
                    s, fields = init_session()
                    carrier, address = search_one(s, fields, company, date)
                    break
                except RuntimeError as e:
                    if "rejected" in str(e):
                        wait = random.randint(50, 65)
                        print(f"  rejected — waiting {wait}s before retry (attempt {attempt + 1}/4)...")
                        time.sleep(wait)
                    else:
                        print(f"  ERROR: {e}")
                        break
                except Exception as e:
                    print(f"  ERROR: {e}")
                    break

            row[col] = carrier
            if address and not row["Company Address"]:
                row["Company Address"] = address
            print(f"  => {carrier or '(not found)'}")

        is_new = not os.path.exists(OUTPUT_CSV) or os.path.getsize(OUTPUT_CSV) == 0
        with open(OUTPUT_CSV, "a", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=FIELDNAMES)
            if is_new:
                writer.writeheader()
            writer.writerow(row)

        print(f"\nWritten to {OUTPUT_CSV}")
        print(row)
        time.sleep(1)


if __name__ == "__main__":
    main()
