"""
Job Radar v5 - GCCs + Startups + Talent500 + All Major Portals (Level-Aware)
============================================================================
Targets: Azure Cloud Operations, Cloud Support, Cloud Engineer, AKS Support,
         Platform Operations, DevOps Support, and Associate SRE (~1.5 yrs exp).

Sources:
- MNC search: named MNCs on LinkedIn/Indeed/Naukri (a new batch each day)
- Direct Career Pages: Greenhouse, Lever, Ashby, SmartRecruiters, Workday (GCCs)
- Talent500 GCC listings (via Google Jobs site filter)
- Portals: LinkedIn, Naukri, Indeed, Glassdoor, Google Jobs (aggregates
  Instahyre, Hirist, Foundit, Wellfound, Cutshort, etc.)

Install:  pip install requests git+https://github.com/speedyapply/JobSpy.git
Env vars: TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID   (optional - prints if missing)
Tuning  : HOURS_OLD=168  MY_EXP_YEARS=1.5  REMOTE_ONLY=0  MIN_MATCH_PCT=40
          MAX_ALERTS=30  FETCH_LINKEDIN_DESC=1  MNC_BATCH=10
"""

import csv
import html
import json
import os
import random
import re
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import requests

try:
    from jobspy import scrape_jobs
    JOBSPY_AVAILABLE = True
except ImportError:
    JOBSPY_AVAILABLE = False

# ==========================================
# 0. SETTINGS
# ==========================================
HOURS_OLD = int(os.environ.get("HOURS_OLD", "168"))
MY_EXP_YEARS = float(os.environ.get("MY_EXP_YEARS", "1.5"))
MAX_MIN_EXP = int(MY_EXP_YEARS) + 2     # rejects jobs asking > 3 yrs minimum
REMOTE_ONLY = os.environ.get("REMOTE_ONLY", "0") == "1"
MIN_MATCH_PCT = int(os.environ.get("MIN_MATCH_PCT", "40"))
MAX_ALERTS = int(os.environ.get("MAX_ALERTS", "30"))
FETCH_LINKEDIN_DESC = os.environ.get("FETCH_LINKEDIN_DESC", "1") == "1"
TARGET_SCORE = 16                       # score that equals 100% match
STATE_FILE, CSV_FILE, STATE_KEEP_DAYS = "seen_jobs.json", "jobs_found.csv", 30

NOW = datetime.now(timezone.utc)
CUTOFF_TIME = NOW - timedelta(hours=HOURS_OLD)

# ==========================================
# 1. YOUR SKILL PROFILE (weights = how much it matters)
# ==========================================
CORE_SKILLS = {
    "dynatrace": 4, "azure": 3, "azure monitor": 3, "log analytics": 3,
    "application insights": 3, "kql": 3, "dql": 3, "aks": 3,
    "azure kubernetes": 3, "observability": 2, "monitoring": 2, "incident": 2,
    "root cause": 2, "rca": 2, "slo": 2, "synthetic": 2, "event hub": 2,
    "iot hub": 2, "kafka": 2, "distributed tracing": 2, "smartscape": 2,
    "azure devops": 2, "vmss": 2, "api management": 2, "alerting": 1,
    "sla": 1, "key vault": 1, "service bus": 1,
}
SUPPORT_SKILLS = {
    "kubernetes": 2, "docker": 1, "linux": 2, "terraform": 1, "bicep": 1,
    "grafana": 1, "prometheus": 1, "ci/cd": 1, "git": 1, "python": 1,
    "bash": 1, "powershell": 1, "servicenow": 1, "jira": 1, "itil": 1,
    "datadog": 1, "new relic": 1, "splunk": 1, "helm": 1,
    "infrastructure as code": 1, "dns": 1, "tls": 1, "load balancer": 1,
    "networking": 1, "vnet": 1, "nsg": 1, "private endpoint": 1,
}
# A job must mention at least one of these
ANCHORS = [
    "azure", "dynatrace", "aks", "application insights",
    "log analytics", "kql", "kubernetes", "observability",
]

# Technologies you do NOT have yet (shown as gaps & slightly reduce score)
GAP_TECH = [
    "aws", "gcp", "google cloud", "java", "golang", "c#", ".net", "windows server",
    "oracle", "sql server", "elasticsearch", "jenkins", "puppet", "chef",
    "openshift", "vmware", "ansible", "nginx", "ruby", "scala", "php",
]

# ==========================================
# 2. TITLE & DESCRIPTION RULES
# ==========================================
TARGET_RE = re.compile(
    r"\bsre\b|site reliability|reliability engineer|azure"
    r"|cloud (engineer|operations|ops|support|infrastructure|associate|analyst|production|platform)"
    r"|devops|observability|monitoring|dynatrace|production support|application support"
    r"|platform (engineer|operations|support)|infrastructure (engineer|operations|support)"
    r"|aks support|kubernetes", re.I)

SENIOR_RE = re.compile(
    r"\bsenior\b|\bsr\b\.?|\bstaff\b|\bprincipal\b|\blead\b|\bmanager\b|\bdirector\b|\barchitect\b"
    r"|\bhead\b|\bvp\b|\bvice president\b|\bdistinguished\b|\biii\b|\biv\b|\bintern(ship)?\b|\bconsultant\b", re.I)

NEG_STRICT_RE = re.compile(
    r"developer|full ?stack|front ?end|back ?end|data (scientist|analyst|engineer)|machine learning|\bml\b"
    r"|\bai\b|security|soc analyst|\bqa\b|tester|sales|customer|service desk|help ?desk|desktop"
    r"|\bnoc\b|\bdba\b|database admin|windows|network engineer|\bsap\b|recruit|\bhr\b", re.I)

NEG_SOFT_RE = re.compile(r"software engineer|\bsde\b|technical support|support engineer", re.I)
SOFT_EXCEPTION_RE = re.compile(
    r"\bsre\b|site reliability|azure|dynatrace|devops|cloud|aks|kubernetes|infrastructure|platform", re.I)

# Reject "fake cloud support" JDs that are actually desktop / M365 / password-reset roles
AVOID_DESC_RE = re.compile(
    r"password resets?|desktop support|microsoft 365 end[- ]user|office 365 support|"
    r"outlook troubleshooting|printer|hardware troubleshooting|active directory password", re.I)

JUNIOR_RE = re.compile(r"\b(associate|junior|jr|entry|fresher|trainee|engineer i|l1|l2|graduate)\b", re.I)
LEVEL_II_RE = re.compile(r"\b(ii|2)\s*$|\b(ii|2)\b", re.I)

INDIA_PLACES = [
    "india", "noida", "ghaziabad", "gurgaon", "gurugram", "delhi", "ncr", "faridabad",
    "bangalore", "bengaluru", "hyderabad", "pune", "mumbai", "thane", "chennai",
    "kolkata", "ahmedabad", "jaipur", "chandigarh", "mohali", "indore", "kochi",
    "coimbatore", "trivandrum", "thiruvananthapuram", "nagpur", "lucknow", "bhubaneswar",
]
REMOTE_OK_WORDS = ["india", "apac", "asia", "anywhere", "worldwide", "global"]

# Used to highlight top GCCs in Telegram/CSV regardless of where the job was scraped
TOP_GCC_KEYWORDS = [
    "jpmorgan", "jp morgan", "goldman sachs", "morgan stanley", "barclays", "citi",
    "citibank", "american express", "amex", "mastercard", "visa", "hsbc",
    "deutsche bank", "wells fargo", "state street", "nomura", "ubs", "fidelity",
    "bny mellon", "standard chartered", "natwest", "societe generale", "vanguard",
    "walmart", "target", "lowe's", "lowes", "tesco", "ikea", "optum", "unitedhealth",
    "philips", "siemens", "bosch", "sap", "cisco", "oracle", "adobe", "intuit",
    "paypal", "shell", "chevron", "exxonmobil", "bp", "boeing", "airbus",
    "mercedes-benz", "daimler", "ford", "general motors", "abbott", "novartis",
    "astrazeneca", "eli lilly", "pfizer", "amgen", "evernorth", "cigna",
    "hitachi", "honeywell", "schneider electric", "qualcomm", "nvidia", "intel",
    "fedex", "maersk", "marriott", "expedia", "booking", "comcast", "verizon",
]


# ==========================================
# MNCs TO SEARCH BY NAME (name : other spellings on portals)
# ==========================================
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
MNC_BATCH = max(1, int(os.environ.get("MNC_BATCH", "10")))   # companies per run
MNC_TERM = "Azure Cloud SRE Support"


# ==========================================
# 3. HELPERS
# ==========================================
def contains(term: str, text: str) -> bool:
    return re.search(r"(?<![a-z0-9])" + re.escape(term) + r"(?![a-z0-9])", text) is not None


def strip_html(raw: str) -> str:
    return re.sub(r"<[^>]+>", " ", html.unescape(raw or ""))


def is_gcc(company: str) -> bool:
    c = (company or "").lower()
    return any(g in c for g in TOP_GCC_KEYWORDS)


def parse_dt(value):
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def location_ok(location: str, description: str = "") -> bool:
    loc = location.lower()
    if any(p in loc for p in INDIA_PLACES):
        return True
    if "remote" in loc or "work from home" in loc:
        return any(w in f"{loc} {description.lower()[:1500]}" for w in REMOTE_OK_WORDS)
    return False


def work_mode(location: str, desc: str, remote_flag=None) -> str:
    blob = f"{location} {desc[:1500]}".lower()
    if remote_flag is True or "remote" in blob or "work from home" in blob or "wfh" in blob:
        if "hybrid" in blob and "fully remote" not in blob:
            return "Hybrid"
        return "Remote"
    if "hybrid" in blob:
        return "Hybrid"
    return "Onsite"


def parse_experience(text: str, trust: bool = False):
    text = (text or "").lower()
    patterns = [
        (r"(\d{1,2})\s*(?:-|–|—|to)\s*(\d{1,2})\s*\+?\s*(?:years?|yrs?)", True),
        (r"(\d{1,2})\s*\+\s*(?:years?|yrs?)", False),
        (r"(\d{1,2})\s*(?:years?|yrs?)", False),
    ]
    used, found = [], []
    for pat, is_range in patterns:
        for m in re.finditer(pat, text):
            s, e = m.span()
            if any(s < ue and e > us for us, ue in used):
                continue
            used.append((s, e))
            window = text[max(0, s - 80): e + 80]
            if not trust and "exp" not in window:
                continue
            found.append((int(m.group(1)), int(m.group(2)) if is_range else None))
    if not found:
        return None
    return max(found, key=lambda c: c[0])


def fmt_exp(exp) -> str:
    if not exp:
        return "Not stated"
    lo, hi = exp
    return f"{lo}–{hi} yrs" if hi is not None else f"{lo}+ yrs"


# ==========================================
# 4. STATE
# ==========================================
def load_state() -> dict:
    try:
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return {}
    cutoff = (NOW - timedelta(days=STATE_KEEP_DAYS)).isoformat()
    return {k: v for k, v in data.items() if v >= cutoff}


STATE = load_state()
RUN_KEYS = set()
JOBS = []
FAILED_SLUGS = []


# ==========================================
# 5. THE MATCHER
# ==========================================
def evaluate(company, title, location, desc, link, source, posted,
             exp_hint="", level_hint="", remote_flag=None):
    if not link or link == "nan":
        return
    if posted and posted < CUTOFF_TIME:
        return

    # "Associate Consultant" is a junior title, so it must not be rejected as "consultant"
    tl = title.lower().replace("associate consultant", "associate cloud engineer")
    if SENIOR_RE.search(tl) or NEG_STRICT_RE.search(tl):
        return
    if NEG_SOFT_RE.search(tl) and not SOFT_EXCEPTION_RE.search(tl):
        return
    if not TARGET_RE.search(tl):
        return
    if not location_ok(location, desc):
        return

    # Reject desktop / password-reset support traps
    if AVOID_DESC_RE.search(desc):
        return

    mode = work_mode(location, desc, remote_flag)
    if REMOTE_ONLY and mode != "Remote":
        return

    blob = f"{tl} {desc.lower()}"
    if not any(contains(a, blob) for a in ANCHORS):
        return

    # ---- experience gate ----
    exp = parse_experience(exp_hint, trust=True) or parse_experience(desc)
    tier_cap = "A"
    if exp:
        if exp[0] > MAX_MIN_EXP:
            return
        if exp[0] == MAX_MIN_EXP:
            tier_cap = "B"
    else:
        if not JUNIOR_RE.search(tl):
            tier_cap = "B"
    if LEVEL_II_RE.search(tl) and not exp:
        tier_cap = "B"
    if "mid-senior" in (level_hint or "").lower() and not exp:
        tier_cap = "B"

    # ---- skill score ----
    core = [s for s in CORE_SKILLS if contains(s, blob)]
    support = [s for s in SUPPORT_SKILLS if contains(s, blob)]
    gaps = [g for g in GAP_TECH if contains(g, blob)]
    score = sum(CORE_SKILLS[s] for s in core) + sum(SUPPORT_SKILLS[s] for s in support)
    score -= min(6, 2 * len(gaps))
    pct = max(0, min(100, int(score / TARGET_SCORE * 100)))
    if pct < MIN_MATCH_PCT:
        return
    tier = "A" if (pct >= 70 and tier_cap == "A") else "B"

    key = f"{company}|{title}|{location}".lower().strip()
    if key in STATE or key in RUN_KEYS or link in RUN_KEYS:
        return
    RUN_KEYS.update({key, link})
    JOBS.append({
        "tier": tier, "pct": pct, "gcc": is_gcc(company) or source == "Talent500",
        "company": company, "title": title, "location": location,
        "mode": mode, "exp": fmt_exp(exp),
        "matched": ", ".join(core + support), "gaps": ", ".join(gaps),
        "source": source, "posted": posted.strftime("%Y-%m-%d") if posted else "",
        "link": link, "_key": key,
    })


# ==========================================
# 6. STARTUP & GCC CAREER PAGES (ATS APIs)
# ==========================================
GREENHOUSE_COMPANIES = [
    # Observability / Cloud / DevOps
    "grafanalabs", "datadog", "newrelic", "elastic", "honeycomb", "chronosphere",
    "logicmonitor", "sumologic", "pagerduty", "cribl", "kentik", "catchpoint",
    "gitlab", "cloudflare", "hashicorp", "digitalocean", "fastly", "netlify",
    "vercel", "circleci", "jfrog", "pulumi", "kong", "spectrocloud", "harness",
    "databricks", "rubrik", "cohesity", "purestorage", "netapp", "couchbase",
    "cockroachlabs", "redis", "confluent", "crowdstrike", "zscaler", "okta",
    "dynatrace", "nutanix", "mongodb", "canonical", "thoughtspot", "sprinklr",
    "snyk", "sentinelone", "lacework", "wiz", "aquasecurity", "armis",
    # Global SaaS / Product
    "stripe", "twilio", "zendesk", "hubspot", "postman", "browserstack",
    "chargebee", "freshworks", "druva", "atlassian", "figma", "notion",
    "airtable", "miro", "amplitude", "mixpanel", "segment", "retool",
    # Indian Startups & Unicorns
    "razorpay", "clevertap", "moengage", "innovaccer", "gupshup", "phonepe",
    "groww", "cred", "meesho", "swiggy", "zeta", "juspay", "sharechat",
    "dream11", "upgrad", "pine-labs", "urbancompany", "lenskart", "nykaa",
    "cars24", "spinny", "acko", "digit", "slice", "jupiter", "fi",
    "smallcase", "zerodha", "khatabook", "udaan", "delhivery", "shiprocket",
    "darwinbox", "leadsquared", "hasura", "atlan", "icertis", "highradius",
    "zenoti", "amagi", "mpl", "winzo", "pocketfm",
]

LEVER_COMPANIES = [
    "rackspace", "veeam", "sysdig", "percona", "scylladb", "hevodata", "yellow-ai",
    "plum", "sprinto", "leena-ai", "lambdatest", "cred", "paytm", "meesho",
    "upgrad", "zeta", "mindtickle", "whatfix", "keka", "fampay", "navi",
    "bharatpe", "cashfree", "setu", "perfios", "signzy", "karza", "gupshup",
    "observeai", "uniphore", "kore-ai", "haptik", "exotel", "kaleyra",
]

ASHBY_COMPANIES = [
    "vultr", "clickhouse", "supabase", "render", "tailscale", "teleport",
    "infisical", "posthog", "checkly", "betterstack", "incident-io", "rootly",
    "linear", "raycast", "replit", "modal", "fly-io", "railway", "neon",
    "turso", "upstash", "resend", "clerk", "workos", "stytch",
]

# Top GCCs & Enterprises using SmartRecruiters public API
SMARTRECRUITERS_COMPANIES = [
    "Visa", "BoschGroup", "ServiceNow", "Equinox", "Skechers", "IKEA",
    "Euroclear", "Experian", "PublicisSapient", "AveryDennison",
]

# Top GCCs using Workday public CXS endpoint: (display_name, tenant, wd_num, site_id)
WORKDAY_GCCS = [
    ("Mastercard", "mastercard", "wd1", "CorporateCareers"),
    ("Target", "target", "wd5", "targetcareers"),
    ("Walmart Global Tech", "walmart", "wd5", "WalmartExternal"),
    ("PayPal", "paypal", "wd1", "jobs"),
    ("Barclays", "barclays", "wd3", "External_Career_Site_Barclays"),
    ("Wells Fargo", "wf", "wd1", "WellsFargoJobs"),
    ("Adobe", "adobe", "wd5", "external_experienced"),
    ("NVIDIA", "nvidia", "wd5", "NVIDIAExternalCareerSite"),
    ("Cisco", "cisco", "wd5", "Cisco_Careers"),
    ("Philips", "philips", "wd3", "jobs-and-careers"),
    ("State Street", "statestreet", "wd1", "Global"),
    ("Fidelity", "fmr", "wd1", "FidelityCareers"),
    ("Shell", "shell", "wd3", "ShellCareers"),
    ("Lowe's India", "lowes", "wd5", "LWS_External_Careers"),
]


def _get_json(url, label):
    try:
        res = requests.get(url, timeout=15)
        if res.status_code != 200:
            FAILED_SLUGS.append(label)
            return None
        return res.json()
    except Exception as e:
        print(f"[Error] {label}: {e}")
        return None


def greenhouse_one(company):
    data = _get_json(f"https://boards-api.greenhouse.io/v1/boards/{company}/jobs?content=true",
                     f"greenhouse:{company}")
    for j in (data or {}).get("jobs", []):
        posted = parse_dt(j.get("first_published")) or parse_dt(j.get("updated_at"))
        evaluate(company, j.get("title", ""), (j.get("location") or {}).get("name", ""),
                 strip_html(j.get("content", "")), j.get("absolute_url", ""),
                 "Career Page", posted)


def lever_one(company):
    data = _get_json(f"https://api.lever.co/v0/postings/{company}?mode=json", f"lever:{company}")
    for j in data or []:
        posted = datetime.fromtimestamp(j.get("createdAt", 0) / 1000.0, tz=timezone.utc)
        cats = j.get("categories", {}) or {}
        evaluate(company, j.get("text", ""),
                 f"{cats.get('location', '')} ({j.get('workplaceType', '')})",
                 j.get("descriptionPlain", ""), j.get("hostedUrl", ""), "Career Page", posted)


def ashby_one(company):
    data = _get_json(f"https://api.ashbyhq.com/posting-api/job-board/{company}", f"ashby:{company}")
    for j in (data or {}).get("jobs", []):
        rem = "Remote" if j.get("isRemote") else "Onsite/Hybrid"
        evaluate(company, j.get("title", ""), f"{j.get('location', '')} ({rem})",
                 j.get("descriptionPlain", ""), j.get("jobUrl", ""), "Career Page",
                 parse_dt(j.get("publishedAt")), remote_flag=bool(j.get("isRemote")))


def smartrecruiters_one(company):
    data = _get_json(
        f"https://api.smartrecruiters.com/v1/companies/{company}/postings?limit=100&q=Azure",
        f"smartrecruiters:{company}",
    )
    for j in (data or {}).get("content", []):
        loc = j.get("location") or {}
        loc_str = f"{loc.get('city', '')}, {loc.get('country', '')}".strip(", ")
        posted = parse_dt(j.get("releasedDate"))
        ref_url = f"https://jobs.smartrecruiters.com/{company}/{j.get('id', '')}"
        title = j.get("name", "")
        if not TARGET_RE.search(title) or not location_ok(loc_str):
            continue
        detail = _get_json(j.get("ref", ""), f"sr-detail:{company}") or {}
        sections = (detail.get("jobAd") or {}).get("sections") or {}
        desc = " ".join(strip_html((sections.get(k) or {}).get("text", ""))
                        for k in ("jobDescription", "qualifications", "additionalInformation"))
        evaluate(company, title, loc_str, desc, ref_url, "GCC Career Page", posted)


def workday_one(entry):
    name, tenant, wd_num, site_id = entry
    base = f"https://{tenant}.{wd_num}.myworkdayjobs.com"
    url = f"{base}/wday/cxs/{tenant}/{site_id}/jobs"
    for term in ("Azure", "Cloud Support", "Site Reliability"):
        try:
            res = requests.post(
                url,
                json={"appliedFacets": {}, "limit": 20, "offset": 0, "searchText": term},
                headers={"Content-Type": "application/json", "Accept": "application/json"},
                timeout=15,
            )
            if res.status_code != 200:
                FAILED_SLUGS.append(f"workday:{name}")
                return
            postings = res.json().get("jobPostings", [])
        except Exception as e:
            print(f"[Error] workday:{name}: {e}")
            return
        for p in postings:
            title = p.get("title", "")
            loc = p.get("locationsText", "")
            ext_path = p.get("externalPath", "")
            if not ext_path or not TARGET_RE.search(title) or not location_ok(loc):
                continue
            detail_url = f"{base}/wday/cxs/{tenant}/{site_id}{ext_path}"
            detail = _get_json(detail_url, f"wd-detail:{name}") or {}
            info = detail.get("jobPostingInfo") or {}
            desc = strip_html(info.get("jobDescription", ""))
            posted = parse_dt(info.get("startDate"))
            link = f"{base}/en-US/{site_id}{ext_path}"
            evaluate(name, title, loc, desc, link, "GCC Career Page", posted)


def _safe(worker, item):
    try:
        worker(item)
    except Exception as e:
        print(f"[Error] {worker.__name__} {item}: {e}")


def fetch_career_pages():
    with ThreadPoolExecutor(max_workers=10) as ex:
        for worker, items in (
            (greenhouse_one, GREENHOUSE_COMPANIES),
            (lever_one, LEVER_COMPANIES),
            (ashby_one, ASHBY_COMPANIES),
            (smartrecruiters_one, SMARTRECRUITERS_COMPANIES),
            (workday_one, WORKDAY_GCCS),
        ):
            list(ex.map(lambda item, w=worker: _safe(w, item), items))


# ==========================================
# 7. TALENT500 + ALL JOB PORTALS
# ==========================================
SEARCH_QUERIES = [
    "Azure Cloud Operations Engineer",
    "Azure Cloud Support Engineer",
    "Cloud Support Engineer AKS",
    "Azure Support Engineer",
    "Associate Site Reliability Engineer Azure",
    "SRE Support Engineer",
    "Platform Operations Engineer Azure",
    "DevOps Support Engineer Azure",
    "Azure Dynatrace",
    "Azure Cloud Engineer",
]
SEARCH_PLAN = [
    ("India", True), ("India", False), ("Noida", False), ("Gurugram", False),
    ("Bengaluru", False), ("Hyderabad", False), ("Pune", False), ("Chennai", False),
]

TALENT500_QUERIES = [
    'site:talent500.com/jobs "Azure" ("Cloud" OR "SRE" OR "DevOps" OR "Support")',
    'site:talent500.com/jobs ("AKS" OR "Kubernetes" OR "Dynatrace") India',
    'site:talent500.com/jobs "Site Reliability" OR "Cloud Operations" India',
    'site:talent500.com/jobs "Cloud Support" OR "Platform Engineer" India',
]


def _clean(v, default=""):
    s = str(v) if v is not None else default
    return default if s in ("nan", "None", "NaT") else s


def fetch_talent500():
    if not JOBSPY_AVAILABLE:
        return
    for q in TALENT500_QUERIES:
        try:
            df = scrape_jobs(
                site_name=["google"],
                search_term="Azure Cloud SRE",
                google_search_term=q,
                location="India",
                hours_old=HOURS_OLD,
                results_wanted=30,
                country_indeed="india",
            )
        except Exception as e:
            print(f"[Talent500 Error] '{q}': {e}")
            time.sleep(random.uniform(2, 4))
            continue
        time.sleep(random.uniform(2, 4))
        if df is None or df.empty:
            continue
        for _, row in df.iterrows():
            link = _clean(row.get("job_url_direct")) or _clean(row.get("job_url"))
            desc = _clean(row.get("description"))
            posted = parse_dt(_clean(row.get("date_posted"))[:10] + "T00:00:00+00:00") \
                if _clean(row.get("date_posted")) else None
            evaluate(
                _clean(row.get("company"), "Talent500 GCC"),
                _clean(row.get("title")),
                _clean(row.get("location"), "India"),
                desc,
                link,
                "Talent500",
                posted,
                exp_hint=_clean(row.get("experience_range")),
                remote_flag=True if row.get("is_remote") is True else None,
            )


def fetch_portals():
    if not JOBSPY_AVAILABLE:
        print("python-jobspy not installed. Skipping portals.")
        return
    for query in SEARCH_QUERIES:
        for loc, remote in SEARCH_PLAN:
            google_q = f"{query} jobs in {loc} since yesterday" if HOURS_OLD <= 48 else f"{query} jobs in {loc}"
            try:
                df = scrape_jobs(
                    site_name=["indeed", "linkedin", "naukri", "glassdoor", "google"],
                    search_term=query,
                    google_search_term=google_q,
                    location=loc,
                    is_remote=remote,
                    hours_old=HOURS_OLD,
                    results_wanted=25,
                    country_indeed="india",
                    linkedin_fetch_description=FETCH_LINKEDIN_DESC,
                )
            except Exception as e:
                print(f"[JobSpy Error] '{query}' @ {loc}: {e}")
                time.sleep(random.uniform(3, 6))
                continue
            time.sleep(random.uniform(2, 4))
            if df is None or df.empty:
                continue
            for _, row in df.iterrows():
                desc = _clean(row.get("description"))
                extra_skills = _clean(row.get("skills"))
                if extra_skills:
                    desc = f"{desc} {extra_skills}"
                direct, portal = _clean(row.get("job_url_direct")), _clean(row.get("job_url"))
                posted = parse_dt(_clean(row.get("date_posted"))[:10] + "T00:00:00+00:00") \
                    if _clean(row.get("date_posted")) else None
                evaluate(
                    _clean(row.get("company"), "Company"), _clean(row.get("title")),
                    _clean(row.get("location"), loc), desc, direct or portal,
                    f"via {_clean(row.get('site'), 'portal').capitalize()}", posted,
                    exp_hint=_clean(row.get("experience_range")),
                    level_hint=_clean(row.get("job_level")),
                    remote_flag=True if row.get("is_remote") is True else None,
                )


def todays_mnc_batch():
    names = list(MNCS)
    groups = [names[i:i + MNC_BATCH] for i in range(0, len(names), MNC_BATCH)]
    return groups[NOW.toordinal() % len(groups)]


def fetch_mncs():
    if not JOBSPY_AVAILABLE:
        print("python-jobspy not installed. Skipping MNC search.")
        return
    for company in todays_mnc_batch():
        print(f"  searching {company}...")
        try:
            df = scrape_jobs(
                site_name=["linkedin", "indeed", "naukri"],
                search_term=f"{company} {MNC_TERM}", location="India",
                hours_old=HOURS_OLD, results_wanted=25, country_indeed="india",
                linkedin_fetch_description=FETCH_LINKEDIN_DESC,
            )
        except Exception as e:
            print(f"[MNC Error] {company}: {e}")
            continue
        time.sleep(random.uniform(3, 6))
        if df is None or df.empty:
            continue
        names = [company] + MNCS[company]
        for _, row in df.iterrows():
            found = _clean(row.get("company"))
            if not any(contains(n, found.lower()) for n in names):
                continue
            date = _clean(row.get("date_posted"))[:10]
            direct, portal = _clean(row.get("job_url_direct")), _clean(row.get("job_url"))
            evaluate(
                found, _clean(row.get("title")), _clean(row.get("location"), "India"),
                _clean(row.get("description")), direct or portal, "MNC search",
                parse_dt(date + "T00:00:00+00:00") if date else None,
                exp_hint=_clean(row.get("experience_range")),
                level_hint=_clean(row.get("job_level")),
                remote_flag=True if row.get("is_remote") is True else None,
            )


# ==========================================
# 8. OUTPUT
# ==========================================
def save_csv(jobs):
    fields = ["tier", "gcc", "pct", "company", "title", "location", "mode", "exp",
              "matched", "gaps", "source", "posted", "link"]
    new = not os.path.exists(CSV_FILE)
    with open(CSV_FILE, "a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        if new:
            w.writeheader()
        w.writerows(jobs)


def fmt(j):
    e = html.escape
    icon = {"Remote": "🏠", "Hybrid": "🔀", "Onsite": "🏢"}[j["mode"]]
    tier = "🟢 A – apply now" if j["tier"] == "A" else "🟡 B – good fit / small stretch"
    gcc_tag = "  🏛 <b>GCC</b>" if j["gcc"] else ""
    lines = [
        f"{tier}  |  {j['pct']}% match{gcc_tag}",
        f"🏢 <b>{e(j['company'])}</b> ({e(j['source'])})",
        f"📌 {e(j['title'])}",
        f"💼 Experience: <b>{e(j['exp'])}</b>   (you: ~{MY_EXP_YEARS} yr)",
        f"{icon} {e(j['mode'])} · {e(j['location'])}" + (f" · 🗓 {j['posted']}" if j["posted"] else ""),
        f"✅ You have: {e(j['matched'] or '-')}",
    ]
    if j["gaps"]:
        lines.append(f"⚠️ Also asks (you lack): {e(j['gaps'])}")
    lines.append(f"🔗 <a href=\"{e(j['link'], quote=True)}\">Apply Here</a>")
    return "\n".join(lines)


def send_telegram(jobs):
    token, chat_id = os.environ.get("TELEGRAM_BOT_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID")
    blocks = [fmt(j) for j in jobs]
    if not token or not chat_id:
        print("\n=== MATCHED JOBS ===\n")
        print("\n\n".join(re.sub(r"<[^>]+>", "", b) for b in blocks))
        return True
    a = sum(1 for j in jobs if j["tier"] == "A")
    g = sum(1 for j in jobs if j["gcc"])
    header = (f"🚀 <b>Job Radar: {len(jobs)} new jobs ({a} tier-A, {g} GCC) · "
              f"{len({j['company'].lower() for j in jobs})} companies · last {max(1, HOURS_OLD // 24)}d</b>\n\n")
    msgs, cur = [], header
    for b in blocks:
        if len(cur) + len(b) + 2 > 3900:
            msgs.append(cur)
            cur = ""
        cur += b + "\n\n"
    msgs.append(cur)
    sent_all = True
    for m in msgs:
        try:
            r = requests.post(f"https://api.telegram.org/bot{token}/sendMessage",
                              json={"chat_id": chat_id, "text": m, "parse_mode": "HTML",
                                    "disable_web_page_preview": True}, timeout=15)
            if r.status_code != 200:
                print(f"Telegram error {r.status_code}: {r.text[:200]}")
                sent_all = False
        except Exception as e:
            print(f"Telegram send error: {type(e).__name__}")
            sent_all = False
        time.sleep(1)
    return sent_all


if __name__ == "__main__":
    print(f"Window {HOURS_OLD}h | your exp {MY_EXP_YEARS}y (accepting jobs asking <= {MAX_MIN_EXP}y) "
          f"| remote_only={REMOTE_ONLY}")
    print("Scanning MNCs...")
    fetch_mncs()
    print(f"  MNC matches: {len(JOBS)}")

    print("Scanning GCC & startup career pages...")
    fetch_career_pages()
    print(f"  career-page matches so far: {len(JOBS)}")

    print("Scanning Talent500 GCC listings...")
    fetch_talent500()
    print(f"  matches after Talent500: {len(JOBS)}")

    print(f"Scanning LinkedIn/Naukri/Indeed/Glassdoor/Google ({len(SEARCH_QUERIES) * len(SEARCH_PLAN)} searches)...")
    fetch_portals()

    tier_rank = {"A": 0, "B": 1}
    mode_rank = {"Remote": 0, "Hybrid": 1, "Onsite": 2}
    # Sort: Tier A first, then GCCs, then Remote/Hybrid, then highest match %
    JOBS.sort(key=lambda j: (tier_rank[j["tier"]], not j["gcc"], mode_rank[j["mode"]], -j["pct"]))
    print(f"Total new matches: {len(JOBS)} from {len({j['company'].lower() for j in JOBS})} companies")
    if FAILED_SLUGS:
        print("Career-page slugs not found: " + ", ".join(sorted(set(FAILED_SLUGS))))

    if JOBS:
        save_csv(JOBS)
        if send_telegram(JOBS[:MAX_ALERTS]):
            for j in JOBS[:MAX_ALERTS]:
                STATE[j["_key"]] = NOW.isoformat()
    else:
        print("No new matching jobs.")

    # always write the file so the workflow can cache it
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(STATE, f)
