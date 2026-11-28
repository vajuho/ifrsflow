import os
from pathlib import Path

import requests
from dotenv import load_dotenv

load_dotenv()
HEADERS = {"User-Agent": os.environ["SEC_USER_AGENT"]}
URL = "https://www.sec.gov/files/company_tickers.json"  # verify at https://www.sec.gov/developer

r = requests.get(URL, headers=HEADERS, timeout=30)
r.raise_for_status()

out = Path("data/raw/edgar")
out.mkdir(parents=True, exist_ok=True)
(out / "company_tickers.json").write_text(r.text)
print(list(r.json().items())[:3])