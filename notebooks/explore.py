import os
from pathlib import Path

import requests
from dotenv import load_dotenv

load_dotenv()
HEADERS = {"User-Agent": os.environ["SEC_USER_AGENT"]}
CIK = "0000320193"  # Apple; CIK is zero-padded to 10 digits
URL = f"https://data.sec.gov/api/xbrl/companyfacts/CIK{CIK}.json"

r = requests.get(URL, headers=HEADERS, timeout=30)
r.raise_for_status()

out = Path("data/raw/edgar")
out.mkdir(parents=True, exist_ok=True)
(out / f"{CIK}.json").write_text(r.text)   # raw stays untouched; data/raw is gitignored

data = r.json()
print(data.keys())
print(data["facts"].keys())
