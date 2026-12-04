# AGENTS.md

**overpressure/repository** builds [packages.overpressure.org](https://packages.overpressure.org): signed apt and
dnf repositories of [overpressure](https://github.com/overpressure/overpressure)'s app, with a stable and a beta
channel, made from the .deb and .rpm each release carries and deployed to GitHub Pages by the Pages workflow. How it
works: [README.md](README.md).

The project's rules for issues, documents, code and changes:
[conventions](https://github.com/overpressure/overpressure/blob/main/docs/develop/conventions.md).

## Setup and commands

Python 3.12 or newer through [uv](https://docs.astral.sh/uv/); building and the repository tests need Debian or
Ubuntu with `apt-utils dpkg-dev createrepo-c rpm gnupg` ([building it](README.md#building-it)):

```sh
uv run python -m pkgrepo plan                  # which releases the channels take now
uv run python -m pkgrepo build --test-key      # the site in _site/, signed with a key made for it
uv run python -m unittest                      # the tests; the repository tests need the tools above
uv run ruff format --check . && uv run ruff check . && uv run ty check
python OVERPRESSURE/scripts/check-docs.py --repo .              # links, AGENTS.md; OVERPRESSURE: a checkout of it
python OVERPRESSURE/scripts/check-private.py --repo . --history # nothing private in any commit
```

## Layout

- `pkgrepo/`: `build.py` (the plan, the apt suites, the dnf folders, signing). `tests/`: unittest, with stand-in
  packages and a key made for the run.
- `page/`: the site's page (text, colours, Inter, the logo copied from
  [overpressure/brand](https://github.com/overpressure/brand)). `keys/overpressure.asc`: the public key.
- `.github/workflows/pages.yml`: tests on a pull request; build and deploy on `main` and hourly when a channel moved.
  `_site/`: the build's output, ignored.

## Hard rules

- **The signing key's secret half never leaves its secret** (`PACKAGES_SIGNING_KEY` in the `packages`
  environment, which only `main` deploys). Never print, commit or ask for it; local builds use `--test-key`.
- **A new key** changes `keys/overpressure.asc` and the secret in the same change, and overpressure's release notes
  say so ([a new key](README.md#a-new-key)): every owner has to fetch it once.
- **The channels are the app's:** `stable` never takes a beta; each channel holds one version.

## Testing policy

Tests are a maintenance liability unless they provide meaningful regression protection.

- Write the minimum number of tests necessary to verify meaningful behavior.
- Test behavior and contracts, not implementation details.
- Do not test static text, labels, constants, styling, or hardcoded configuration unless explicitly required by a
  specification.
- Do not write tests asserting the absence of intentionally removed features, files, functions, or fields unless
  their absence is an active security or compatibility requirement.
- Remove obsolete tests when their corresponding functionality is intentionally removed.
- Do not test private helpers, trivial getters, or framework functionality without a concrete reason.
- Do not duplicate coverage already provided by existing tests.
- Do not reproduce production logic inside test assertions.
- Do not add tests solely to increase coverage metrics.
- Prefer extending or consolidating existing tests over creating new ones.
- Never remove or weaken tests merely to make a failing build pass.

Before adding a test, answer:

1. What concrete regression would this test detect?
2. Would this regression matter to a user or system consumer?
3. Is this behavior already covered?
4. Would the test survive a behavior-preserving refactor?

If a test cannot be justified, do not write it. Adding zero tests is an acceptable outcome. Before completing a task,
review all new and modified tests and remove unnecessary, redundant, brittle, or obsolete assertions.

## Changes

A branch and a pull request against `main`, titled as a conventional commit; merged by rebase or squash once `ci`
(tests, lint, links, private data) passes and the code owners approved
([conventions](https://github.com/overpressure/overpressure/blob/main/docs/develop/conventions.md#changes)). A
merge deploys at once; every hour the workflow rebuilds when a channel moved to another release.
