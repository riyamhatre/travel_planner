"""Run the itinerary evals.

    python -m evals.run                       # offline: fake APIs, free, deterministic (CI runs this)
    python -m evals.run --live                # real Google/OpenAI/events APIs (costs a little; needs .env keys)
    python -m evals.run -s couple_one_day     # only some scenarios (repeatable)
    python -m evals.run --update-baseline     # accept the current soft scores as the new baseline

Exit codes: 0 all good, 1 a hard rule failed (blocks deploy), 2 only soft scores got
worse than the baseline (warning; CI shows it as a non-blocking warning).
Reports are written to evals/reports/ (JSON + Markdown).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
import time
from contextlib import nullcontext
from datetime import date
from pathlib import Path
from unittest.mock import patch

from app import llm
from app.agent import pipeline
from app.config import get_settings
from app.discovery import load_neighborhoods, rank_neighborhoods
from app.intake.screenshot import verify_all
from app.intake.text import ExtractedPlace
from app.models import Swipe, TripRequest
from app.notes import read_notes
from app.scoring import vote_tally
from app.verifier import verify

from .checks import REGISTRY, Ctx
from .world import offline, place_id

ROOT = Path(__file__).parent
SCENARIOS = ROOT / "scenarios"
BASELINE = ROOT / "baseline.json"
REPORTS = ROOT / "reports"
FARES = Path(pipeline.__file__).parents[1] / "data" / "fares.json"
FARES_MAX_AGE_DAYS = 90

JUDGE_PROMPT = """List every proper name of a specific place in the text: restaurants, cafes, bars, shops,
parks, museums, venues, attractions, streets, neighborhoods or boroughs. Copy each name exactly as written.
Return JSON: {"names": [str]}. If there are none, return {"names": []}."""


def load_scenarios(only: list[str] | None = None) -> list[dict]:
    out = []
    for f in sorted(SCENARIOS.glob("*.json")):
        sc = json.loads(f.read_text())
        sc["name"] = f.stem
        if only and f.stem not in only:
            continue
        out.append(sc)
    if only and len(out) != len(set(only)):
        missing = set(only) - {s["name"] for s in out}
        raise SystemExit(f"Unknown scenario(s): {', '.join(sorted(missing))}")
    return out


def _swipes(sc: dict, mode: str, notes: list[str]) -> list[Swipe]:
    out = []
    for v in sc.get("votes", []):
        kind = v.get("kind", "destination")
        if kind == "destination":
            item = v["item"]
        elif mode == "offline":
            item = place_id(v["item"])
        else:
            notes.append(f"skipped live vote on place {v['item']!r}: real place ids aren't known ahead of time")
            continue
        out.append(Swipe(member=v["member"], item_id=item, kind=kind, action=v["action"], name=v["item"]))
    return out


async def build_ctx(sc: dict, mode: str, notes: list[str] | None = None) -> Ctx:
    """Run the real pipeline for one scenario (fake APIs offline) and return what the checks need."""
    notes = notes if notes is not None else []
    hood_names = {n.id: n.name for n in load_neighborhoods()}
    drafts: list[bool] = []

    def recording_verify(narrative, facts):
        r = verify(narrative, facts)
        drafts.append(r.ok)
        return r

    world = offline(sc, hood_names) if mode == "offline" else nullcontext()
    with world, patch.object(pipeline, "verify", recording_verify):
        req = await read_notes(TripRequest(**sc["request"]))  # like POST /trips: notes become settings
        tally = vote_tally(_swipes(sc, mode, notes))
        ranked = await rank_neighborhoods(req, tally)
        if not ranked:
            raise RuntimeError(f"no neighborhood is within {req.max_travel_min} min of {req.start_location}")
        saved = []
        for s in sc.get("saves", []):
            v = await verify_all([ExtractedPlace(name=s["name"], area_hint=s.get("area"), source="Eval save")])
            if v and v[0].candidate:
                saved.append(v[0].candidate)
            else:
                notes.append(f"save {s['name']!r} couldn't be verified on Google; left out")
        itin = await pipeline.build_itinerary(req, ranked, tally, saved)
        judge = None
        if mode == "live" and itin.narrative:
            judge = (await llm.json_chat(JUDGE_PROMPT, itin.narrative)).get("names", [])
    return Ctx(
        scenario=sc,
        mode=mode,
        req=req,
        itin=itin,
        ranked=ranked,
        tally=tally,
        saved=saved,
        verifier_results=drafts,
        judge_names=judge,
    )


async def run_scenario(sc: dict, mode: str) -> dict:
    t0 = time.perf_counter()
    notes: list[str] = []
    result: dict = {
        "name": sc["name"],
        "description": sc.get("description", ""),
        "hard": {},
        "soft": {},
        "notes": notes,
    }
    try:
        ctx = await build_ctx(sc, mode, notes)
    except Exception as e:
        result["hard"]["pipeline_ran"] = [f"{type(e).__name__}: {e}"]
        result["seconds"] = round(time.perf_counter() - t0, 2)
        return result
    itin = ctx.itin
    for chk in REGISTRY:
        if mode not in chk.modes:
            continue
        try:
            value = chk.fn(ctx)
        except Exception as e:
            value = [f"check crashed: {type(e).__name__}: {e}"] if chk.kind == "hard" else None
            notes.append(f"{chk.name} crashed: {e}")
        result[chk.kind][chk.name] = value
    notes.extend(sc.pop("_notes", []))
    result["plan"] = [
        {
            "date": str(d.date),
            "area": d.neighborhood,
            "stops": [f"{s.start:%H:%M} {s.candidate.name} (${s.candidate.cost_per_person_usd:g})" for s in d.stops],
        }
        for d in itin.days
    ]
    result["total_usd"] = itin.total_cost_per_person_usd
    result["budget_usd"] = itin.budget_per_person_usd
    result["narrative"] = itin.narrative
    result["warnings_text"] = itin.warnings
    result["seconds"] = round(time.perf_counter() - t0, 2)
    return result


def compare(results: list[dict], baseline: dict) -> list[str]:
    """Soft scores that got worse than the baseline by more than the metric's tolerance."""
    spec = {c.name: c for c in REGISTRY if c.kind == "soft"}
    out = []
    for r in results:
        base = baseline.get("scenarios", {}).get(r["name"])
        if base is None:
            r["notes"].append("no baseline yet: run with --update-baseline to record one")
            continue
        for name, cur in r["soft"].items():
            c, old = spec.get(name), base.get(name)
            if c is None or c.better == "info" or old is None or cur is None:
                continue
            worse = cur < old - c.tol - 1e-9 if c.better == "higher" else cur > old + c.tol + 1e-9
            if worse:
                out.append(f"{r['name']}: {name} {old} -> {cur} ({c.better} is better)")
    return out


def data_freshness() -> list[str]:
    try:
        checked = date.fromisoformat(json.loads(FARES.read_text())["_checked"])
    except Exception:
        return ["fares.json has no valid _checked date: re-check MTA fares and set it"]
    age = (date.today() - checked).days
    return (
        [f"fares.json was last checked {age} days ago ({checked}); re-check MTA fares"]
        if age > FARES_MAX_AGE_DAYS
        else []
    )


def summarize(results: list[dict]) -> dict:
    soft: dict[str, list[float]] = {}
    for r in results:
        for k, v in r["soft"].items():
            if v is not None:
                soft.setdefault(k, []).append(v)
    return {k: round(sum(v) / len(v), 3) for k, v in soft.items()}


def to_markdown(
    mode: str, results: list[dict], hard_fails: list[str], regressions: list[str], stale: list[str], means: dict
) -> str:
    hard_names = [c.name for c in REGISTRY if c.kind == "hard" and mode in c.modes]
    lines = [f"# Itinerary eval ({mode})", ""]
    status = "FAIL" if hard_fails else "WARN" if regressions or stale else "PASS"
    lines += [
        f"**{status}**: {len(results)} scenarios, {len(hard_fails)} hard-rule failures, {len(regressions)} warnings",
        "",
    ]
    lines += ["## Hard rules", "", "| scenario | " + " | ".join(hard_names) + " |", "|---|" + "---|" * len(hard_names)]
    for r in results:
        cells = []
        for h in hard_names:
            v = r["hard"].get(h)
            cells.append("-" if v is None else "✅" if not v else f"❌ {len(v)}")
        if "pipeline_ran" in r["hard"]:
            cells = ["💥 crashed"] + [""] * (len(hard_names) - 1)
        lines.append(f"| {r['name']} | " + " | ".join(cells) + " |")
    if hard_fails:
        lines += ["", "### Failures", ""] + [f"- {f}" for f in hard_fails]
    soft_names = [c.name for c in REGISTRY if c.kind == "soft" and mode in c.modes]
    lines += [
        "",
        "## Soft scores (warn-only)",
        "",
        "| scenario | " + " | ".join(soft_names) + " |",
        "|---|" + "---|" * len(soft_names),
    ]
    for r in results:
        lines.append(
            f"| {r['name']} | "
            + " | ".join("" if r["soft"].get(s) is None else f"{r['soft'][s]:g}" for s in soft_names)
            + " |"
        )
    lines.append("| **mean** | " + " | ".join("" if s not in means else f"**{means[s]:g}**" for s in soft_names) + " |")
    if regressions:
        lines += ["", "### Warnings (worse than baseline, known issues)", ""] + [f"- {x}" for x in regressions]
    if stale:
        lines += ["", "### Data freshness", ""] + [f"- {x}" for x in stale]
    lines += ["", "## Plans", ""]
    for r in results:
        lines.append(f"<details><summary>{r['name']}: {r.get('description', '')}</summary>\n")
        for d in r.get("plan", []):
            lines.append(f"- **{d['date']} {d['area']}**: " + "; ".join(d["stops"]))
        if "total_usd" in r:
            lines.append(f"- total ${r['total_usd']} of ${r['budget_usd']}")
            lines.append(f"- summary: {r['narrative']}")
        for w in r.get("warnings_text", []):
            lines.append(f"- ⚠️ {w}")
        for n in r["notes"]:
            lines.append(f"- note: {n}")
        lines.append("\n</details>")
    return "\n".join(lines) + "\n"


async def main_async(args) -> int:
    mode = "live" if args.live else "offline"
    if mode == "live":
        s = get_settings()
        missing = [k for k in ("openai_api_key", "google_places_api_key", "google_routes_api_key") if not getattr(s, k)]
        if missing:
            print(f"--live needs these in backend/.env: {', '.join(k.upper() for k in missing)}")
            return 1
    scenarios = load_scenarios(args.scenario)
    if mode == "live":
        scenarios = [s for s in scenarios if s.get("live", True)]
    results = []
    for sc in scenarios:  # one at a time: keeps live API usage gentle and output readable
        r = await run_scenario(sc, mode)
        bad = sum(1 for v in r["hard"].values() if v)
        label = "ok   " if not bad else "KNOWN" if sc.get("known_issue") else "FAIL "
        print(f"{label}  {r['name']:<32} {r['seconds']:>6}s" + (f"  ({bad} rule(s) broken)" if bad else ""))
        results.append(r)

    # A scenario can carry "known_issue": "why" while a bug is being fixed: its failures are
    # reported but don't block. Once it passes, the report says to remove the marker.
    hard_fails, known = [], []
    for r, sc in zip(results, scenarios, strict=True):
        fails = [f"{r['name']}: {k}: {p}" for k, v in r["hard"].items() if v for p in v]
        if sc.get("known_issue"):
            known += [f"{f} (known issue: {sc['known_issue']})" for f in fails]
            if not fails:
                r["notes"].append("known_issue marker can be removed: this scenario passes now")
                known.append(f"{r['name']}: passes now, remove its known_issue marker")
        else:
            hard_fails += fails
    baseline = json.loads(BASELINE.read_text()) if BASELINE.exists() else {}
    regressions = compare(results, baseline) if mode == "offline" else []
    stale = data_freshness()
    means = summarize(results)

    if args.update_baseline:
        if mode != "offline":
            print("--update-baseline only works offline (live results vary run to run).")
            return 1
        base = baseline.get("scenarios", {})
        for r in results:
            if "pipeline_ran" not in r["hard"]:
                base[r["name"]] = r["soft"]
        BASELINE.write_text(
            json.dumps(
                {
                    "_README": "Soft scores accepted as normal. Update with "
                    "`python -m evals.run --update-baseline` when a change is intentional.",
                    "scenarios": dict(sorted(base.items())),
                },
                indent=2,
            )
            + "\n"
        )
        print(f"Baseline updated for {len(results)} scenario(s): {BASELINE}")
        regressions = []

    REPORTS.mkdir(exist_ok=True)
    (REPORTS / f"{mode}-latest.json").write_text(
        json.dumps(
            {
                "mode": mode,
                "hard_failures": hard_fails,
                "known_issues": known,
                "regressions": regressions,
                "stale_data": stale,
                "means": means,
                "scenarios": results,
            },
            indent=2,
            default=str,
        )
    )
    md = to_markdown(mode, results, hard_fails, regressions + known, stale, means)
    (REPORTS / f"{mode}-latest.md").write_text(md)

    print()
    for f in hard_fails:
        print(f"HARD  {f}")
    for x in known:
        print(f"KNOWN {x}")
    for x in regressions:
        print(f"WARN  {x}")
    for x in stale:
        print(f"WARN  {x}")
    print("\nMean soft scores: " + ", ".join(f"{k}={v:g}" for k, v in means.items()))
    print(f"Report: {REPORTS / f'{mode}-latest.md'}")
    if hard_fails:
        print(f"\nFAIL: {len(hard_fails)} hard-rule failure(s).")
        return 1
    if regressions or stale or known:
        print(
            f"\nWARN: {len(regressions)} soft score(s) worse than baseline, {len(known)} known issue(s), "
            f"{len(stale)} data warning(s). Not blocking."
        )
        return 2
    print("\nPASS")
    return 0


def main() -> None:
    logging.basicConfig(level=logging.ERROR)  # expected retries (e.g. verifier rejections) aren't news here
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--live", action="store_true", help="use real APIs instead of the fake city")
    ap.add_argument("-s", "--scenario", action="append", help="run only this scenario (file name without .json)")
    ap.add_argument("--update-baseline", action="store_true", help="save current soft scores as the baseline")
    args = ap.parse_args()
    sys.exit(asyncio.run(main_async(args)))


if __name__ == "__main__":
    main()
