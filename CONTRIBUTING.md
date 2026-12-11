# Contributing to voicehook

Thank you for helping. A few rules keep the project healthy.

## Contributor License Agreement (CLA)

Before we can merge a contribution, you must agree to the Contributor License Agreement in
[`CLA.md`](CLA.md). The CLA lets the project owner publish your contribution under the
AGPL-3.0 and also under other licenses (for example a commercial license). You keep the
copyright to your work.

How to sign: state in your pull request description

> I have read and agree to the voicehook CLA (CLA.md, version 0.1).

(An automated CLA check may replace this later.)

## Before you open a pull request

1. One topic per pull request; keep it small.
2. Add or update tests for behavior changes (`apps/agent/tests/`).
3. Run locally:
   ```bash
   .venv/bin/ruff check .
   .venv/bin/pytest -q
   ```
4. Never commit secrets, real call recordings, transcripts or personal data. Use obvious
   placeholders in tests (`example.com`, `test-key-do-not-use`).

## Reporting bugs and ideas

Open an issue with what you did, what you saw and what you expected. Security issues go
through [`SECURITY.md`](SECURITY.md), not through public issues.

## Code of conduct

Be respectful and constructive. Harassment is not tolerated.
