# CodeQL: what is configured here

Two files, one switch, one follow-up.

## The config: `codeql-config.yml`

GitHub's **default** CodeQL setup analyses the whole repository and reads a fixed query
suite. Choosing **"CodeQL with custom configuration"** makes that same setup read
`.github/codeql/codeql-config.yml` from the default branch — no workflow file needed. The
scope in this file is `app/` and `scripts/`: the code that ships and the command-line entry
points that run against a live database. `tests/` is out of scope on purpose. It imports
every code path with made-up credentials, and a finding there describes a fixture, not
something that deploys. Deployment YAML is not CodeQL's job: Trivy scans the rendered
manifests in `.github/workflows/security-scan.yml`.

## The switch (one time, needs repository admin)

**Settings → Code security and analysis → Code scanning → CodeQL → Manage → CodeQL with
custom configuration.** Until that is chosen, the committed config is inert and the default
whole-repository analysis keeps running. Nothing in this directory breaks the current
scans, which is the point: switching is a deliberate, reversible click, not a merge that
silently changes what is analysed.

## Two routes read this file — pick one

- **The default setup**, switched as above, reads `.github/codeql/codeql-config.yml` by
  itself. No workflow file is involved.
- **A committed workflow** reads it only if the workflow says so. The CodeQL workflow on
  `new-visualizations-patch` (`.github/workflows/codeql.yml`) analyzes the whole repository
  as written; one line in its `init` step points it at this config:

  ```yaml
      - name: Initialize CodeQL
        uses: github/codeql-action/init@v4
        with:
          languages: ${{ matrix.language }}
          configuration-file: .github/codeql/codeql-config.yml
  ```

  Then turn the default setup off, in the same Settings page. A default setup and a
  workflow both enabled analyze the same commit twice and raise the alerts twice.

`paths:` is the part of this file that matters on either route: `tests/` leaves the
analysis, the shipped code stays in it.

## The follow-up: `models/`

`py/clear-text-logging-sensitive-data` is name-driven: a value that flows out of a field
named `password` counts as credential text wherever it goes, and a project function in the
middle of the path means nothing to it. Two of the five alerts this repository carries were
real in that sense — the summary the app prints assembled its `"Password"` row out of the
password field. Those are fixed in `app/config.py`: the row is now one of two string
literals, so no printed value is built from the credential.

The other three print a driver failure, which is the only useful clue to an auth, TLS,
routing, or permission problem. That text goes through
`app/db/driver.py::safe_error_text` — scrubbed for anything credential-shaped, one line,
capped at 240 characters. CodeQL cannot see through a project function, so `models/` tells
it: a pack declaring `safe_error_text` and `scrub_secrets` sanitizers.

The `model-packs:` line in `codeql-config.yml` is **commented out**, because an
unparseable pack stops the analysis, and no CodeQL CLI exists in this development
environment to check it with. Verify first:

```bash
codeql pack install .github/codeql/models
codeql pack check   .github/codeql/models
codeql database create /tmp/nv-db --language=python --source-root=.
codeql database analyze /tmp/nv-db --download --format=sarif-latest --output=/tmp/nv.sarif \
  --model-packs=.github/codeql/models        # see `--help`; the flag name is versioned
```

If the CLI resolves the pack and the SARIF comes out, uncomment the `model-packs:` entry.
An Action old enough to lack model packs ignores the key, so also check that
`actions/setup` for CodeQL in use supports it before relying on the pack in CI.

Until the pack is live, expect three alerts of this rule to stay open. Suppressing them
in-place (`# codeql:disable` at the print) is the wrong shape of fix: it silences the
warning about the one place the app must be careful with credentials, and it survives
future edits that make the warning correct.
