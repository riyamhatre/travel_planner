"""Social import accuracy: does a post turn into the right NYC place(s)?

Runs the app's real import path (links -> captions -> LLM extraction -> Google
verification) on hand-labeled examples in evals/import_cases/cases.json, and
compares the result with the right answer. Needs real API keys (it's measuring
the LLM and Google), so it's a live-only eval.

    python -m evals.imports                     # run every case
    python -m evals.imports --case caption-katz # one case
    python -m evals.imports --rescore           # re-score the last run after fixing labels (free)
    python -m evals.imports add --type caption --input "katz's pastrami is unreal" \\
        --expect "Katz's Delicatessen @ Houston"
    python -m evals.imports add --type screenshot --file ~/Desktop/post.png --expect "Nom Wah Tea Parlor @ Doyers"
    python -m evals.imports add --type link --input https://www.tiktok.com/@x/video/123 --expect none

`--expect "Name @ address words"`: the address part is optional and must appear in
Google's address, as Google writes it ("5th Ave", not "Fifth"); use it for chains.
`--alias` adds another name for the --expect just before it ("The Met").
`--expect none` = the post names no NYC place. Adding the same post twice is skipped.

Exit codes: 0 fine, 2 below the warning thresholds (never blocks: warn-only).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import shutil
import sys
from pathlib import Path

from app.config import get_settings
from app.intake.social import import_places
from app.itinerary import same_place

ROOT = Path(__file__).parent / "import_cases"
CASES = ROOT / "cases.json"
FILES = ROOT / "files"
REPORTS = Path(__file__).parent / "reports"

# Warn when the import gets worse than this
MIN_RECALL = 0.8  # share of expected places that end up saved correctly
MAX_WRONG_SAVES = 0  # places saved that the post didn't mean: these pollute the trip


def _tokens(name: str) -> set[str]:
    """'LOS TACOS No.1' and 'Los Tacos No. 1' -> {los, tacos, no1}; plurals folded ('balls' -> 'ball')."""
    low = name.lower().replace("'", "").replace("\u2019", "").replace("&", " and ")
    low = re.sub(r"\bno\.?\s*(\d)", r"no\1", low)  # "No. 1" / "No.1" -> "no1"
    words = re.findall(r"[a-z0-9]+", low)
    return {w[:-1] if len(w) > 3 and w.endswith("s") and not w.endswith("ss") else w for w in words} - {"the"}


def _matches(name: str, exp: dict) -> bool:
    """Same place, allowing Google's extra words ('Jing Feng Fish Ball Inc.' = 'Jing Feng Fish Balls').
    Deliberately separate from the app's own name check, so a bug there still shows up here."""
    got = _tokens(name)
    for n in [exp["name"], *exp.get("aliases", [])]:
        want = _tokens(n)
        if same_place(name, n) or (want and want <= got) or (got and got <= want):
            return True
    return False


def _address_ok(exp: dict, addr: str) -> bool:
    """`address_contains` may list alternatives: "74th|Amsterdam" (e.g. two branches in one area)."""
    need = (exp.get("address_contains") or "").lower()
    return not need or any(n.strip() in (addr or "").lower() for n in need.split("|"))


def score_case(
    expected: list[dict], extracted: list[str], saved: list[tuple[str, str]], also_ok: list[dict] | None = None
) -> dict:
    """Pure scoring, unit-tested. `saved` = [(Google name, Google address)] that the user would get.
    `also_ok`: places that are fine to save but not required (a mall the stalls are in)."""
    also_ok = also_ok or []

    def saved_ok(exp: dict) -> bool:
        return any(_matches(n, exp) and _address_ok(exp, addr) for n, addr in saved)

    found = [e for e in expected if any(_matches(x, e) for x in extracted)]
    correct = [e for e in expected if saved_ok(e)]
    wrong = [n for n, _ in saved if not any(_matches(n, e) for e in [*expected, *also_ok])]
    extra = [x for x in extracted if not any(_matches(x, e) for e in [*expected, *also_ok])]
    return {
        "expected": len(expected),
        "extracted_right": len(found),
        "saved_right": len(correct),
        "wrong_saves": wrong,
        "extra_extractions": extra,  # extracted but not expected (harmless if Google then rejects them)
        "missed": [e["name"] for e in expected if e not in correct],
        "ok": len(correct) == len(expected) and not wrong,
    }


def _load() -> dict:
    return json.loads(CASES.read_text()) if CASES.exists() else {"cases": []}


async def run_case(case: dict) -> dict:
    text, images = "", []
    if case["type"] in ("caption", "link"):
        text = case["input"]
    elif case["type"] == "screenshot":
        images = [(ROOT / case["file"]).read_bytes()]
        text = case.get("caption", "")
    else:
        raise ValueError(f"unknown case type {case['type']!r}")
    extracted, verified, notices = await import_places(text, images)
    saved = [(v.candidate.name, v.candidate.address or "") for v in verified if v.verified and v.candidate]
    s = score_case(case.get("expected", []), [e.name for e in extracted], saved, case.get("also_ok"))
    s.update(
        id=case["id"],
        type=case["type"],
        notices=notices,
        extracted=[e.name for e in extracted],
        saved=[f"{n} ({a})" for n, a in saved],
        saved_raw=saved,
        known_issue=case.get("known_issue"),
    )
    if notices and case["type"] == "link":
        s["unreadable"] = True  # e.g. TikTok blocked the request: a different failure than a wrong answer
    return s


def report(all_results: list[dict]) -> tuple[str, bool]:
    """Headline numbers leave out cases marked known_issue (listed on their own below)."""
    results = [r for r in all_results if not r.get("known_issue")]
    known = [r for r in all_results if r.get("known_issue")]
    exp = sum(r["expected"] for r in results)
    right = sum(r["saved_right"] for r in results)
    extracted_right = sum(r["extracted_right"] for r in results)
    wrong = sum(len(r["wrong_saves"]) for r in results)
    none_cases = [r for r in results if r["expected"] == 0]
    recall = right / exp if exp else 1.0
    lines = [
        "# Social import eval",
        "",
        f"- cases: {len(results)} ({sum(r['ok'] for r in results)} fully right)",
        f"- **saved correctly: {right}/{exp} ({recall:.0%})**  (warn below {MIN_RECALL:.0%})",
        f"- extracted by the LLM: {extracted_right}/{exp}; lost at Google verification: {extracted_right - right}",
        f"- **wrong places saved: {wrong}**  (warn above {MAX_WRONG_SAVES})",
        f"- posts with no place handled right: {sum(r['ok'] for r in none_cases)}/{len(none_cases)}",
        f"- links that couldn't be read: {sum(1 for r in results if r.get('unreadable'))}",
        f"- known hard cases (not counted above): {len(known)}"
        + (
            f", {sum(r['ok'] for r in known)} now passing: remove their known_issue marker"
            if any(r["ok"] for r in known)
            else ""
        ),
        "",
        "| case | type | ok | saved | missed | wrong saves |",
        "|---|---|---|---|---|---|",
    ]
    by_type: dict[str, list[dict]] = {}
    for r in all_results:
        if not r.get("known_issue"):
            by_type.setdefault(r["type"], []).append(r)
        mark = "✅" if r["ok"] else "⚠️ known" if r.get("known_issue") else "❌"
        lines.append(
            f"| {r['id']} | {r['type']} | {mark} | {'; '.join(r['saved'])} | "
            f"{', '.join(r['missed'])} | {', '.join(r['wrong_saves'])} |"
        )
    lines += ["", "| type | cases | fully right |", "|---|---|---|"]
    lines += [f"| {t} | {len(rs)} | {sum(r['ok'] for r in rs)} |" for t, rs in sorted(by_type.items())]
    warn = recall < MIN_RECALL or wrong > MAX_WRONG_SAVES
    return "\n".join(lines) + "\n", warn


async def run(only: list[str] | None) -> int:
    s = get_settings()
    missing = [k.upper() for k in ("openai_api_key", "google_places_api_key") if not getattr(s, k)]
    if missing:
        print(f"Import evals call the real LLM and Google Places. Set {', '.join(missing)} in backend/.env.")
        return 1
    cases = [c for c in _load()["cases"] if not only or c["id"] in only]
    results = []
    for c in cases:
        try:
            r = await run_case(c)
        except Exception as e:
            r = {
                "id": c["id"],
                "type": c["type"],
                "expected": len(c.get("expected", [])),
                "extracted_right": 0,
                "saved_right": 0,
                "wrong_saves": [],
                "missed": [e["name"] for e in c.get("expected", [])],
                "saved": [f"crashed: {type(e).__name__}: {e}"],
                "ok": False,
            }
        label = "ok   " if r["ok"] else "KNOWN" if c.get("known_issue") else "MISS "
        print(f"{label} {r['id']:<36} saved={r['saved']} missed={r['missed']} wrong={r['wrong_saves']}")
        results.append(r)
    md, warn = report(results)
    REPORTS.mkdir(exist_ok=True)
    (REPORTS / "imports-latest.md").write_text(md)
    (REPORTS / "imports-latest.json").write_text(json.dumps(results, indent=2))
    print("\n" + md)
    print(f"Report: {REPORTS / 'imports-latest.md'}")
    return 2 if warn else 0


class _Ordered(argparse.Action):
    """Keeps --expect and --alias in the order typed, so each alias belongs to the
    --expect just before it."""

    def __call__(self, parser, namespace, value, option_string=None):
        items = getattr(namespace, "items", None) or []
        items.append((self.dest, value))
        namespace.items = items


def parse_expected(items: list[tuple[str, str]]) -> list[dict] | str:
    """[("expect", "Name @ addr"), ("alias", "Nick"), ...] -> expected list, or an error message."""
    expected: list[dict] = []
    saw_none = False
    for kind, value in items:
        if kind == "expect":
            if value.strip().lower() == "none":
                saw_none = True
                continue
            name, _, addr = (x.strip() for x in value.partition("@"))
            item: dict = {"name": name}
            if addr:
                item["address_contains"] = addr
            expected.append(item)
        else:
            if not expected:
                return f"--alias {value!r} must come after the --expect it belongs to"
            expected[-1].setdefault("aliases", []).append(value)
    if saw_none and expected:
        return "--expect none can't be combined with other --expect places"
    if not saw_none and not expected:
        return 'Say what the right answer is: --expect "Place name @ address words" (repeatable) or --expect none'
    return expected


def rescore() -> int:
    """Re-score the last run against the current labels, without calling any API (free).
    Use after fixing a label or the scoring."""
    path = REPORTS / "imports-latest.json"
    if not path.exists():
        print("No previous run to re-score. Run `python -m evals.imports` first.")
        return 1
    old = {r["id"]: r for r in json.loads(path.read_text())}
    results = []
    for c in _load()["cases"]:
        r = old.get(c["id"])
        if r is None:
            print(f"skip {c['id']}: not in the last run")
            continue
        saved = [tuple(x) for x in r.get("saved_raw") or [s.rsplit(" (", 1) for s in r["saved"] if " (" in s]]
        saved = [(n, a.removesuffix(")")) for n, a in saved]
        s = score_case(c.get("expected", []), r.get("extracted", []), saved, c.get("also_ok"))
        s.update(
            {k: r[k] for k in ("id", "type", "notices", "extracted", "saved") if k in r},
            saved_raw=saved,
            known_issue=c.get("known_issue"),
        )
        if r.get("unreadable"):
            s["unreadable"] = True
        results.append(s)
    md, warn = report(results)
    (REPORTS / "imports-latest.md").write_text(md)
    path.write_text(json.dumps(results, indent=2))
    print(md)
    return 2 if warn else 0


def add(args) -> int:
    data = _load()
    if any(c["id"] == args.id for c in data["cases"]):
        print(f"A case with id {args.id!r} already exists.")
        return 1
    if args.input and args.type != "screenshot":
        dup = next((c for c in data["cases"] if c.get("input") == args.input), None)
        if dup:
            print(f"Already added as {dup['id']}, skipping: {args.input[:60]}")
            return 0
    expected = parse_expected(getattr(args, "items", None) or [])
    if isinstance(expected, str):
        print(expected)
        return 1
    case: dict = {"id": args.id, "type": args.type}
    if args.type == "screenshot":
        if not args.file:
            print("--type screenshot needs --file")
            return 1
        FILES.mkdir(parents=True, exist_ok=True)
        dest = FILES / f"{args.id}{Path(args.file).suffix.lower()}"
        shutil.copyfile(Path(args.file).expanduser(), dest)
        case["file"] = str(dest.relative_to(ROOT))
        if args.input:
            case["caption"] = args.input
    else:
        if not args.input:
            print(f"--type {args.type} needs --input (the caption text or the link)")
            return 1
        case["input"] = args.input
    case["expected"] = expected
    if args.note:
        case["note"] = args.note
    case["source"] = args.source
    data["cases"].append(case)
    CASES.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n")

    def show(e: dict) -> str:
        return (
            e["name"]
            + (f" @ {e['address_contains']}" if "address_contains" in e else "")
            + (f" (aka {', '.join(e['aliases'])})" if e.get("aliases") else "")
        )

    print(f"Added {args.id}: " + ("; ".join(map(show, expected)) or "no place expected"))
    return 0


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd")
    ap.add_argument("--case", action="append", help="run only this case id (repeatable)")
    ap.add_argument("--rescore", action="store_true", help="re-score the last run with current labels (no API calls)")
    a = sub.add_parser("add", help="add a labeled example")
    a.add_argument("--id", help="short unique name, e.g. tiktok-katz (default: generated)")
    a.add_argument("--type", required=True, choices=["caption", "link", "screenshot"])
    a.add_argument("--input", help="caption text or link (for screenshots: optional caption)")
    a.add_argument("--file", help="screenshot image path")
    a.add_argument("--expect", action=_Ordered, help='"Name @ address words", repeatable; or "none"')
    a.add_argument("--alias", action=_Ordered, help="another name for the --expect just before it (repeatable)")
    a.add_argument("--note", help="why this case is interesting")
    a.add_argument("--source", default="team", help="who collected it (default: team)")
    args = ap.parse_args()
    if args.cmd == "add":
        if not args.id:
            taken = {c["id"] for c in _load()["cases"]}
            n = len(taken) + 1
            while f"{args.type}-{n:03d}" in taken:
                n += 1
            args.id = f"{args.type}-{n:03d}"
        sys.exit(add(args))
    if args.rescore:
        sys.exit(rescore())
    sys.exit(asyncio.run(run(args.case)))


if __name__ == "__main__":
    main()
