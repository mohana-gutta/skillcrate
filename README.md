# skillcrate

Agent plugins for Claude Code, OpenAI Codex and Gemini CLI. Each plugin is one reusable skill packaged for every platform.

Docs: see the [wiki pages](wiki/Home.md) for the catalog, architecture, release verification and contributing guide.

## Plugins

<!-- plugins:table:start -->
| Plugin | Version | Platforms | Permissions |
|---|---|---|---|
| [`iam-policy-diff-reviewer`](#iam-policy-diff-reviewer) | 0.2.0 | Claude Code, Codex, Gemini CLI, portable | read-only |
| [`actions-cache-key-auditor`](#actions-cache-key-auditor) | 0.1.1 | Claude Code, Codex, Gemini CLI, portable | read-only |
| [`transitive-fix-planner`](#transitive-fix-planner) | 0.1.0 | Claude Code, Codex, Gemini CLI, portable | read-only |
| [`migration-code-compat-gate`](#migration-code-compat-gate) | 0.1.0 | Claude Code, Codex, Gemini CLI, portable | elevated |
<!-- plugins:table:end -->

## Install

Each plugin below lists its install steps. For everything except Claude Code from GitHub, clone the repo first:

```bash
git clone https://github.com/mohana-gutta/skillcrate.git && cd skillcrate
```

<!-- plugin:iam-policy-diff-reviewer:start -->
## iam-policy-diff-reviewer

Offline, credential-free review of AWS IAM policy changes, from two policy JSONs or directly from a terraform plan, reporting newly granted access for human review.

### Install

**Claude Code**
```
/plugin marketplace add mohana-gutta/skillcrate
/plugin install iam-policy-diff-reviewer@skillcrate
```

**Gemini CLI** (from a clone of this repo)
```bash
gemini extensions link plugins/gemini/iam-policy-diff-reviewer
```

**Codex** (from a clone; use `.agents/skills/` in a repo instead of `~/` for one repo only)
```bash
mkdir -p ~/.agents/skills && cp -r plugins/codex/iam-policy-diff-reviewer/.agents/skills/iam-policy-diff-reviewer ~/.agents/skills/
```

**Any other agent**: copy `plugins/portable/iam-policy-diff-reviewer` into its skills directory.

### Usage

#### Two ways to use it

1. **Two policy documents.** Ask your agent: *"Use iam-policy-diff-reviewer to compare old-policy.json and new-policy.json."*
2. **A Terraform plan.** Export the plan, then ask: *"Use iam-policy-diff-reviewer to review the IAM changes in plan.json."*
   ```bash
   terraform plan -out=tfplan && terraform show -json tfplan > plan.json
   ```
   It reviews every changed `aws_iam_policy`, `aws_iam_role_policy`, `aws_iam_user_policy` and `aws_iam_group_policy`
   and reports findings per resource. Unlike AWS `check-no-new-access`, it needs no AWS access and no second document.

#### Without an agent

Run the script directly (Python 3, standard library only):

```bash
python plugins/portable/iam-policy-diff-reviewer/scripts/iam_diff.py old.json new.json
python plugins/portable/iam-policy-diff-reviewer/scripts/iam_diff.py --terraform-plan plan.json
```

Exit code `0` = no added grants detected, `1` = review required, `2` = invalid input. Try it on the bundled examples in
`plugins/portable/iam-policy-diff-reviewer/examples/`.

#### Limits

It compares policy statements only. It does not evaluate SCPs, permission boundaries, session policies or
resource policies, and it errs toward flagging, so treat `NO_ADDED_GRANTS_DETECTED` as "nothing found by this check", never
as proof a change is safe. For an authoritative result, also use IAM Access Analyzer `check-no-new-access`.
<!-- plugin:iam-policy-diff-reviewer:end -->

<!-- plugin:actions-cache-key-auditor:start -->
## actions-cache-key-auditor

Statically audits GitHub Actions workflows for actions/cache keys that never refresh or never hit, with cited evidence and minimal line-level patch suggestions.

### Install

**Claude Code**
```
/plugin marketplace add mohana-gutta/skillcrate
/plugin install actions-cache-key-auditor@skillcrate
```

**Gemini CLI** (from a clone of this repo)
```bash
gemini extensions link plugins/gemini/actions-cache-key-auditor
```

**Codex** (from a clone; use `.agents/skills/` in a repo instead of `~/` for one repo only)
```bash
mkdir -p ~/.agents/skills && cp -r plugins/codex/actions-cache-key-auditor/.agents/skills/actions-cache-key-auditor ~/.agents/skills/
```

**Any other agent**: copy `plugins/portable/actions-cache-key-auditor` into its skills directory.

### Usage

# Usage

## With an agent

Example prompts:

- "My GitHub Actions cache never hits. Audit this repo's workflows."
- "Run the cache key auditor and show me patches for the errors."

The agent runs the script, explains the findings with evidence, and applies a patch only after you approve.

## Direct commands

```
python3 scripts/cache_audit.py --path . 
python3 scripts/cache_audit.py --path . --format json --patches
python3 scripts/cache_audit.py --path . --fail-on warning   # for CI, exit 1 on warning or error
```

Try the bundled example:

```
python3 scripts/cache_audit.py --path examples/repo --patches
```

## Options

| Flag | Meaning |
|---|---|
| `--path DIR` | Repository root (default `.`) |
| `--format text\|json` | Output format (default text). JSON has `schema_version: "1"` |
| `--patches` | Include suggested unified diffs where one can be determined safely |
| `--fail-on possible\|warning\|error` | Exit 1 when a finding at or above that severity exists |

## Limits

- Static and offline only. Needs Python 3.9+ and no packages. It uses no network and never writes files.
- Workflows are read with a line-based scanner, not a full YAML or expression evaluator. Unusual layouts (anchors, flow-style `with: {...}`, keys built entirely from expressions) are skipped or reported as `possible`. Expect some misses.
- Patches are only produced for CK001 when the ecosystem is recognised from `path` and a matching lock file exists in the repo root.
- Limits: workflow files over 1 MiB are skipped, at most 200 workflow files are read, and symlinks are not followed.
- Not implemented: live GitHub API checks (cache quota, stale entries) and wasted-minutes estimates.
<!-- plugin:actions-cache-key-auditor:end -->

## Persona skills library (SDLC roles with industry overlays)

A separate set of role skills for AI agents: product manager, solution architect, data engineer, SRE, security engineer, technical writer, product analyst, controller, revenue accountant, sales operations and 27 more, each producing named deliverables
(PRD, architecture decisions, threat model, test plan, SLOs, ...). Retail Media, Healthcare and Insurance have 11 sector overlays each, E-commerce and Banking 10, Manufacturing 9 and SaaS 12, plus 10-13 overlays each for 23 more sectors and 5 for cybersecurity and IT services, so all 31 sector profiles have them, 20 niche technology and domain specialty skills (Snowflake, Kafka, dbt, Kubernetes, AWS/Azure/GCP data platforms, ASC 606, FHIR, ISO 20022, ...), month-end close and revenue-to-cash workflows, with domain-specific steps and checks
(for example ad-event deduplication and ROAS reconciliation, or HL7/FHIR interfaces and PHI audit trails). It lives under `skills/` in a clone of this repo and is not part of the plugin table above.

```bash
python scripts/recommend_skills.py --sector healthcare --team "Product Manager,Solution Architect,QA Engineer" --install .claude/skills
```

`--install .agents/skills` is the Codex equivalent. The command prints the skills it chose, an ordered plan (parallel where inputs allow) and the approvals a human must give.
See [skills/README.md](skills/README.md) and [docs/skills/SELECTION.md](docs/skills/SELECTION.md). All skills are drafts that have not been reviewed by domain experts; see the [audit](docs/skills/AUDIT.md) and [per-skill scorecard](docs/skills/SCORECARD.md).

<!-- plugin:transitive-fix-planner:start -->
## transitive-fix-planner

Explains why a transitive dependency security alert is stuck in an npm lockfile and recommends refresh, override, upgrade or wait. Also checks a bot PR for dropped overrides and manifest/lockfile desync. Every statement is typed as fact, assumption or forecast.

### Install

**Claude Code**
```
/plugin marketplace add mohana-gutta/skillcrate
/plugin install transitive-fix-planner@skillcrate
```

**Gemini CLI** (from a clone of this repo)
```bash
gemini extensions link plugins/gemini/transitive-fix-planner
```

**Codex** (from a clone; use `.agents/skills/` in a repo instead of `~/` for one repo only)
```bash
mkdir -p ~/.agents/skills && cp -r plugins/codex/transitive-fix-planner/.agents/skills/transitive-fix-planner ~/.agents/skills/
```

**Any other agent**: copy `plugins/portable/transitive-fix-planner` into its skills directory.

### Usage

# Usage

## Agent prompts

- "Why is the lodash alert stuck in this repo? Vulnerable range is `<4.17.21`, patched is `4.17.21`."
- "Review this Dependabot PR: did it drop our overrides or desync package.json and the lockfile?"

The agent loads `SKILL.md`, runs the commands below, and reports facts, assumptions and forecasts separately.

## Direct commands

Plan a stuck transitive alert (from the capability folder):

```
python scripts/tfp.py analyze --repo examples/analyze --package vuln-pkg --vulnerable '<1.1.0' --patched 1.1.0 --format md
```

Optional severity and registry facts:

```
python scripts/tfp.py analyze --repo . --package vuln-pkg --vulnerable '<1.1.0' --patched 1.1.0 --severity low --registry-facts examples/registry-facts.json
```

Check a bot PR from four plain files (base and head copies):

```
python scripts/tfp.py pr-check --base-manifest examples/pr-check/base/package.json --head-manifest examples/pr-check/head/package.json --base-lock examples/pr-check/base/package-lock.json --head-lock examples/pr-check/head/package-lock.json --format md
```

Add `--fail-on-findings` to exit with code 1 when high or medium findings exist. Default output is JSON; use `--format md` for a readable report.

## Registry facts file (optional)

A JSON file you supply, never fetched by this tool:

```
{"fetched_at": "2025-01-01T00:00:00Z", "parents": {"parent-lib": {"latest": "2.0.0", "latest_dependencies": {"vuln-pkg": "^1.1.0"}}}}
```

Without it, decisions that depend on newer parent releases carry an explicit assumption.

## Limits

- npm `package-lock.json` lockfileVersion 2 or 3 only. pnpm, yarn and bun lockfiles exit with code 4. This is a deliberate scope reduction from the original design.
- No network, no git, no package-manager execution, no file writes. It reads only the lockfile (and the files you pass to pr-check).
- npm lockfiles do not record overrides, so an override counts as reflected when the resolved versions satisfy its spec. Nested override objects and selector keys are not checked and this is stated in the report.
- Prerelease handling in range matching is simplified (prereleases are ordered below releases but not excluded from ranges).
- Peer dependency edges inherit the class of the declaring parent, reported as an assumption.
- Reachability of vulnerable code is not analyzed. An override can break its parent: always install and run tests.
- Caps: 50 MB per file, 200000 packages, 50 paths per instance, 10 s time limit (exit 6).
<!-- plugin:transitive-fix-planner:end -->

<!-- plugin:migration-code-compat-gate:start -->
## migration-code-compat-gate

Checks whether a Postgres migration breaks the application code still deployed, by scanning the code at the deployed git ref instead of the working tree. Verdicts are computed by a deterministic script.

### Install

**Claude Code**
```
/plugin marketplace add mohana-gutta/skillcrate
/plugin install migration-code-compat-gate@skillcrate
```

**Gemini CLI** (from a clone of this repo)
```bash
gemini extensions link plugins/gemini/migration-code-compat-gate
```

**Codex** (from a clone; use `.agents/skills/` in a repo instead of `~/` for one repo only)
```bash
mkdir -p ~/.agents/skills && cp -r plugins/codex/migration-code-compat-gate/.agents/skills/migration-code-compat-gate ~/.agents/skills/
```

**Any other agent**: copy `plugins/portable/migration-code-compat-gate` into its skills directory.

### Usage

# Usage

`migration-code-compat-gate` tells you whether a Postgres migration would break the application version that is **still deployed**. It reads the code from the deployed git ref (a release tag or any ref) using read-only git commands. It never checks out files, never touches the network and never modifies your repository.

## Agent prompts

- "Check `db/migrations/0042_drop_legacy.sql` against the code deployed at tag `v1.8.0`."
- "Will the migrations in this PR break production? Production runs `v2.3.1`, base branch is `main`."
- "Run the migration compatibility gate and give me an expand/backfill/contract plan for anything that breaks."

## Direct commands

```
# Migration files vs. the code at a deployed ref
python3 scripts/mcg.py check --repo . --migrations db/migrations --deployed-ref v1.8.0

# PR mode: analyze .sql files changed between a base ref and HEAD
python3 scripts/mcg.py check --repo . --base origin/main --deployed-ref v1.8.0 --format json

# Fail CI on unknown results too
python3 scripts/mcg.py check --repo . --migrations m.sql --fail-on unknown
```

Options: `--repo`, `--migrations` (files or directories), `--base`, `--deployed-ref`, `--format md|json`, `--fail-on breaks|unknown|never`.

Deployed ref resolution order: `--deployed-ref`, `MCG_DEPLOYED_REF`, latest tag reachable from HEAD, `origin/main` (with a warning). The resolved ref and SHA are always printed.

Exit codes: `0` nothing breaking, `1` a change breaks the deployed version, `2` unknown (only with `--fail-on unknown`), `3` usage or git error.

## Detected changes

`DROP TABLE`, `ALTER TABLE ... RENAME TO`, `RENAME COLUMN`, `DROP COLUMN`, `ALTER COLUMN ... TYPE`, `ALTER COLUMN ... SET NOT NULL`, and `ADD COLUMN ... NOT NULL` without a default. Multiple comma-separated actions in one `ALTER TABLE` are handled.

## Verdicts

- `BREAKS_OLD_VERSION`: at least one medium or high confidence reference exists in the deployed code.
- `NO_REFERENCES_FOUND`: no static reference found. This is **not** a proof of safety.
- `UNKNOWN`: only low-confidence matches, or the scan was truncated or failed.
- `NO_BREAKING_CHANGES_DETECTED`: none of the supported change types appears in the migrations.

## Configuration

Optional `.mcg.toml` in the repo root:

```toml
ignore_paths = ["vendor/", "docs/"]   # substrings, added to the defaults migrations/ and db/migrate/
max_hits = 2000                        # scan cap per search term; exceeding it gives UNKNOWN
```

In `--base` mode the file is read from the base ref, so a PR cannot hide breakage. The number of ignored hits is reported.

## Limits (read these)

- Static text search with word-boundary matching. It does **not** parse SQL with a real Postgres parser (standard library only), so dollar-quoted bodies and string literals containing `--` or `;` can confuse statement splitting.
- ORM awareness is limited to explicit table names: Django `db_table`, SQLAlchemy `__tablename__`, Prisma `@@map`, Drizzle `pgTable('name')`. Django default table names (`app_model`) and Prisma/Drizzle column mappings are not resolved.
- Dynamic SQL, query builders, raw string concatenation, and consumers in other repositories are invisible. Hence the name `NO_REFERENCES_FOUND`.
- Column matching is by word, so common column names can produce false positives (comments are downgraded to low confidence).
- Only Postgres-style DDL in `.sql` files is analyzed. Migrations written in Python or other DSLs are not.
- Report snippets are source lines and may contain sensitive text. Be careful with CI logs.
<!-- plugin:migration-code-compat-gate:end -->

## Downloads

Each release on the [Releases page](https://github.com/mohana-gutta/skillcrate/releases) attaches one zip per platform,
`SHA256SUMS`, a CycloneDX SBOM and Sigstore attestation bundles, and is signed. Verify a download with the GitHub CLI:

```bash
gh attestation verify <plugin>-<version>-claude.zip -R mohana-gutta/skillcrate
sha256sum -c SHA256SUMS
```

A valid attestation shows which workflow, repository and commit built the file. It does not mean the plugin is safe. Then follow the install steps above using the unzipped folder.

Licensed under the [MIT License](LICENSE).
