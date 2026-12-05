# Skill: Continue OWUI - Resume Planned Work from Roadmap

**Version:** 1.1.0 (2026-12-05 — roadmap state, working branch, harness constraints)
**Usage:** `/continue-owui`

---

## Objective

Automatically identify and start working on the next priority task from the Open Terminal / OWUI improvement roadmap (GitHub issues on jsboige/open-webui).

---

## Workflow

### Phase 1: State Assessment

**Actions:**
1. Read auto-memory (`MEMORY.md`) for current deployment state
2. Check git status and recent commits for in-progress work
3. Fetch open GitHub issues from the roadmap

**Commands:**
```bash
# Current state
git log --oneline -5
git status

# Open issues (roadmap)
gh issue list --repo jsboige/open-webui --state open --json number,title,labels,body --limit 20
```

### Phase 2: Issue Selection

**State of the original roadmap (2026-12-05):** #1-#6, #8, #10 and #12 are **closed** — the graph below is kept for history only. `gh issue list --state open` is the source of truth; as of 2026-12-05 the open set is #9 (Phase 2c, user-gated), #11 (stale audit, to close — registry), #13 (Paperfold study, user-gated), #14 (EPF dossier coordination, waiting on the school), #16 (fork CI debt).

```
#1 (packages DS) ──┬── #2 (ACL) ──┬── #4 (per-school images)
                   │               ├── #5 (per-tenant isolation)
                   │               └── #6 (TP guidés)
                   └── #3 (sk-agent + terminal)
```

**Rules:**

- An issue is "ready" when nothing outside the lane blocks it **and** no user arbitration is pending on it (see `memory/user-question-registry.md` — a gated issue is not worked without its answer)
- Among ready issues, prefer the one the lane owns end-to-end and that needs no production change
- An issue whose only remaining criterion belongs to someone else (upstream, another lane, the user) gets an explicit dated note on the issue, not a re-scan every cycle

**Historical dependency map (all closed):**

```
1 → []
2 → [1]
3 → [1]
4 → [1, 2]
5 → [2]
6 → [1, 2]
```

### Phase 3: Task Planning

**For each issue, before implementing:**

1. Read the full issue body (`gh issue view <N> --repo jsboige/open-webui`)
2. Check if any preparatory work was already done (grep MEMORY.md, check files)
3. If the task is complex (multi-file, architectural decision needed): write the plan to a scratchpad and split the work into reviewable commits — **plan mode is denied in this harness**; a decision that needs the user goes to the question registry, it does not block
4. If the task is straightforward: proceed directly

**Track sub-steps in a turn-local ledger** (TodoWrite is not available in this harness).

### Phase 4: Implementation

**Pattern that applies to every issue now open:** measure before changing, change in the smallest reviewable unit, prove the change did what it claims (AST equivalence, dry-run, a real run), and never touch production without an explicit GO. The historical per-issue patterns (#1-#6) are closed.

### Phase 5: Completion

After implementing:

1. **Test** the change (API, UI if applicable) — with an instrument that can see the result
2. **Commit** with a conventional message referencing the issue (`Refs #N`; `closes #N` only when the issue's own criteria are all met) + the `Lane:` trailer
3. **Open a PR against `main`** (the working branch since 2026-12-04 — never push to `dev`, it is a frozen snapshot) and wait for its checks; merge only when they are green (switch to the `jsboige` gh account if the active one cannot merge)
4. **Close the issue** only when its criteria are met (`gh issue close <N> --repo jsboige/open-webui --comment "Implemented in <commit>"`); otherwise leave a dated comment stating exactly what remains and who owns it
5. **Update** `MEMORY.md` and, when a decision or a measured fact changed, the project `CLAUDE.md` (through its own PR)
6. **Post the `[DONE]`** on the workspace dashboard — after commit + PR, never before
7. **Report** to user: what was done, what is next

---

## Tools Used

- **Read/Edit**: Memory files, Dockerfiles, docker-compose, scripts
- **Bash**: Docker build/deploy, git, gh CLI, API calls (curl)
- **Grep/Glob**: Code exploration for OWUI internals
- **Agent**: Complex research (OWUI source code, access_control patterns)
- **Write**: New Dockerfiles, configs
- **TodoWrite**: Track sub-tasks

---

## Context Requirements

- Must be in the `d:\Open-WebUI\myia-open-webui` workspace
- GitHub CLI (`gh`) authenticated with access to jsboige/open-webui
- Docker available for building/deploying
- `.env` file with tenant credentials at repo root

---

## Notes

- **Duration**: Varies (15 min for config tasks, 1h+ for Dockerfiles)
- **Incremental**: Each invocation handles ONE issue, not the full roadmap
- **Safe**: Always tests on myia tenant first before deploying to others
- **Resumable**: If interrupted, the next invocation picks up from the same point
