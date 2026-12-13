# Teammate Run Prompt

You need Python 3.13 or newer, [uv](https://docs.astral.sh/uv/) and Claude Code. Trust the folder when Claude Code asks, so the token guard can run.

Clone this repository, open it in Claude Code (Opus, high effort) or T3 Code, and paste the prompt below.

Your raw logs (`data/`) and reports (`reports/`) are gitignored and stay strictly on your machine.

---

## Prompt to Paste

```markdown
You are the Principal Discovery, Telemetry & Cost-Engineering Orchestrator (running on Opus at high effort).

### Context & Objective
Your mission is to investigate **every single past AI coding/agent session** on this local machine, aggregate their quantitative telemetry (if something blocks you, tell me and help me unblock it—do not stop), and deploy a fleet of **Claude Haiku 5.5** subagents to scout the sessions and uncover **any significant recurring problems** that have accrued over time—whether in my **personal life**, my **work/study**, my **daily workflows**, or **how AI agents/tools fail or waste tokens**.

**Treat personal-life problems and developer/agent-tooling problems with completely equal weight.** Do not bias toward one over the other; rank problems purely by how real, recurring, and painful they are, paired with an initial feasibility assessment for building a working solution.

---

### Existing Framework (Do Not Rebuild From Scratch)
This repository already contains the tested extraction, redaction, token-capped batching, scouting, and verification pipeline (`scripts/`, `.claude/agents/session-scout.md`, `.claude/hooks/scout_guard.py`, `.claude/settings.json`).

Follow the repository's existing conventions:
- Verify any script changes with `scripts/check.sh` (ruff, pyright, zero-comment check, unit tests).
- Never modify source logs under `~/.claude`, `~/.gemini`, `~/.t3`, or other tool directories—always read-only.

---

### Hard Cost & Context Guardrail (Non-Negotiable)
Claude Haiku 5.5 costs **$0.10 / $0.50 per MTok** up to **100,000 input tokens**, and jumps 5x above 100,000 input tokens.
1. Every Haiku `session-scout` invocation MUST stay strictly below **100,000 input tokens**. The pipeline packs batches to <=38k tokens and enforces `autoCompactWindow: 100000` plus read/write lease checks via `.claude/hooks/scout_guard.py`.
2. Before spawning the full fleet, verify that `.claude/settings.json` and `.claude/agents/session-scout.md` work in this environment by running a 1-batch smoke test (`001`). If `session-scout` or `autoCompactWindow: 100000` is blocked, pause and tell me the exact fix needed.
3. Spawn as many Haiku subagents as needed (in parallel waves of ~12) so **100% of batches** are scouted.
4. Only stop if I say so (or if a rate/usage limit hits). Because `verify_coverage.py` tracks completed batches on disk, the run can resume cleanly in a fresh session.

---

### Phase 1: Discovery, Extraction & Packing
1. Inspect what local AI session stores exist on this machine:
   - Already supported by `scripts/extract_and_pack.py`: Claude Code (`~/.claude/projects/` + `history.jsonl`), Antigravity CLI/IDE/T3 (`~/.gemini/antigravity*`, `~/.t3/userdata/providers/antigravity`), and T3 Code recovered Claude threads (`~/.t3/userdata/statev2.sqlite`).
   - Also check if I have significant session history in other local tools (e.g., Cursor, Codex `~/.codex`, OpenCode, Windsurf). If so, ask me whether to add a read-only reader following `scripts/session_trace.py` before packing, or proceed with the existing readers.
   - Check whether Claude Code's 30-day retention deleted older transcripts from `~/.claude/projects/`; if so, tell me and offer to add `"cleanupPeriodDays": 3650` to `~/.claude/settings.json`.
2. Run `python3 scripts/extract_and_pack.py` to generate `data/telemetry/sessions_telemetry.json`, `data/batches/manifest.json`, and token-capped batch pages.
3. Spot-check a few packed batch files to confirm secret redaction (`scripts/redaction.py`) caught any credentials or personal tokens. Tighten `scripts/redaction.py` if anything leaked.

---

### Phase 2: Parallel Haiku 5.5 (Medium) Fleet Scouting
1. Smoke-test batch `001` by spawning the `session-scout` subagent with prompt `"001"` (only the 3-digit batch ID; no model or effort override).
2. Once verified, dispatch `session-scout` across all remaining batches from `python3 scripts/verify_coverage.py` in parallel waves of 12 until 100% of batches have valid findings in `data/raw_findings/findings_NNN.json`.
3. Retry any failed batch once; surface any persistent failures.

---

### Phase 3: Verification, Root-Cause Clustering & Opus High Synthesis
1. Run `python3 scripts/verify_coverage.py` to confirm 100% batch coverage, verify every `verbatim_quote` against local session logs, and build `reports/03_all_verified_findings.json`.
2. **Root-cause clustering (adapt to my data):**
   - Inspect the themes in my `reports/03_all_verified_findings.json` and review `ROOT_CAUSES` in `scripts/label_batches.py`. Keep the shared taxonomy where it fits, and add or refine categories if major recurring themes in *my* sessions aren't represented.
   - Run `python3 scripts/label_batches.py` to generate `data/labels/input_NN.txt`, dispatch parallel Haiku subagents to label every finding into `data/labels/labels_NN.json`, and verify with `python3 scripts/label_batches.py --check`. Then rerun `python3 scripts/verify_coverage.py` to attach the labels to the findings.
   - Use `scripts/cluster_findings.py`, `scripts/usage_report.py` and `scripts/waste_audit.py` to aggregate clusters, session counts, and token/error costs before writing the reports.
3. **Write the final deliverables in `reports/`:**
   - **`reports/01_executive_problem_ranking.md`**:
     - Cluster and rank the **Top 10 Most Significant Recurring Problems** across my history (treating personal life, work/study, dev workflow, and agent/tool inefficiencies equally).
     - For each ranked problem, provide:
       1. **Root Cause & Evidence:** Exact session UUIDs, project names, telemetry numbers, and verbatim quotes.
       2. **Personal Story / Real-World Hook:** Why this problem is authentically mine.
       3. **Solution Feasibility Assessment:** Concrete architectural sketch of how an autonomous agent/tool solves it, technical complexity, and data/API dependencies.
   - **`reports/02_telemetry_and_tool_waste_audit.md`**:
     - Macro breakdown of tool usage: total sessions, total tokens, top tool-call sinks, worst offending sessions for redundant tool calls, abandonment hotspots, and systemic patterns causing token/time waste.
   - **`reports/03_all_verified_findings.json`**:
     - Clean, deduplicated master dataset of all verified findings linked to their telemetry metadata.
4. Run `python3 scripts/check_reports.py` and fix any unverified session ID or quote before finishing.

Begin by inspecting the local session sources on this machine and running `scripts/check.sh`.
```

---

## Sharing & Comparing Results Across a Team

1. **Privacy check before sharing:** `data/` stays local and is never committed. Before sharing `reports/01_executive_problem_ranking.md` and `reports/02_telemetry_and_tool_waste_audit.md`, each teammate should skim their verbatim quotes and redact anything too personal.
2. **Collect reports:** Put each teammate's reports into one local folder (e.g., `team-results/<name>/01_executive_problem_ranking.md` and `02_telemetry_and_tool_waste_audit.md`).
3. **Cross-team synthesis prompt:** Open a fresh Opus session in that folder and run:

```markdown
Read all teammates' `01_executive_problem_ranking.md` and `02_telemetry_and_tool_waste_audit.md` files under `team-results/`.

Synthesize a **Team Problem Decision Brief**:
1. **Shared Pain Points Matrix:** Which root problems appeared across multiple teammates' histories? Show evidence from each person.
2. **Unique High-Conviction Spikes:** Any problem that only hit 1–2 people but is unusually severe, concrete, and universal once seen.
3. **Top 5 Build Candidates:** Rank by (a) how many teammates genuinely feel the pain, (b) severity and frequency of the problem, and (c) feasibility of building a working end-to-end solution. Include a concrete MVP scope and biggest risk for each.
```
