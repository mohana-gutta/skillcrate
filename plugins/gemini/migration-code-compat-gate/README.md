# migration-code-compat-gate (gemini)

Checks whether a Postgres migration breaks the application code still deployed, by scanning the code at the deployed git ref instead of the working tree. Verdicts are computed by a deterministic script.

## Install

From a clone of the repo: `gemini extensions link plugins/gemini/migration-code-compat-gate`.
(`gemini extensions install <path>` also works but asks you to trust the folder interactively.)

