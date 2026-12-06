# Infrastructure project (AI Infrastructure & Security, 2026–2027)

Individual project, La Salle – Universitat Ramon Llull.

## What is where

| Phase | Path | Contents |
| --- | --- | --- |
| 1 – Night Shift | [`phase-1/DESIGN.md`](phase-1/DESIGN.md) | The five design sections, all diagrams (Mermaid, rendered by GitHub), the acceptance plan and the dated checkpoint |
| 1 | [`phase-1/diagrams/`](phase-1/diagrams/) | PNG copies of the same diagrams, for reading outside GitHub |
| 1 | [`phase-1/synthetic-data/`](phase-1/synthetic-data/) | Supplied fixtures (`04-multi-5.json`, `08-multi-100000.json`) |
| 1 | [`phase-1/acceptance/`](phase-1/acceptance/) | Threshold example and malformed batch fixtures, plus `expected.py`, which prints the expected report for any fixture |
| 2 – Museum catalogue | [`phase-2/starter/`](phase-2/starter/) | The full starter (including `.gitignore`), with completed templates in `tasks/` and `EVIDENCE.md` |
| 2 | [`phase-2/RUN-GUIDE.md`](phase-2/RUN-GUIDE.md) | How I run the lab on my laptop (WSL2 + Docker Desktop) and keep secrets out of Git |

## Phase 2 working directory

All Phase 2 commands run from `phase-2/starter/` (the folder with `compose.yaml`). The generated `.lab/` folder (AWS config, kubeconfig, IDs, cookie key, credentials) is ignored by Git and is never committed or zipped. A classmate regenerates it by running the handout from step 1.1 on a clean checkout.

## Check the expected Phase 1 results

```bash
cd phase-1
python acceptance/expected.py acceptance/01-threshold.json     # 1 normal, 2 alerts: r2, r3
python acceptance/expected.py synthetic-data/04-multi-5.json   # 5 reports, alerts only team-2 and team-3
python acceptance/expected.py acceptance/02-malformed.json     # rejected with 3 diagnostics
```

## AI use (AIAS Level 3)

- **AIAS 3 declaration.** I used Claude (Anthropic, Claude Opus 5.5) to draft the Phase 1 design text, to structure md files and assist with code and diagrams.
