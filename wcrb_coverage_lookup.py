import asyncio
import csv
import os
import re
from playwright.async_api import async_playwright, TimeoutError as PlaywrightTimeoutError
from bs4 import BeautifulSoup

COVERAGE_URL = "https://www.wcrb.org/coverage-lookup/"
INPUT_CSV    = "/home/paja/PycharmProjects/Scott2/EXP Mode Details 10k do kraja.csv"
OUTPUT_CSV   = "/home/paja/PycharmProjects/Scott2/coverage_lookup_output.csv"

# Number of parallel browser pages
WORKERS = 5

# Resume: 1-based position in the input CSV to start from (876 = skip first 875)
START_FROM_INDEX = 1322543

# ── Selectors ────────────────────────────────────────────────────────────────
NAME_INPUT     = "#ctl00_body_txtEmplName_name"
DATE_INPUT     = "#ctl00_body_txtEmplName_date"
SEARCH_BUTTON  = "#ctl00_body_btnEmployerSearch"
RESULT_TABLE   = "#ctl00_body_dgResult"
NEW_SEARCH_BTN = '[name="ctl00$body$btnOverviewNewSearch"]'
ACCEPT_BTN     = "#ctl00_body_btnDisclaimerAccept"

# ── Dates → column names ─────────────────────────────────────────────────────
LOOKUP_DATES = [
    ("Carrier Current", "4/26/2026"),
    ("Carrier 2025",    "4/26/2025"),
    ("Carrier 2024",    "4/26/2024"),
    ("Carrier 2023",    "4/26/2023"),
    ("Carrier 2022",    "4/26/2022"),
    ("Carrier 2021",    "4/26/2021"),
    ("Carrier 2020",    "4/26/2020"),
]

FIELDNAMES = [
    "Company Name",
    "Company Address",
    "Carrier Current",
    "Carrier 2025",
    "Carrier 2024",
    "Carrier 2023",
    "Carrier 2022",
    "Carrier 2021",
    "Carrier 2020",
]


def load_companies():
    seen = set()
    companies = []
    with open(INPUT_CSV, "r", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        for row in reader:
            name = row["Company Name"].strip()
            if name and name not in seen:
                seen.add(name)
                companies.append(name)
    return companies


def load_done():
    """Return set of company names already written to the output file."""
    done = set()
    if os.path.exists(OUTPUT_CSV) and os.path.getsize(OUTPUT_CSV) > 0:
        with open(OUTPUT_CSV, "r", encoding="utf-8") as f:
            reader = csv.DictReader(f)
            for row in reader:
                name = row.get("Company Name", "").strip()
                if name:
                    done.add(name)
    return done


async def go_to_search(page):
    """Cold start: URL → New Search → Accept → search form ready."""
    await page.goto(COVERAGE_URL)
    await page.wait_for_load_state("networkidle")

    try:
        await page.click(NEW_SEARCH_BTN, timeout=8000)
        await page.wait_for_load_state("networkidle")
    except PlaywrightTimeoutError:
        pass

    try:
        await page.click(ACCEPT_BTN, timeout=8000)
        await page.wait_for_load_state("networkidle")
    except PlaywrightTimeoutError:
        pass

    await page.wait_for_selector(NAME_INPUT, timeout=15000)


async def reset_to_search(page):
    try:
        await page.click(NEW_SEARCH_BTN, timeout=5000)
        await page.wait_for_load_state("networkidle")
        await page.wait_for_selector(NAME_INPUT, timeout=8000)
        return
    except Exception:
        pass
    await go_to_search(page)


def extract_from_td(td, company_name):
    """Return (carrier, address) from the matched result <td>."""
    name_upper = company_name.upper()

    div = td.find("div", id=re.compile(r"^div_\d+"))
    carrier = ""
    div_text_lines = set()

    if div:
        raw = [l.strip() for l in div.get_text(separator="\n").splitlines() if l.strip()]
        div_text_lines = set(raw)
        filtered = [l for l in raw if "Insurance Company Information" not in l]
        carrier = filtered[0] if filtered else ""

    all_lines = [l.strip() for l in td.get_text(separator="\n").splitlines() if l.strip()]
    addr_lines = [
        l for l in all_lines
        if l.upper() != name_upper and l not in div_text_lines
    ]
    street   = addr_lines[0] if len(addr_lines) > 0 else ""
    city_zip = addr_lines[1] if len(addr_lines) > 1 else ""
    address  = f"{street}\n{city_zip}" if city_zip else street

    return carrier, address


async def search_and_extract(page, company_name, date_str):
    """Search by name + date, return (carrier, address) for exact name match."""
    await page.fill(NAME_INPUT, "")
    await page.fill(NAME_INPUT, company_name)

    try:
        await page.fill(DATE_INPUT, "")
        await page.fill(DATE_INPUT, date_str)
    except Exception:
        pass

    await page.click(SEARCH_BUTTON)
    await page.wait_for_load_state("networkidle")

    try:
        await page.wait_for_selector(RESULT_TABLE, timeout=10000)
    except PlaywrightTimeoutError:
        return "", ""

    html = await page.content()
    soup = BeautifulSoup(html, "html.parser")
    table = soup.find(id="ctl00_body_dgResult")
    if not table:
        return "", ""

    name_upper = company_name.upper()

    for tr in table.find_all("tr"):
        td = tr.find("td")
        if not td:
            continue
        link = td.find("a", title=lambda t: t and "Insurance" in t)
        if not link:
            continue
        if link.get_text(strip=True).upper() != name_upper:
            continue
        return extract_from_td(td, company_name)

    return "", ""


async def worker(worker_id, queue, page, writer, lock, f, total):
    while True:
        try:
            idx, name = queue.get_nowait()
        except asyncio.QueueEmpty:
            break

        try:
            print(f"[W{worker_id}] [{idx}/{total}] {name}")
            row = {"Company Name": name, "Company Address": ""}

            for col_name, date_str in LOOKUP_DATES:
                try:
                    carrier, address = await search_and_extract(page, name, date_str)
                    row[col_name] = carrier
                    if address and not row["Company Address"]:
                        row["Company Address"] = address
                    print(f"  [W{worker_id}] {col_name}: {carrier or '(not found)'}")
                    await reset_to_search(page)
                except Exception as e:
                    print(f"  [W{worker_id}] {col_name}: ERROR — {e}")
                    row[col_name] = ""
                    try:
                        await go_to_search(page)
                    except Exception:
                        pass

            async with lock:
                writer.writerow(row)
                f.flush()

        finally:
            queue.task_done()


async def main():
    all_companies = load_companies()
    done          = load_done()
    todo          = [name for name in all_companies if name not in done]

    print(f"Total: {len(all_companies)} | Already done: {len(done)} | Remaining: {len(todo)}")

    if not todo:
        print("Nothing left to do.")
        return

    queue = asyncio.Queue()
    for idx, name in enumerate(todo, start=len(done) + 1):
        queue.put_nowait((idx, name))

    is_new = not os.path.exists(OUTPUT_CSV) or os.path.getsize(OUTPUT_CSV) == 0
    lock   = asyncio.Lock()

    num_workers = min(WORKERS, len(todo))

    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)

        # Each worker gets its own browser context + page
        pages = []
        for i in range(num_workers):
            ctx  = await browser.new_context()
            page = await ctx.new_page()
            await go_to_search(page)
            pages.append(page)
            print(f"Worker {i + 1} ready")

        with open(OUTPUT_CSV, "a", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=FIELDNAMES)
            if is_new:
                writer.writeheader()

            tasks = [
                asyncio.create_task(
                    worker(i + 1, queue, pages[i], writer, lock, f, len(all_companies) - len(done))
                )
                for i in range(num_workers)
            ]

            await asyncio.gather(*tasks)

        await browser.close()

    print(f"\nDone → {OUTPUT_CSV}")


if __name__ == "__main__":
    asyncio.run(main())
