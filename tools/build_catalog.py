#!/usr/bin/env python3
"""Builds catalog/ for the app.

Step 1 (if tools/sources.json is missing, or with --discover): ask oldtime.radio which
archive.org items back each show, and which stations each show belongs to. Discovery
only ever adds to an existing sources.json, so hand edits to it survive.
Step 2: read the full file list for each item from archive.org and write
  catalog/index.json      stations + shows (small, loaded at startup)
  catalog/<show-id>.json  [[title, "item/file.mp3", seconds], ...]  (loaded on demand)

A show that can't be fetched keeps its entry and episode file from the previous run.

Run from the project root:  python3 tools/build_catalog.py [--discover] [show-id ...]
With show ids, only those shows are discovered and rebuilt.
"""
import html, json, os, re, sys, time, urllib.parse, urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SOURCES = os.path.join(ROOT, "tools", "sources.json")
OUT = os.path.join(ROOT, "catalog")
SITE = "https://oldtime.radio"
UA = {"User-Agent": "otr-lite-catalog-builder/1.0 (personal use)"}
SAMPLE_STEP = 8    # discovery looks up at least every 8th episode a schedule doesn't show


def get(url, retries=3, parse=json.load):
    for i in range(retries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=40) as r:
                return parse(r)
        except Exception as e:
            if i == retries - 1:
                raise
            time.sleep(1.5 * (i + 1))


def get_page(path):
    page = get(SITE + path, parse=lambda r: r.read().decode("utf-8"))
    time.sleep(0.35)
    return page


def item_of(url):
    """archive.org item of an episode URL. A few are mirrored under oldtime.radio/audio/<item>/."""
    m = re.match(r"https?://(?:archive\.org/download|oldtime\.radio/audio)/([^/]+)/", url)
    if not m:
        raise RuntimeError(f"unexpected episode URL {url}")
    return urllib.parse.unquote(m.group(1))


def find_items(show):
    """-> the archive.org items oldtime.radio uses for a show.

    A channel schedule covers at most 24 hours from "now", so for a longer show it only
    reveals some of the items. The rest are found from the site's episode pages: sample
    the show's episode list, and bisect wherever neighbouring samples differ in item.
    """
    code = get(f"{SITE}/api/channel/generate/{show['index']}")
    time.sleep(0.25)
    sched = get(f"{SITE}/api/channel/{code}?length=86400")
    time.sleep(0.25)
    scheduled = {e["id"]: item_of(e["url"]) for e in sched["list"]}
    items = list(dict.fromkeys(scheduled.values()))
    if not show.get("hasSummaries"):       # no episode pages to sample
        return items
    ids = [html.unescape(i) for i in re.findall(r'href="/episode/([^"]+)"', get_page(f"/episodes/{show['id']}"))]
    if not ids:
        raise RuntimeError("no episode list")
    found = {n: scheduled[i] for n, i in enumerate(ids) if i in scheduled}

    def look_up(n):
        page = get_page("/episode/" + urllib.parse.quote(ids[n]))
        m = re.search(r'<audio[^>]*\ssrc="([^"]+)"', page)
        if not m:
            raise RuntimeError(f"no audio on the page for {ids[n]}")
        found[n] = item_of(html.unescape(m.group(1)))

    last = -SAMPLE_STEP
    for n in range(len(ids)):
        if n in found:
            last = n
        elif n - last >= SAMPLE_STEP or n in (0, len(ids) - 1):
            look_up(n)
            last = n
    while True:
        at = sorted(found)
        gaps = [(a + b) // 2 for a, b in zip(at, at[1:]) if b - a > 1 and found[a] != found[b]]
        if not gaps:
            break
        for n in gaps:
            look_up(n)
    return list(dict.fromkeys(items + [found[n] for n in sorted(found)]))


def discover(src, only):
    """Adds shows and items that oldtime.radio has and src doesn't. Never removes or rewrites."""
    shows = sorted((s for s in get(f"{SITE}/api/shows") if not s["isCommercial"]), key=lambda s: s["index"])
    fresh = not src["shows"]
    known = {s["id"]: s for s in src["shows"]}
    for s in shows:
        if only and s["id"] not in only:
            continue
        try:
            items = find_items(s)
        except Exception as e:
            if fresh:                      # don't write a sources.json with shows missing
                raise
            print(f"  ! {s['id']}: discovery failed: {e}", file=sys.stderr)
            continue
        entry = known.get(s["id"])
        if entry is None:
            entry = {"id": s["id"], "name": s["name"], "expected": s["episodeCount"],
                     "channels": s["channels"], "items": []}
            src["shows"].append(entry)
        new = [i for i in items if i not in entry["items"]]
        entry["items"] += new
        entry["expected"] = s["episodeCount"]
        if new:
            print(f"  discovered {s['id']}: added {new}", file=sys.stderr)
    if not src["stations"]:
        src["stations"] = get(f"{SITE}/api/channels")
    with open(SOURCES, "w") as f:
        json.dump(src, f, indent=1)


def norm(t):
    return re.sub(r"[^a-z0-9]+", " ", t.lower()).strip()


def parse_title(raw, show_name, fname):
    """-> (episode title, year or 0). Best effort: archive titles are wildly inconsistent."""
    t = (raw or "").strip() or re.sub(r"\.mp3$", "", fname, flags=re.I)
    t = t.replace("_", " ")
    year = 0
    m = re.search(r"\b(19[2-7]\d)[-./ ](?:\d\d|xx)[-./ ](?:\d\d|xx)\b", t, re.I)
    if m:
        year = int(m.group(1)); t = t.replace(m.group(0), " ")
    else:
        m = re.search(r"\b(\d\d)[-./](\d\d|xx)[-./](\d\d|xx)\b", t, re.I)
        if m and 20 <= int(m.group(1)) <= 99:
            year = 1900 + int(m.group(1)); t = t.replace(m.group(0), " ")
        else:
            m = re.search(r"(?<!\d)(\d\d)(0[1-9]|1[0-2])(0[1-9]|[12]\d|3[01])(?!\d)", t)
            if m and 20 <= int(m.group(1)) <= 99:
                year = 1900 + int(m.group(1)); t = t.replace(m.group(0), " ")
            else:
                m = re.search(r"\b(19[2-7]\d)\b", t)
                if m:
                    year = int(m.group(1)); t = t.replace(m.group(0), " ")
    t = re.sub(r"(?<!\d)(\d\d)-(\d\d)-(\d\d)(?!\d)", lambda m: " ", t) if not year else t
    t = re.sub(r"\(\s*(?:ep\.?\s*)?\d{1,4}\s*\)", " ", t)          # (001)
    t = re.sub(r"(?<!\w)[A-Za-z&']{0,12}\s?#\d{1,4}\b", " ", t)           # "FKB #152"
    t = re.sub(r"^\W*(?:ep(?:isode)?\.?\s*)?#?\d{1,4}\b(?=\W)", " ", t, flags=re.I)  # leading number
    words = norm(show_name).split()
    low = t.lower()
    for k in range(len(words), 0, -1):
        rx = r"\W*" + r"\W*".join(map(re.escape, words[:k])) + r"(?![a-z])"
        m = re.match(rx, low)
        if m and (k == len(words) or k >= 2):
            t = t[m.end():]; break
    # leading initials such as "FKB", "JB", "O&H", "DF"
    initials = "".join(w[0] for w in words)
    initials_no_the = "".join(w[0] for w in words if w != "the")
    m = re.match(r"\W*([A-Z][A-Z&']{1,4})(?=[\s\d#]|[A-Z][a-z])", t)
    if m:
        tok = re.sub(r"[^a-z]", "", m.group(1).lower())
        def subseq(a, b):
            it = iter(b)
            return all(c in it for c in a)
        if tok and (subseq(tok, initials) or subseq(tok, initials_no_the)):
            t = t[m.end():]
    t = re.sub(r"^\W*(?:ep(?:isode)?\.?\s*)?#?\d{1,4}\b(?=\W|[A-Z])", " ", t, flags=re.I)
    t = re.sub(r"\.mp3$", "", t, flags=re.I)
    t = re.sub(r"\b(?:ep(?:isode)?\.?\s*)?#?\d{1,4}\b(?=\s*[-:.]\s)", " ", t, count=1, flags=re.I)
    t = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", t)                       # RunTogetherWords
    t = re.sub(r"\s+", " ", t)
    t = re.sub(r"^[\s\-–:.,]+|[\s\-–:.,]+$", "", t)
    if not t or not re.search(r"[A-Za-z]", t):
        t = "Untitled episode"
    if t.islower():
        t = t.title()
    return t, year


def seconds(v):
    if v is None:
        return 0
    try:
        return int(float(v))
    except ValueError:
        parts = [float(p) for p in v.split(":")]
        sec = 0
        for p in parts:
            sec = sec * 60 + p
        return int(sec)


def episodes_for(show):
    eps, seen, files = [], set(), []
    exclude = set(show.get("exclude", []))  # hand-picked "item/file.mp3" repeats to leave out
    earlier = set()                        # checksums of files taken from previous items
    for item in show["items"]:
        meta = get(f"https://archive.org/metadata/{item}")
        time.sleep(0.3)
        if not meta.get("files"):          # archive.org answers {} for an item it can't serve
            raise RuntimeError(f"no file list for {item}")
        sums = set()
        mp3s = [f for f in meta["files"] if "MP3" in f.get("format", "").upper()
                and f["name"].lower().endswith(".mp3") and "/" not in f["name"]]
        names = {f["name"] for f in mp3s}
        for f in mp3s:
            if f.get("md5") in earlier or f"{item}/{f['name']}" in exclude:   # repeats
                continue
            if f.get("md5"):
                sums.add(f["md5"])
            # archive.org's own re-encode of an MP3 in the same item, e.g. name_64kb.mp3
            if f.get("source") == "derivative" and f.get("original") in names:
                continue
            files.append((item, f))
        earlier |= sums
    durs = sorted(seconds(f.get("length")) for _, f in files if seconds(f.get("length")))
    floor = min(240, 0.25 * durs[len(durs) // 2]) if durs else 0   # skip teasers/bumpers, keep genuinely short shows
    if True:
        for item, f in files:
            name = f["name"]
            dur = seconds(f.get("length"))
            if 0 < dur < floor:
                continue
            title, year = parse_title(f.get("title"), show["name"], name)
            key = f"{item}/{name}"
            if key in seen:
                continue
            seen.add(key)
            eps.append([title, key, dur, year])
    eps.sort(key=lambda e: (e[3], e[1]))
    return eps


def main():
    args = sys.argv[1:]
    only = {a for a in args if not a.startswith("-")}
    unknown = [a for a in args if a.startswith("-") and a != "--discover"]
    if unknown:
        sys.exit(f"unknown option: {' '.join(unknown)}")
    have_sources = os.path.exists(SOURCES)
    src = json.load(open(SOURCES)) if have_sources else {"shows": [], "stations": []}
    if "--discover" in args or not have_sources:
        discover(src, only if have_sources else set())
    missing = only - {s["id"] for s in src["shows"]}
    if missing:
        sys.exit(f"unknown show: {' '.join(sorted(missing))}")
    os.makedirs(OUT, exist_ok=True)
    index_path = os.path.join(OUT, "index.json")
    previous = {s["id"]: s for s in json.load(open(index_path))["shows"]} if os.path.exists(index_path) else {}
    index = {"stations": [], "shows": []}
    kept = []
    for st in src["stations"]:
        index["stations"].append({"id": st, "shows": [s["id"] for s in src["shows"] if st in s["channels"]]})
    for show in src["shows"]:
        path = os.path.join(OUT, show["id"] + ".json")
        if only and show["id"] not in only:
            if show["id"] in previous:
                index["shows"].append(previous[show["id"]])
            continue
        try:
            eps = episodes_for(show)
            if not eps:
                raise RuntimeError("no episodes")
        except Exception as e:
            old = previous.get(show["id"])
            if old and os.path.exists(path):
                index["shows"].append(old)
                kept.append(show["id"])
                print(f"  ! {show['id']}: {e} (kept the previous {old['n']} episodes)", file=sys.stderr)
            else:
                print(f"  ! {show['id']}: {e} (left out)", file=sys.stderr)
            continue
        json.dump(eps, open(path, "w"), separators=(",", ":"))
        index["shows"].append({"id": show["id"], "name": show["name"], "n": len(eps)})
        print(f"  {show['id']}: {len(eps)} episodes (site lists {show['expected']})", file=sys.stderr)
    keep = {s["id"] for s in index["shows"]}
    for st in index["stations"]:
        st["shows"] = [s for s in st["shows"] if s in keep]
    json.dump(index, open(index_path, "w"), separators=(",", ":"))
    print(f"done: {len(index['shows'])} shows, {sum(s['n'] for s in index['shows'])} episodes", file=sys.stderr)
    if kept:
        print(f"not refreshed, previous data kept: {', '.join(kept)}", file=sys.stderr)


if __name__ == "__main__":
    main()
