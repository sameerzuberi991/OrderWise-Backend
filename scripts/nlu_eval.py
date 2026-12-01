"""Measure how well the WhatsApp agent understands retailers, on the labelled test set
(scripts/nlu_testset.jsonl: English, Roman Urdu, Urdu script and mixed messages).

    python -m scripts.nlu_eval                  # as in production: LLM_PROVIDERS, rules when they fail
    python -m scripts.nlu_eval --rules          # the rules fallback only: no API calls
    python -m scripts.nlu_eval --out results.json
    python -m scripts.nlu_eval --no-products    # skip product matching (no embedding model)

Products are matched against an in-memory copy of the seed data with the real
embedding model (cached after the first download), never the shared database.

Scores, per message:
- intent:   the type is right (order, reorder, price_query, ... confirm, cancel, other)
- language: en / roman_ur / ur / mixed is right (skipped for a bare number)
- items:    for messages that name products, the same lines: each with the right
            product, quantity and unit, nothing missing and nothing extra
"""
import argparse
import json
import logging
import os
import re
import sys
import time
from collections import Counter, defaultdict
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Optional

TESTSET = Path(__file__).with_name("nlu_testset.jsonl")
LANGUAGE_ORDER = ["en", "roman_ur", "ur", "mixed", None]


def load_cases(path: Path = TESTSET) -> list[dict]:
    with open(path, encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


# ---------------------------------------------------------------- scoring (pure)
def _line(sku: Optional[str], qty, unit: Optional[str]) -> tuple:
    return sku, None if qty is None else Decimal(str(qty)).normalize(), unit


def score_case(case: dict, got_type: str, got_language: Optional[str], got_lines: list[tuple]) -> dict:
    """Compare one answer with its label. `got_lines` are (sku, qty, unit) per product named;
    sku is None when products were not matched."""
    expected = Counter(_line(i["sku"], i["qty"], i["unit"]) for i in case["items"])
    got = Counter(_line(*line) for line in got_lines)
    if got_lines and all(line[0] is None for line in got_lines):   # products not matched: compare amounts only
        expected = Counter((None, qty, unit) for _, qty, unit in expected.elements())
    return {
        "intent": got_type == case["type"],
        "language": None if case["language"] is None else got_language == case["language"],
        "items": None if not case["items"] else got == expected,
        "lines_found": sum((expected & got).values()),
        "lines_expected": sum(expected.values()),
        "lines_extra": sum((got - expected).values()),
    }


def summarise(results: list[dict]) -> dict:
    def rate(rows, key):
        scored = [r["score"][key] for r in rows if r["score"][key] is not None]
        return {"right": sum(scored), "of": len(scored)}

    groups = defaultdict(list)
    for r in results:
        groups[r["expected"]["language"]].append(r)
    by_language = {str(lang): {"n": len(groups[lang]), **{k: rate(groups[lang], k) for k in ("intent", "language", "items")}}
                   for lang in LANGUAGE_ORDER if groups[lang]}
    by_type = defaultdict(list)
    for r in results:
        by_type[r["expected"]["type"]].append(r)
    lines = [line for r in results for line in r["got"]["items"] if r["expected"]["items"]]
    return {
        "all": {"n": len(results), **{k: rate(results, k) for k in ("intent", "language", "items")}},
        "by_language": by_language,
        "by_type": {t: rate(rows, "intent") | {"n": len(rows)} for t, rows in sorted(by_type.items())},
        "lines": {"found": sum(r["score"]["lines_found"] for r in results),
                  "expected": sum(r["score"]["lines_expected"] for r in results),
                  "extra": sum(r["score"]["lines_extra"] for r in results),
                  "taken_without_asking": sum(1 for line in lines if line.get("accepted")),
                  "matched": len(lines)},
        "fell_back_to_rules": sum(1 for r in results if r["fell_back"]),
    }


# ---------------------------------------------------------------- running the agent
def run(cases: list[dict], db=None, retries: int = 6, pace: float = 0.0, progress: bool = False) -> list[dict]:
    """Each case through service.understand (model, then rules), its products matched
    when `db` is given (a seeded session with embedded aliases). `pace` waits between
    messages to stay under a rate limit. Ctrl+C stops early and keeps what was done."""
    from app.models import Product
    from app.whatsapp import llm, repository, service
    from app.whatsapp.types import ConversationState, Stage

    sku_of = {p.id: p.sku for p in db.query(Product)} if db is not None else {}
    real_complete = llm.complete_json
    fell_back = [False]

    def patient(*args, **kwargs):
        """The model, waiting out rate limits so they don't count as misunderstanding."""
        for attempt in range(retries + 1):
            try:
                return real_complete(*args, **kwargs)
            except llm.LLMError as exc:
                if attempt < retries and ("RateLimit" in str(exc) or " 429" in str(exc)):
                    hint = re.search(r"try again in (?:(\d+)m)?([\d.]+)s", str(exc))
                    wait = (int(hint.group(1) or 0) * 60 + float(hint.group(2)) + 1) if hint else 5 * 2 ** attempt
                    if progress:
                        print(f"   rate limited, waiting {wait:.0f} s", file=sys.stderr, flush=True)
                    time.sleep(wait)
                    continue
                fell_back[0] = True
                raise

    llm.complete_json = patient
    results = []
    try:
        for n, case in enumerate(cases, start=1):
            if pace and n > 1:
                time.sleep(pace)
            fell_back[0] = False
            started = time.perf_counter()
            intent = service.understand(case["text"], ConversationState(stage=Stage(case.get("stage", "idle"))))
            elapsed_ms = round((time.perf_counter() - started) * 1000)
            items = []
            for item in intent.items:
                found = {"query": item.query, "qty": None if item.qty is None else float(item.qty), "unit": item.unit}
                if db is not None and item.query:
                    matches = repository.match_product(db, item.query, k=3)
                    if matches:
                        found |= {"sku": sku_of.get(matches[0].product_id), "score": matches[0].score,
                                  "accepted": service.accepted_match(matches) is not None}
                items.append(found)
            got_lines = [(i.get("sku"), i["qty"], i["unit"]) for i in items]
            results.append({
                "id": case["id"], "text": case["text"], "stage": case.get("stage", "idle"),
                "expected": {"type": case["type"], "language": case["language"], "items": case["items"]},
                "got": {"type": intent.type.value, "language": intent.language.value, "items": items},
                "score": score_case(case, intent.type.value, intent.language.value, got_lines),
                "fell_back": fell_back[0], "ms": elapsed_ms,
            })
            if progress:
                ok = results[-1]["score"]
                mark = "ok" if all(v in (True, None) for k, v in ok.items() if k in ("intent", "language", "items")) else "MISS"
                print(f"[{n}/{len(cases)}] {case['id']:8} {intent.type.value:12} {mark:4} {elapsed_ms:>6} ms"
                      + (" (rules: model failed)" if fell_back[0] else ""), file=sys.stderr, flush=True)
    except KeyboardInterrupt:
        print(f"Stopped after {len(results)} of {len(cases)} messages.", file=sys.stderr)
    finally:
        llm.complete_json = real_complete
    return results


def seeded_database():
    """A fresh in-memory database with the demo seed and every alias embedded."""
    from app.db import Base, SessionLocal, get_engine
    from app.seed import seed
    from app.whatsapp import service

    Base.metadata.create_all(get_engine())
    db = SessionLocal()
    seed(db, demo_phone="923001111111", pin="0000")
    db.commit()
    service.refresh_aliases(db)
    return db


# ---------------------------------------------------------------- report
def _pct(score: dict) -> str:
    return f"{100 * score['right'] / score['of']:5.1f}%" if score["of"] else "    -"


def report(results: list[dict], summary: dict, setup: str) -> str:
    out = [f"NLU evaluation: {summary['all']['n']} messages. {setup}"]
    if not setup.startswith("Rules only"):
        out.append(f"Answered by the rules because the model failed: {summary['fell_back_to_rules']}")
    out += ["", f"{'':10} {'n':>4}  {'intent':>7}  {'language':>8}  {'items':>7}"]
    rows = list(summary["by_language"].items()) + [("all", summary["all"])]
    for name, s in rows:
        label = "(number)" if name == "None" else name
        out.append(f"{label:10} {s['n']:>4}  {_pct(s['intent']):>7}  {_pct(s['language']):>8}  "
                   f"{_pct(s['items']):>7} ({s['items']['of']})")
    out += ["", "Intent by type: " + ", ".join(f"{t} {_pct(s).strip()} ({s['n']})"
                                               for t, s in summary["by_type"].items())]
    lines = summary["lines"]
    out.append(f"Order lines: {lines['found']} of {lines['expected']} right, {lines['extra']} extra; "
               f"{lines['taken_without_asking']} of {lines['matched']} products matched without asking back.")
    misses = [r for r in results if not all(v in (True, None) for k, v in r["score"].items()
                                            if k in ("intent", "language", "items"))]
    if misses:
        out += ["", f"Misses ({len(misses)}):"]
        for r in misses:
            wrong = [k for k in ("intent", "language", "items") if r["score"][k] is False]
            got, exp = r["got"], r["expected"]
            detail = []
            if "intent" in wrong:
                detail.append(f"type {got['type']} (want {exp['type']})")
            if "language" in wrong:
                detail.append(f"language {got['language']} (want {exp['language']})")
            if "items" in wrong:
                detail.append("items " + json.dumps([[i.get("sku") or i["query"], i["qty"], i["unit"]]
                                                     for i in got["items"]], ensure_ascii=False)
                              + " want " + json.dumps([[i["sku"], i["qty"], i["unit"]] for i in exp["items"]]))
            out.append(f"  {r['id']:8} {r['text'][:48]!r}: " + "; ".join(detail))
    return "\n".join(out)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--rules", action="store_true", help="the rules fallback only (no API calls)")
    parser.add_argument("--no-products", action="store_true", help="don't match products")
    parser.add_argument("--only", help="comma-separated case ids, or a prefix such as ru-")
    parser.add_argument("--out", type=Path, help="write every result as JSON here")
    parser.add_argument("--pace", type=float, default=0.0, help="seconds to wait between messages (rate limits)")
    parser.add_argument("--quiet", action="store_true", help="no per-message progress")
    args = parser.parse_args()

    # Before anything reads the settings: never the shared database, and no model with --rules.
    os.environ["DATABASE_URL"] = "sqlite://"
    os.environ["CELERY_EAGER"] = "true"
    if args.rules:
        os.environ["LLM_PROVIDERS"] = ""
    logging.basicConfig(level=logging.ERROR)

    from app.config import get_settings
    from app.whatsapp.prompts import INTENT_PROMPT_VERSION

    cases = load_cases()
    if args.only:
        wanted = args.only.split(",")
        cases = [c for c in cases if c["id"] in wanted or any(c["id"].startswith(w) for w in wanted if w.endswith("-"))]
    settings = get_settings()
    models = {"groq": settings.groq_model, "claude": settings.claude_nlu_model}
    providers = settings.llm_provider_list
    setup = ("Rules only." if not providers else
             "Models: " + " then ".join(f"{p} {models.get(p, '?')}" for p in providers) + f", prompt {INTENT_PROMPT_VERSION}.")
    db = None if args.no_products else seeded_database()
    started = time.perf_counter()
    results = run(cases, db, pace=args.pace, progress=not args.quiet)
    summary = summarise(results)
    print(report(results, summary, setup + f" {time.perf_counter() - started:.0f} s."))
    if args.out:
        args.out.write_text(json.dumps({
            "run_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "setup": setup,
            "providers": providers, "models": {p: models.get(p) for p in providers},
            "prompt_version": INTENT_PROMPT_VERSION, "summary": summary, "results": results,
        }, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"\nWrote {args.out}")


if __name__ == "__main__":
    main()
