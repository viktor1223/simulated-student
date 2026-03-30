---
title: Research Roadmap
description: >-
  What's needed to turn this work into a full publication, with prioritized
  experiments and estimated scope.
author: Viktor Ciroski
ms.date: 2026-03-30
ms.topic: overview
keywords:
  - research roadmap
  - simulated student
  - publication plan
  - ablation study
  - real student validation
---

## Current status

The simulated student passes all internal validation criteria and produces
metrics consistent with published SOTA on 6 of 8 benchmarks. Two benchmarks
(instruction sensitivity and negative transfer) are novel contributions with
no prior published baselines.

The work is currently at **workshop paper / arXiv preprint** readiness. The
path to a full venue paper (e.g., AIED, LAK, EDM) requires the studies below.

## Priority 1: Ablation study

**Purpose:** Demonstrate that each component of the model contributes
meaningfully and that the model is not overfit to its parameters.

**Experiments:**

* Remove conditional learning (revert to v2: all instruction helps equally).
  Measure discrimination loss.
* Remove confusion model (no cumulative harm from wrong instruction). Measure
  negative transfer loss.
* Remove prerequisite gating. Measure learning curve shape changes.
* Remove consolidation tracking. Measure instruction sensitivity changes.

**Expected outcome:** Each ablation should degrade at least one benchmark
metric by a meaningful amount (d > 0.3). If removing a component has no
effect, it should be removed from the final model.

**Scope:** 1-2 days of experiment coding and analysis.

## Priority 2: Sensitivity analysis

**Purpose:** Show that results are robust to parameter choices, not artifacts
of specific values.

**Experiments:**

* Sweep `correct_target_learning_bonus` from 1.0 to 5.0 (currently 2.5)
* Sweep `wrong_target_reinforcement` from 0.05 to 0.50 (currently 0.20)
* Sweep `confusion_threshold` from 1.0 to 5.0 (currently 2.0)
* For each sweep, re-run all 8 benchmarks and plot metric stability curves

**Expected outcome:** Metrics should be robust across a reasonable range.
Sharp phase transitions at specific parameter values would indicate fragility
and need discussion.

**Scope:** 1-2 days of scripting and plotting.

## Priority 3: Real student validation (pilot study)

**Purpose:** The single most important missing piece. Validates that the
simulated student's behaviors correlate with actual student behaviors.

**Design:**

* Recruit 20-30 middle school algebra students through an existing tutoring
  platform or school partnership
* Have each student work through 10-15 algebra problems with a tutor
* Record their responses, misconceptions exhibited, and learning trajectories
* Generate matched simulated students (same initial p_know and misconception
  profile, estimated from first 3-5 responses)
* Compare: error recurrence rate, misconception consistency, learning curve
  shape, sessions to resolution

**Key metric:** Correlation between simulated and real student learning
trajectories. Even r = 0.5 would be a strong result for this type of model.

**Scope:** Requires IRB approval, student recruitment, data collection (4-8
weeks), analysis (1 week).

**Note:** This is the blocker for a full conference paper. Without real
student data, the paper's contribution is limited to "we built a thing with
nice properties" rather than "we built a thing that matches reality."

## Priority 4: Second domain (generalizability)

**Purpose:** Demonstrate the architecture works beyond algebra.

**Candidate domains:**

* **Physics misconceptions** (force and motion). Well-documented misconception
  taxonomy (Halloun & Hestenes, 1985). Would require a new knowledge graph
  and problem bank.
* **Programming misconceptions** (Python). Would enable direct BEAGLE
  comparison. MalAlgoPy-style graph representation could be adapted.
* **Reading comprehension.** Very different domain, would be a strong
  generalizability claim if it works.

**Scope:** 2-3 days per domain for knowledge graph + problem bank creation,
1 day for validation experiments.

## Priority 5: Downstream utility proof

**Purpose:** Show that using the simulated student to evaluate a tutoring
system produces meaningful signal for system improvement.

**Design:**

* Build two versions of a misconception classifier: a good one and a bad one
* Run both through 1000 simulated tutoring sessions
* Measure the gap in student learning outcomes
* Then run both through a real tutoring session (ties to Priority 3)
* Show that the simulated gap predicts the real gap

**Scope:** Depends on Priority 3 completion. The simulation part is 1-2 days;
the real validation requires the pilot study.

## Publication targets

| Target | Readiness | Requirements |
|--------|-----------|-------------|
| arXiv preprint | Ready now | Clean up, add related work section |
| AIED 2027 workshop | Ready now | Ablation + sensitivity analysis |
| LAK 2027 (full paper) | Needs Priority 1-3 | Ablation + sensitivity + pilot study |
| AIED 2027 (full paper) | Needs Priority 1-4 | All above + second domain |
| EDM 2027 (full paper) | Needs Priority 1-3 | Ablation + sensitivity + pilot study |

## Related work for the paper

The paper should position this work at the intersection of three threads:

1. **Simulated students for tutoring evaluation** (BEAGLE, Scarlatos, SimStudent, MalAlgoPy)
2. **Knowledge tracing models** (BKT, DKT, AKT, DKVMN)
3. **Misconception modeling in education** (BUGGY, Repair Theory, MaE Dataset)

The key argument is: existing simulated students model *what* students know
(knowledge tracing) or *how* they fail (misconception catalogs), but not
*how instruction quality affects learning outcomes*. Our model is the first
to combine all three, enabling its use as a discrimination instrument for
tutoring system evaluation.
