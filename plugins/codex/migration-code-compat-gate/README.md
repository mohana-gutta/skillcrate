# migration-code-compat-gate (codex)

Checks whether a Postgres migration breaks the application code still deployed, by scanning the code at the deployed git ref instead of the working tree. Verdicts are computed by a deterministic script.

## Install

Copy `.agents/skills/migration-code-compat-gate` into your repo's `.agents/skills/` or into `~/.agents/skills/`.
Codex only discovers skills there, not from this package folder unless you start Codex inside it.

