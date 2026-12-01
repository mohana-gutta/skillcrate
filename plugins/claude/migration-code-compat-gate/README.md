# migration-code-compat-gate (claude)

Checks whether a Postgres migration breaks the application code still deployed, by scanning the code at the deployed git ref instead of the working tree. Verdicts are computed by a deterministic script.

## Install

```
/plugin marketplace add mohana-gutta/skillcrate
/plugin install migration-code-compat-gate@skillcrate
```
(Tested with a local clone as the marketplace source; the GitHub form uses the same mechanism.)

