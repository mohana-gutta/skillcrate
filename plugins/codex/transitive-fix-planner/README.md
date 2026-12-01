# transitive-fix-planner (codex)

Explains why a transitive dependency security alert is stuck in an npm lockfile and recommends refresh, override, upgrade or wait. Also checks a bot PR for dropped overrides and manifest/lockfile desync. Every statement is typed as fact, assumption or forecast.

## Install

Copy `.agents/skills/transitive-fix-planner` into your repo's `.agents/skills/` or into `~/.agents/skills/`.
Codex only discovers skills there, not from this package folder unless you start Codex inside it.

