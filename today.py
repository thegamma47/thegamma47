"""
Generates dark_mode.svg and light_mode.svg for the GitHub profile README.

- ASCII art is built from the current GitHub avatar (so it follows avatar changes)
- Uptime is computed from the date of birth (changes every day)
- GitHub stats (repos, stars, commits, followers, lines of code) come from the GitHub API

Run locally:   GH_TOKEN=<token> python today.py
In Actions:    the workflow passes a token in ACCESS_TOKEN / GITHUB_TOKEN
"""

import io
import json
import os
import time
from datetime import date, datetime, timedelta, timezone
from urllib.parse import parse_qs, urlparse
from xml.sax.saxutils import escape

import requests
from PIL import Image, ImageEnhance, ImageFilter, ImageOps

# ----------------------------------------------------------------------------
# Profile data: edit these to change what the card shows
# ----------------------------------------------------------------------------
USER = "thegamma47"
HEADER = "thegamma47@github"
BIRTHDAY = date(2004, 10, 11)
IST = timezone(timedelta(hours=5, minutes=30))

ABOUT = [
    ("OS", "Windows, macOS"),
    ("Uptime", None),  # filled in automatically
    ("Host", "Gautam Buddha University"),
    ("Kernel", "B.Tech AI (2026)"),
    ("IDE", "VS Code, Cursor, Claude Code, Antigravity"),
    None,
    ("Languages.Programming", "Python, TypeScript, JS, SQL"),
    ("Languages.Real", "Hindi, English"),
    ("Hobbies", "Music"),
]

CONTACT = [
    ("Email", "abhayrajput11104@gmail.com"),
    ("LinkedIn", "in/abhayrajpoot7380"),
    ("Portfolio", "abhayrajpoot47.vercel.app"),
]

# ----------------------------------------------------------------------------
# Layout
# ----------------------------------------------------------------------------
WIDTH_CHARS = 58          # width of every info line, in characters
ART_COLS, ART_ROWS = 40, 24
PORTRAIT_COLS = 64        # higher-detail ASCII for background-removed portraits
PORTRAIT_FONT_PX = 9.0
PORTRAIT_LINE_H = 11.4
LINE_H = 20
SVG_W, SVG_H = 985, 530
TEXT_X, ART_X = 405, 15
RAMP = " .:-=+*#%@"
PORTRAIT_RAMP = ".:-=+*#%@"

THEMES = {
    "dark": dict(bg="#161b22", border="#30363d", text="#c9d1d9", key="#ffa657",
                 value="#a5d6ff", cc="#616e7f", add="#3fb950", dele="#f85149", art="#b1bac4"),
    "light": dict(bg="#f6f8fa", border="#d0d7de", text="#24292f", key="#953800",
                  value="#0a3069", cc="#c2cfde", add="#1a7f37", dele="#cf222e", art="#3d444d"),
}

TOKEN = os.environ.get("ACCESS_TOKEN") or os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
HEADERS = {"Authorization": f"bearer {TOKEN}"} if TOKEN else {}
ROOT = os.path.dirname(os.path.abspath(__file__))
CACHE_FILE = os.path.join(ROOT, "cache", "loc.json")
AVATAR_CUTOUT = os.path.join(ROOT, "assets", "avatar_cutout.png")
AVATAR_META = os.path.join(ROOT, "cache", "avatar.txt")


# ----------------------------------------------------------------------------
# Uptime
# ----------------------------------------------------------------------------
def uptime(today: date) -> str:
    y = today.year - BIRTHDAY.year
    m = today.month - BIRTHDAY.month
    d = today.day - BIRTHDAY.day
    if d < 0:
        m -= 1
        prev_month_end = today.replace(day=1) - timedelta(days=1)
        d += prev_month_end.day
    if m < 0:
        y -= 1
        m += 12
    plural = lambda n, w: f"{n} {w}{'' if n == 1 else 's'}"
    text = f"{plural(y, 'year')}, {plural(m, 'month')}, {plural(d, 'day')}"
    if (today.month, today.day) == (BIRTHDAY.month, BIRTHDAY.day):
        text += " \U0001F382"
    return text


# ----------------------------------------------------------------------------
# GitHub API
# ----------------------------------------------------------------------------
def graphql(query: str, variables: dict) -> dict:
    r = requests.post("https://api.github.com/graphql", json={"query": query, "variables": variables},
                      headers=HEADERS, timeout=30)
    r.raise_for_status()
    body = r.json()
    if "errors" in body:
        raise RuntimeError(body["errors"])
    return body["data"]


def fetch_stats() -> dict:
    user = graphql("""
        query($login: String!) {
          user(login: $login) {
            id
            avatarUrl(size: 400)
            followers { totalCount }
            contributionsCollection { contributionYears }
            repositoriesContributedTo(contributionTypes: [COMMIT, PULL_REQUEST, REPOSITORY]) { totalCount }
          }
        }""", {"login": USER})["user"]

    repos, cursor = [], None
    while True:
        page = graphql("""
            query($login: String!, $cursor: String) {
              user(login: $login) {
                repositories(ownerAffiliations: OWNER, first: 100, after: $cursor) {
                  totalCount
                  pageInfo { hasNextPage endCursor }
                  nodes { nameWithOwner stargazerCount isFork isEmpty }
                }
              }
            }""", {"login": USER, "cursor": cursor})["user"]["repositories"]
        repos += page["nodes"]
        if not page["pageInfo"]["hasNextPage"]:
            break
        cursor = page["pageInfo"]["endCursor"]

    commits = 0
    for year in user["contributionsCollection"]["contributionYears"]:
        cc = graphql("""
            query($login: String!, $from: DateTime!, $to: DateTime!) {
              user(login: $login) {
                contributionsCollection(from: $from, to: $to) {
                  totalCommitContributions restrictedContributionsCount
                }
              }
            }""", {"login": USER, "from": f"{year}-01-01T00:00:00Z", "to": f"{year}-12-31T23:59:59Z"}
        )["user"]["contributionsCollection"]
        commits += cc["totalCommitContributions"]

    added, deleted = lines_of_code([r["nameWithOwner"] for r in repos if not r["isFork"] and not r["isEmpty"]])

    return dict(
        avatar=user["avatarUrl"],
        repos=len(repos),
        contributed=user["repositoriesContributedTo"]["totalCount"],
        stars=sum(r["stargazerCount"] for r in repos),
        followers=user["followers"]["totalCount"],
        commits=commits,
        added=added,
        deleted=deleted,
    )


def lines_of_code(repo_names: list[str]) -> tuple[int, int]:
    """Sum additions/deletions by USER across their repos. Falls back to cached
    numbers for any repo whose stats GitHub is still computing (HTTP 202)."""
    cache = {}
    if os.path.exists(CACHE_FILE):
        with open(CACHE_FILE) as f:
            cache = json.load(f)

    pending = list(repo_names)
    for attempt in range(6):
        still_pending = []
        for name in pending:
            r = requests.get(f"https://api.github.com/repos/{name}/stats/contributors", headers=HEADERS, timeout=30)
            if r.status_code == 202:
                still_pending.append(name)
                continue
            if r.status_code != 200 or not r.text.strip():
                cache[name] = cache.get(name, [0, 0]) if r.status_code != 204 else [0, 0]
                continue
            a = d = 0
            for contributor in r.json() or []:
                if (contributor.get("author") or {}).get("login", "").lower() == USER.lower():
                    a = sum(w["a"] for w in contributor["weeks"])
                    d = sum(w["d"] for w in contributor["weeks"])
            cache[name] = [a, d]
        pending = still_pending
        if not pending:
            break
        time.sleep(5 * (attempt + 1))

    cache = {k: v for k, v in cache.items() if k in repo_names}
    os.makedirs(os.path.dirname(CACHE_FILE), exist_ok=True)
    with open(CACHE_FILE, "w") as f:
        json.dump(cache, f, indent=1, sort_keys=True)

    return sum(v[0] for v in cache.values()), sum(v[1] for v in cache.values())


# ----------------------------------------------------------------------------
# ASCII art from avatar
# ----------------------------------------------------------------------------
def avatar_key(url: str) -> str:
    """Stable identifier for a GitHub avatar URL."""
    qs = parse_qs(urlparse(url).query)
    if "u" in qs and qs["u"]:
        return qs["u"][0]
    return url.split("?")[0]


def cutout_ascii(img: Image.Image, theme: str) -> list[str]:
    """Render a transparent-background portrait cutout into crisp ASCII with
    empty space around the silhouette and clear facial features."""
    rgba = img.convert("RGBA")
    alpha = rgba.getchannel("A")
    gray = rgba.convert("L")

    # Head + collar + upper shoulders crop centered horizontally on the face
    w, h = rgba.size
    head_box = alpha.crop((0, 0, w, int(h * 0.45))).point(lambda v: 255 if v > 120 else 0).getbbox()
    full_box = alpha.point(lambda v: 255 if v > 100 else 0).getbbox()
    if head_box and full_box:
        cx = (head_box[0] + head_box[2]) // 2
        half_w = int(w * 0.39)
        x0 = max(0, cx - half_w)
        x1 = min(w, cx + half_w)
        y0 = max(0, head_box[1] - 4)
        y1 = min(h, int(full_box[1] + (full_box[3] - full_box[1]) * 0.78))
        gray = gray.crop((x0, y0, x1, y1))
        alpha = alpha.crop((x0, y0, x1, y1))
    elif full_box:
        y0 = max(0, full_box[1] - 4)
        y1 = min(h, int(full_box[1] + (full_box[3] - full_box[1]) * 0.78))
        gray = gray.crop((max(0, full_box[0] - 4), y0, min(w, full_box[2] + 4), y1))
        alpha = alpha.crop((max(0, full_box[0] - 4), y0, min(w, full_box[2] + 4), y1))

    # Crisp edge boost for eyes, brows, nose, lips, beard, and collar
    gray = gray.filter(ImageFilter.UnsharpMask(radius=1.5, percent=155, threshold=2))
    gray = ImageEnhance.Contrast(gray).enhance(1.22)

    cw, ch = gray.size
    cols = PORTRAIT_COLS
    # Match actual monospace cell aspect ratio: (0.55 * font_px) / line_h ~= 0.434
    cell_aspect = (0.55 * PORTRAIT_FONT_PX) / PORTRAIT_LINE_H
    rows_n = max(1, round(cols * ch / cw * cell_aspect))
    sg = gray.resize((cols, rows_n), Image.LANCZOS)
    sa = alpha.resize((cols, rows_n), Image.LANCZOS)

    px_g, px_a = sg.load(), sa.load()
    fg_vals = sorted(px_g[x, y] for y in range(rows_n) for x in range(cols) if px_a[x, y] > 125)
    if fg_vals:
        lo = fg_vals[int(len(fg_vals) * 0.03)]
        hi = fg_vals[min(len(fg_vals) - 1, int(len(fg_vals) * 0.98))]
    else:
        lo, hi = 0, 255
    span = max(hi - lo, 1)
    gamma = 0.88 if theme == "dark" else 1.05
    floor = 0.10 if theme == "dark" else 0.08

    rows = []
    for y in range(rows_n):
        chars = []
        for x in range(cols):
            if px_a[x, y] < 115:
                chars.append(" ")
                continue
            v = min(1.0, max(0.0, (px_g[x, y] - lo) / span)) ** gamma
            if theme == "light":
                v = 1.0 - v
            v = floor + v * (1.0 - floor)
            idx = min(int(v * len(PORTRAIT_RAMP)), len(PORTRAIT_RAMP) - 1)
            chars.append(PORTRAIT_RAMP[idx])
        rows.append("".join(chars).rstrip())
    return rows


def ascii_art(avatar_url: str, theme: str = "dark") -> tuple[list[str], float, float]:
    """Return (rows, font_px, line_h). Uses the saved transparent cutout when
    the avatar matches cache/avatar.txt so the portrait has zero background."""
    if os.path.exists(AVATAR_CUTOUT) and os.path.exists(AVATAR_META):
        with open(AVATAR_META, encoding="utf-8") as f:
            saved_key = f.read().strip()
        if saved_key and saved_key == avatar_key(avatar_url):
            with Image.open(AVATAR_CUTOUT) as cutout:
                return cutout_ascii(cutout, theme), PORTRAIT_FONT_PX, PORTRAIT_LINE_H

    img = Image.open(io.BytesIO(requests.get(avatar_url, timeout=30).content)).convert("L")
    w, h = img.size
    corners = [img.getpixel(p) for p in ((0, 0), (w - 1, 0), (0, h - 1), (w - 1, h - 1))]
    is_flat_bg = (max(corners) - min(corners)) <= 15
    if is_flat_bg:
        bg = sum(sorted(corners)[1:3]) / 2
        src = img.point(lambda v: min(255, int(abs(v - bg) * 2)))
        box = src.point(lambda v: 255 if v > 40 else 0).getbbox()
        if box:
            pad = 4
            box = (max(box[0] - pad, 0), max(box[1] - pad, 0), min(box[2] + pad, w), min(box[3] + pad, h))
            src = src.crop(box)
        src = ImageOps.autocontrast(src, cutoff=1)
    else:
        src = ImageOps.autocontrast(img, cutoff=2)
        src = ImageEnhance.Contrast(src).enhance(1.15)
        if theme == "light":
            src = ImageOps.invert(src)
    cw, ch = src.size
    cols = ART_COLS
    rows_n = min(ART_ROWS, max(1, round(cols * ch / cw * 0.5)))
    if rows_n == ART_ROWS:
        cols = min(ART_COLS, round(rows_n * cw / ch * 2))
    small = src.resize((cols, rows_n), Image.LANCZOS)
    px = small.load()
    lpad = " " * ((ART_COLS - cols) // 2)
    rows = []
    for y in range(rows_n):
        row = "".join(RAMP[min(int(px[x, y] / 256 * len(RAMP)), len(RAMP) - 1)] for x in range(cols))
        rows.append((lpad + row).rstrip())
    return rows, 16, LINE_H


# ----------------------------------------------------------------------------
# SVG
# ----------------------------------------------------------------------------
def dotted(key: str, value: str, width: int) -> str:
    """'Key: ....... value' padded to exactly `width` characters."""
    n = max(width - len(key) - len(value) - 4, 1)
    return (f'<tspan class="key">{escape(key)}</tspan>:<tspan class="cc"> {"." * n} </tspan>'
            f'<tspan class="value">{escape(value)}</tspan>')


def section(title: str) -> str:
    rule = "—" * max(WIDTH_CHARS - len(title) - 3, 1)
    return f'<tspan class="cc">—</tspan> <tspan class="header">{escape(title)}</tspan> <tspan class="cc">{rule}</tspan>'


def fmt(n: int) -> str:
    return f"{n:,}"


def build_lines(s: dict, today: date) -> list[str]:
    rule = "—" * (WIDTH_CHARS - len(HEADER) - 1)
    lines = [f'<tspan class="header">{HEADER}</tspan> <tspan class="cc">{rule}</tspan>', ""]
    for item in ABOUT:
        if item is None:
            lines.append("")
            continue
        key, value = item
        lines.append(dotted(key, uptime(today) if key == "Uptime" else value, WIDTH_CHARS))
    lines += ["", section("Contact")]
    lines += [dotted(k, v, WIDTH_CHARS) for k, v in CONTACT]
    lines += ["", section("GitHub Stats")]
    half_l, half_r = 32, WIDTH_CHARS - 32 - 3
    sep = '<tspan class="cc"> | </tspan>'
    lines.append(dotted("Repos", f"{fmt(s['repos'])} {{Contributed: {fmt(s['contributed'])}}}", half_l)
                 + sep + dotted("Stars", fmt(s["stars"]), half_r))
    lines.append(dotted("Commits", fmt(s["commits"]), half_l)
                 + sep + dotted("Followers", fmt(s["followers"]), half_r))
    lines.append(f'<tspan class="key">Lines of Code</tspan>: <tspan class="value">{fmt(s["added"] - s["deleted"])}</tspan>'
                 f' <tspan class="cc">(</tspan> <tspan class="add">{fmt(s["added"])}++</tspan><tspan class="cc">,</tspan>'
                 f' <tspan class="del">{fmt(s["deleted"])}--</tspan> <tspan class="cc">)</tspan>')
    return lines


def render(theme: str, lines: list[str], art: list[str], art_font_px: float, art_line_h: float) -> str:
    c = THEMES[theme]
    text_top = (SVG_H - len(lines) * LINE_H) // 2 + 14
    art_h = len(art) * art_line_h
    art_top = (SVG_H - art_h) / 2 + art_font_px * 0.8
    max_cols = max((len(r) for r in art), default=0)
    art_x = int(round((TEXT_X - max_cols * 0.55 * art_font_px) / 2)) if art_font_px < 16 else ART_X
    art_x = max(15, art_x)
    out = [
        f'<svg xmlns="http://www.w3.org/2000/svg" font-family="Consolas,\'Courier New\',monospace" '
        f'width="{SVG_W}px" height="{SVG_H}px" font-size="16px">',
        "<style>",
        f".key{{fill:{c['key']}}} .value{{fill:{c['text']}}} .cc{{fill:{c['cc']}}} .header{{fill:{c['value']}}}",
        f".add{{fill:{c['add']}}} .del{{fill:{c['dele']}}} .art{{fill:{c['art']};font-size:{art_font_px:g}px}}",
        "text,tspan{white-space:pre}",
        "</style>",
        f'<rect width="{SVG_W - 2}px" height="{SVG_H - 2}px" x="1" y="1" fill="{c["bg"]}" '
        f'stroke="{c["border"]}" stroke-width="1" rx="15"/>',
        f'<text x="{art_x}" y="{art_top:.1f}" class="art">',
    ]
    for i, row in enumerate(art):
        out.append(f'<tspan x="{art_x}" y="{art_top + i * art_line_h:.1f}">{escape(row)}</tspan>')
    out.append("</text>")
    out.append(f'<text x="{TEXT_X}" y="{text_top}" fill="{c["text"]}">')
    for i, line in enumerate(lines):
        if line:
            out.append(f'<tspan x="{TEXT_X}" y="{text_top + i * LINE_H}">{line}</tspan>')
    out.append("</text>")
    out.append("</svg>")
    return "\n".join(out) + "\n"


def main():
    today = datetime.now(IST).date()
    stats = fetch_stats()
    lines = build_lines(stats, today)
    for theme in ("dark", "light"):
        art, art_font_px, art_line_h = ascii_art(stats["avatar"], theme=theme)
        svg = render(theme, lines, art, art_font_px, art_line_h)
        with open(os.path.join(ROOT, f"{theme}_mode.svg"), "w", encoding="utf-8") as f:
            f.write(svg)
    print(f"Updated for {today}: {uptime(today)}")
    print(json.dumps({k: v for k, v in stats.items() if k != "avatar"}, indent=1))


if __name__ == "__main__":
    main()
