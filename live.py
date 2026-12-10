"""Draws every live card on my profile from my real GitHub data.

GitHub Actions runs this every 6 hours (see .github/workflows/snake.yml):
  live.svg       daily activity            stats.svg     totals + streak
  radar.svg      my public projects        terminal.svg  `ls projects/` line
  languages.svg  languages in my code      training.svg  skills found in my code

Privacy: with the optional PROFILE_TOKEN secret, private repos are scanned,
but only totals are drawn (language bytes, skill counts). Private repo names
never appear; private projects show on the radar only if I list them in
projects.txt myself. Nothing is invented.
"""
import base64
import json
import math
import os
import re
import sys
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta, timezone
from html import escape

USER = os.environ.get("GH_USER", "zainmalik688")
TOKEN = os.environ.get("GH_TOKEN", "")
PRIVATE_TOKEN = os.environ.get("PROFILE_TOKEN", "")  # optional, read-only, lets me count private repos
GQL = "https://api.github.com/graphql"
OUT = sys.argv[1] if len(sys.argv) > 1 else "live.svg"
HERE = os.path.dirname(os.path.abspath(__file__))  # projects.txt and terminal.svg live here
PKT = timezone(timedelta(hours=5))  # Pakistan time, no daylight saving

SANS = "'Segoe UI', Inter, Helvetica, Arial, sans-serif"
MONO = "Consolas, 'Cascadia Code', 'Courier New', monospace"
MAGMA = ["#51127c", "#7b2382", "#a3307e", "#cc4071", "#ec6a5c", "#fb9b67", "#fecf92", "#fcfdbf"]
UP, DOWN, SAME = "#5FD891", "#ec6a5c", "#8b98ad"


# ------------------------------------------------------------------ data
def api(url, body=None, token=None):
    token = TOKEN if token is None else token
    headers = {"User-Agent": "profile-live-card", "Accept": "application/vnd.github+json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, headers=headers)
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


def gql(query):
    d = api(GQL, {"query": query, "variables": {"u": USER}})
    if d.get("errors") or not (d.get("data") or {}).get("user"):
        raise SystemExit(f"GitHub GraphQL error: {d.get('errors')}")
    return d["data"]["user"]


def get_history():
    """Every day since I joined GitHub, plus this year's totals and my stars."""
    user = gql("query($u:String!){user(login:$u){createdAt followers{totalCount} "
               "repositories(ownerAffiliations:OWNER,isFork:false,first:100){totalCount nodes{stargazerCount}}}}")
    now = datetime.now(timezone.utc)
    years = range(int(user["createdAt"][:4]), now.year + 1)
    parts = []
    for y in years:  # GitHub gives at most one year per request, so ask once per year
        end = f"{y}-12-31T23:59:59Z" if y < now.year else now.strftime("%Y-%m-%dT%H:%M:%SZ")
        parts.append(f'y{y}:contributionsCollection(from:"{y}-01-01T00:00:00Z",to:"{end}")'
                     "{totalCommitContributions totalPullRequestContributions totalIssueContributions "
                     "contributionCalendar{weeks{contributionDays{date contributionCount}}}}")
    data = gql("query($u:String!){user(login:$u){" + " ".join(parts) + "}}")
    days = {}
    for y in years:
        for w in data[f"y{y}"]["contributionCalendar"]["weeks"]:
            for d in w["contributionDays"]:
                if d["date"].startswith(str(y)) and d["date"] <= now.date().isoformat():
                    days[d["date"]] = d["contributionCount"]
    this = data[f"y{now.year}"]
    return {
        "days": sorted(days.items()),
        "since": date.fromisoformat(user["createdAt"][:10]),
        "commits": this["totalCommitContributions"],
        "prs": this["totalPullRequestContributions"],
        "issues": this["totalIssueContributions"],
        "stars": sum(n["stargazerCount"] for n in user["repositories"]["nodes"]),
        "repos": user["repositories"]["totalCount"],
        "followers": user["followers"]["totalCount"],
    }


def describe(e):
    """One short sentence for a public event, or None to skip it."""
    p, kind = e.get("payload", {}), e["type"]
    full = e["repo"]["name"]
    owner, _, name = full.partition("/")
    repo = "profile README" if full == f"{USER}/{USER}" else (name if owner == USER else full)
    repo = repo if len(repo) <= 24 else repo[:23] + "…"
    action = p.get("action")
    if kind == "PushEvent":
        return f"pushed code to {repo}"
    if kind == "CreateEvent" and p.get("ref_type") == "repository":
        return f"created {repo}"
    if kind == "PullRequestEvent" and action in ("opened", "merged"):
        return f"{action} a pull request in {repo}"
    if kind == "PullRequestEvent" and action == "closed" and p.get("pull_request", {}).get("merged"):
        return f"merged a pull request in {repo}"
    if kind == "IssuesEvent" and action in ("opened", "closed"):
        return f"{action} an issue in {repo}"
    if kind == "IssueCommentEvent":
        return f"commented in {repo}"
    if kind == "WatchEvent":
        return f"starred {repo}"
    if kind == "ForkEvent":
        return f"forked {repo}"
    if kind == "ReleaseEvent":
        return f"published a release of {repo}"
    if kind == "PublicEvent":
        return f"made {repo} public"
    return None


def get_activity(limit=4):
    items, seen = [], set()
    for e in api(f"https://api.github.com/users/{USER}/events/public?per_page=50"):
        text = describe(e)
        when = datetime.fromisoformat(e["created_at"].replace("Z", "+00:00")).astimezone(PKT)
        key = (text, when.date())
        if text and key not in seen:
            seen.add(key)
            items.append((text, when.strftime("%d %b").lstrip("0")))
        if len(items) == limit:
            break
    return items


# ------------------------------------------------------------------ projects
def get_repos():
    """My own public repos, newest activity first (no forks, no archived, no profile repo)."""
    repos = api(f"https://api.github.com/users/{USER}/repos?type=owner&sort=pushed&per_page=100")
    return [r for r in repos if not r["fork"] and not r["archived"] and r["name"].lower() != USER.lower()]


def read_projects_txt():
    """Lines of: name shown | what it does | tools | repo name (empty = private)."""
    rows = []
    path = os.path.join(HERE, "projects.txt")
    if not os.path.exists(path):
        return rows
    with open(path, encoding="utf-8-sig", errors="replace") as f:  # works even if Notepad adds a BOM
        for line in f:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            parts = [x.strip() for x in line.split("|")] + ["", "", "", ""]
            rows.append({"name": parts[0], "line": parts[1], "tech": parts[2], "repo": parts[3]})
    return rows


def build_projects(repos, listed):
    """Private projects from projects.txt first, then every public repo by latest activity."""
    by_repo = {p["repo"].lower(): p for p in listed if p["repo"]}
    projects = [dict(p, private=True, folder=p["name"].replace(" ", "-")) for p in listed if not p["repo"]]
    for r in repos:
        mine = by_repo.get(r["name"].lower(), {})
        tech = " · ".join([x for x in [r["language"]] + r.get("topics", [])[:4] if x])
        folder = r["name"].lower() if r["name"].isupper() else r["name"]
        projects.append({
            "name": mine.get("name") or r["name"].replace("-", " ").replace("_", " "),
            "line": mine.get("line") or r["description"] or "No description yet",
            "tech": mine.get("tech") or tech,
            "private": False, "folder": folder,
        })
    return projects


def cut(text, n):
    return text if len(text) <= n else text[: n - 1] + "…"


def radar_svg(projects, limit=6):
    W, H = 1000, 440
    cx, cy, R, dur = 230, 220, 175, 4.0
    colours = ["#5FD891", "#F4BF5C", "#36BCF7", "#C084FC", "#fb9b67", "#ff7b9c"]
    dists = [0.70, 0.55, 0.78, 0.45, 0.62, 0.38]
    shown = projects[:limit]
    n = max(1, len(shown))
    step = 72 if n == 1 else min(72, 288 / (n - 1))
    big = step >= 64
    rings = "".join(f'<circle cx="{cx}" cy="{cy}" r="{R * k / 4:.0f}" fill="none" stroke="#1f3b2c" stroke-width="1.5"/>' for k in (1, 2, 3, 4))
    cross = (f'<line x1="{cx - R}" y1="{cy}" x2="{cx + R}" y2="{cy}" stroke="#1f3b2c"/>'
             f'<line x1="{cx}" y1="{cy - R}" x2="{cx}" y2="{cy + R}" stroke="#1f3b2c"/>')
    tx, ty = cx - R * math.sin(math.radians(50)), cy - R * math.cos(math.radians(50))
    sweep = (f'<g><animateTransform attributeName="transform" type="rotate" from="0 {cx} {cy}" to="360 {cx} {cy}" dur="{dur}s" repeatCount="indefinite"/>'
             f'<path d="M{cx},{cy} L{cx},{cy - R} A{R},{R} 0 0,0 {tx:.1f},{ty:.1f} Z" fill="#5FD891" fill-opacity="0.22"/>'
             f'<line x1="{cx}" y1="{cy}" x2="{cx}" y2="{cy - R}" stroke="#5FD891" stroke-width="2.5"/></g>')
    blips, legend = [], []
    for i, p in enumerate(shown):
        col, ang, dist = colours[i % 6], (40 + i * 360 / n) % 360, dists[i % 6]
        bx, by = cx + R * dist * math.sin(math.radians(ang)), cy - R * dist * math.cos(math.radians(ang))
        begin = dur * ang / 360
        anim = (f'<animate attributeName="opacity" values="1;0.25;0.25" keyTimes="0;0.7;1" dur="{dur}s" '
                f'begin="{begin:.2f}s" repeatCount="indefinite"/>')
        anchor = "start" if bx >= cx else "end"
        lx = bx + 14 if anchor == "start" else bx - 14
        name = escape(cut(p["name"], 18))
        blips.append(f'<g opacity="0.25">{anim}<circle cx="{bx:.1f}" cy="{by:.1f}" r="7" fill="{col}"/>'
                     f'<text x="{lx:.1f}" y="{by + 5:.1f}" fill="{col}" font-size="15" font-weight="700" text-anchor="{anchor}">{name}</text></g>')
        y = 94 + i * step
        lock = '<tspan fill="#5a6270" font-size="12" font-weight="400" dx="8">private</tspan>' if p["private"] else ""
        sizes = (21, 15, 12, 23, 42) if big else (18, 14, 11, 20, 36)
        legend.append(f'<g opacity="0.35">{anim}<circle cx="490" cy="{y - 6:.0f}" r="8" fill="{col}"/>'
                      f'<text x="512" y="{y:.0f}" fill="#e6edf3" font-size="{sizes[0]}" font-weight="700">{name}{lock}</text>'
                      f'<text x="512" y="{y + sizes[3]:.0f}" fill="#a9b6c9" font-size="{sizes[1]}">{escape(cut(p["line"], 58))}</text>'
                      f'<text x="512" y="{y + sizes[4]:.0f}" fill="#5a6270" font-size="{sizes[2]}" font-family="{MONO}">{escape(cut(p["tech"], 70))}</text></g>')
    found = f"{len(projects)} found" + (f", showing {len(shown)}" if len(projects) > len(shown) else "")
    if not shown:
        legend.append('<text x="476" y="100" fill="#8b98ad" font-size="15">No projects yet.</text>')
    return f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" width="{W}" height="{H}" font-family="{SANS}">
<title>Project radar for {USER}</title>
<defs><clipPath id="frame"><rect width="{W}" height="{H}" rx="22"/></clipPath></defs>
<g clip-path="url(#frame)">
<rect width="{W}" height="{H}" fill="#06090d"/>
<circle cx="{cx}" cy="{cy}" r="{R}" fill="#07130e"/>
{rings}{cross}{sweep}
{''.join(blips)}
<circle cx="{cx}" cy="{cy}" r="5" fill="#5FD891"/>
<text x="476" y="52" font-size="15" font-family="{MONO}"><tspan fill="#5FD891">$ radar --scan ./projects</tspan><tspan fill="#5a6270" dx="10"># {found}</tspan></text>
{''.join(legend)}
</g>
<rect x="1" y="1" width="{W - 2}" height="{H - 2}" rx="21" fill="none" stroke="#30363d" stroke-width="2"/>
</svg>
"""


def terminal_svg(projects):
    """Same terminal card, with the `ls projects/` line filled from my real projects."""
    path = os.path.join(HERE, "terminal.svg")
    if not os.path.exists(path):
        return None
    with open(path, encoding="utf-8") as f:
        svg = f.read()
    names, line = [p["folder"] + "/" for p in projects], ""
    for i, name in enumerate(names):
        more = f"  +{len(names) - i} more"
        if len(line) + len(name) + 2 > 100 - len(more):
            line += more
            break
        line += ("  " if line else "") + name
    return re.sub(r'(<g clip-path="url\(#c5\)">.*?<tspan fill="#a9b6c9">)(.*?)(</tspan>)',
                  lambda m: m.group(1) + escape(line) + m.group(3), svg, count=1)


# ------------------------------------------------------------------ stats + streak
def streaks(days):
    """(current, start, end) and (longest, start, end). Today with 0 doesn't break the streak yet."""
    runs, start = [], None
    for i, (d, c) in enumerate(days):
        if c and start is None:
            start = i
        if not c and start is not None:
            runs.append((i - start, days[start][0], days[i - 1][0]))
            start = None
    if start is not None:
        runs.append((len(days) - start, days[start][0], days[-1][0]))
    longest = max(runs, default=(0, None, None))
    last = runs[-1] if runs else (0, None, None)
    yesterday = days[-2][0] if len(days) > 1 else None
    current = last if last[2] in (days[-1][0], yesterday) else (0, None, None)
    return current, longest


def nice(day):
    return date.fromisoformat(day).strftime("%d %b %Y").lstrip("0") if day else ""


def stats_svg(h, now):
    current, longest = streaks(h["days"])
    total = sum(c for _, c in h["days"])
    since = h["since"].strftime("%b %Y")

    def big(x, label, value, note, colour):
        return (f'<g transform="translate({x} 66)"><rect width="222" height="112" rx="12" fill="#111723" stroke="#222a38"/>'
                f'<text x="16" y="26" font-family="{MONO}" font-size="12" fill="#8b98ad">{escape(label)}</text>'
                f'<text x="16" y="70" font-size="36" font-weight="700" fill="{colour}">{value}</text>'
                f'<text x="16" y="96" font-size="12" fill="#8b98ad">{escape(note)}</text></g>')

    cur_note = f"{nice(current[1])} – {nice(current[2])}" if current[0] else "starts with my next contribution"
    small = [("commits", h["commits"]), ("pull requests", h["prs"]), ("issues", h["issues"]),
             ("stars earned", h["stars"]), ("public repos", h["repos"])]
    rows = "".join(f'<text x="756" y="{106 + i * 16}" font-size="12" fill="#8b98ad">{escape(k)}</text>'
                   f'<text x="954" y="{106 + i * 16}" text-anchor="end" font-family="{MONO}" font-size="12" fill="#e6edf3">{v}</text>'
                   for i, (k, v) in enumerate(small))
    W, H = 1000, 210
    return f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" width="{W}" height="{H}" font-family="{SANS}">
<title>GitHub stats and streak for {USER}</title>
<defs><clipPath id="frame"><rect width="{W}" height="{H}" rx="22"/></clipPath></defs>
<g clip-path="url(#frame)"><rect width="{W}" height="{H}" fill="#0a0e15"/>
<text x="30" y="42" font-family="{MONO}" font-size="16" fill="#5FD891">$ git stats --all-time</text>
<text x="970" y="42" text-anchor="end" font-family="{MONO}" font-size="12" fill="#8b98ad">synced {escape(now.astimezone(PKT).strftime("%d %b %Y, %H:%M PKT").lstrip("0"))}</text>
{big(30, "total contributions", total, f"since {since}", "#e6edf3")}
{big(266, "current streak", f"{current[0]} days", cur_note, "#fb9b67")}
{big(502, "longest streak", f"{longest[0]} days", f"{nice(longest[1])} – {nice(longest[2])}" if longest[0] else "", "#e6edf3")}
<rect x="738" y="66" width="232" height="112" rx="12" fill="#111723" stroke="#222a38"/>
<text x="756" y="86" font-family="{MONO}" font-size="12" fill="#8b98ad">this year</text>
{rows}
</g>
<rect x="1" y="1" width="{W - 2}" height="{H - 2}" rx="21" fill="none" stroke="#30363d" stroke-width="2"/>
</svg>
"""


# ------------------------------------------------------------------ my code: languages + skills
LANG_COLOURS = {
    "Python": "#3572A5", "Jupyter Notebook": "#DA5B0B", "TypeScript": "#3178C6", "JavaScript": "#F1E05A",
    "HTML": "#E34C26", "CSS": "#663399", "Java": "#B07219", "Kotlin": "#A97BFF", "Shell": "#89E051",
    "PowerShell": "#012456", "Dockerfile": "#384D54", "C++": "#F34B7D", "C": "#555555", "C#": "#178600",
    "Go": "#00ADD8", "Dart": "#00B4AB", "PLpgSQL": "#336790", "TSQL": "#E38C00", "SQL": "#E38C00", "R": "#198CE7",
}
SKILLS = [  # name, colour, words I look for in imports and dependency files
    ("Machine Learning", "#7C9CFF", ["sklearn", "scikit-learn", "xgboost", "lightgbm", "catboost"]),
    ("Deep Learning", "#C084FC", ["tensorflow", "torch", "keras", "pytorch"]),
    ("Computer Vision", "#fb9b67", ["cv2", "opencv-python", "opencv-python-headless", "ultralytics", "torchvision", "mediapipe", "skimage"]),
    ("LLMs + RAG", "#F4BF5C", ["langchain", "llama_index", "llama-index", "openai", "anthropic", "google-genai",
                               "google.genai", "google-generativeai", "google.generativeai", "transformers",
                               "sentence_transformers", "sentence-transformers", "chromadb", "faiss", "faiss-cpu", "pinecone"]),
    ("FastAPI + PostgreSQL", "#5FD891", ["fastapi", "psycopg", "psycopg2", "psycopg2-binary", "asyncpg", "sqlalchemy", "sqlmodel"]),
    ("React Native", "#61DAFB", ["react-native", "expo"]),
]
SKIP_DIRS = ("node_modules/", "venv/", ".venv/", "env/", "site-packages/", "dist/", "build/", "__pycache__/")
MANIFESTS = ("pyproject.toml", "setup.py", "package.json", "environment.yml", "pipfile")


def my_repos():
    """Every repo I own: private too when PROFILE_TOKEN works, otherwise public only."""
    if PRIVATE_TOKEN:
        try:
            repos = api("https://api.github.com/user/repos?affiliation=owner&visibility=all&per_page=100", token=PRIVATE_TOKEN)
            return [r for r in repos if not r["fork"] and r["name"].lower() != USER.lower()], PRIVATE_TOKEN, True
        except urllib.error.HTTPError as e:
            print(f"PROFILE_TOKEN did not work (HTTP {e.code}), so only public repos are counted")
    return get_repos(), TOKEN, False


def scan(repo, token):
    """Languages (bytes) and the words found in its imports and dependency files."""
    langs = api(repo["languages_url"], token=token) or {}
    try:
        tree = api(f"{repo['url']}/git/trees/{repo['default_branch']}?recursive=1", token=token).get("tree", [])
    except urllib.error.HTTPError:  # empty repo
        return langs, set(), False
    files = [t for t in tree if t["type"] == "blob" and not any(f"/{d}" in "/" + t["path"] for d in SKIP_DIRS)]
    base = lambda t: t["path"].rsplit("/", 1)[-1].lower()
    docker = any(base(t).startswith(("dockerfile", "docker-compose", "compose.y")) for t in files)
    wanted = [t for t in files if base(t) in MANIFESTS or (base(t).startswith("requirements") and base(t).endswith(".txt"))][:8]
    code = sorted((t for t in files if t["path"].endswith((".py", ".ipynb")) and t.get("size", 0) < 1_500_000),
                  key=lambda t: t.get("size", 0))[:25]
    words = set()
    for t in wanted + code:
        try:
            blob = api(f"{repo['url']}/git/blobs/{t['sha']}", token=token)
        except urllib.error.HTTPError:
            continue  # skip a file GitHub won't give us instead of stopping everything
        text = base64.b64decode(blob.get("content", "")).decode("utf-8", "ignore").lower()
        if t in code:  # .py and notebook imports
            words |= set(re.findall(r'(?:^|")\s*(?:from|import)\s+([\w.]+)', text, re.M))
        elif base(t) == "package.json":  # dependency names are the JSON keys
            words |= set(re.findall(r'"([\w@/.-]+)"\s*:', text))
        else:  # requirements.txt, pyproject.toml...: package name at the start of a line or in quotes
            words |= set(re.findall(r'^\s*"?([\w.-]+)', text, re.M))
    words |= {w.split(".")[0] for w in words}
    return langs, words, docker


def my_code():
    repos, token, private = my_repos()
    langs, skills, created = {}, {}, []
    for r in repos:
        rl, words, docker = scan(r, token)
        for k, v in rl.items():
            langs[k] = langs.get(k, 0) + v
        found = set()
        if "Python" in rl or "Jupyter Notebook" in rl:
            found.add("Python")
        found |= {name for name, _, keys in SKILLS if words & set(keys)}
        if {"HTML", "CSS", "JavaScript"} & set(rl):
            found.add("Web (HTML/CSS/JS)")
        if docker or "Dockerfile" in rl:
            found.add("Docker")
        for f in found:
            skills[f] = skills.get(f, 0) + 1
        created.append(r["created_at"][:10])
    return {"langs": langs, "skills": skills, "count": len(repos), "private": private, "created": sorted(created)}


def frame_svg(W, H, title, inner):
    return f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" width="{W}" height="{H}" font-family="{SANS}">
<title>{escape(title)}</title>
<defs><clipPath id="frame"><rect width="{W}" height="{H}" rx="22"/></clipPath></defs>
<g clip-path="url(#frame)"><rect width="{W}" height="{H}" fill="#0a0e15"/>
{inner}
</g>
<rect x="1" y="1" width="{W - 2}" height="{H - 2}" rx="21" fill="none" stroke="#30363d" stroke-width="2"/>
</svg>
"""


def languages_svg(code):
    total = sum(code["langs"].values()) or 1
    ranked = sorted(code["langs"].items(), key=lambda kv: -kv[1])
    top, rest = ranked[:11], sum(v for _, v in ranked[11:])
    if rest:
        top.append(("Other", rest))
    scope = "public + private" if code["private"] else "public"
    bar, x = [], 30.0
    for name, v in top:
        w = 940 * v / total
        bar.append(f'<rect x="{x:.1f}" y="72" width="{max(w, 1.5):.1f}" height="14" fill="{LANG_COLOURS.get(name, "#8b98ad")}"/>')
        x += w
    legend = []
    for i, (name, v) in enumerate(top):
        lx, ly = 30 + (i % 4) * 238, 124 + (i // 4) * 30
        legend.append(f'<circle cx="{lx + 6}" cy="{ly - 5}" r="6" fill="{LANG_COLOURS.get(name, "#8b98ad")}"/>'
                      f'<text x="{lx + 20}" y="{ly}" font-size="14" fill="#e6edf3">{escape(name)}'
                      f'<tspan fill="#8b98ad" font-family="{MONO}" font-size="12" dx="8">{100 * v / total:.1f}%</tspan></text>')
    H = 124 + ((len(top) - 1) // 4) * 30 + 34 if top else 150
    inner = f"""<text x="30" y="44" font-size="16" font-family="{MONO}"><tspan fill="#5FD891">$ cloc ~/projects</tspan><tspan fill="#5a6270" dx="10"># {len(code["langs"])} languages in {code["count"]} repos ({scope}), by size of code</tspan></text>
<clipPath id="bar"><rect x="30" y="72" width="940" height="14" rx="7"/></clipPath>
<g clip-path="url(#bar)"><rect x="30" y="72" width="940" height="14" fill="#1b2230"/>{''.join(bar)}</g>
{''.join(legend) or '<text x="30" y="124" fill="#8b98ad" font-size="14">No code found yet.</text>'}"""
    return frame_svg(1000, H, f"Languages in {USER}'s code", inner)


def training_svg(code, now):
    rows_data = sorted(code["skills"].items(), key=lambda kv: -kv[1])[:8]
    colours = {name: col for name, col, _ in SKILLS}
    colours.update({"Python": "#36BCF7", "Docker": "#2496ED", "Web (HTML/CSS/JS)": "#E34C26"})
    n, bar_x, bar_w = max(1, code["count"]), 350, 230
    rows = []
    for i, (name, count) in enumerate(rows_data):
        y, b = 104 + i * 40, 0.6 + i * 0.3
        col = colours.get(name, "#8b98ad")
        word = "strong" if count >= 5 else "solid" if count >= 3 else "growing" if count == 2 else "learning"
        rows.append(f"""<text x="32" y="{y}" fill="#5a6270">epoch {i + 1}/{len(rows_data)}</text>
<text x="130" y="{y}" fill="#e6edf3">{escape(name)}</text>
<rect x="{bar_x}" y="{y - 14}" width="{bar_w}" height="16" rx="8" fill="#1b2230"/>
<rect x="{bar_x}" y="{y - 14}" width="0" height="16" rx="8" fill="{col}"><animate attributeName="width" from="0" to="{max(16, bar_w * count / n):.0f}" dur="1s" begin="{b:.2f}s" fill="freeze"/></rect>
<text x="{bar_x + bar_w + 16}" y="{y}" fill="{col}">{word}<tspan fill="#5a6270" font-size="13" dx="8">{count} repo{'s' if count != 1 else ''}</tspan></text>""")
    if not rows:
        rows.append('<text x="32" y="104" fill="#8b98ad">No skills detected yet.</text>')
    H = max(330, 104 + len(rows_data) * 40 + 40)
    # projects built over time (real "improvement" curve)
    gx, gy, gw, gh = 805, 90, 160, H - 190
    first = date.fromisoformat(code["created"][0]) if code["created"] else now.date()
    span = max(1, (now.date() - first).days)
    pts = [f"{gx},{gy + gh}"]
    for i, c in enumerate(code["created"]):
        x = gx + gw * (date.fromisoformat(c) - first).days / span
        pts += [f"{x:.1f},{gy + gh - gh * i / n:.1f}", f"{x:.1f},{gy + gh - gh * (i + 1) / n:.1f}"]
    pts.append(f"{gx + gw},{gy}")
    scope = "public + private" if code["private"] else "public"
    inner = f"""<g font-family="{MONO}" font-size="17">
<text x="32" y="50" fill="#C084FC">&gt;&gt;&gt; <tspan fill="#e6edf3">model.fit(</tspan><tspan fill="#fb9b67">skills</tspan><tspan fill="#e6edf3">, epochs=</tspan><tspan fill="#5FD891">{code["count"]}</tspan><tspan fill="#e6edf3">)</tspan></text>
{''.join(rows)}
<text x="32" y="{H - 24}" fill="#5FD891" font-size="14">✓ found in my own code · {code["count"]} repos scanned ({scope})</text>
</g>
<rect x="{gx - 20}" y="{gy - 40}" width="{gw + 40}" height="{gh + 80}" rx="14" fill="#0f1622" stroke="#30363d"/>
<text x="{gx}" y="{gy - 12}" fill="#a9b6c9" font-size="14" font-family="{MONO}">projects built ↑</text>
<line x1="{gx}" y1="{gy + gh}" x2="{gx + gw}" y2="{gy + gh}" stroke="#30363d"/><line x1="{gx}" y1="{gy}" x2="{gx}" y2="{gy + gh}" stroke="#30363d"/>
<path d="M{' L'.join(pts)}" fill="none" stroke="#C084FC" stroke-width="3" stroke-linejoin="round" stroke-dasharray="1200" stroke-dashoffset="1200"><animate attributeName="stroke-dashoffset" from="1200" to="0" dur="3s" begin="0.5s" fill="freeze"/></path>
<text x="{gx}" y="{gy + gh + 24}" fill="#5a6270" font-size="12" font-family="{MONO}">{first.strftime("%b %Y")}</text>
<text x="{gx + gw}" y="{gy + gh + 24}" text-anchor="end" fill="#5a6270" font-size="12" font-family="{MONO}">now · {code["count"]}</text>"""
    return frame_svg(1000, H, f"Skills found in {USER}'s code", inner)


# ------------------------------------------------------------------ maths
def stats(days):
    counts = [c for _, c in days]
    n = len(counts)
    s = {
        "week": sum(counts[-7:]), "prev_week": sum(counts[-14:-7]),
        "month": sum(counts[-30:]), "prev_month": sum(counts[-60:-30]),
        "active": sum(1 for c in counts[-30:] if c > 0),
    }
    best_i = max(range(n), key=lambda i: (counts[i], i))
    s["best"], s["best_date"] = counts[best_i], date.fromisoformat(days[best_i][0])
    s["quarter"], s["prev_quarter"] = sum(counts[-90:]), sum(counts[-180:-90])
    # the last 12 calendar months (the newest one is still in progress)
    months = {}
    for d, c in days:
        months[d[:7]] = months.get(d[:7], 0) + c
    s["bins"] = [(months[m], date.fromisoformat(m + "-01").strftime("%b")) for m in sorted(months)[-12:]]
    return s


def change(now, before, period, as_percent=True):
    """(text, colour) comparing two periods honestly."""
    if now == before:
        return f"same as {period}", SAME
    if before == 0:
        return f"▲ {period} had 0", UP
    diff = now - before
    if as_percent and now >= 2 * before:
        times = now / before
        return f"▲ {times:.0f}× the {period}" if times >= 10 else f"▲ {times:.1f}× the {period}", UP
    amount = f"{abs(diff) / before:.0%}" if as_percent else str(abs(diff))
    if diff > 0:
        return f"▲ {amount} more vs {period}", UP
    return f"▼ {amount} {'less' if as_percent else 'fewer'} vs {period}", DOWN


# ------------------------------------------------------------------ drawing
def tile(x, label, value, unit, note, note_color):
    return f"""<g transform="translate({x} 74)">
<rect width="222" height="96" rx="12" fill="#111723" stroke="#222a38"/>
<text x="16" y="25" font-family="{MONO}" font-size="12" fill="#8b98ad">{escape(label)}</text>
<text x="16" y="62" font-size="32" font-weight="700" fill="#e6edf3">{value}<tspan font-size="14" font-weight="400" fill="#8b98ad" dx="6">{escape(unit)}</tspan></text>
<text x="16" y="83" font-size="12" fill="{note_color}">{escape(note)}</text>
</g>"""


def render(days, activity, now):
    s = stats(days)
    wk_txt, wk_col = change(s["week"], s["prev_week"], "previous 7 days", as_percent=False)
    mo_txt, mo_col = change(s["month"], s["prev_month"], "previous 30 days")
    q_txt, q_col = change(s["quarter"], s["prev_quarter"], "previous 90 days")

    tiles = "\n".join([
        tile(30, "last 7 days", s["week"], "contributions", wk_txt, wk_col),
        tile(266, "last 30 days", s["month"], "contributions", mo_txt, mo_col),
        tile(502, "active days", s["active"], "of the last 30", "days with 1+ contribution", SAME),
        tile(738, "busiest day", s["best"], "contributions",
             f"on {s['best_date'].strftime('%d %b %Y').lstrip('0')}", SAME),
    ])

    # 12-month bars
    top = max(v for v, _ in s["bins"]) or 1
    bx, base, bh, step = 46, 352, 112, 46
    bars = []
    for i, (v, month) in enumerate(s["bins"]):
        h = max(3, round(bh * v / top))
        col = MAGMA[min(len(MAGMA) - 1, round((len(MAGMA) - 1) * v / top))] if v else "#1b2230"
        x = bx + i * step
        delay = f"{0.15 + i * 0.06:.2f}s"
        bars.append(
            f'<rect x="{x}" y="{base - h}" width="30" height="{h}" rx="4" fill="{col}">'
            f'<animate attributeName="height" from="0" to="{h}" dur="0.7s" begin="{delay}" fill="freeze"/>'
            f'<animate attributeName="y" from="{base}" to="{base - h}" dur="0.7s" begin="{delay}" fill="freeze"/></rect>'
            f'<text x="{x + 15}" y="{base - h - 7}" text-anchor="middle" font-family="{MONO}" font-size="11" fill="#8b98ad">{v}</text>'
            f'<text x="{x + 15}" y="{base + 18}" text-anchor="middle" font-family="{MONO}" font-size="11" fill="#5a6270">{month}</text>')

    # latest public activity
    rows = []
    for i, (text, when) in enumerate(activity):
        y = 252 + i * 32
        rows.append(f'<circle cx="652" cy="{y - 4}" r="4" fill="#fb9b67"/>'
                    f'<text x="666" y="{y}" font-size="13" fill="#e6edf3">{escape(text)}</text>'
                    f'<text x="970" y="{y}" text-anchor="end" font-family="{MONO}" font-size="12" fill="#5a6270">{escape(when)}</text>')
    if not rows:
        rows.append('<text x="644" y="252" font-size="14" fill="#8b98ad">No public activity in the last 90 days.</text>')

    synced = now.astimezone(PKT).strftime("%d %b %Y, %H:%M PKT").lstrip("0")
    W, H = 1000, 400
    return f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" width="{W}" height="{H}" font-family="{SANS}">
<title>Live GitHub activity for {USER}</title>
<defs><clipPath id="frame"><rect width="{W}" height="{H}" rx="22"/></clipPath></defs>
<g clip-path="url(#frame)">
<rect width="{W}" height="{H}" fill="#0a0e15"/>
<text x="30" y="44" font-family="{MONO}" font-size="16" fill="#5FD891">$ git log --author=zain --since="1 year"</text>
<circle cx="716" cy="39" r="5" fill="#5FD891"><animate attributeName="opacity" values="1;0.25;1" dur="1.6s" repeatCount="indefinite"/></circle>
<text x="970" y="44" text-anchor="end" font-family="{MONO}" font-size="12" fill="#8b98ad">live · synced {escape(synced)}</text>
{tiles}
<text x="30" y="214" font-size="15" font-weight="600" fill="#e6edf3">Contributions per month</text>
<text x="590" y="214" text-anchor="end" font-size="13" fill="{q_col}">last 90 days: {escape(q_txt)}</text>
<path d="M30 {base + 0.5}H600" stroke="#222a38"/>
{''.join(bars)}
<path d="M622 196V374" stroke="#222a38"/>
<text x="644" y="214" font-size="15" font-weight="600" fill="#e6edf3">Latest public activity</text>
{''.join(rows)}
</g>
<rect x="1" y="1" width="{W - 2}" height="{H - 2}" rx="21" fill="none" stroke="#30363d" stroke-width="2"/>
</svg>
"""


def write(name, svg):
    path = os.path.join(os.path.dirname(OUT) or ".", name)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(svg)
    print("wrote", path)


def main():
    os.makedirs(os.path.dirname(OUT) or ".", exist_ok=True)
    now = datetime.now(timezone.utc)
    history = get_history()
    write(os.path.basename(OUT), render(history["days"], get_activity(), now))
    write("stats.svg", stats_svg(history, now))
    projects = build_projects(get_repos(), read_projects_txt())
    write("radar.svg", radar_svg(projects))
    terminal = terminal_svg(projects)
    if terminal:
        write("terminal.svg", terminal)
    code = my_code()
    write("languages.svg", languages_svg(code))
    write("training.svg", training_svg(code, now))


if __name__ == "__main__":
    main()
