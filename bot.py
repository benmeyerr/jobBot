"""Internship alert bot: finds newly posted tech internships and sends them to Discord.

Sources
  * Community feeds (SimplifyJobs, vanshb03), which cover thousands of companies.
  * Company job boards polled directly. The board list is rebuilt on every run
    from the links in the Simplify feed, so new companies are added automatically.

Standard library only. Usage:
  python bot.py            normal run (needs DISCORD_WEBHOOK_URL)
  python bot.py --dry-run  print what would be sent; sends and saves nothing
  python bot.py --test     send one test message to Discord
"""
import json
import os
import random
import re
import sys
import time
import urllib.error
import urllib.request
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from urllib.parse import parse_qsl, quote, urlencode, urlparse

SIMPLIFY = "https://raw.githubusercontent.com/SimplifyJobs/Summer2027-Internships/dev/.github/scripts/listings.json"
VANSH = "https://raw.githubusercontent.com/vanshb03/Summer2027-Internships/dev/.github/scripts/listings.json"
AMAZON = "https://www.amazon.jobs/en/search.json?base_query=intern&sort=recent&result_limit=100&country[]=USA"

STATE_FILE = os.environ.get("STATE_FILE", "state.json")
US_ONLY = os.environ.get("US_ONLY", "").strip().lower() != "false"
LOCAL_ONLY = os.environ.get("LOCAL_ONLY", "").strip().lower() != "false"          # only NYC and New Jersey
INCLUDE_REMOTE = os.environ.get("INCLUDE_REMOTE", "").strip().lower() == "true"   # also remote jobs
FIRST_RUN_DAYS = 2   # first run: only send feed jobs this recent
BOARD_MAX_DAYS = 7   # company boards: never alert on jobs older than this
FORGET_DAYS = 45     # drop remembered jobs not seen anywhere for this long
WORKERS = 24
DAY = 86400
USER_AGENT = "internship-alert-bot/1.0"

# ---------------------------------------------------------------- filters

INTERN = re.compile(r"\b(interns?|internships?|co-?ops?|apprentices?|apprenticeships?)\b", re.I)
TECH = re.compile(
    r"software|\bswe\b|\bsde\b|\bsdet\b|developer|programmer|programming|full[ -]?stack|front[ -]?end|back[ -]?end"
    r"|\bweb\b|mobile (app|dev|eng|soft)|engineer\w*( intern)?, mobile|\bios\b|android|devops|devsecops|site reliability|\bsre\b|platform eng|infrastructure (eng|soft|intern)|it infrastructure"
    r"|cloud|cyber|security eng|security analyst|information security|application security|infosec|network eng"
    r"|\bdata\b|analytics|machine learning|\bml\b|\bmlops\b|\bai\b|artificial intelligence|deep learning|\bllm"
    r"|computer vision|\bnlp\b|robotics|autonomy|perception|algorithm|comput(er|ing|ational)|quant(itative)?\b"
    r"|embedded|firmware|fpga|\basic\b|compiler|kernel|\bgpu\b|\bqa\b|quality assurance|test automation"
    r"|information technology|\bit\b|information systems|technology|technical|systems? (engineer|admin|analyst)"
    r"|database|\bsql\b|blockchain|\bui\b|\bux\b|game (eng|dev|play)|graphics|solutions? (engineer|architect)"
    r"|forward deployed|applied scien|research (engineer|scientist)"
    r"|^\W*(summer |fall |winter |spring |20\d\d )*engineer(ing)?,? intern", re.I)
# Simplify has already reviewed these categories, so their titles are not re-checked.
TECH_CATEGORIES = ("Software", "AI/ML/Data", "Data Science", "Quant")

STATES = ("AL|AK|AZ|AR|CA|CO|CT|DE|DC|FL|GA|HI|ID|IL|IN|IA|KS|KY|LA|ME|MD|MA|MI|MN|MS|MO|MT|NE|NV|NH|NJ|NM|NY"
          "|NC|ND|OH|OK|OR|PA|RI|SC|SD|TN|TX|UT|VT|VA|WA|WV|WI|WY")
US_NAME = re.compile(r"united states|\bU\.?S\.?A?\b(?!\w)")
US_STATE = re.compile(rf"[,\-(] ?({STATES})\b|^({STATES})\b[-, ]")
FOREIGN = re.compile(
    r"\b(canada|mexico|brazil|argentina|colombia|chile|peru|costa rica|united kingdom|england|scotland|ireland"
    r"|france|germany|spain|portugal|italy|netherlands|belgium|switzerland|austria|poland|czech\w*|romania|hungary"
    r"|bulgaria|serbia|greece|ukraine|sweden|norway|denmark|finland|estonia|lithuania|latvia|t[uü]rki?ye?|turkey"
    r"|israel|egypt|nigeria|kenya|south africa|united arab emirates|uae|saudi arabia|india|pakistan|bangladesh"
    r"|china|hong kong|taiwan|japan|korea|singapore|malaysia|indonesia|thailand|vietnam|philippines|australia"
    r"|new zealand|armenia|luxembourg|uk|emea|apac|latam"
    r"|toronto|montr[eé]al|ottawa|munich|münchen|berlin, (de|germany)|bengaluru|bangalore|hyderabad|mumbai|pune"
    r"|gurugram|gurgaon|chennai|noida|tel aviv|tokyo|seoul|shanghai|beijing|shenzhen|taipei|hsinchu|s[aã]o paulo"
    r"|zurich|zürich|stockholm|copenhagen|bucharest|warsaw|krak[oó]w|prague|budapest|barcelona|amsterdam)\b", re.I)
PROVINCE = re.compile(r", ?(ON|BC|QC|AB|MB|SK|NS|NB)\b|, (CAN|MEX|BRA|COL|CRI|ARG|CHL|GBR|IRL|DEU|FRA|ESP|ITA|NLD|POL|ROU|LUX|ISR|EGY|ZAF|ARE"
                      r"|SAU|IND|CHN|HKG|TWN|JPN|KOR|SGP|MYS|IDN|THA|VNM|PHL|AUS|NZL)$")
FOREIGN_CITY = re.compile(r"\b(london|paris|dublin|cambridge|vancouver|waterloo|sydney|melbourne|berlin|madrid|milan)\b", re.I)


def is_foreign(location):
    """True only when a location is clearly outside the US. Unclear ones are kept."""
    if US_NAME.search(location) or "united states" in location.lower():
        return False
    if FOREIGN.search(re.sub("new mexico", "", location, flags=re.I)) or PROVINCE.search(location):
        return True
    if US_STATE.search(location):
        return False
    return bool(FOREIGN_CITY.search(location))


NEW_JERSEY = re.compile(r"\bNJ\b|\b(?i:new jersey|jersey city|hoboken)\b")
NYC = re.compile(r"\b(nyc|new york|manhattan(?!,? (ks|kansas|beach))|brooklyn(?!,? (oh|mn|park|center|heights))"
                 r"|long island city|staten island|queens,? (ny|new york)|(the )?bronx)\b", re.I)
# "Albany, New York" names the state, not the city.
UPSTATE = re.compile(r"\b(albany|buffalo|rochester|syracuse|ithaca|binghamton|utica|troy|schenectady|saratoga springs"
                     r"|poughkeepsie|malta|corning|endicott|niskayuna|plattsburgh|rome|clifton park|fishkill"
                     r"|hopewell junction|rensselaer|east aurora|liverpool|owego)(,? new york( state)?)\b", re.I)


def is_local(location):
    return bool(NEW_JERSEY.search(location) or NYC.search(UPSTATE.sub("", location)))


def location_ok(locations):
    locations = [loc for loc in locations if loc]
    if LOCAL_ONLY:
        return any(is_local(loc) or (INCLUDE_REMOTE and "remote" in loc.lower() and not is_foreign(loc))
                   for loc in locations)
    return not US_ONLY or not locations or not all(is_foreign(loc) for loc in locations)


# ---------------------------------------------------------------- helpers

def fetch(url, tries=2):
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    for attempt in range(tries):
        try:
            with urllib.request.urlopen(request, timeout=20) as response:
                return json.load(response)
        except urllib.error.HTTPError as error:
            if error.code < 500 or attempt == tries - 1:
                raise
        except (OSError, ValueError):
            if attempt == tries - 1:
                raise
        time.sleep(1)


def parse_time(value):
    """ISO date string or epoch milliseconds -> epoch seconds (None if unknown)."""
    if not value:
        return None
    if isinstance(value, (int, float)):
        return value / 1000
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return (parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)).timestamp()


UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.I)


def job_key(url):
    """Stable ID for a job link, so one job found through several sources alerts once."""
    parts = urlparse(url)
    host, path = parts.netloc.lower(), parts.path.rstrip("/")
    query = dict(parse_qsl(parts.query))
    if query.get("gh_jid"):
        return "gh:" + query["gh_jid"]
    if "greenhouse.io" in host:
        match = re.search(r"/jobs/(\d+)", path)
        job_id = match[1] if match else query.get("token")
        if job_id:
            return "gh:" + job_id
    if "lever.co" in host or "ashbyhq.com" in host:
        match = UUID.search(path)
        if match:
            return "id:" + match[0].lower()
    if "smartrecruiters.com" in host:
        match = re.search(r"/(\d{9,})", path)
        if match:
            return "sr:" + match[1]
    if host == "apply.workable.com":
        match = re.search(r"/j/(\w+)", path)
        if match:
            return "wk:" + match[1].lower()
    if "amazon.jobs" in host:
        match = re.search(r"/jobs/(\d+)", path)
        if match:
            return "amz:" + match[1]
    if "oraclecloud.com" in host:
        match = re.search(r"/job/([^/]+)", path)
        if match:
            return f"orc:{host}:{match[1]}"
    path = re.sub(r"/(apply|application)$", "", path)
    if "myworkdayjobs.com" in host:
        return f"wd:{host}:{path.rsplit('/', 1)[-1].lower()}"
    kept = sorted((k, v) for k, v in query.items()
                  if not k.lower().startswith("utm") and k.lower() not in ("ref", "src", "source", "embed"))
    return host + path.lower() + ("?" + urlencode(kept) if kept else "")


def make_job(url, company, title, locations, posted, source):
    return {"key": job_key(url), "url": url, "company": company, "title": title.strip(),
            "locations": [loc for loc in locations if loc], "posted": posted, "source": source}


# ---------------------------------------------------------------- company boards

def greenhouse(slug, name):
    for j in fetch(f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs")["jobs"]:
        yield make_job(j["absolute_url"], j.get("company_name") or name, j["title"],
                       [(j.get("location") or {}).get("name")], parse_time(j.get("first_published")), "Greenhouse"), ""


def lever(slug, name, region=""):
    for j in fetch(f"https://api.{region}lever.co/v0/postings/{slug}?mode=json"):
        cats = j.get("categories") or {}
        yield make_job(j["hostedUrl"], name, j["text"], cats.get("allLocations") or [cats.get("location")],
                       parse_time(j.get("createdAt")), "Lever"), cats.get("commitment") or ""


def lever_eu(slug, name):
    return lever(slug, name, "eu.")


def ashby(slug, name):
    for j in fetch(f"https://api.ashbyhq.com/posting-api/job-board/{slug}")["jobs"]:
        places = [j.get("location")] + [s.get("location") for s in j.get("secondaryLocations") or []]
        yield make_job(j["jobUrl"], name, j["title"], places,
                       parse_time(j.get("publishedAt")), "Ashby"), j.get("employmentType") or ""


def smartrecruiters(slug, name):
    for j in fetch(f"https://api.smartrecruiters.com/v1/companies/{slug}/postings?limit=100")["content"]:
        yield make_job(f"https://jobs.smartrecruiters.com/{slug}/{j['id']}", name, j["name"],
                       [(j.get("location") or {}).get("fullLocation")],
                       parse_time(j.get("releasedDate")), "SmartRecruiters"), ""


def oracle(slug, name):
    host, site = slug.split("/")
    data = fetch(f"https://{host}/hcmRestApi/resources/latest/recruitingCEJobRequisitions?onlyData=true"
                 f"&expand=requisitionList.secondaryLocations&finder=findReqs;siteNumber={site},limit=100,"
                 "sortBy=POSTING_DATES_DESC,keyword=intern")
    for j in data["items"][0]["requisitionList"]:
        yield make_job(f"https://{host}/hcmUI/CandidateExperience/en/sites/{site}/job/{j['Id']}", name, j["Title"],
                       [j.get("PrimaryLocation")], parse_time(j.get("PostedDate")), "Oracle"), ""


def amazon(_slug, name):
    for j in fetch(AMAZON)["jobs"]:
        try:
            posted = datetime.strptime(" ".join(j["posted_date"].split()), "%B %d, %Y").replace(tzinfo=timezone.utc).timestamp()
        except (KeyError, ValueError):
            posted = None
        yield make_job("https://www.amazon.jobs" + j["job_path"], name, j["title"],
                       [j.get("normalized_location")], posted, "Amazon"), ""


BOARD_PATTERNS = [
    (greenhouse, re.compile(r"https://(?:job-)?boards(?:\.eu)?\.greenhouse\.io/(?!embed/)([\w.-]+)/jobs")),
    (lever_eu, re.compile(r"https://jobs\.eu\.lever\.co/([\w.%-]+)")),
    (lever, re.compile(r"https://jobs\.lever\.co/([\w.%-]+)")),
    (ashby, re.compile(r"https://jobs\.ashbyhq\.com/([^/?]+)")),
    (smartrecruiters, re.compile(r"https://jobs\.smartrecruiters\.com/([\w.%-]+)/")),
    (oracle, re.compile(r"https://([\w.-]+\.oraclecloud\.com)/hcmUI/CandidateExperience/(?:[\w-]+/)?sites/([\w-]+)/")),
]


def discover_boards(listings):
    boards = {(amazon, "amazon"): "Amazon"}
    for item in listings:
        for reader, pattern in BOARD_PATTERNS:
            match = pattern.match(item["url"])
            if match:
                slug = "/".join(match.groups())
                if reader is ashby:
                    slug = quote(slug, safe="%")
                boards[(reader, slug)] = item["company_name"]
                break
    return boards


rate_limited = Counter()


def read_board(entry):
    """Return (reader name, matching jobs, error)."""
    (reader, slug), name = entry
    if rate_limited[reader] >= 3:  # this service asked us to slow down: leave it until the next run
        return reader.__name__, [], "skipped, rate limited"
    try:
        jobs = [job for job, kind in reader(slug, name)
                if (INTERN.search(job["title"]) or INTERN.search(kind))
                and TECH.search(job["title"])]
        return reader.__name__, jobs, None
    except Exception as error:
        if getattr(error, "code", None) == 429:
            rate_limited[reader] += 1
        # One broken board must never stop the others.
        return reader.__name__, [], f"{type(error).__name__} {getattr(error, 'code', '')}".strip()


# ---------------------------------------------------------------- feeds

def feed_jobs(listings, source):
    for item in listings:
        if not item.get("active") or not item.get("is_visible", True):
            continue
        reviewed = str(item.get("category") or "").startswith(TECH_CATEGORIES)
        if reviewed or TECH.search(item["title"]):
            yield make_job(item["url"], item["company_name"], item["title"], item.get("locations") or [],
                           item.get("date_posted"), source)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def resolve(url):
    """Follow one go.vansh.nyc short link to the real application page."""
    if urlparse(url).netloc != "go.vansh.nyc":
        return url
    try:
        urllib.request.build_opener(NoRedirect).open(
            urllib.request.Request(url, headers={"User-Agent": USER_AGENT}), timeout=15)
    except urllib.error.HTTPError as error:
        target = error.headers.get("Location") or ""
        if target.startswith("http"):
            return target
    except OSError:
        pass
    return url


# ---------------------------------------------------------------- selection

def select_new(feeds, board_jobs, state, now):
    """Pick jobs to alert on. Marks skipped jobs as seen; alerted ones are marked after sending."""
    seen, today = state["seen"], int(now // DAY)
    new = {}
    # Jobs in unwanted places are remembered too, so widening the area later
    # alerts on new jobs only instead of every old one at once.
    for job in [*board_jobs, *(job for jobs in feeds.values() for job in jobs)]:
        if not location_ok(job["locations"]):
            seen[job["key"]] = today
    board_jobs = [job for job in board_jobs if location_ok(job["locations"])]
    feeds = {source: [job for job in jobs if location_ok(job["locations"])] for source, jobs in feeds.items()}
    for job in board_jobs:
        if job["key"] in seen:
            seen[job["key"]] = today
        elif job["posted"] and now - job["posted"] > BOARD_MAX_DAYS * DAY:
            seen[job["key"]] = today
        else:
            new.setdefault(job["key"], job)
    for source, jobs in feeds.items():
        first_run = source not in state["feeds"]
        for job in jobs:
            if job["key"] in seen:
                seen[job["key"]] = today
                continue
            if first_run and now - (job["posted"] or 0) > FIRST_RUN_DAYS * DAY:
                seen[job["key"]] = today
                continue
            original = job["key"]
            url = resolve(job["url"])
            if url != job["url"]:
                job = {**job, "url": url, "key": job_key(url), "alias": original}
            if job["key"] in seen:
                seen[original] = today
            elif job["key"] in new:
                new[job["key"]].setdefault("alias", original)
            else:
                new[job["key"]] = job
        if first_run:
            state["feeds"].append(source)
    return sorted(new.values(), key=lambda j: j["posted"] or now, reverse=True)


# ---------------------------------------------------------------- Discord

def post_discord(webhook, payload):
    body = json.dumps({"username": "Internship Alerts", **payload}).encode()
    for _ in range(6):
        request = urllib.request.Request(webhook, data=body, headers={
            "Content-Type": "application/json", "User-Agent": USER_AGENT})
        try:
            with urllib.request.urlopen(request, timeout=20):
                return
        except urllib.error.HTTPError as error:
            if error.code == 429:
                time.sleep(min(float(error.headers.get("Retry-After") or 2), 60) + 0.5)
            elif error.code >= 500:
                time.sleep(2)
            else:
                # Do not print the webhook URL: it is a secret.
                raise RuntimeError(f"Discord rejected the message: HTTP {error.code} {error.read()[:300]!r}") from None
    raise RuntimeError("Discord kept failing or rate limiting; will retry next run")


def build_message(jobs, mention=""):
    first = f"{jobs[0]['company']}: {jobs[0]['title']}"[:200]
    more = f" (+{len(jobs) - 1} more)" if len(jobs) > 1 else ""
    embeds = []
    for job in jobs:
        lines = ["📍 " + ("; ".join(job["locations"][:4]) or "Location not listed")[:300]]
        if job["posted"]:
            lines.append(f"🕒 Posted <t:{int(job['posted'])}:R>")
        lines.append(f"**[Apply here]({job['url']})**")
        embeds.append({"title": f"{job['company']}: {job['title']}"[:250], "url": job["url"],
                       "description": "\n".join(lines), "color": 0x5865F2,
                       "footer": {"text": f"via {job['source']}"}})
    return {"content": f"{mention} 🚨 {first}{more}".strip(), "embeds": embeds,
            "allowed_mentions": {"parse": ["users", "roles", "everyone"] if mention else []}}


# ---------------------------------------------------------------- main

def load_state():
    if not os.path.exists(STATE_FILE):
        return {"seen": {}, "feeds": []}
    with open(STATE_FILE, encoding="utf-8") as file:
        return json.load(file)


def save_state(state, now):
    oldest = int(now // DAY) - FORGET_DAYS
    state["seen"] = {key: day for key, day in state["seen"].items() if day >= oldest}
    with open(STATE_FILE + ".tmp", "w", encoding="utf-8") as file:
        json.dump(state, file, separators=(",", ":"), sort_keys=True)
    os.replace(STATE_FILE + ".tmp", STATE_FILE)


def collect():
    feeds, listings = {}, []
    for source, url in (("Simplify", SIMPLIFY), ("vanshb03", VANSH)):
        try:
            data = fetch(url)
            feeds[source] = list(feed_jobs(data, source))
            if source == "Simplify":
                listings = data
        except Exception as error:
            print(f"::warning::{source} feed failed: {error}")
    totals, errors, board_jobs = Counter(), Counter(), []
    boards = list(discover_boards(listings).items())
    random.shuffle(boards)  # so a rate limit never skips the same companies every time
    with ThreadPoolExecutor(WORKERS) as pool:
        for reader, jobs, error in pool.map(read_board, boards):
            totals[reader] += 1
            if error:
                errors[f"{reader}: {error}"] += 1
            board_jobs += jobs
    print("Boards polled:", dict(totals))
    print("Board errors:", dict(errors))
    print("Matching jobs open:", {**{k: len(v) for k, v in feeds.items()}, "boards": len(board_jobs)})
    return feeds, board_jobs


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    dry_run = "--dry-run" in sys.argv
    webhook = os.environ.get("DISCORD_WEBHOOK_URL", "").strip()
    if not webhook and not dry_run:
        sys.exit("DISCORD_WEBHOOK_URL is not set. See README.md.")
    if "--test" in sys.argv:
        post_discord(webhook, {"content": "✅ Internship bot is connected. Alerts will appear here."})
        return
    started = now = time.time()
    state = load_state()
    feeds, board_jobs = collect()
    new = select_new(feeds, board_jobs, state, now)
    print(f"New jobs: {len(new)} (took {time.time() - started:.0f}s)")
    for job in new:
        print(f"  {job['company']} | {job['title']} | {'; '.join(job['locations'][:2])} | {job['source']} | {job['url']}")
    if dry_run:
        return
    try:
        for start in range(0, len(new), 5):
            batch = new[start:start + 5]
            post_discord(webhook, build_message(batch, os.environ.get("DISCORD_MENTION", "").strip()))
            for job in batch:
                state["seen"][job["key"]] = int(now // DAY)
                if "alias" in job:
                    state["seen"][job["alias"]] = int(now // DAY)
            time.sleep(0.5)
    finally:
        save_state(state, now)  # keep what was sent, so a failure never repeats or loses jobs
    if not feeds:
        sys.exit("Both feeds failed.")  # makes GitHub email you about the failed run


if __name__ == "__main__":
    main()
