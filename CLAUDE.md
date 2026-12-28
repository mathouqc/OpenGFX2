# CLAUDE.md — OpenGFX2 High Def (`ai-highdef`)

@AGENTS.md

`AGENTS.md` holds the permanent rules (art direction, NML, build, QA loop). It was written for Gemini / Antigravity.
This file only translates what differs in Claude Code. The user speaks French: reply in French; repository text stays in English.

## Tool equivalents

| `AGENTS.md` says | In Claude Code |
|---|---|
| `image-generator` subagent | Not available. Generate images with **Codex**: the `codex_run` MCP tool, or `codex exec` in the shell if it is not loaded. |
| `sprite-qa-reviewer` subagent | Defined in `.claude/agents/sprite-qa-reviewer.md`. If it is not listed, give those instructions to a general-purpose agent. |
| `IsDaemon: true` (review server) | Bash with `run_in_background: true`, started by the main conversation. |
| `WaitMsBeforeAsync` (`wait_for_review.py`) | Run by the **hub**, not by the agents: Bash with `run_in_background: true`. Its exit wakes the hub, which passes the result to the agent with `SendMessage`. Never poll. |

## Roles

- **Main conversation = hub**, in `OpenGFX2` on `ai-highdef`: runs the review servers, starts one agent per worktree,
  merges finished branches, regenerates `docs/hd-inventory.*` and updates the roadmap.
- When an agent reports a batch ready, the hub looks at its diagnostic sheets (or starts `sprite-qa-reviewer`), starts
  `wait_for_review.py` in that worktree, and only then tells the user.
- **One agent per worktree**. It prepares a batch, reports to the hub and stops; the hub resumes it after the review. It only edits files of its own worktree and commits only on its own branch.
- Never let two agents (Claude, Gemini or Codex) work in the same worktree at once.

| Worktree | Branch | Port |
|---|---|---|
| `OpenGFX2` (hub at `/hub`) | `ai-highdef` | 8765 |
| `OpenGFX2-wt-aircraft` | `ai-wt-signals-trees` | 8766 |
| `OpenGFX2-wt-rail` | `ai-wt-rail` | 8767 |
| `OpenGFX2-wt-road-gen2` | `ai-wt-road-gen2` | 8768 |

## Known gaps in the QA loop

- `wait_for_review.py --blocks` only reports the current batch. After every wake-up and before every commit, also look in
  `ai_pipeline/tmp/reviews_wt.json` for `rejected` blocks of **earlier** batches, and fix those first.
- It only reacts to submissions made **after** it starts. Start it before telling the user that a batch is ready.
- Only the user approves blocks. Never write an approval into a reviews file.

## Codex

- From the shell: `codex exec -s workspace-write -C <worktree> -i <guide.png> -i <style_ref.png> - < prompt.txt`. One sheet takes about a minute.
- Ask for opaque grilles and windows ("no green pixels inside the vehicle"), and look for green specks before ingestion.
- Give it the worktree as working directory and keep the `workspace-write` sandbox.
- Have it write images only under `ai_pipeline/tmp/<batch>/`; ingestion, NML and commits stay with the Claude agent.
- Always pass the pose guide **and** an approved 4x style reference, as `AGENTS.md` section 5 requires.
