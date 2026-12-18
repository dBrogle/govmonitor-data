"""Which sitting House members are not coming back after the November 2026 election.

Writes pipeline/output/m1_outcomes/house_2026.json, which the web app seeds and shows as a
"term ends" note on each departing member.

Two independent sources must agree before a member is listed:

  1. Wikipedia's 2026 House elections article, read as raw wikitext. Its state tables give
     one status line per incumbent ("Incumbent lost re-election.", "Incumbent retired to run
     for U.S. Senate.", ...). This is where the REASON comes from.
  2. The Clerk of the House's unofficial list of members of the next Congress (a PDF). A
     departing member must be absent from it; a returning one must be on it.

A member the sources disagree on is left out and printed, never guessed. Members who were
re-elected get no entry at all: the file only makes claims about people who are leaving.

It does not say whether someone who left to run for another office won that race.

    python data/scripts/build_election_outcomes.py [--dry-run]
"""

import argparse
import collections
import json
import re
import sys
import unicodedata
import urllib.request
import zlib
from datetime import date
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent.parent
OUT = REPO / "data" / "pipeline" / "output" / "m1_outcomes" / "house_2026.json"

ELECTION_DATE = "2026-11-03"
NEXT_CONGRESS = 120
WIKI_PAGE = "https://en.wikipedia.org/wiki/2026_United_States_House_of_Representatives_elections"
WIKI_RAW = "https://en.wikipedia.org/w/index.php?title=2026_United_States_House_of_Representatives_elections&action=raw"
CLERK_PDF = f"https://clerk.house.gov/member_info/UOLM-{NEXT_CONGRESS}.pdf"
LEGISLATORS = "https://unitedstates.github.io/congress-legislators/legislators-current.json"

STATES = {
    "ALABAMA": "AL", "ALASKA": "AK", "ARIZONA": "AZ", "ARKANSAS": "AR", "CALIFORNIA": "CA",
    "COLORADO": "CO", "CONNECTICUT": "CT", "DELAWARE": "DE", "FLORIDA": "FL", "GEORGIA": "GA",
    "HAWAII": "HI", "IDAHO": "ID", "ILLINOIS": "IL", "INDIANA": "IN", "IOWA": "IA", "KANSAS": "KS",
    "KENTUCKY": "KY", "LOUISIANA": "LA", "MAINE": "ME", "MARYLAND": "MD", "MASSACHUSETTS": "MA",
    "MICHIGAN": "MI", "MINNESOTA": "MN", "MISSISSIPPI": "MS", "MISSOURI": "MO", "MONTANA": "MT",
    "NEBRASKA": "NE", "NEVADA": "NV", "NEW HAMPSHIRE": "NH", "NEW JERSEY": "NJ", "NEW MEXICO": "NM",
    "NEW YORK": "NY", "NORTH CAROLINA": "NC", "NORTH DAKOTA": "ND", "OHIO": "OH", "OKLAHOMA": "OK",
    "OREGON": "OR", "PENNSYLVANIA": "PA", "RHODE ISLAND": "RI", "SOUTH CAROLINA": "SC",
    "SOUTH DAKOTA": "SD", "TENNESSEE": "TN", "TEXAS": "TX", "UTAH": "UT", "VERMONT": "VT",
    "VIRGINIA": "VA", "WASHINGTON": "WA", "WEST VIRGINIA": "WV", "WISCONSIN": "WI", "WYOMING": "WY",
}


def _get(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "roster-check/1.0"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return r.read()


def norm(s: str) -> str:
    """Letters only, accents folded to their base letter."""
    s = s.replace("&nbsp;", " ")
    return re.sub(r"[^a-z]", "", unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode().lower())


def bare(s: str) -> str:
    """Letters only, accented letters dropped: how the PDF text comes out."""
    return re.sub(r"[^a-z]", "", s.lower().encode("ascii", "ignore").decode())


# ── Source 1: Wikipedia state tables ─────────────────────────────────────────

def _clean(s: str) -> str:
    s = re.sub(r"<ref[^>]*/>", "", s)
    s = re.sub(r"<ref[^>]*>.*?</ref>", "", s, flags=re.S)
    s = re.sub(r"\{\{efn[^}]*\}\}", "", s)
    s = re.sub(r"\[\[(?:[^|\]]*\|)?([^\]]*)\]\]", r"\1", s)
    s = re.sub(r"'''?", "", s)
    s = re.sub(r"<br\s*/?>", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def parse_wiki(wikitext: str) -> list[dict]:
    """One row per incumbent: state, the district they ran in, and the status line."""
    lines = wikitext.split("\n")
    start = next(i for i, l in enumerate(lines) if l.strip() == "==Alabama==")
    end = next(i for i, l in enumerate(lines) if l.strip() == "==Non-voting delegates==")
    rows, current = [], None
    for chunk in re.split(r"\n\|-\s*\n", "\n".join(lines[start:end])):
        m = re.search(r'^!\s*(?:rowspan="?\d+"?\s*\|)?\s*\{\{ushr\|([^|]+)\|([^|]+)\|[^}]*\}\}', chunk, flags=re.M)
        cells = chunk
        if m:
            current = (m.group(1), m.group(2))
            cells = chunk[m.end():]
        if current is None:
            continue
        # A district shared by two incumbents continues in the next chunk, with no header.
        head = cells.split("{{plainlist}}")[0]
        status = re.search(r"\|\s*(Incumbent[^\n]*)", head)
        if not status:
            continue
        before = head[:status.start()]
        names = [" ".join(p for p in pair if p).strip()
                 for pair in re.findall(r"\{\{sortname\|([^|}]*)\|([^|}]*)", before)]
        if not names:
            names = [n.split("|")[-1] for n in re.findall(r"^\|\s*\[\[([^\]]+)\]\]", before, flags=re.M)][:1]
        if not names:
            continue
        rows.append({"state": current[0], "district": current[1], "incumbent": names[0],
                     "status": _clean(status.group(1))})
    return rows


def classify(status: str) -> dict | None:
    """Turn a status line into a category. None means 're-elected' or 'not understood'."""
    if status.startswith("Incumbent lost re-election"):
        return {"category": "lost_general"}
    if status.startswith("Incumbent lost renomination") or "primary, which he already lost" in status \
            or "primary, which she already lost" in status:
        return {"category": "lost_primary"}
    m = re.match(r"Incumbent retired to run for ([^.]+?)\.", status)
    if m:
        return {"category": "other_office", "sought_office": m.group(1).strip()}
    if status.startswith("Incumbent retired."):
        return {"category": "retired"}
    if status.startswith("Incumbent renominated but withdrew"):
        return {"category": "withdrew"}
    return None


# ── Source 2: the Clerk's list ───────────────────────────────────────────────

def pdf_text(data: bytes) -> str:
    """Text of a simple PDF: inflate each content stream and read its show-text operators."""
    out = []
    for m in re.finditer(rb"stream\r?\n(.*?)\r?\nendstream", data, re.S):
        try:
            s = zlib.decompress(m.group(1))
        except zlib.error:
            continue
        if b"BT" not in s:
            continue
        for op in re.finditer(rb"\[(.*?)\]\s*TJ|\((.*?)(?<!\\)\)\s*Tj|(T\*|Td|TD|Tm|ET)", s, re.S):
            if op.group(1) is not None:
                out.append(b"".join(re.findall(rb"\((.*?)(?<!\\)\)", op.group(1), re.S)).decode("latin-1"))
            elif op.group(2) is not None:
                out.append(op.group(2).decode("latin-1"))
            else:
                out.append("\n")
    return "".join(out)


def parse_clerk(text: str) -> tuple[dict[str, list[str]], str]:
    """state → member names on the Clerk's list, plus the list's own headline line."""
    text = re.sub(r"\\(\d{3})", "", text).replace("\\(", "(").replace("\\)", ")")
    lines = [l.strip() for l in text.split("\n") if l.strip()]
    headline = " ".join(l for l in lines[:20] if "Democrats" in l or "Republicans" in l or "total" in l)
    by_state: dict[str, list[str]] = collections.defaultdict(list)
    state = None
    for l in lines:
        key = re.sub(r"\W*CONTINUED", "", l.upper()).strip()
        if key in STATES:
            state = STATES[key]
        elif state and "...." in l:
            by_state[state].append(re.sub(r"\.{3,}.*", "", l).strip())
    return by_state, headline


# ── Join ─────────────────────────────────────────────────────────────────────

def build(legislators: list[dict], wiki_rows: list[dict], clerk: dict[str, list[str]]) -> tuple[list[dict], list[str]]:
    by_state = collections.defaultdict(list)
    for r in wiki_rows:
        by_state[r["state"]].append(r)

    departing, problems = [], []
    for leg in legislators:
        term = leg["terms"][-1]
        if term["type"] != "rep" or term["state"] not in STATES.values():
            continue
        nm, st = leg["name"], term["state"]
        display = nm.get("official_full") or f"{nm['first']} {nm['last']}"
        seat = f"{st}-{term['district']}"
        firsts = {norm(x)[:3] for x in (nm["first"], nm.get("nickname"), nm.get("middle"), display.split()[0]) if x}

        def first_ok(full: str) -> bool:
            return any(full.startswith(f) for f in firsts)

        # Surname first; the given name settles two members (or relatives) who share one.
        on_list = [n for n in clerk[st] if norm(nm["last"]) in bare(n) or bare(nm["last"]) in bare(n)]
        on_list = [n for n in on_list if first_ok(bare(n))]
        rows = [r for r in by_state[st] if norm(nm["last"]) in norm(r["incumbent"])]
        if len(rows) > 1:
            rows = [r for r in rows if first_ok(norm(r["incumbent"]))]

        if len(rows) != 1:
            # Not an incumbent in the election tables (e.g. seated by a later special election).
            if not on_list:
                problems.append(f"{seat} {display}: no election row and not on the Clerk's list")
            continue
        status = rows[0]["status"]
        outcome = classify(status)
        if outcome is None:
            if not status.startswith("Incumbent re-elected"):
                problems.append(f"{seat} {display}: status not understood: {status!r}")
            elif not on_list:
                problems.append(f"{seat} {display}: re-elected per Wikipedia but not found on the Clerk's list")
            continue
        if on_list:
            problems.append(f"{seat} {display}: {status!r} per Wikipedia but on the Clerk's list as {on_list}")
            continue

        entry = {"bioguide_id": leg["id"]["bioguide"], "name": display, "state": st,
                 "district": term["district"], "term_ends": term["end"], **outcome}
        ran_in = 0 if rows[0]["district"] == "AL" else int(rows[0]["district"])
        if ran_in != term["district"] and outcome["category"] in {"lost_general", "lost_primary"}:
            entry["ran_in_district"] = ran_in  # redrawn map: they ran for a differently numbered seat
        departing.append(entry)
    departing.sort(key=lambda e: (e["state"], e["district"]))
    return departing, problems


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    wiki_rows = parse_wiki(_get(WIKI_RAW).decode("utf-8"))
    clerk, headline = parse_clerk(pdf_text(_get(CLERK_PDF)))
    legislators = json.loads(_get(LEGISLATORS))
    on_clerk = sum(len(v) for v in clerk.values())
    print(f"  Wikipedia: {len(wiki_rows)} incumbent rows · Clerk: {on_clerk} names read ({headline})")
    if len(wiki_rows) < 400 or on_clerk < 400:
        sys.exit("[error] a source parsed far too few rows; its format probably changed")

    departing, problems = build(legislators, wiki_rows, clerk)
    counts = collections.Counter(e["category"] for e in departing)
    print(f"  {len(departing)} departing: " + ", ".join(f"{k} {v}" for k, v in sorted(counts.items())))
    for p in problems:
        print(f"  [check] {p}")

    payload = {
        "election_date": ELECTION_DATE,
        "as_of": date.today().isoformat(),
        "sources": [
            {"name": "Wikipedia, 2026 United States House of Representatives elections", "url": WIKI_PAGE},
            {"name": f"Clerk of the House, unofficial list of members of the {NEXT_CONGRESS}th Congress", "url": CLERK_PDF},
        ],
        "members": departing,
    }
    if args.dry_run:
        print("  [dry-run] not writing.")
        return
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n")
    print(f"  wrote {OUT.relative_to(REPO)}")


if __name__ == "__main__":
    main()
