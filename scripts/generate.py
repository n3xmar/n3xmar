#!/usr/bin/env python3
"""Builds README.md and assets/*.svg from the portfolio repo and GitHub data.

In GitHub Actions:  python scripts/generate.py --site _site
Offline preview:    python scripts/generate.py --site ../n3xmar.space --local ../repos
"""
import argparse, base64, datetime as dt, hashlib, io, json, os, re, subprocess, textwrap
import urllib.request
from collections import Counter
from pathlib import Path
from xml.sax.saxutils import escape

import yaml
from PIL import Image

USER = "n3xmar"
SITE = "https://n3xmar.space"
ROOT = Path(__file__).resolve().parent.parent
AMMAN = dt.timezone(dt.timedelta(hours=3))

BG, SURFACE, ACCENT, TEXT, MUTED = "#141414", "#292725", "#E9B44C", "#F0ECE4", "#ABA29A"
BORDER, DIVIDER, SCREEN, DIM = "#514739", "#403C35", "#181716", "#77716A"

FONTS = {"head": ("space-grotesk-latin-700", 700), "body": ("inter-latin-400", 400),
         "mono": ("jetbrains-mono-latin-400", 400)}


# ---------------------------------------------------------------- data
def front_matter(path):
    return yaml.safe_load(path.read_text(encoding="utf-8").split("---", 2)[1])


def read_site(site):
    projects = [dict(front_matter(p), id=p.stem.lower())
                for p in (site / "src/content/projects").glob("*.md")]
    projects.sort(key=lambda p: str(p["date"]), reverse=True)
    log = json.loads((site / "src/data/log.json").read_text(encoding="utf-8"))
    return {
        "projects": projects[:4],
        "project_count": len(projects),
        "certs": len(list((site / "src/content/certificates").glob("*.md"))),
        "ctfs": sum(1 for e in log if e["category"] == "event"
                    and re.search(r"CTF|Challenge", e["title"])),
        "quest": json.loads((site / "src/data/currently.json").read_text(encoding="utf-8"))["mainQuest"],
        "avatar": site / "public/avatar.png",
    }


def pick_commits(per_repo):
    """per_repo: {repo: [(iso_date, headline, author)]}; at most 2 readable ones each."""
    found = []
    for repo, commits in per_repo.items():
        seen = []
        for date, msg, author in commits:
            msg = re.sub(r"\s*\(via Pages CMS\)", "", msg)
            if "[bot]" in author or re.search(r"data\.json|via upload|^Merge |^(Update|Create|Delete) \S*/", msg) or msg in seen:
                continue
            seen.append(msg)
            found.append((date, f"{repo}: {msg}"))
            if len(seen) == 2:
                break
    return [m for _, m in sorted(found, reverse=True)[:6]]


def from_api():
    query = """query($u:String!){user(login:$u){
      contributionsCollection{contributionCalendar{totalContributions weeks{contributionDays{date contributionCount contributionLevel}}}}
      repositories(first:50,ownerAffiliations:OWNER,isFork:false,privacy:PUBLIC,orderBy:{field:PUSHED_AT,direction:DESC}){nodes{
        name languages(first:10){edges{size node{name}}}
        defaultBranchRef{target{... on Commit{history(first:15){nodes{messageHeadline committedDate author{name}}}}}}}}}}"""
    req = urllib.request.Request(
        "https://api.github.com/graphql",
        json.dumps({"query": query, "variables": {"u": USER}}).encode(),
        {"Authorization": f"bearer {os.environ['GITHUB_TOKEN']}"})
    reply = json.load(urllib.request.urlopen(req, timeout=30))
    if reply.get("errors"):
        raise SystemExit(f"GitHub API error: {reply['errors']}")
    user = reply["data"]["user"]
    langs, commits = Counter(), {}
    for r in user["repositories"]["nodes"]:
        if r["name"].lower() == USER.lower():
            continue
        for e in r["languages"]["edges"]:
            langs[e["node"]["name"]] += e["size"]
        if r["defaultBranchRef"]:
            commits[r["name"]] = [(c["committedDate"], c["messageHeadline"], c["author"]["name"] or "")
                                  for c in r["defaultBranchRef"]["target"]["history"]["nodes"]]
    cal = user["contributionsCollection"]["contributionCalendar"]
    levels = ["NONE", "FIRST_QUARTILE", "SECOND_QUARTILE", "THIRD_QUARTILE", "FOURTH_QUARTILE"]
    days = [(d["date"], d["contributionCount"], levels.index(d["contributionLevel"]), w)
            for w, week in enumerate(cal["weeks"]) for d in week["contributionDays"]]
    return {"langs": langs, "commits": pick_commits(commits),
            "total": cal["totalContributions"], "days": days}


def from_local(folder):
    """Preview mode: languages and commits from local clones, no contribution data."""
    ext = {".py": "Python", ".js": "JavaScript", ".ts": "TypeScript", ".html": "HTML",
           ".css": "CSS", ".astro": "Astro", ".cpp": "C++"}
    langs, commits = Counter(), {}
    for repo in sorted(folder.iterdir()):
        if repo.name.lower() == USER.lower() or not (repo / ".git").exists():
            continue
        git = lambda *a: subprocess.check_output(["git", "-C", str(repo), *a], text=True)
        for f in git("ls-files").splitlines():
            if Path(f).suffix in ext:
                langs[ext[Path(f).suffix]] += (repo / f).stat().st_size
        commits[repo.name] = [tuple(l.split("\t")) for l in
                              git("log", "-30", "--format=%cI%x09%s%x09%an").splitlines()]
    return {"langs": langs, "commits": pick_commits(commits), "total": None, "days": []}


def weather():
    try:
        url = ("https://api.open-meteo.com/v1/forecast?latitude=31.95&longitude=35.93"
               "&current=weather_code,is_day")
        now = json.load(urllib.request.urlopen(url, timeout=15))["current"]
        return now["weather_code"], bool(now["is_day"])
    except Exception as err:
        print("weather unavailable:", err)
        return None


def streaks(days):
    best = run = 0
    for _, n, _, _ in days:
        run = run + 1 if n else 0
        best = max(best, run)
    # an empty today does not break the current streak yet
    tail = days[:-1] if days and days[-1][1] == 0 else days
    current = 0
    for _, n, _, _ in reversed(tail):
        if not n:
            break
        current += 1
    return current, best


# ---------------------------------------------------------------- svg helpers
def rect(x, y, w, h, fill, extra=""):
    return f'<rect x="{x}" y="{y}" width="{w}" height="{h}" fill="{fill}" {extra}/>'


def text(x, y, s, font, size, fill=TEXT, extra="", cls=""):
    return (f'<text x="{x}" y="{y}" class="{font} {cls}" font-size="{size}" fill="{fill}" {extra}>'
            f'{escape(str(s))}</text>')


def svg(w, h, body, fonts, css=""):
    faces = ""
    for key in fonts:
        file, weight = FONTS[key]
        data = base64.b64encode((ROOT / f"scripts/fonts/{file}-normal.woff2").read_bytes()).decode()
        fallback = "monospace" if key == "mono" else "sans-serif"
        faces += (f"@font-face{{font-family:'{key}';font-weight:{weight};"
                  f"src:url(data:font/woff2;base64,{data}) format('woff2')}}"
                  f".{key}{{font-family:'{key}',{fallback};font-weight:{weight}}}")
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" width="{w}" height="{h}">'
            f'<style>{faces}{css}@media (prefers-reduced-motion:reduce){{*{{animation:none!important}}}}</style>'
            f'{body}</svg>')


def card(w, h, stroke=DIVIDER, fill=SURFACE):
    return rect(.5, .5, w - 1, h - 1, fill, f'rx="10" stroke="{stroke}"')


def clip(s, n):
    return s if len(s) <= n else s[:n - 1].rstrip() + "…"


# ---------------------------------------------------------------- pixel room (1 unit = 4px)
CAT = """
...............o....o...
..............oko..oko..
..............okkookko..
.......oooooookkkkkkkko.
.....ookkkkkkkokkkkkkko.
....okkkkkkkkkokaakkaao.
...okkkkkkkkkkokkkkkkko.
..okkkkkkkkkkkkookkkoo..
..okkkkkkkkkkkkkkooo....
.ookkkkkkkkkkkkkkko.....
okkoooooooooooooooo.....
.oooooooooooo...........
"""


def sprite(rows, x, y, colors, px=1):
    out = []
    for j, row in enumerate(rows):
        for m in re.finditer(r"(.)\1*", row):
            if m.group(1) in colors:
                out.append(rect(x + m.start() * px, y + j * px, len(m.group()) * px, px,
                                colors[m.group(1)]))
    return "".join(out)


def sky(now):
    code, day = now if now else (0, False)
    o = [rect(10, 16, 48, 42, "#3d372c" if day else "#101011")]
    if day:
        o.append(rect(44, 21, 7, 7, ACCENT))
    else:
        o += [rect(46, 21, 6, 6, TEXT), rect(44, 21, 4, 4, "#101011")]
        for i, (x, y) in enumerate([(14, 20), (23, 27), (31, 19), (38, 33), (53, 36), (18, 38)]):
            o.append(rect(x, y, 1, 1, MUTED, f'class="tw" style="animation-delay:{i * .7}s"'))
    if code >= 2:  # clouds
        for x, y in [(13, 22), (35, 29), (22, 35)]:
            o += [rect(x, y, 16, 4, DIM), rect(x + 4, y - 3, 8, 3, DIM)]
    rain = 51 <= code <= 67 or 80 <= code <= 82 or code >= 95
    snow = 71 <= code <= 77 or code in (85, 86)
    if rain or snow:
        drops = "".join(rect(11 + (i * 17) % 46, -26 + (i * 11) % 68, 1, 1 if snow else 3,
                             TEXT if snow else MUTED) for i in range(36))
        o.append(f'<g class="{"snow" if snow else "rain"}">{drops}</g>')
    # skyline
    for x, w, h in [(10, 9, 9), (19, 7, 14), (26, 11, 7), (37, 8, 12), (45, 13, 8)]:
        o.append(rect(x, 58 - h, w, h, "#201F1D" if not day else "#1C1B19"))
        o.append(rect(x + 2, 58 - h + 2, 1, 2, ACCENT))
        if w > 7:
            o.append(rect(x + w - 3, 58 - h + 5, 1, 2, BORDER))
    return "".join(o)


def room(data, today):
    o = ['<defs><clipPath id="win"><rect x="10" y="16" width="48" height="42"/></clipPath>'
         '<clipPath id="all"><rect width="840" height="420" rx="10"/></clipPath>'
         '<clipPath id="crt"><rect x="276" y="116" width="288" height="128"/></clipPath></defs>',
         '<g clip-path="url(#all)"><g transform="scale(4)" shape-rendering="crispEdges">',
         rect(0, 0, 210, 105, "#1b1a19")]
    o += [rect(x, 0, 5, 86, "#1e1d1b") for x in range(0, 210, 14)]
    o += [rect(0, 86, 210, 19, SURFACE), rect(0, 86, 210, 1, BORDER)]
    for j, y in enumerate((92, 98)):
        o.append(rect(0, y, 210, 1, "#1f1e1c"))
        o += [rect(x, y - 5, 1, 5, "#1f1e1c") for x in range(12 + j * 19, 210, 41)]
    # window
    o += [rect(8, 14, 52, 46, BORDER), f'<g clip-path="url(#win)">{sky(data["weather"])}</g>',
          rect(33, 16, 2, 42, BORDER), rect(10, 41, 48, 1, BORDER), rect(6, 60, 56, 3, BORDER)]
    # plant
    o += [rect(23, 70, 2, 10, DIM), rect(17, 71, 6, 3, MUTED), rect(15, 68, 4, 3, MUTED),
          rect(25, 74, 7, 3, DIM), rect(29, 71, 4, 3, DIM), rect(22, 65, 4, 6, MUTED),
          rect(18, 79, 13, 2, "#8C6C31"), rect(19, 81, 11, 9, "#6b5429")]
    # name plate
    o += [rect(79, 6, 52, 15, BORDER), rect(80, 7, 50, 13, SURFACE)]
    # desk, monitor, lamp, mug
    o.append('<polygon points="60,50 66,50 78,68 52,68" fill="#E9B44C" opacity=".10"/>')
    o += [rect(58, 49, 10, 4, ACCENT), rect(62, 53, 2, 14, DIM), rect(59, 66, 8, 2, DIM)]
    o += [rect(68, 28, 74, 34, BORDER), rect(69, 29, 72, 32, SCREEN),
          rect(101, 62, 8, 5, DIVIDER), rect(94, 66, 22, 2, DIVIDER)]
    o += [rect(54, 68, 102, 3, "#6b5429"), rect(58, 71, 3, 22, "#4a3c22"),
          rect(149, 71, 3, 22, "#4a3c22"), rect(88, 70, 34, 1, DIM)]
    o += [rect(145, 61, 6, 7, TEXT), rect(151, 63, 2, 3, TEXT),
          rect(147, 56, 1, 3, DIM, 'class="steam"')]
    # emblem from the site
    emblem = (ROOT / "scripts/emblem.txt").read_text().split()
    o.append(sprite(emblem, 160, 6, {"#": ACCENT}, .75))
    # book shelf and CTF flags
    shades = [ACCENT, TEXT, MUTED, "#8C6C31", DIM]
    labels = []
    for i, (lang, _) in enumerate(data["langs"].most_common(5)):
        x, h = 161 + i * 8, 19 - (i % 3) * 1
        o.append(rect(x, 56 - h, 7, h, shades[i]))
        labels.append((x * 4 + 11, 220, lang))
    o.append(rect(158, 56, 46, 2, BORDER))
    for i in range(min(data["ctfs"], 6)):
        x = 161 + i * 7
        o += [rect(x, 63, 1, 10, MUTED), rect(x + 1, 63, 4, 3, ACCENT)]
    o.append(rect(158, 73, 46, 2, BORDER))
    # sleeping cat
    o.append(sprite(CAT.split(), 164, 84, {"o": ACCENT, "k": "#0d0d0d", "a": ACCENT}))
    o.append("</g>")
    # text layer
    o.append(text(420, 63, "n3xmar", "head", 30, TEXT, 'text-anchor="middle"'))
    lines = ["$ git log --oneline"] + [clip(c, 41) for c in data["commits"]]
    o.append('<g clip-path="url(#crt)">')
    for i, line in enumerate(lines[:7]):
        o.append(text(284, 134 + i * 17, line, "mono", 11, ACCENT if i == 0 else MUTED,
                      f'style="animation-delay:{i * .35}s"', "ln"))
    o.append("</g>")
    for x, y, lang in labels:
        o.append(text(x, y, lang, "mono", 9, BG, f'transform="rotate(-90 {x} {y})"'))
    for i, (x, y) in enumerate([(754, 328), (766, 316), (780, 302)]):
        o.append(text(x, y, "z", "mono", 11 + i * 2, MUTED,
                      f'style="animation-delay:{i * .8}s"', "zz"))
    o.append(text(828, 410, f"updated {today}", "mono", 10, DIM, 'text-anchor="end"'))
    o.append(f'</g>{rect(.5, .5, 839, 419, "none", f"rx=\"10\" stroke=\"{DIVIDER}\"")}')
    css = (".rain{animation:fall 1.1s linear infinite}.snow{animation:fall 6s linear infinite}"
           "@keyframes fall{to{transform:translateY(26px)}}"
           ".tw{animation:tw 4s ease-in-out infinite}@keyframes tw{50%{opacity:.25}}"
           ".ln{animation:in .3s both}@keyframes in{from{opacity:0}}"
           ".zz{animation:zz 2.4s ease-in-out infinite}@keyframes zz{0%,100%{opacity:0}50%{opacity:1}}"
           ".steam{animation:tw 2s ease-in-out infinite}")
    return svg(840, 420, "".join(o), ["head", "mono"], css)


# ---------------------------------------------------------------- cards
def about(data):
    pic = Image.open(data["avatar"]).convert("RGB").resize((360, 360), Image.LANCZOS)
    buf = io.BytesIO()
    pic.save(buf, "JPEG", quality=86)
    uri = "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()
    o = [card(840, 236),
         text(32, 54, "Ammar Alseidi", "head", 30),
         text(32, 88, "One goal. Too many side quests.", "head", 18, ACCENT)]
    for i, line in enumerate([
            "Cybersecurity student from Jordan. I like pentesting, Linux,",
            "CTFs, and building random things that have absolutely nothing",
            "to do with what I was supposed to be doing."]):
        o.append(text(32, 126 + i * 26, line, "body", 16))
    o.append(text(32, 212, "Jordan  /  JUST, class of 2028  /  n3xmar.space", "mono", 12, MUTED))
    o.append('<clipPath id="av"><rect x="620" y="24" width="188" height="188" rx="6"/></clipPath>'
             f'<image href="{uri}" x="620" y="24" width="188" height="188" clip-path="url(#av)"/>'
             + rect(620.5, 24.5, 187, 187, "none", f'rx="6" stroke="{BORDER}"'))
    return svg(840, 236, "".join(o), ["head", "body", "mono"])


def stats(data):
    total = "–" if data["total"] is None else f'{data["total"]:,}'
    items = [(total, "contributions, 12 months"), (data["project_count"], "projects"),
             (data["ctfs"], "CTFs played"), (data["certs"], "course completions")]
    o = [card(840, 96)]
    for i, (value, label) in enumerate(items):
        x = 32 + i * 208
        o += [text(x, 49, value, "head", 30), text(x, 74, label, "mono", 12, MUTED)]
        if i:
            o.append(rect(x - 22, 24, 1, 50, DIVIDER))
    return svg(840, 96, "".join(o), ["head", "mono"])


def quest(data):
    q = data["quest"]
    o = [card(840, 118, ACCENT),
         text(32, 36, "Main quest", "mono", 12, ACCENT),
         text(808, 36, q["status"].rstrip("."), "mono", 12, ACCENT, 'text-anchor="end"'),
         text(32, 70, q["title"], "head", 24),
         text(32, 96, clip(q["description"], 95), "body", 14, MUTED)]
    return svg(840, 118, "".join(o), ["head", "body", "mono"])


def icon(name):
    """Mirrored 7x7 pixel mark, stable for each project name."""
    bits = int(hashlib.sha256(name.encode()).hexdigest(), 16)
    o = [rect(20, 20, 46, 46, SCREEN, 'rx="4"')]
    for y in range(7):
        for x in range(4):
            if bits >> (y * 4 + x) & 1:
                for cx in {x, 6 - x}:
                    o.append(rect(22 + cx * 6, 22 + y * 6, 6, 6, ACCENT))
    return "".join(o)


def project(p):
    o = [card(410, 190), icon(p["title"]),
         text(80, 49, clip(p["title"], 26), "head", 19)]
    desc = textwrap.wrap(" ".join(p["description"].split()), 50)
    if len(desc) > 4:
        desc = desc[:4]
        desc[3] = clip(desc[3] + " …", 50)
    for i, line in enumerate(desc):
        o.append(text(20, 94 + i * 20, line, "body", 14, MUTED))
    o.append(text(20, 174, clip("  /  ".join(p["tags"][:3]), 48), "mono", 12, ACCENT))
    return svg(410, 190, "".join(o), ["head", "body", "mono"])


def activity(data):
    days = data["days"]
    ramp = ["#201F1D", "#5A4726", "#8C6C31", "#BB9140", ACCENT]
    o = [card(840, 160), text(32, 36, "Activity", "head", 17)]
    if days:
        weeks = days[-1][3] + 1
        for date, _, level, w in days:
            row = (dt.date.fromisoformat(date).weekday() + 1) % 7
            o.append(rect(32 + (w - max(weeks - 53, 0)) * 11, 54 + row * 13, 9, 11, ramp[level], 'rx="2"'))
        cur, best = streaks(days)
        values = [f"{cur} days", f"{best} days"]
    else:
        for w in range(53):
            o += [rect(32 + w * 11, 54 + r * 13, 9, 11, ramp[0], 'rx="2"') for r in range(7)]
        values = ["–", "–"]
        o.append(text(615, 36, "fills in after the first run", "mono", 11, MUTED, 'text-anchor="end"'))
    for i, (label, value) in enumerate(zip(["current streak", "best streak"], values)):
        y = 70 + i * 48
        o += [text(660, y, label, "mono", 12, MUTED), text(660, y + 24, value, "head", 20)]
    return svg(840, 160, "".join(o), ["head", "mono"])


def readme(data):
    cells = "\n".join(
        f'<a href="{SITE}/projects/{p["id"]}/"><img src="assets/project-{i}.svg" width="410" '
        f'alt="{escape(p["title"])}: {escape(" ".join(p["description"].split()), {chr(34): "&quot;"})}"></a>'
        for i, p in enumerate(data["projects"], 1))
    q = data["quest"]
    return f"""<!-- Generated by scripts/generate.py. Edit that file, not this one. -->
<a href="{SITE}"><img src="assets/room.svg" width="100%" alt="n3xmar: a pixel-art desk at night, with a sleeping cat"></a>

The window shows the weather in Amman, the monitor lists recent commits, and the shelf holds a book for each language in my repos.

[Website]({SITE}) | [LinkedIn](https://www.linkedin.com/in/ammar-alseidi/) | [TryHackMe](https://tryhackme.com/p/n3XmaR) | [Hack The Box](https://profile.hackthebox.com/profile/019c4df2-5da1-704b-9f5f-df8f3a23f8da) | [Email](mailto:n3xmar@gmail.com)

<img src="assets/about.svg" width="100%" alt="Ammar Alseidi. One goal. Too many side quests. Cybersecurity student from Jordan into pentesting, Linux and CTFs.">

<img src="assets/stats.svg" width="100%" alt="{data['project_count']} projects, {data['ctfs']} CTFs played, {data['certs']} course completions">

<img src="assets/quest.svg" width="100%" alt="Main quest: {escape(q['title'])}. {escape(q['description'])}">

### Projects

<p>
{cells}
</p>

<a href="https://github.com/{USER}"><img src="assets/activity.svg" width="100%" alt="GitHub contribution activity"></a>

<sub>you can sleep when you're dead</sub>
"""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--site", type=Path, required=True)
    ap.add_argument("--local", type=Path)
    args = ap.parse_args()
    data = read_site(args.site)
    data.update(from_local(args.local) if args.local else from_api())
    data["weather"] = weather()
    today = dt.datetime.now(AMMAN).date().isoformat()
    out = ROOT / "assets"
    out.mkdir(exist_ok=True)
    files = {"room": room(data, today), "about": about(data), "stats": stats(data),
             "quest": quest(data), "activity": activity(data)}
    files.update({f"project-{i}": project(p) for i, p in enumerate(data["projects"], 1)})
    for name, content in files.items():
        (out / f"{name}.svg").write_text(content, encoding="utf-8")
    (ROOT / "README.md").write_text(readme(data), encoding="utf-8")
    print(f"wrote {len(files)} images; commits={len(data['commits'])} langs={dict(data['langs'])}")


if __name__ == "__main__":
    main()
