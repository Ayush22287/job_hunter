"""
MNC add-on for Job Radar v5.
Keep this file in the same folder as your script, saved as job_radar.py.
Run:  python mnc_radar.py      (instead of python job_radar.py)
"""
import json
import os
import random
import time

import job_radar as jr

# name searched : other spellings seen on job portals
MNCS = {
    # IT services
    "infosys": [], "tcs": ["tata consultancy services"], "wipro": [],
    "tech mahindra": [], "accenture": [], "capgemini": [], "cognizant": [],
    "ltimindtree": [], "mphasis": [], "persistent systems": ["persistent"],
    "coforge": [], "birlasoft": [], "hexaware": [], "ntt data": [],
    "dxc technology": ["dxc"], "kyndryl": [], "ust": [], "virtusa": [],
    "nagarro": [], "publicis sapient": [], "genpact": [], "atos": ["eviden"],
    # Consulting
    "deloitte": [], "pwc": ["pricewaterhousecoopers"], "ey": ["ernst & young"],
    "kpmg": [], "crowe": [],
    # Cloud, product and infrastructure
    "microsoft": [], "ibm": [], "oracle": [], "sap": [], "dell": [],
    "hewlett packard enterprise": ["hpe"], "cisco": [], "rackspace": [],
    "softwareone": [], "qualys": [], "amdocs": [],
    # Global capability centres and industry
    "siemens": [], "ericsson": [], "nokia": [], "honeywell": [], "bosch": [],
    "schneider electric": [], "optum": [], "cardinal health": [], "shell": [],
    "maersk": [], "walmart": [],
}
BATCH = int(os.environ.get("MNC_BATCH", "10"))   # companies per run
TERM = "Azure Cloud SRE Support"

# Fix: wrong Wells Fargo tenant in the main script
jr.WORKDAY_GCCS = [("Wells Fargo", "wf", "wd1", "WellsFargoJobs") if e[0] == "Wells Fargo" else e
                   for e in jr.WORKDAY_GCCS]

# Fix: do not reject "Associate Consultant" titles
_evaluate = jr.evaluate


def evaluate(company, title, *args, **kwargs):
    before = len(jr.JOBS)
    _evaluate(company, title.lower().replace("associate consultant", "associate cloud engineer"),
              *args, **kwargs)
    if len(jr.JOBS) > before:
        jr.JOBS[-1]["title"] = title          # show the real title in alerts


jr.evaluate = evaluate


def todays_batch():
    """A different group each day, so every company is covered within a week."""
    names = list(MNCS)
    groups = [names[i:i + BATCH] for i in range(0, len(names), BATCH)]
    return groups[int(time.time() // 86400) % len(groups)]


def fetch_mncs():
    if not jr.JOBSPY_AVAILABLE:
        print("python-jobspy not installed. Skipping MNC search.")
        return
    for company in todays_batch():
        print(f"  searching {company}...")
        try:
            df = jr.scrape_jobs(
                site_name=["linkedin", "indeed", "naukri"],
                search_term=f"{company} {TERM}", location="India",
                hours_old=jr.HOURS_OLD, results_wanted=25,
                country_indeed="india", linkedin_fetch_description=jr.FETCH_LINKEDIN_DESC)
        except Exception as e:
            print(f"[MNC Error] {company}: {e}")
            continue
        time.sleep(random.uniform(3, 6))
        if df is None or df.empty:
            continue
        names = [company] + MNCS[company]
        for _, row in df.iterrows():
            found = jr._clean(row.get("company"))
            if not any(jr.contains(n, found.lower()) for n in names):
                continue
            date = jr._clean(row.get("date_posted"))[:10]
            jr.evaluate(
                found, jr._clean(row.get("title")), jr._clean(row.get("location"), "India"),
                jr._clean(row.get("description")),
                jr._clean(row.get("job_url_direct")) or jr._clean(row.get("job_url")),
                "MNC search", jr.parse_dt(date + "T00:00:00+00:00") if date else None,
                exp_hint=jr._clean(row.get("experience_range")),
                level_hint=jr._clean(row.get("job_level")))


if __name__ == "__main__":
    print("Scanning MNCs...")
    fetch_mncs()
    print("Scanning career pages, Talent500 and portals...")
    jr.fetch_career_pages()
    jr.fetch_talent500()
    jr.fetch_portals()

    mode_rank = {"Remote": 0, "Hybrid": 1, "Onsite": 2}
    jr.JOBS.sort(key=lambda j: (j["tier"], not j["gcc"], mode_rank[j["mode"]], -j["pct"]))
    print(f"Total new matches: {len(jr.JOBS)}")

    if jr.JOBS:
        jr.save_csv(jr.JOBS)
        jr.send_telegram(jr.JOBS[:jr.MAX_ALERTS])
        for j in jr.JOBS:
            jr.STATE[j["_key"]] = jr.NOW.isoformat()
        with open(jr.STATE_FILE, "w", encoding="utf-8") as f:
            json.dump(jr.STATE, f)
    else:
        print("No new matching jobs.")
