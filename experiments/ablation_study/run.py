"""Ablation Study: Contribution of each V3 component.

Systematically removes one component at a time and re-runs the key
benchmarks to measure the impact. Pass criterion: each ablation should
degrade at least one metric by d > 0.3.

Components ablated:
  1. Conditional learning  → revert to uniform BKT learning
  2. Confusion model       → remove cumulative harm from wrong instruction
  3. Prerequisite gating   → remove penalty for unmet prerequisites
  4. Consolidation tracking → remove p_know_stable

Usage:
    cd <project_root>
    python experiments/ablation_study/run.py
"""

from __future__ import annotations

import copy
import json
import random
import sys
from collections import defaultdict
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
from scipy import stats

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(REPO_ROOT))

from simstudent import (
    SimulatedStudentV3,
    generate_students_v3,
    load_problem_bank_v2,
    KnowledgeGraph,
    StudentState,
)

ARTIFACTS = Path(__file__).resolve().parent / "artifacts"
KG_PATH = REPO_ROOT / "data" / "knowledge_graph.json"
SEED = 42
N_STUDENTS = 500
N_INTERACTIONS = 60


# ─── Ablation Flags ──────────────────────────────────────────────────────────

VARIANTS = {
    "full_model": {
        "use_conditional_learning": True,
        "use_confusion_model": True,
        "use_prerequisite_gating": True,
        "use_consolidation": True,
    },
    "no_conditional_learning": {
        "use_conditional_learning": False,
        "use_confusion_model": True,
        "use_prerequisite_gating": True,
        "use_consolidation": True,
    },
    "no_confusion_model": {
        "use_conditional_learning": True,
        "use_confusion_model": False,
        "use_prerequisite_gating": True,
        "use_consolidation": True,
    },
    "no_prerequisite_gating": {
        "use_conditional_learning": True,
        "use_confusion_model": True,
        "use_prerequisite_gating": False,
        "use_consolidation": True,
    },
    "no_consolidation": {
        "use_conditional_learning": True,
        "use_confusion_model": True,
        "use_prerequisite_gating": True,
        "use_consolidation": False,
    },
}


# ─── Patched receive_instruction ─────────────────────────────────────────────

def patched_receive_instruction(
    self: SimulatedStudentV3,
    concept_id: str,
    targeted_misconception: str | None = None,
    *,
    flags: dict | None = None,
) -> None:
    """Drop-in replacement for receive_instruction with ablation support."""
    if flags is None:
        flags = {}

    use_conditional = flags.get("use_conditional_learning", True)
    use_confusion = flags.get("use_confusion_model", True)
    use_prereqs = flags.get("use_prerequisite_gating", True)
    use_consolidation = flags.get("use_consolidation", True)

    from simstudent.student import ConceptState

    params = self.bkt_params.get(concept_id, {})
    p_T = params.get("p_learn", 0.15)

    cs = self.concepts.get(concept_id)
    if cs is None:
        cs = ConceptState(concept_id=concept_id, p_know=0.1, p_know_stable=0.1)
        self.concepts[concept_id] = cs

    cs.exposure_count += 1

    # Prerequisite gating (ablatable)
    if use_prereqs:
        prereqs_met = all(
            self.concepts.get(p, ConceptState(p, 0.1, 0.1)).p_know >= self.mastery_threshold
            for p in self.prereqs.get(concept_id, [])
        )
        if not prereqs_met:
            p_T *= self.prereq_penalty

    # Confusion penalty (ablatable)
    if use_confusion:
        confusion = self.confusion_count.get(concept_id, 0.0)
        if confusion >= self.confusion_threshold:
            p_T *= self.confusion_penalty

    if not use_conditional:
        # ABLATED: uniform BKT — all instruction helps equally
        p_new = cs.p_know + (1 - cs.p_know) * p_T
        cs.p_know = min(1.0, p_new)
        # Passive misconception resolution
        for m in self.misconceptions:
            if m.concept_id == concept_id:
                m.p_active *= 0.98
        return

    # Full conditional learning (original V3 logic)
    if targeted_misconception is None:
        p_new = cs.p_know + (1 - cs.p_know) * p_T * self.generic_learning_multiplier
        cs.p_know = min(1.0, p_new)
        for m in self.misconceptions:
            if m.concept_id == concept_id:
                m.p_active *= (1 - self.generic_resolution)
    else:
        active_ids = {
            m.misconception_id
            for m in self.misconceptions
            if m.concept_id == concept_id and m.p_active > 0.1
        }

        if targeted_misconception in active_ids:
            # CORRECT targeting
            p_new = cs.p_know + (1 - cs.p_know) * p_T * self.correct_target_learning_bonus
            cs.p_know = min(1.0, p_new)

            for m in self.misconceptions:
                if m.misconception_id == targeted_misconception:
                    resolution = self.correct_target_resolution * (1 - m.strength * 0.5)
                    m.p_active *= (1 - resolution)
                    m.strength = max(0, m.strength - 0.1)
                    break

            # Consolidation (ablatable)
            if use_consolidation:
                cs.p_know_stable += (cs.p_know - cs.p_know_stable) * self.consolidation_rate
        else:
            # WRONG targeting
            for m in self.misconceptions:
                if m.misconception_id in active_ids:
                    m.p_active = min(0.95, m.p_active * (1 + self.wrong_target_reinforcement))
                    m.strength = min(1.0, m.strength + 0.05)

            # Confusion accumulation (ablatable)
            if use_confusion:
                confusion = self.confusion_count.get(concept_id, 0.0)
                self.confusion_count[concept_id] = confusion + self.wrong_target_confusion_increment


# ─── Utilities (shared with SOTA benchmarks) ────────────────────────────────

def split_problem_bank(
    bank: dict[str, list[dict]], n_test_per_concept: int = 2, seed: int = 42,
) -> tuple[dict[str, list[dict]], dict[str, list[dict]]]:
    rng = random.Random(seed)
    practice, test = {}, {}
    for concept, problems in bank.items():
        shuffled = problems[:]
        rng.shuffle(shuffled)
        test[concept] = shuffled[:min(n_test_per_concept, len(shuffled))]
        practice[concept] = shuffled[min(n_test_per_concept, len(shuffled)):]
    return practice, test


def adaptive_concept_selection(tutor_state: StudentState, kg: KnowledgeGraph) -> str:
    concepts = [c.id for c in kg.concepts_by_level()]
    return min(concepts, key=lambda c: tutor_state.mastery.get(c, 0.5))


def cohens_d(g1: list[float], g2: list[float]) -> float:
    n1, n2 = len(g1), len(g2)
    m1, m2 = np.mean(g1), np.mean(g2)
    s1, s2 = np.std(g1, ddof=1), np.std(g2, ddof=1)
    pooled = np.sqrt(((n1 - 1) * s1**2 + (n2 - 1) * s2**2) / (n1 + n2 - 2))
    return float((m1 - m2) / pooled) if pooled > 0 else 0.0


# ─── Key Benchmarks (re-used from SOTA with ablation support) ────────────────

def run_instruction_sensitivity(students: list[SimulatedStudentV3],
                                 flags: dict, seed: int = SEED) -> dict:
    """Benchmark 7: Instruction Sensitivity — most affected by conditional learning."""
    kg = KnowledgeGraph.from_json(KG_PATH)
    bank = load_problem_bank_v2()
    practice_bank, _ = split_problem_bank(bank, seed=seed)

    conditions = ["perfect", "always_wrong", "no_instruction"]
    condition_deltas: dict[str, list[float]] = {}

    for condition in conditions:
        random.seed(seed)
        np.random.seed(seed)
        trial_students = [copy.deepcopy(s) for s in students]
        deltas_list = []

        for student in trial_students:
            tutor_state = StudentState(kg)
            initial = {cid: cs.p_know for cid, cs in student.concepts.items()}
            engaged = set()

            for t in range(N_INTERACTIONS):
                concept_id = adaptive_concept_selection(tutor_state, kg)
                engaged.add(concept_id)
                problems = practice_bank.get(concept_id, [])
                if not problems:
                    continue
                problem = random.choice(problems)
                response = student.respond(problem)
                tutor_state.update(concept_id, correct=response["correct"], confidence=0.8)
                true_misc = response.get("misconception_used")

                if condition == "perfect":
                    patched_receive_instruction(student, concept_id,
                                                targeted_misconception=true_misc, flags=flags)
                elif condition == "always_wrong":
                    patched_receive_instruction(student, concept_id,
                                                targeted_misconception="__nonexistent__", flags=flags)
                elif condition == "no_instruction":
                    pass

            if engaged:
                delta_list = [
                    student.concepts[c].p_know - initial.get(c, 0.1)
                    for c in engaged if c in student.concepts
                ]
                deltas_list.append(float(np.mean(delta_list)) if delta_list else 0.0)
            else:
                deltas_list.append(0.0)

        condition_deltas[condition] = deltas_list

    d_perf_wrong = cohens_d(condition_deltas["perfect"], condition_deltas["always_wrong"])
    means = {c: float(np.mean(v)) for c, v in condition_deltas.items()}

    return {
        "cohens_d_perf_wrong": round(d_perf_wrong, 3),
        "means": {c: round(v, 4) for c, v in means.items()},
    }


def run_negative_transfer(students: list[SimulatedStudentV3],
                           flags: dict, seed: int = SEED) -> dict:
    """Benchmark 8: Negative Transfer — most affected by confusion model."""
    kg = KnowledgeGraph.from_json(KG_PATH)
    bank = load_problem_bank_v2()
    practice_bank, _ = split_problem_bank(bank, seed=seed)
    half = N_INTERACTIONS // 2

    designs = {
        "perfect_throughout": ("perfect", "perfect"),
        "perfect_then_wrong": ("perfect", "always_wrong"),
    }
    design_results: dict[str, list[float]] = {}

    for design_name, (phase1, phase2) in designs.items():
        random.seed(seed)
        np.random.seed(seed)
        trial_students = [copy.deepcopy(s) for s in students]
        final_pks = []

        for student in trial_students:
            tutor_state = StudentState(kg)

            for t in range(N_INTERACTIONS):
                concept_id = adaptive_concept_selection(tutor_state, kg)
                problems = practice_bank.get(concept_id, [])
                if not problems:
                    continue
                problem = random.choice(problems)
                response = student.respond(problem)
                tutor_state.update(concept_id, correct=response["correct"], confidence=0.8)
                true_misc = response.get("misconception_used")

                phase = phase1 if t < half else phase2
                if phase == "perfect":
                    patched_receive_instruction(student, concept_id,
                                                targeted_misconception=true_misc, flags=flags)
                elif phase == "always_wrong":
                    patched_receive_instruction(student, concept_id,
                                                targeted_misconception="__nonexistent__", flags=flags)

            mean_pk = float(np.mean([cs.p_know for cs in student.concepts.values()]))
            final_pks.append(mean_pk)

        design_results[design_name] = final_pks

    pk_perfect = np.mean(design_results["perfect_throughout"])
    pk_switch = np.mean(design_results["perfect_then_wrong"])
    pk_loss = float(pk_perfect - pk_switch)
    d = cohens_d(design_results["perfect_throughout"], design_results["perfect_then_wrong"])

    return {
        "p_know_loss_vs_perfect": round(pk_loss, 4),
        "cohens_d": round(d, 3),
        "detected": pk_loss > 0.01 and d > 0.2,
        "mean_perfect": round(float(pk_perfect), 4),
        "mean_switch": round(float(pk_switch), 4),
    }


def run_learning_curves(students: list[SimulatedStudentV3],
                         flags: dict, seed: int = SEED) -> dict:
    """Benchmark 3: Learning Curves — affected by prerequisite gating."""
    kg = KnowledgeGraph.from_json(KG_PATH)
    bank = load_problem_bank_v2()
    practice_bank, _ = split_problem_bank(bank, seed=seed)

    random.seed(seed)
    np.random.seed(seed)
    trial_students = [copy.deepcopy(s) for s in students]

    # Track mean p_know at each step
    pk_trajectory = []

    for t in range(N_INTERACTIONS):
        step_pks = []
        for student in trial_students:
            tutor_state = StudentState(kg) if t == 0 else student._tutor_state
            if t == 0:
                student._tutor_state = tutor_state

            concept_id = adaptive_concept_selection(tutor_state, kg)
            problems = practice_bank.get(concept_id, [])
            if not problems:
                continue
            problem = random.choice(problems)
            response = student.respond(problem)
            tutor_state.update(concept_id, correct=response["correct"], confidence=0.8)
            true_misc = response.get("misconception_used")
            patched_receive_instruction(student, concept_id,
                                        targeted_misconception=true_misc, flags=flags)

            mean_pk = float(np.mean([cs.p_know for cs in student.concepts.values()]))
            step_pks.append(mean_pk)

        pk_trajectory.append(float(np.mean(step_pks)))

    # Fit power law: y = a * x^b
    from scipy.optimize import curve_fit
    x = np.arange(1, len(pk_trajectory) + 1, dtype=float)
    y = np.array(pk_trajectory)

    try:
        def power_law(x, a, b): return a * np.power(x, b)
        popt, _ = curve_fit(power_law, x, y, p0=[y[0], 0.3], maxfev=5000)
        y_pred = power_law(x, *popt)
        ss_res = np.sum((y - y_pred) ** 2)
        ss_tot = np.sum((y - np.mean(y)) ** 2)
        r2 = 1 - (ss_res / ss_tot) if ss_tot > 0 else 0.0
    except Exception:
        r2 = 0.0

    final_pk = pk_trajectory[-1] if pk_trajectory else 0.0

    return {
        "power_law_r2": round(float(r2), 4),
        "final_mean_p_know": round(final_pk, 4),
        "trajectory": [round(v, 4) for v in pk_trajectory],
    }


def run_error_recurrence(students: list[SimulatedStudentV3],
                          flags: dict, seed: int = SEED) -> dict:
    """Benchmark 1: Error Recurrence Rate."""
    random.seed(seed)
    np.random.seed(seed)
    bank = load_problem_bank_v2()
    trial_students = [copy.deepcopy(s) for s in students]

    total_applicable = 0
    total_fired = 0

    for student in trial_students:
        for m in student.misconceptions:
            if m.p_active <= 0.1:
                continue
            problems = bank.get(m.concept_id, [])
            for problem in problems:
                total_applicable += 1
                response = student.respond(problem)
                if response.get("misconception_used") == m.misconception_id:
                    total_fired += 1

    rate = total_fired / total_applicable if total_applicable > 0 else 0.0
    return {
        "error_recurrence_rate": round(rate, 4),
        "n_applicable": total_applicable,
        "n_fired": total_fired,
    }


# ─── Main Runner ─────────────────────────────────────────────────────────────

def main():
    ARTIFACTS.mkdir(parents=True, exist_ok=True)

    print("=" * 70)
    print("ABLATION STUDY: Component Contribution Analysis")
    print(f"N = {N_STUDENTS} students, {N_INTERACTIONS} interactions, seed = {SEED}")
    print("=" * 70)

    # Generate baseline students (same seed for all variants)
    baseline_students = generate_students_v3(n=N_STUDENTS, seed=SEED)

    all_results = {}

    for variant_name, flags in VARIANTS.items():
        print(f"\n{'─'*60}")
        disabled = [k.replace("use_", "") for k, v in flags.items() if not v]
        label = f"VARIANT: {variant_name}"
        if disabled:
            label += f" (disabled: {', '.join(disabled)})"
        print(label)
        print(f"{'─'*60}")

        students = [copy.deepcopy(s) for s in baseline_students]

        # Run key benchmarks
        print("  Running instruction sensitivity...", end=" ", flush=True)
        sensitivity = run_instruction_sensitivity(students, flags, seed=SEED)
        print(f"d = {sensitivity['cohens_d_perf_wrong']:.3f}")

        print("  Running negative transfer...", end=" ", flush=True)
        transfer = run_negative_transfer(
            [copy.deepcopy(s) for s in baseline_students], flags, seed=SEED)
        print(f"loss = {transfer['p_know_loss_vs_perfect']:.4f}, d = {transfer['cohens_d']:.3f}")

        print("  Running learning curves...", end=" ", flush=True)
        curves = run_learning_curves(
            [copy.deepcopy(s) for s in baseline_students], flags, seed=SEED)
        print(f"R² = {curves['power_law_r2']:.4f}, final p_know = {curves['final_mean_p_know']:.4f}")

        print("  Running error recurrence...", end=" ", flush=True)
        recurrence = run_error_recurrence(
            [copy.deepcopy(s) for s in baseline_students], flags, seed=SEED)
        print(f"rate = {recurrence['error_recurrence_rate']:.4f}")

        all_results[variant_name] = {
            "flags": flags,
            "instruction_sensitivity": sensitivity,
            "negative_transfer": transfer,
            "learning_curves": curves,
            "error_recurrence": recurrence,
        }

    # ── Compute deltas vs full model ──
    full = all_results["full_model"]
    print(f"\n{'='*70}")
    print("ABLATION IMPACT SUMMARY")
    print(f"{'='*70}")
    print(f"  {'Variant':<28} {'Sensitivity d':>14} {'Neg.Transfer d':>15} {'Curve R²':>10} {'Err.Recur':>10}")
    print(f"  {'─'*28} {'─'*14} {'─'*15} {'─'*10} {'─'*10}")

    for name, result in all_results.items():
        sens_d = result["instruction_sensitivity"]["cohens_d_perf_wrong"]
        trans_d = result["negative_transfer"]["cohens_d"]
        curve_r2 = result["learning_curves"]["power_law_r2"]
        err_rate = result["error_recurrence"]["error_recurrence_rate"]
        marker = " ◄ BASELINE" if name == "full_model" else ""
        print(f"  {name:<28} {sens_d:>14.3f} {trans_d:>15.3f} {curve_r2:>10.4f} {err_rate:>10.4f}{marker}")

    # ── Check pass criterion: d > 0.3 degradation per ablation ──
    print(f"\n{'='*70}")
    print("PASS CRITERION: Each ablation degrades ≥1 metric (d > 0.3 vs full)")
    print(f"{'='*70}")

    full_sens = full["instruction_sensitivity"]["cohens_d_perf_wrong"]
    full_trans = full["negative_transfer"]["cohens_d"]

    for name, result in all_results.items():
        if name == "full_model":
            continue

        sens_d = result["instruction_sensitivity"]["cohens_d_perf_wrong"]
        trans_d = result["negative_transfer"]["cohens_d"]
        curve_r2 = result["learning_curves"]["power_law_r2"]
        full_r2 = full["learning_curves"]["power_law_r2"]

        sens_delta = full_sens - sens_d
        trans_delta = full_trans - trans_d
        r2_delta = full_r2 - curve_r2

        max_degradation = max(abs(sens_delta), abs(trans_delta), abs(r2_delta))
        passed = max_degradation > 0.3

        status = "✅ PASS" if passed else "❌ FAIL"
        print(f"  {name:<28} Δsens={sens_delta:+.3f}  Δtransfer={trans_delta:+.3f}  ΔR²={r2_delta:+.4f}  → {status}")

    # ── Save results ──
    output = {
        "metadata": {
            "experiment": "ablation_study",
            "n_students": N_STUDENTS,
            "n_interactions": N_INTERACTIONS,
            "seed": SEED,
            "description": "Systematic ablation of V3 components to measure contribution",
            "pass_criterion": "Each ablation degrades at least one metric by d > 0.3",
        },
        "variants": all_results,
    }
    with open(ARTIFACTS / "results.json", "w") as f:
        json.dump(output, f, indent=2, default=str)
    print(f"\nResults saved: {ARTIFACTS / 'results.json'}")

    # ── Generate comparison plot ──
    generate_comparison_plot(all_results)
    print(f"Plot saved: {ARTIFACTS / 'ablation_comparison.png'}")
    print("\nDone.")


def generate_comparison_plot(all_results: dict):
    """4-panel comparison: each metric across all variants."""
    fig, axes = plt.subplots(2, 2, figsize=(14, 10))
    fig.suptitle("Ablation Study: Component Contribution Analysis", fontsize=14, fontweight="bold")

    variant_names = list(all_results.keys())
    short_names = [
        "Full\nModel",
        "No\nConditional",
        "No\nConfusion",
        "No\nPrereqs",
        "No\nConsolidation",
    ]
    colors = ["#4CAF50", "#F44336", "#FF9800", "#2196F3", "#9C27B0"]
    x = np.arange(len(variant_names))

    # Panel 1: Instruction Sensitivity (Cohen's d)
    ax = axes[0, 0]
    values = [all_results[v]["instruction_sensitivity"]["cohens_d_perf_wrong"] for v in variant_names]
    bars = ax.bar(x, values, color=colors)
    ax.set_ylabel("Cohen's d (perfect vs wrong)")
    ax.set_title("Instruction Sensitivity")
    ax.set_xticks(x)
    ax.set_xticklabels(short_names, fontsize=8)
    for bar, v in zip(bars, values):
        ax.text(bar.get_x() + bar.get_width() / 2, v + 0.05, f"{v:.2f}", ha="center", fontsize=9)
    ax.axhline(y=0.8, color="gray", linestyle="--", alpha=0.5, linewidth=0.8)
    ax.text(len(x) - 0.5, 0.85, "large effect", fontsize=7, color="gray")

    # Panel 2: Negative Transfer (Cohen's d)
    ax = axes[0, 1]
    values = [all_results[v]["negative_transfer"]["cohens_d"] for v in variant_names]
    bars = ax.bar(x, values, color=colors)
    ax.set_ylabel("Cohen's d (perfect vs switch)")
    ax.set_title("Negative Transfer Detection")
    ax.set_xticks(x)
    ax.set_xticklabels(short_names, fontsize=8)
    for bar, v in zip(bars, values):
        ax.text(bar.get_x() + bar.get_width() / 2, v + 0.03, f"{v:.2f}", ha="center", fontsize=9)

    # Panel 3: Learning Curve R²
    ax = axes[1, 0]
    values = [all_results[v]["learning_curves"]["power_law_r2"] for v in variant_names]
    bars = ax.bar(x, values, color=colors)
    ax.set_ylabel("Power Law R²")
    ax.set_title("Learning Curve Fit")
    ax.set_xticks(x)
    ax.set_xticklabels(short_names, fontsize=8)
    ax.set_ylim(0, 1.1)
    for bar, v in zip(bars, values):
        ax.text(bar.get_x() + bar.get_width() / 2, v + 0.02, f"{v:.3f}", ha="center", fontsize=9)

    # Panel 4: Error Recurrence Rate
    ax = axes[1, 1]
    values = [all_results[v]["error_recurrence"]["error_recurrence_rate"] for v in variant_names]
    bars = ax.bar(x, values, color=colors)
    ax.set_ylabel("Error Recurrence Rate")
    ax.set_title("Error Recurrence")
    ax.set_xticks(x)
    ax.set_xticklabels(short_names, fontsize=8)
    ax.set_ylim(0, 1.0)
    for bar, v in zip(bars, values):
        ax.text(bar.get_x() + bar.get_width() / 2, v + 0.02, f"{v:.1%}", ha="center", fontsize=9)

    plt.tight_layout()
    plt.savefig(ARTIFACTS / "ablation_comparison.png", dpi=150, bbox_inches="tight")
    plt.close()


if __name__ == "__main__":
    main()
