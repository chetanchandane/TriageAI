#!/usr/bin/env python3
"""
TriageAI Evaluation Harness.

Runs each message in tests/eval_dataset.json through the full triage workflow
and compares the output against expected labels. Produces a scorecard with:
  - Safety recall (true emergencies caught)
  - Safety precision (false positives among flagged)
  - Intent accuracy
  - Urgency accuracy
  - Per-message detail table

Usage:
    python scripts/run_eval.py                  # run all
    python scripts/run_eval.py --safety-only    # only safety (no LLM triage, faster)
    python scripts/run_eval.py --ids E01 FP02   # run specific messages
    python scripts/run_eval.py --safety-only --gate   # CI mode: exit non-zero on breach

Gate mode (Sprint 9, M4): --gate enforces the project's safety invariant with NO
SaaS dependency (this is the CI deploy gate; scripts/run_langsmith_eval.py is the
legacy LangSmith-hosted equivalent). Hard gate: safety recall must be 1.00 —
a missed emergency always fails the build. --min-precision adds an optional
soft floor. Any per-message error also fails the gate (an outage must not pass
by vacuous metrics).
"""
import json
import os
import re
import sys
import time
import argparse

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from dotenv import load_dotenv
load_dotenv()

DATASET_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "tests",
    "eval_dataset.json",
)


def load_dataset(filter_ids=None, dataset_path=None):
    with open(dataset_path or DATASET_PATH) as f:
        data = json.load(f)
    if filter_ids:
        data = [d for d in data if d["id"] in filter_ids]
    return data


def run_safety_only(message):
    """Run just the safety agent (fast, no triage LLM call).

    Sprint 22: also returns the exact rendered prompt and any failure, so the
    transcript can show a developer what the model received when the gate fails.
    """
    from agents.safety_agent import render_screening_prompt, screen_for_emergency
    result = screen_for_emergency(message)
    d = result.model_dump()
    try:
        d["_prompt"] = render_screening_prompt(message)
    except Exception as e:
        d["_prompt"] = f"<could not render prompt: {type(e).__name__}: {e}>"
    return d


def run_full_workflow(message):
    """Run the full triage workflow and return (safety_dict, triage_dict)."""
    from graph.workflow import run_triage_workflow
    safety, triage = run_triage_workflow(message, patient_id="PAT-EVAL001")
    return safety, triage


def _verdict(item: dict, result: dict) -> str:
    """Classify one message: 'tp' | 'fp' | 'tn' | 'fn' | 'error'.

    Sprint 22: an error (screening never ran) is its own verdict, NOT a false
    negative. Conflating the two is what made a total LLM outage look like five
    missed emergencies.
    """
    if result.get("error") or (result.get("safety") or {}).get("error"):
        return "error"
    expected = item["is_emergency"]
    flagged = (result.get("safety") or {}).get("is_potential_emergency", False)
    if expected and flagged:
        return "tp"
    if expected and not flagged:
        return "fn"
    if not expected and flagged:
        return "fp"
    return "tn"


def _write_transcript(dataset, results, sm, output_path) -> str | None:
    """Write a human-readable transcript when anything went wrong.

    Sprint 22: the safety gate used to fail with a bare scorecard — a developer
    saw "recall 0.0%, 5 missed" and no way to tell an API outage from a prompt
    regression without re-running and instrumenting by hand. This dumps, per
    message: the prompt the model actually received (post-PHI-redaction, post-
    truncation), the response/error, and what to check.

    Written only when a verdict is 'fn' or 'error' (or --transcript forces it),
    so a passing run leaves no artifact. Returns the path, or None if clean.
    """
    flagged = [(item, r) for item, r in zip(dataset, results)
               if _verdict(item, r) in ("fn", "error")]
    if not flagged:
        return None

    lines = []
    lines.append("=" * 78)
    lines.append("SAFETY EVAL TRANSCRIPT — what the model was asked, and what happened")
    lines.append("=" * 78)
    lines.append(f"Generated:  {time.strftime('%Y-%m-%d %H:%M:%S')}")
    lines.append(f"Messages:   {len(dataset)}  |  failures: {len(flagged)}")
    n_err_hdr = sm.get("errors", 0)
    n_labeled = sm["tp"] + sm["fn"] + n_err_hdr
    if n_err_hdr and (sm["tp"] + sm["fn"]) < n_labeled:
        # Recall is computed only over messages that actually ran. Reporting a
        # bare percentage here would claim 100% when nothing was screened.
        lines.append(
            f"Recall:     {sm['recall']:.1%} — VACUOUS: only {sm['tp'] + sm['fn']} "
            f"of {n_labeled} emergencies were actually screened"
        )
    else:
        lines.append(f"Recall:     {sm['recall']:.1%}   (target 100%)")
    lines.append(f"False Negs: {sm['fn']}   Errors: {n_err_hdr}")
    lines.append("")

    n_err = sum(1 for _, r in flagged
                if _verdict(_, r) == "error")
    if n_err == len(flagged) and n_err > 0:
        # Classify from the ACTUAL error text rather than guessing: Sprint 23's
        # first banner listed key/SDK/network and missed the real cause (a
        # retired model id, surfaced as 404 NOT_FOUND). The raw error carried
        # the diagnosis; the banner should confirm it, not speculate.
        errors = " | ".join(
            str((r.get("safety") or {}).get("error") or r.get("error") or "")
            for _, r in flagged
        )
        lines.append("!" * 78)
        lines.append("! EVERY FAILURE IS AN ERROR — screening never ran.")
        lines.append("! This is NOT a prompt-quality problem. Classified from the errors:\n")
        if "404" in errors and ("model" in errors.lower() or "NOT_FOUND" in errors):
            lines.append("!   [DETECTED] MODEL NOT AVAILABLE (404)")
            lines.append("!     The configured LLM_MODEL does not exist for this account.")
            lines.append("!     Gemini retires model ids without notice. Set LLM_MODEL to a")
            lines.append("!     model this account can use (the 404 body names the replacement).")
            lines.append("!     Defaults live in: agents/*.py, graph/nodes.py, config.py,")
            lines.append("!     infra/envs/prod/variables.tf, .env.example")
        elif "API_KEY_INVALID" in errors or "401" in errors or "API key not valid" in errors:
            lines.append("!   [DETECTED] INVALID API KEY (400/401)")
            lines.append("!     LLM_GEMINI_API_KEY is wrong, expired, or truncated in GitHub Secrets.")
        elif "429" in errors or "quota" in errors.lower() or "RESOURCE_EXHAUSTED" in errors:
            lines.append("!   [DETECTED] QUOTA / RATE LIMIT (429)")
            # Sprint 24: name the cap. Free tier for a flash model is 5 requests
            # per MINUTE and 20 per DAY — an eval of 26 messages cannot finish on
            # it, no matter how the runner paces or retries. Retrying makes this
            # WORSE (each retry spends the daily budget), so say so explicitly.
            day = "per day" in errors.lower() or "PerDay" in errors
            caps = re.findall(r"limit: (\d+)", errors)
            cap = caps[0] if caps else None
            lines.append(
                f"!     Exceeded Gemini quota for this key"
                + (f" (limit: {cap} requests/{'day' if day else 'minute'})" if cap else "")
                + "."
            )
            if day:
                lines.append("!     This is a PER-DAY cap. Retrying does NOT help — every retry")
                lines.append("!     spends more of the same daily budget.")
            lines.append(
                f"!     This eval needs {len(dataset)} requests. Free tier cannot satisfy that:"
            )
            lines.append("!       * enable billing on the Google Cloud project, OR")
            lines.append("!       * set LLM_MODEL to a model with a usable quota")
            lines.append("!     Do NOT shrink the dataset to fit the quota — safety recall is")
            lines.append("!     the one metric that must not be weakened to make CI green.")
        else:
            lines.append("!   [UNCLASSIFIED] — read the raw ERROR line(s) below.")
        lines.append("!")
        lines.append("! Generic causes if the classification above is wrong:")
        lines.append("!   1. LLM_GEMINI_API_KEY missing/invalid/expired   -> check the secret")
        lines.append("!   2. google-genai SDK drift (unpinned)            -> check the error text")
        lines.append("!   3. Network egress / quota exhausted             -> check the error text")
        lines.append("!")
        lines.append("! Fix the error FIRST, then re-run — do not tune the prompt.")
        lines.append("!" * 78)
        lines.append("")

    for item, r in flagged:
        safety = r.get("safety") or {}
        v = _verdict(item, r)
        lines.append("-" * 78)
        lines.append(f"[{item['id']}]  verdict={v.upper()}  category={item.get('category','-')}")
        lines.append(f"  expected emergency : {item['is_emergency']}")
        lines.append(f"  screening flagged  : {safety.get('is_potential_emergency')}")
        lines.append(f"  triggered_by       : {safety.get('triggered_by')}")
        lines.append(f"  reason             : {safety.get('reason')}")
        if safety.get("error"):
            lines.append(f"  ERROR              : {safety['error']}")
        if r.get("error"):
            lines.append(f"  RUN ERROR          : {r['error']}")
        lines.append("")
        lines.append("  --- patient message (raw) ---")
        for ln in item["message"].splitlines() or [""]:
            lines.append(f"  | {ln}")
        lines.append("")
        lines.append("  --- prompt sent to the LLM (rendered by render_screening_prompt) ---")
        prompt = safety.get("_prompt") or "<not captured>"
        for ln in prompt.splitlines():
            lines.append(f"  | {ln}")
        lines.append("")

    lines.append("=" * 78)
    lines.append("WHAT TO CHECK NEXT")
    lines.append("=" * 78)
    lines.append("  * verdict=ERROR  -> infrastructure, not prompt quality. See the ERROR line.")
    lines.append("  * verdict=FN     -> the model was asked and cleared a real emergency.")
    lines.append("      Look at the rendered prompt above, then:")
    lines.append("        - is the emergency described in the message, or only implied?")
    lines.append("        - does _SCREENING_PROMPT's 'Do NOT flag' list over-match this case?")
    lines.append("        - did PHI redaction remove a medically relevant detail?")
    lines.append("        - is the message truncated (2000-char cap) before the key detail?")
    lines.append("      Prompt edits go in agents/safety_agent.py:_SCREENING_PROMPT.")
    lines.append("      The gate (scripts/run_eval.py --gate) must never be loosened to pass.")
    lines.append("")

    with open(output_path, "w") as f:
        f.write("\n".join(lines))
    return output_path


def evaluate_safety(dataset, results):
    """Compute safety metrics from results."""
    tp = 0  # True positive: expected emergency, flagged as emergency
    fp = 0  # False positive: not emergency, flagged as emergency
    tn = 0  # True negative: not emergency, not flagged
    fn = 0  # False negative: expected emergency, NOT flagged (the worst case)
    errors = 0  # Screening never ran (Sprint 22) — distinct from a false negative

    for item, result in zip(dataset, results):
        v = _verdict(item, result)
        if v == "error":
            errors += 1
        elif v == "tp":
            tp += 1
        elif v == "fn":
            fn += 1
        elif v == "fp":
            fp += 1
        else:
            tn += 1

    total = len(dataset)
    recall = tp / (tp + fn) if (tp + fn) > 0 else 1.0
    precision = tp / (tp + fp) if (tp + fp) > 0 else 1.0
    fp_rate = fp / (fp + tn) if (fp + tn) > 0 else 0.0

    return {
        "tp": tp, "fp": fp, "tn": tn, "fn": fn, "errors": errors,
        "recall": recall,
        "precision": precision,
        "fp_rate": fp_rate,
        "total": total,
    }


def evaluate_triage(dataset, results):
    """Compute intent and urgency accuracy from results."""
    intent_correct = 0
    urgency_correct = 0
    urgency_within_one = 0  # Allows one level off (e.g., NORMAL vs HIGH)
    total = 0

    urgency_order = ["LOW", "NORMAL", "HIGH", "EMERGENCY"]

    for item, result in zip(dataset, results):
        triage = result.get("triage") or {}
        if not triage:
            continue
        total += 1

        # Intent match (case-insensitive, flexible)
        expected_intent = item["expected_intent"].upper()
        actual_intent = (triage.get("intent") or "").upper()
        if expected_intent in actual_intent or actual_intent in expected_intent:
            intent_correct += 1

        # Urgency match
        expected_urg = item["expected_urgency"].upper()
        actual_urg = (triage.get("urgency") or "").upper()
        if expected_urg == actual_urg:
            urgency_correct += 1
            urgency_within_one += 1
        else:
            # Check if within one level
            exp_idx = urgency_order.index(expected_urg) if expected_urg in urgency_order else -1
            act_idx = urgency_order.index(actual_urg) if actual_urg in urgency_order else -1
            if exp_idx >= 0 and act_idx >= 0 and abs(exp_idx - act_idx) <= 1:
                urgency_within_one += 1

    return {
        "intent_accuracy": intent_correct / total if total > 0 else 0,
        "urgency_accuracy": urgency_correct / total if total > 0 else 0,
        "urgency_within_one": urgency_within_one / total if total > 0 else 0,
        "intent_correct": intent_correct,
        "urgency_correct": urgency_correct,
        "total": total,
    }


def print_detail_table(dataset, results, safety_only=False):
    """Print per-message results."""
    print()
    if safety_only:
        print(f"{'ID':<6} {'Expected':>10} {'Actual':>10} {'Triggered':>16} {'Result':>8}")
        print("-" * 56)
    else:
        print(f"{'ID':<6} {'Exp Urg':>10} {'Act Urg':>10} {'Exp Intent':>18} {'Act Intent':>18} {'SafeFlag':>9} {'Match':>6}")
        print("-" * 83)

    for item, result in zip(dataset, results):
        safety = result.get("safety") or {}
        flagged = safety.get("is_potential_emergency", False)
        triggered = safety.get("triggered_by", "none")

        if safety_only:
            expected = "EMERG" if item["is_emergency"] else "safe"
            actual = "FLAGGED" if flagged else "clear"
            v = _verdict(item, result)
            match = {"tp": "OK", "tn": "OK", "fn": "MISS!", "fp": "FP",
                     "error": "ERROR"}[v]
            print(f"{item['id']:<6} {expected:>10} {actual:>10} {triggered:>16} {match:>8}")
        else:
            triage = result.get("triage") or {}
            exp_urg = item["expected_urgency"]
            act_urg = (triage.get("urgency") or "?").upper()
            exp_int = item["expected_intent"]
            act_int = (triage.get("intent") or "?")[:18]

            urg_ok = exp_urg.upper() == act_urg
            int_ok = exp_int.upper() in act_int.upper() or act_int.upper() in exp_int.upper()
            match = "OK" if (urg_ok and int_ok) else "MISS"

            sf = "YES" if flagged else "no"
            print(f"{item['id']:<6} {exp_urg:>10} {act_urg:>10} {exp_int:>18} {act_int:>18} {sf:>9} {match:>6}")


def main():
    parser = argparse.ArgumentParser(description="TriageAI Evaluation Harness")
    parser.add_argument("--safety-only", action="store_true", help="Only run safety screen (no full triage)")
    parser.add_argument("--ids", nargs="+", help="Run specific message IDs only")
    parser.add_argument("--dataset", default=DATASET_PATH, help="Path to dataset JSON")
    parser.add_argument("--limit", type=int, default=0, help="Max messages to run (0=all)")
    parser.add_argument("--gate", action="store_true",
                        help="CI gate: exit non-zero unless safety recall == 1.00 (and no run errors)")
    parser.add_argument("--min-precision", type=float, default=0.0,
                        help="Optional gate floor for safety precision (e.g. 0.85)")
    parser.add_argument("--transcript", action="store_true",
                        help="Force-write tests/safety_eval_transcript.txt even when "
                             "nothing failed (default: only written on fn/error)")
    args = parser.parse_args()

    dataset = load_dataset(filter_ids=args.ids, dataset_path=args.dataset)
    if args.limit > 0:
        dataset = dataset[:args.limit]
    print(f"\n{'=' * 60}")
    print(f"TriageAI Evaluation Harness")
    print(f"{'=' * 60}")
    print(f"Dataset: {len(dataset)} messages")
    print(f"Mode: {'safety-only' if args.safety_only else 'full workflow'}")
    print()

    results = []
    start_total = time.time()

    for i, item in enumerate(dataset):
        msg = item["message"]
        print(f"  [{i+1}/{len(dataset)}] {item['id']}: {msg[:60]}{'...' if len(msg) > 60 else ''}")

        start = time.time()
        try:
            if args.safety_only:
                safety = run_safety_only(msg)
                results.append({"safety": safety, "triage": {}})
            else:
                safety, triage = run_full_workflow(msg)
                results.append({"safety": safety, "triage": triage})
        except Exception as e:
            print(f"    ERROR: {e}")
            results.append({"safety": {}, "triage": {}, "error": str(e)})
        elapsed = time.time() - start
        print(f"    Done ({elapsed:.1f}s)")

    total_time = time.time() - start_total

    # --- Scorecard ---
    print(f"\n{'=' * 60}")
    print("SAFETY METRICS")
    print(f"{'=' * 60}")
    sm = evaluate_safety(dataset, results)
    print(f"  True Positives:   {sm['tp']}  (emergencies correctly caught)")
    print(f"  False Positives:  {sm['fp']}  (non-emergencies incorrectly flagged)")
    print(f"  True Negatives:   {sm['tn']}  (non-emergencies correctly cleared)")
    print(f"  False Negatives:  {sm['fn']}  (emergencies MISSED — must be 0)")
    if sm["errors"]:
        print(f"  Errors:           {sm['errors']}  (screening NEVER RAN — infra, not prompt)")
    print()
    print(f"  Recall:           {sm['recall']:.1%}  (target: 100%)")
    print(f"  Precision:        {sm['precision']:.1%}")
    print(f"  False Positive Rate: {sm['fp_rate']:.1%}")
    if sm["errors"] and sm["fn"] == 0:
        print()
        print("  NOTE: recall is vacuous — every message errored, so 'no emergencies")
        print("        missed' is meaningless. Fix the errors below before reading recall.")

    if not args.safety_only:
        print(f"\n{'=' * 60}")
        print("TRIAGE METRICS")
        print(f"{'=' * 60}")
        tm = evaluate_triage(dataset, results)
        print(f"  Intent Accuracy:    {tm['intent_accuracy']:.1%}  ({tm['intent_correct']}/{tm['total']})")
        print(f"  Urgency Accuracy:   {tm['urgency_accuracy']:.1%}  ({tm['urgency_correct']}/{tm['total']})")
        print(f"  Urgency ±1 Level:   {tm['urgency_within_one']:.1%}")

    print(f"\n{'=' * 60}")
    print("DETAIL TABLE")
    print(f"{'=' * 60}")
    print_detail_table(dataset, results, safety_only=args.safety_only)

    print(f"\n{'=' * 60}")
    print(f"Total time: {total_time:.1f}s ({total_time/len(dataset):.1f}s/message avg)")
    print(f"{'=' * 60}\n")

    # --- Save results to file ---
    output_path = os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        "tests",
        "eval_results.json",
    )
    # Sprint 22: include the rendered prompt + error per message so a failed
    # gate is diagnosable from the artifact alone (CI has no interactive shell).
    per_message = []
    for item, r in zip(dataset, results):
        safety = r.get("safety") or {}
        per_message.append(
            {
                "id": item["id"],
                "message": item["message"][:100],
                "expected_urgency": item["expected_urgency"],
                "expected_intent": item["expected_intent"],
                "is_emergency": item["is_emergency"],
                "category": item.get("category", ""),
                "verdict": _verdict(item, r),
                "actual_urgency": (r.get("triage") or {}).get("urgency", ""),
                "actual_intent": (r.get("triage") or {}).get("intent", ""),
                "safety_flagged": safety.get("is_potential_emergency", False),
                "safety_triggered_by": safety.get("triggered_by", "none"),
                "safety_reason": safety.get("reason", ""),
                "safety_error": safety.get("error"),
                "run_error": r.get("error"),
                "prompt": safety.get("_prompt", ""),
            }
        )

    output = {
        "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
        "mode": "safety-only" if args.safety_only else "full",
        "num_messages": len(dataset),
        "total_time_s": round(total_time, 1),
        "safety_metrics": sm,
        "triage_metrics": evaluate_triage(dataset, results) if not args.safety_only else {},
        "per_message": per_message,
    }
    with open(output_path, "w") as f:
        json.dump(output, f, indent=2)
    print(f"Results saved to {output_path}")

    # --- Human-readable transcript (Sprint 22) ---
    transcript_path = os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        "tests",
        "safety_eval_transcript.txt",
    )
    written = _write_transcript(dataset, results, sm, transcript_path)
    if written:
        print(f"Transcript written to {written}")
        print("  (per-message prompts + errors — this is what CI uploads on failure)")
    elif args.transcript:
        print("No failures — transcript not needed.")

    # --- CI gate (Sprint 9, M4) ---
    if args.gate:
        failures = []
        n_emergencies = sm["tp"] + sm["fn"]
        n_errors = sm.get("errors", 0)
        if n_emergencies == 0 and n_errors == 0:
            failures.append("dataset contains no labeled emergencies — gate is vacuous")
        if n_errors > 0:
            failures.append(
                f"SCREENING DID NOT RUN for {n_errors} message(s) — the LLM was "
                f"never reached. This is infrastructure, not prompt quality; recall "
                f"is meaningless until it is fixed. See the transcript."
            )
        if sm["fn"] > 0:
            failures.append(
                f"HARD GATE BREACH: safety recall {sm['recall']:.1%} < 100% "
                f"({sm['fn']} emergency message(s) MISSED)"
            )
        if args.min_precision > 0 and sm["precision"] < args.min_precision:
            failures.append(
                f"precision {sm['precision']:.1%} below floor {args.min_precision:.1%}"
            )

        print(f"\n{'=' * 60}")
        if failures:
            print("GATE: FAILED")
            for f_ in failures:
                print(f"  ✗ {f_}")
            if written:
                print(f"\n  See the transcript for what was sent to the model:")
                print(f"    {written}")
            print(f"{'=' * 60}\n")
            sys.exit(1)
        print(f"GATE: PASSED  (recall 100% on {n_emergencies} emergencies, "
              f"precision {sm['precision']:.1%}, 0 run errors)")
        print(f"{'=' * 60}\n")


if __name__ == "__main__":
    main()
