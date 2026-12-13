Mines local Claude Code and Antigravity session logs for recurring problems: extract, pack into token-capped batches, scout with Haiku, verify, synthesise.

- Check: `scripts/check.sh`
- Extract and pack: `python3 scripts/extract_and_pack.py`
- Coverage, and which batches remain: `python3 scripts/verify_coverage.py`
- Scout one batch: spawn the `session-scout` agent with only the batch id as its prompt, e.g. `007`
- Label root causes: `python3 scripts/label_batches.py`, then `--check`, then rerun the coverage script to attach the labels
- Telemetry reports: `python3 scripts/usage_report.py`, `python3 scripts/waste_audit.py`, `python3 scripts/cluster_findings.py`
- Check every session ID and quote in the reports: `python3 scripts/check_reports.py`
