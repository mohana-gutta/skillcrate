# migration-code-compat-gate

Checks whether a Postgres migration breaks the application code still deployed, by scanning the code at the deployed git ref instead of the working tree. Verdicts are computed by a deterministic script.

See skills/migration-code-compat-gate/SKILL.md.
