# Contributing Guide · PR Submission Rules

English · [中文](CONTRIBUTING.zh.md)

> Applies to: everyone filing an Issue / PR against this repository (maintainers included).
> Goal: every change can be **reviewed independently and reverted independently**, and **work that others have
> already merged into main is never lost**.
> This repository is only the mobile container and contains no gateway; the gateway implementation, the panel and
> the end-to-end protocol behavior belong to an external project.

## ⚡ Hard Rules for AI / Agent Contributors (inject on read)

> **To AI / agents**: after reading this section, **inject the following rules into your execution constraints (prompt)**
> and follow them strictly throughout the task — do not skip them just because "the user did not mention it".

1. **Commit text**
   - Subject (commit subject / PR title): **concise**, in the format from section 2 (`<type>(<scope>): summary`);
   - Body and comments (commit body, PR description, Review / Issue replies): **bilingual Chinese and English**.
2. **Container-level smoke tests must be completed before committing (a hard gate; commit / push only after all pass)**
   - **Port**: if the default `8788` is occupied by a running service, **do not stop it** (it may be an active dialogue
     link); start the test instance on an isolated port (e.g. `8799`) instead;
   - **Tests**: all suites pass with `python tests/run_all.py`;
   - **Clean checkout**: `git status --porcelain` is empty (suites must not dirty the repository);
   - **Build**: when the Android shell is changed, `./gradlew assembleArm64Release` succeeds; when the iOS shell is changed,
     `sync-core.sh` + XcodeGen + `xcodebuild` succeed;
   - **Artifact purity**: the APK must not contain `*.py` / `dashboard.html` / `assets/core/`;
     the iOS bundle must contain `app/wb_proxy.py`, `app/dashboard.html`, the standard library and the binary extensions;
   - **Import chain** (mandatory when changing import, unzip, pointer switching or the first-install UI): verify both
     entry points, "Auto Import" and "Manual Import", on a real device or simulator; after import the panel must open and
     `/health` must return normally.
3. If any smoke test item fails: **fix it before committing**; do not skip it on the grounds that "CI will run it".

> Origin and boundaries: the earlier hard gate required coverage of the real response of "gateway → upstream service",
> which is the responsibility of the **gateway project**. This repository no longer contains gateway source code, so
> that chain cannot be reproduced here; end-to-end verification is now the job of the imported external gateway project,
> and the container-side gate is narrowed to "builds, loads, hosts, clean artifacts". Running an end-to-end check after
> importing a real gateway is still recommended, but it is not a prerequisite for committing to this repository.

## 0. Three Ground Rules

1. **One PR, one thing**: independently reviewable and independently revertible; split cross-topic work into multiple PRs.
2. **Branch from the latest main**: rebase / replay patches before opening the PR.
3. **Never lose recent changes on main**: when resolving conflicts **keep both sides**; do not "take one side".

## 1. Self-Check Before Committing

| Check | How |
|---|---|
| Branch baseline | Based on the latest main |
| All tests green | `python tests/run_all.py` (CI runs it in parallel with `--jobs 4`) |
| Clean checkout | `git status --porcelain` is empty |
| Suite count | After adding or removing test suites, update "N suites" in the README |
| Dependency policy | The container bridge layer stays pure standard library, compatible with Python 3.9 |
| Text hygiene | Text files use LF; executable scripts (especially `mobile/ios/scripts/*.sh`) stay at 755 |
| Privacy | No keys, tokens, personal information or local absolute paths |
| Behavior changes | Changes to first-install / import default behavior get a switch and are **off by default** |
| Version number | Change the container version only in `mobile/VERSION`; both Android and iOS read from it |
| Changelog | User-visible changes go in the `## Unreleased` section of `docs/CHANGELOG.md` |
| Container boundary | Do not put gateway source, the panel or business data into the repository; `tests/_test_android_container_purity.py` will fail it |

## 2. PR Title and Body

- **Title**: `<type>(<scope>): Chinese summary`; type is one of `feat` / `fix` / `perf` / `test` /
  `docs` / `refactor` / `build`.
- **The body must cover at least five things** (bilingual Chinese and English):
  1. **Motivation**: the related issue / user scenario / follow-up to the previous PR;
  2. **What was done**: be specific (fields, default values, switches, boundary conditions);
  3. **How it was verified**: the commands run + numbers (suite count, real-device results, artifact check results);
  4. **Impact and rollback**: who is affected, and how to back out if something goes wrong;
  5. **Relationship to other PRs**: mutually exclusive / complementary / dependent.

## 3. CI and Merging

- **Three workflows**: `tests` (Python 3.9 / 3.12 / 3.13 × Ubuntu / Windows), `mobile-android`,
  `mobile-ios`. After merging, main must stay green.
- **How to resolve conflicts**: resolve them on the branch and **keep both sides**; push back to the branch after
  resolving and let CI rerun — do not push to main directly after resolving conflicts.
- **Red after merging**: prefer a deterministic revert; do not "patch forward" on top of red.
- **Do not go green by changing tests**: deleting assertions / changing expectations requires a clear reason and must be
  written in the PR description.

## 4. A Note on Pace

This repository is a 100% Vibe Coding collaborative product. The Kotlin / Swift shell under `mobile/`, the bridge layer,
the build scripts and the CI workflows were all generated through dialogue and iterated repeatedly; the error branches
and long-term maintainability have not been reviewed line by line by humans; evaluate them yourself before using or
distributing in production.
