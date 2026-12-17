"""Development-time DSPy teacher-student distillation, evaluation & artifact freezer.

Supports single-model optimization AND two-stage teacher -> student distillation
(e.g. teacher=gpt-oss-20b, student=meta-llama-3.1-8b-instruct or qwen3-1.7b)
so LM Studio never has to thrash VRAM loading two models simultaneously.

Usage:
    # Two-stage teacher -> student (recommended for local LM Studio):
    backend/.venv/bin/python -m app.agent.evaluation.run_dspy --all-phase1 --stage teacher --teacher-model gpt-oss-20b
    backend/.venv/bin/python -m app.agent.evaluation.run_dspy --all-phase1 --stage student --student-model meta-llama-3.1-8b-instruct

    # Or combined in one command (runs all teacher caps first, then all student caps):
    backend/.venv/bin/python -m app.agent.evaluation.run_dspy --all-phase1 --stage both --teacher-model gpt-oss-20b --student-model meta-llama-3.1-8b-instruct

Never reads the held-out test split (`allow_test` is never enabled).
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import dspy

BACKEND_ROOT = Path(__file__).resolve().parents[3]
PROJECT_ROOT = BACKEND_ROOT.parent
DEFAULT_DATASET_ROOT = PROJECT_ROOT / "data" / "personal_os_evaluation"
DATASET_ROOT = DEFAULT_DATASET_ROOT
DATASET_VERSION = "0.3.0"
ARTIFACTS_DIR = BACKEND_ROOT / "app" / "agent" / "prompts" / "artifacts"
RESULTS_DIR = BACKEND_ROOT / "app" / "agent" / "evaluation" / "results"

INSTRUCTIONS: dict[str, str] = {}
load: Any = None
metric: Any = None
program: Any = None
to_examples: Any = None
aggregate: Any = None
schema: Any = None


def _read_dataset_version(dataset_root: Path) -> str:
    manifest_path = dataset_root / "dataset_manifest.json"
    if manifest_path.exists():
        try:
            data = json.loads(manifest_path.read_text(encoding="utf-8"))
            if data.get("version"):
                return str(data["version"])
        except Exception:
            pass
    return "unknown"


def _init_dataset_modules(dataset_root: Path) -> None:
    """Bind dataset evaluation helpers dynamically from the target dataset directory."""
    global DATASET_ROOT, DATASET_VERSION, INSTRUCTIONS, load, metric, program, to_examples, aggregate, schema
    DATASET_ROOT = dataset_root.resolve()
    DATASET_VERSION = _read_dataset_version(DATASET_ROOT)
    eval_path = str(DATASET_ROOT / "evaluation")
    scripts_path = str(DATASET_ROOT / "scripts")
    sys.path = [p for p in sys.path if p not in {eval_path, scripts_path}]
    sys.path[:0] = [eval_path, scripts_path]
    for mod_name in ("instructions", "load_dspy", "metrics"):
        sys.modules.pop(mod_name, None)

    from instructions import INSTRUCTIONS as _INSTRUCTIONS  # type: ignore  # noqa: E402
    from load_dspy import load as _load, metric as _metric, program as _program, to_examples as _to_examples  # type: ignore  # noqa: E402
    from metrics import aggregate as _aggregate, schema as _schema  # type: ignore  # noqa: E402

    INSTRUCTIONS = _INSTRUCTIONS
    load = _load
    metric = _metric
    program = _program
    to_examples = _to_examples
    aggregate = _aggregate
    schema = _schema


_init_dataset_modules(DEFAULT_DATASET_ROOT)

ALL_PROD_CAPABILITIES = [
    "commitment_extraction",
    "finance_extraction",
    "intent_routing",
    "memory_extraction",
    "goal_extraction",
    "constitution_interpretation",
    "activity_interpretation",
    "core_evidence_classification",
    "intervention_assessment",
    "intervention_message",
    "next_action_recommendation",
]

PHASE1_PLUS_CORE = [
    "commitment_extraction",
    "finance_extraction",
    "intent_routing",
    "memory_extraction",
    "goal_extraction",
    "core_evidence_classification",
]


def _make_lm(model_id: str, api_base: str, api_key: str, max_tokens: int) -> dspy.LM:
    return dspy.LM(
        f"openai/{model_id}",
        api_base=api_base,
        api_key=api_key,
        temperature=0.0,
        max_tokens=max_tokens,
    )


def _evaluate_split(prog: Any, rows: list[dict[str, Any]], examples: list[dspy.Example]) -> tuple[dict[str, Any], list[Any]]:
    preds: list[Any] = []
    t0 = time.perf_counter()
    for ex in examples:
        try:
            out = prog(input=ex.input, context=ex.context)
            preds.append(out.output)
        except Exception:
            preds.append(None)
    elapsed = round(time.perf_counter() - t0, 2)
    agg = aggregate(rows, preds)
    agg["elapsed_seconds"] = elapsed
    return agg, preds


def _extract_demos(prog: Any) -> list[dict[str, Any]]:
    demos_out: list[dict[str, Any]] = []
    for predictor in prog.predictors():
        for d in getattr(predictor, "demos", []) or []:
            inp = getattr(d, "input", None)
            ctx = getattr(d, "context", None)
            out = getattr(d, "output", None)
            if isinstance(inp, dict) and isinstance(ctx, dict) and isinstance(out, dict):
                demos_out.append({"input": inp, "context": ctx, "output": out})
    return demos_out


def _extract_instructions(prog: Any, capability: str) -> str:
    """Extract signature instructions without the appended JSON schema suffix."""
    default_inst = str(INSTRUCTIONS[capability])
    for predictor in prog.predictors():
        sig = getattr(predictor, "signature", None)
        inst = getattr(sig, "instructions", None) if sig is not None else None
        if isinstance(inst, str) and inst.strip():
            marker = " Output JSON schema:"
            cleaned = inst.split(marker, 1)[0].strip() if marker in inst else inst.strip()
            if cleaned:
                return cleaned
    return default_inst


def _attach_demos(prog: Any, demos: list[dict[str, Any]]) -> Any:
    dspy_demos = [
        dspy.Example(input=d["input"], context=d["context"], output=d["output"]).with_inputs("input", "context")
        for d in demos
    ]
    for predictor in prog.predictors():
        predictor.demos = dspy_demos
    return prog


def run_teacher_stage(
    capability: str,
    *,
    teacher_model: str,
    api_base: str,
    api_key: str,
    teacher_max_tokens: int = 3072,
    max_bootstrapped: int = 3,
    max_labeled: int = 3,
) -> dict[str, Any]:
    """
    Stage 1 (Teacher):
    - Evaluates teacher baseline on validation (quality ceiling).
    - Bootstraps metric-verified demonstrations on training split only.
    - Saves candidate teacher demos to results/<capability>_teacher.json for student evaluation.
    """
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    teacher_lm = _make_lm(teacher_model, api_base, api_key, max_tokens=teacher_max_tokens)
    dspy.configure(lm=teacher_lm)

    train_rows = load(capability, "training", allow_test=False)
    val_rows = load(capability, "validation", allow_test=False)
    train_ex = to_examples(train_rows)
    val_ex = to_examples(val_rows)

    print(f"[TEACHER:{capability}] model={teacher_model} dataset_v={DATASET_VERSION} train={len(train_ex)} val={len(val_ex)}")

    base_prog = program(capability)
    teacher_base_metrics, _ = _evaluate_split(base_prog, val_rows, val_ex)
    print(f"[TEACHER:{capability}] baseline val: {json.dumps(teacher_base_metrics)}")

    opt = dspy.BootstrapFewShot(
        metric=metric,
        max_bootstrapped_demos=max_bootstrapped,
        max_labeled_demos=max_labeled,
    )
    bootstrapped_prog = opt.compile(program(capability), trainset=train_ex)
    demos = _extract_demos(bootstrapped_prog)
    teacher_tuned_metrics, _ = _evaluate_split(bootstrapped_prog, val_rows, val_ex)
    print(f"[TEACHER:{capability}] tuned    val: {json.dumps(teacher_tuned_metrics)} (demos={len(demos)})")

    out = {
        "capability": capability,
        "dataset_version": DATASET_VERSION,
        "teacher_model": teacher_model,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "train_count": len(train_ex),
        "validation_count": len(val_ex),
        "teacher_baseline": teacher_base_metrics,
        "teacher_tuned": teacher_tuned_metrics,
        "demos": demos,
    }
    path = RESULTS_DIR / f"{capability}_teacher.json"
    path.write_text(json.dumps(out, indent=2, ensure_ascii=False), encoding="utf-8")
    return out


def _passes_gate(candidate: dict[str, Any], reference: dict[str, Any]) -> bool:
    return (
        candidate["mean_score"] > reference["mean_score"]
        and candidate["critical_error_rate"] <= reference["critical_error_rate"]
        and candidate["schema_valid_rate"] >= reference["schema_valid_rate"] - 0.02
    )


def run_student_stage(
    capability: str,
    *,
    student_model: str,
    api_base: str,
    api_key: str,
    student_max_tokens: int = 1024,
    max_bootstrapped: int = 3,
    max_labeled: int = 3,
    use_teacher_demos: bool = True,
    include_mipro: bool = False,
) -> dict[str, Any]:
    """
    Stage 2 (Student):
    - Evaluates student baseline (0 demos) on validation.
    - Evaluates student with teacher-bootstrapped demos (if available) on validation.
    - Also evaluates student self-bootstrapped demos (and optional MIPROv2 light).
    - Selects winning variant strictly on student validation metrics without increasing critical errors.
    - Freezes winning runtime artifact (instructions + demos) for production loading.
    """
    ARTIFACTS_DIR.mkdir(parents=True, exist_ok=True)
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)

    student_lm = _make_lm(student_model, api_base, api_key, max_tokens=student_max_tokens)
    dspy.configure(lm=student_lm)

    train_rows = load(capability, "training", allow_test=False)
    val_rows = load(capability, "validation", allow_test=False)
    train_ex = to_examples(train_rows)
    val_ex = to_examples(val_rows)

    print(f"[STUDENT:{capability}] model={student_model} dataset_v={DATASET_VERSION} train={len(train_ex)} val={len(val_ex)}")

    base_inst = str(INSTRUCTIONS[capability])
    base_prog = program(capability)
    base_metrics, _ = _evaluate_split(base_prog, val_rows, val_ex)
    print(f"[STUDENT:{capability}] baseline          val: {json.dumps(base_metrics)}")

    teacher_path = RESULTS_DIR / f"{capability}_teacher.json"
    teacher_data = json.loads(teacher_path.read_text(encoding="utf-8")) if (use_teacher_demos and teacher_path.exists()) else None

    candidates: list[tuple[str, dict[str, Any], list[dict[str, Any]], str]] = [
        ("baseline", base_metrics, [], base_inst),
    ]

    # Candidate A: Teacher-bootstrapped demos (distilled from larger teacher model)
    teacher_distilled_metrics: dict[str, Any] | None = None
    if teacher_data and teacher_data.get("demos"):
        distilled_prog = _attach_demos(program(capability), teacher_data["demos"])
        teacher_distilled_metrics, _ = _evaluate_split(distilled_prog, val_rows, val_ex)
        print(f"[STUDENT:{capability}] teacher_distilled val: {json.dumps(teacher_distilled_metrics)}")
        candidates.append(("teacher_distilled", teacher_distilled_metrics, teacher_data["demos"], base_inst))

    # Candidate B: Always compare self-bootstrapped demos too so we pick the true best on student
    opt = dspy.BootstrapFewShot(
        metric=metric,
        max_bootstrapped_demos=max_bootstrapped,
        max_labeled_demos=max_labeled,
    )
    self_prog = opt.compile(program(capability), trainset=train_ex)
    self_demos = _extract_demos(self_prog)
    self_inst = _extract_instructions(self_prog, capability)
    self_tuned_metrics, _ = _evaluate_split(self_prog, val_rows, val_ex)
    print(f"[STUDENT:{capability}] self_tuned        val: {json.dumps(self_tuned_metrics)}")
    candidates.append(("self_tuned", self_tuned_metrics, self_demos, self_inst))

    # Candidate C (optional): MIPROv2 light (splits trainset internally, never sees held-out validation)
    mipro_metrics: dict[str, Any] | None = None
    if include_mipro:
        mipro = dspy.MIPROv2(
            metric=metric,
            auto="light",
            num_threads=1,
            max_bootstrapped_demos=max_bootstrapped,
            max_labeled_demos=max_labeled,
        )
        mipro_prog = mipro.compile(
            program(capability),
            trainset=train_ex,
            valset=None,
            minibatch=False,
            requires_permission_to_run=False,
        )
        mipro_demos = _extract_demos(mipro_prog)
        mipro_inst = _extract_instructions(mipro_prog, capability)
        mipro_metrics, _ = _evaluate_split(mipro_prog, val_rows, val_ex)
        print(f"[STUDENT:{capability}] mipro_light       val: {json.dumps(mipro_metrics)}")
        candidates.append(("mipro_light", mipro_metrics, mipro_demos, mipro_inst))

    # Select best candidate that passes the safety gate relative to baseline
    best_name, best_metrics, best_demos, best_inst = "baseline", base_metrics, [], base_inst
    for name, m, demos, inst in candidates[1:]:
        if _passes_gate(m, base_metrics):
            if m["mean_score"] > best_metrics["mean_score"] or (
                m["mean_score"] == best_metrics["mean_score"]
                and m["critical_error_rate"] < best_metrics["critical_error_rate"]
            ):
                best_name, best_metrics, best_demos, best_inst = name, m, demos, inst

    artifact_path = ARTIFACTS_DIR / f"{capability}.v1.json"
    artifact = {
        "capability": capability,
        "version": "v1",
        "dataset_version": DATASET_VERSION,
        "selected_variant": best_name,
        "model_tested": student_model,
        "teacher_model": teacher_data["teacher_model"] if teacher_data else None,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "instructions": best_inst,
        "output_schema": schema(capability)["output"],
        "demos": best_demos,
        "validation_metrics": best_metrics,
        "teacher_validation_ceiling": teacher_data["teacher_baseline"] if teacher_data else None,
    }
    artifact_path.write_text(json.dumps(artifact, indent=2, ensure_ascii=False), encoding="utf-8")

    report = {
        "capability": capability,
        "dataset_version": DATASET_VERSION,
        "model": student_model,
        "teacher_model": teacher_data["teacher_model"] if teacher_data else None,
        "train_count": len(train_ex),
        "validation_count": len(val_ex),
        "baseline": base_metrics,
        "teacher_distilled": teacher_distilled_metrics,
        "tuned": teacher_distilled_metrics or self_tuned_metrics or base_metrics,
        "self_tuned": self_tuned_metrics,
        "mipro_light": mipro_metrics,
        "teacher_ceiling": teacher_data["teacher_baseline"] if teacher_data else None,
        "selected": best_name,
        "artifact_path": str(artifact_path),
    }
    report_path = RESULTS_DIR / f"{capability}_eval.json"
    report_path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"[STUDENT:{capability}] selected={best_name} -> froze {artifact_path}")
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description="DSPy dev-time teacher-student optimization for Pacteus")
    parser.add_argument("--capability", type=str, default=None)
    parser.add_argument("--all-phase0", action="store_true", help="commitment_extraction & finance_extraction")
    parser.add_argument("--all-phase1", action="store_true", help="Phase 1 chat capabilities + core_evidence_classification")
    parser.add_argument("--all", action="store_true", help="All 11 production capabilities")
    parser.add_argument("--stage", choices=["teacher", "student", "both"], default="both")
    parser.add_argument("--teacher-model", type=str, default="gpt-oss-20b")
    parser.add_argument("--student-model", type=str, default=None)
    parser.add_argument("--model", type=str, default="meta-llama-3.1-8b-instruct", help="Alias for --student-model")
    parser.add_argument("--teacher-max-tokens", type=int, default=3072)
    parser.add_argument("--student-max-tokens", type=int, default=1024)
    parser.add_argument("--api-base", type=str, default="http://localhost:1234/v1")
    parser.add_argument("--api-key", type=str, default="lm-studio")
    parser.add_argument("--dataset-dir", type=str, default=None, help="Override path to personal_os_evaluation directory")
    parser.add_argument("--no-teacher-demos", action="store_true", help="Skip saved teacher demos during student stage")
    parser.add_argument("--include-mipro", action="store_true", help="Also evaluate MIPROv2 (light) on student stage")
    args = parser.parse_args()

    if args.dataset_dir:
        _init_dataset_modules(Path(args.dataset_dir))

    student_model = args.student_model or args.model

    if args.all:
        caps = ALL_PROD_CAPABILITIES
    elif args.all_phase1:
        caps = PHASE1_PLUS_CORE
    elif args.all_phase0:
        caps = ["commitment_extraction", "finance_extraction"]
    elif args.capability:
        caps = [args.capability]
    else:
        caps = ["commitment_extraction", "finance_extraction"]

    teacher_reports: list[dict[str, Any]] = []
    student_reports: list[dict[str, Any]] = []

    if args.stage in {"teacher", "both"}:
        for cap in caps:
            teacher_reports.append(
                run_teacher_stage(
                    cap,
                    teacher_model=args.teacher_model,
                    api_base=args.api_base,
                    api_key=args.api_key,
                    teacher_max_tokens=args.teacher_max_tokens,
                )
            )

    if args.stage in {"student", "both"}:
        for cap in caps:
            student_reports.append(
                run_student_stage(
                    cap,
                    student_model=student_model,
                    api_base=args.api_base,
                    api_key=args.api_key,
                    student_max_tokens=args.student_max_tokens,
                    use_teacher_demos=not args.no_teacher_demos,
                    include_mipro=args.include_mipro,
                )
            )

    if teacher_reports:
        print("\n=== Teacher Summary ===")
        for r in teacher_reports:
            tb, tt = r["teacher_baseline"], r["teacher_tuned"]
            print(
                f"{r['capability']}: teacher_base={tb['mean_score']:.3f} (sv={tb['schema_valid_rate']:.2f}, crit={tb['critical_error_rate']:.2f}) "
                f"-> teacher_tuned={tt['mean_score']:.3f} (demos={len(r['demos'])})"
            )

    if student_reports:
        print("\n=== Student Selection Summary ===")
        for r in student_reports:
            sel = r["selected"]
            chosen = r.get(sel) or r["baseline"]
            td = r["teacher_distilled"]["mean_score"] if r["teacher_distilled"] else float("nan")
            print(
                f"{r['capability']}: selected={sel} | base={r['baseline']['mean_score']:.3f} "
                f"| teacher_distilled={td:.3f} | chosen_sv={chosen['schema_valid_rate']:.2f} "
                f"| chosen_crit={chosen['critical_error_rate']:.2f}"
            )


if __name__ == "__main__":
    main()
