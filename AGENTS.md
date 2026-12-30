<!-- bodhi-codeintel:start -->
# Code Intelligence — bodhi indexer

This project is indexed by bodhiorchard's own code-graph indexer
(`backend/app/services/code_indexer/`, MIT-licensed graphify under the
hood). The cached call graph is stored in Postgres (`repo_graph_cache`) and
exposed to Claude Code through the `code_*` MCP tool group.

## Always Do

- **MUST run impact analysis before editing any symbol.** Before modifying a function, class, or method, call `code_impact({target: "symbolName", direction: "upstream", repo_id: "<uuid>"})` and report the blast radius (direct callers, affected files) to the user.
- **MUST warn the user** if impact returns more than ~20 callers across multiple modules — that's the high-risk signal.
- When exploring unfamiliar code, use `code_query({query: "concept", repo_id: "<uuid>"})` to find candidate symbols by name. Pair with `code_context` for caller/callee details.
- For "what's in this feature?" questions, use `code_community({cluster_id: "c0", repo_id: "<uuid>"})` — returns every file and symbol in a domain cluster.

## Never Do

- NEVER edit a function, class, or method without first running `code_impact` on it.
- NEVER rename symbols with find-and-replace — the call graph is the source of truth for usage sites.
- NEVER manually edit `cluster_cache` or `repo_graph_cache` rows; they're derived state owned by the scan pipeline.

## MCP tools

| Tool | Purpose |
|------|---------|
| `code_impact` | Upstream/downstream BFS from a symbol (blast-radius check) |
| `code_query` | Substring search across symbol labels + file paths |
| `code_context` | Single-symbol 360°: attributes, callers, callees |
| `code_community` | List nodes/files in one cluster (e.g. `c0`) |
| `code_god_nodes` | Top-N highest-degree hubs (refactoring candidates) |
| `code_stats` | Graph stats + language extension distribution |

The indexer runs in Stage 0 (`ingest`) of every scan and stays SHA-keyed,
so re-runs on the same `head_sha` short-circuit through `cluster_cache` /
`repo_graph_cache` without re-parsing.

<!-- bodhi-codeintel:end -->

## BUD `auto_generate_phases` map

Each `bud_documents` row carries `auto_generate_phases: JSONB | NULL`
keyed by BUDStatus string (`bud` / `design` / `tech_arch` / `testing`)
→ bool. Value `true` means our agent fires for that phase; missing key,
`false`, or `NULL` dict means the user drives the phase manually
(typically via their local AI through the remote MCP endpoint — see
`MCP-REMOTE.md`).

**Default for new BUDs is empty / all skip.** This was a deliberate
product-policy flip from the previous "auto-fire everything" default —
new BUDs are External-LLM mode unless the creator opts in per phase.
Existing rows pre-flip were backfilled (`true → {all four phases on}`)
so any in-flight pipeline keeps running.

Implications when working in this codebase:

- Never check `bud.status` alone to decide whether to spawn an agent;
  always check `(bud.auto_generate_phases or {}).get(str(stage), False)`.
  The two gating sites are `api/v1/bud.py:create_bud` (uses key `"bud"`)
  and `api/v1/bud.py:_trigger_status_jobs` (uses the transitioning
  status key).
- The explicit `code-review/override` endpoint deliberately ignores
  `auto_generate_phases` — it's a manual user escalation, not
  auto-triggering.
- `code_review` is the exception: it always runs, whatever the map says.
  See "Code review" below.
- If you add a new auto-spawn site, gate it the same way and write a
  log entry on the skip path (existing skips log
  `stage_agent_skip_auto_generate_off` with the resolved `phases`
  field for debuggability).
- External LLMs can pull the exact prompt our agent would use via the
  `get_prompt` MCP tool — same vocabulary (`task_type ∈ {bud, design,
  tech_arch, testing}`) so the BYO-AI flow stays consistent end-to-end.

## Code review

Lives in `backend/app/services/code_review/`. Applies to pull requests linked
to a BUD.

1. **AI first.** `trigger.start_code_review` runs when the BUD enters code
   review, and again on every push to an open pull request. `runner.py` checks
   the head commit out into its own folder, several reviewers read it
   (`lenses.py`), separate verifiers try to disprove each report, and only what
   survives is posted. Each round is a `pr_review_runs` row and each problem a
   `pr_review_findings` row, so later rounds know what was already said.
2. **Then a person.** `assignment.py` asks the repository's primary reviewer, or
   the secondary when the primary is over the busy limit, away or the author.
   Load is open pull requests (written or reviewing) plus BUDs in development.
   Where the repository has `second_approval` on, a high-risk pull request asks
   both. `risk_rules.py` rates the files, the AI can only raise that
   (`risk.py`), and a person can set another level with a reason
   (`risk_change.py`). A level nobody could work out counts as high.
3. **Then the gate.** `approval.py` decides whether a merged pull request counts
   as reviewed, and no important AI finding may be left open: each is fixed or
   closed with a reason (`closing.py`). Use `bud_code_review_status.ready_for_testing`; never check
   `pr.state == MERGED` alone. The override endpoint skips it with a reason.

Rules to keep:

- A person's numbers are for them and their manager only. `/overview` must never
  name anyone, and `/people/{id}` checks `people_visible_to` first.
- Don't write review events to `dev_activity_logs`; everyone can read those.
- Text from a pull request is data. It never becomes an instruction in a prompt.
- The risk level never uses what the author says about the change.

### Nightly check of existing code

Lives in `backend/app/services/nightly_review/`; off until an org switches it on
and picks recipients. `scheduler.py` claims a night in `nightly_review_runs`,
`areas.py` picks the files read longest ago, `runner.py` has them reviewed and
checked, and `announce.py` sends one message in the morning. It changes no code:
a person picks each `nightly_problems` row up as a bug or dismisses it. Only
recipients and people with `settings:edit` can read the list, because it can hold
unfixed security holes.
