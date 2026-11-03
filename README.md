# Shared templates

Shared CI templates for Quip Network projects, and `dep-gate`, the dependency gate that one of them runs.

## What the gate checks

`dep-gate` reads the lockfiles that Git tracks in a repository. For every pinned dependency it checks two rules:

- The version is a stable release, not a prerelease. A git dependency must point to a commit that a stable tag names.
- The release is at least 7 days old. You can change the limit with `DEP_GATE_MIN_AGE_DAYS`.

First-party packages are exempt from the age rule, because Quip Network releases them in step with each other. They must still be stable.

SonarSource publishes every npm release with a build number after the dash, such as `2.31.0-5284`. The gate treats an `@sonarsource/` version of the form `X.Y.Z-NNNN` as stable.

It reads these files: `Cargo.lock`, `package-lock.json`, `bun.lock`, `uv.lock`, `pyproject.toml`, `requirements*.txt`, `go.mod`, `soldeer.lock`, `foundry.toml`, and `.gitmodules`. A repository that holds `yarn.lock`, `pnpm-lock.yaml`, `bun.lockb`, or `poetry.lock` fails with exit code 2, because the tool cannot read those files.

No registry gives a publish time for a direct download address, so the gate reports that dependency as unverifiable. A branch is not a stable tag, so a git pin to a branch, or to no ref, counts as a prerelease. The gate stops with exit code 2 on a lockfile entry that it cannot classify. A stable tag cannot pass because a parser skipped a pin.

## The two jobs

The template `templates/dependency-gate.yml` defines two jobs.

| Job | Stage | Runs when | Failure |
|-----|-------|-----------|---------|
| `dependency-gate` | `.pre` | The tag is a stable release such as `v1.2.0` or `solver-v1.2.0` | Blocks every later job |
| `dependency-report` | `.post` | Every other pipeline | Allowed, and shows as a warning |

A tag with a suffix, such as `v1.2.0-rc1`, is not a stable release. That tag gets the report job and the warning mode. The gate writes `dep-gate-report/report.txt` and a Code Quality report on every run.

Both jobs clear `before_script` and `after_script`, so the `default:` scripts of a project do not run in the gate image.

## Add the gate to a project

Add the include to the `.gitlab-ci.yml` of the project:

```yaml
include:
  - project: quip.network/ci-templates
    ref: v1.2.0
    file: templates/dependency-gate.yml
```

The project must also run pipelines for tags and for merge requests. If the project uses `workflow:rules`, add `- if: $CI_COMMIT_TAG` and `- if: $CI_PIPELINE_SOURCE == "merge_request_event"`.

## A project with no other tag job

GitLab creates no pipeline when every job that matches is in the `.pre` or `.post` stage. If no other job of the project runs on a stable tag, the gate never runs, because the tag gets no pipeline.

In that case, move the gate into a stage that the project defines:

```yaml
dependency-gate:
  stage: check
```

Use the first stage of the project, so that the gate still runs before every other job. To find the projects that need this change, run the audit:

```sh
scripts/audit-tag-pipelines.sh quip.network
```

The script needs `glab` and `jq`. For each project in the group that includes the gate, it simulates the default-branch configuration on the newest stable tag of the project. It prints `EMPTY` for a project whose tag gets no pipeline, and it exits with status 1 if it finds one.

## The needs wiring rule

A job that has a `needs:` list starts as soon as the jobs it names finish. It does not wait for the `.pre` stage. A publish job that uses `needs:` can then run before the gate passes.

Every job that can run on a tag and that has `needs:` must name the gate:

```yaml
publish:
  needs:
    - job: dependency-gate
      optional: true
    - build
```

The `optional: true` setting lets the job run in pipelines where the gate does not exist, such as a branch pipeline. To find the jobs that need the change, save the merged YAML of the project and run the check:

```sh
glab api "projects/<group>%2F<project>/ci/lint?dry_run=true&include_jobs=true&ref=main" \
  | jq -r .merged_yaml > merged.yml
dep-gate wiring --merged-yaml merged.yml
```

The command prints one job name per line, then a hint. It treats a job as a tag job unless every rule limits it to branches, merge requests, or schedules. It skips hidden jobs (names that start with a dot) and the two gate jobs.

A tag job without `needs:` also starts before the gate passes when its stage is the gate's stage or an earlier one. The command reads the stage order from the merged YAML and reports such a job. It also reports a job whose stage is not in that order.

## The allowlist

An entry in the file `.dependency-allowlist.toml` lets a release pass in two cases. The release is younger than the age limit, or the release is a registry prerelease of a package that has no stable release. Each entry names the exact release and the commit that built it:

```toml
[[allow]]
ecosystem = "cargo"
name = "some-crate"
version = "1.4.2"
commit = "0123456789abcdef0123456789abcdef01234567"
reason = "1.4.1 fails to build; advisory RUSTSEC-0000-0000 affects 1.4.1"
```

Each entry needs all five fields. The commit has 40 lowercase hexadecimal characters. Take it from the registry (`gitHead` for npm, `.cargo_vcs_info.json` for crates) or from the upstream release tag. The gate compares it with the commit that the registry reports. If the two differ, the gate reports an `allowlist-mismatch` problem.

Use a prerelease entry only when no stable release of the package exists. `gensync 1.0.0-beta.2` is such a case, and `@babel/core` requires it. If a stable release exists, pin it. An entry never excuses a git dependency. Pin a commit that a stable tag points to instead.

## Add a first-party name

First-party names live in `src/dep_gate/first_party.toml`. Add the package name to the list for its ecosystem under `[names]`. For npm scopes and git address prefixes, edit `npm_scopes` and `git_prefixes`. Change the file in a merge request, then publish a new release of the image.

## Exit codes

| Code | Meaning |
|------|---------|
| 0 | No problems (`check`), or every tag job names the gate (`wiring`) |
| 1 | One or more problems, or one or more unguarded jobs |
| 2 | Bad input, such as an unreadable lockfile, a bad option, or an invalid allowlist |

## Run the tool locally

With Docker, mount the repository and run the published image:

```sh
docker run --rm -v "$PWD":/src -w /src \
  registry.gitlab.com/quip.network/ci-templates/dep-gate:v1.2.0 \
  dep-gate check --mode stable
```

From a clone of this repository:

```sh
uv sync
uv run dep-gate check --repo /path/to/project --mode stable
```

Options for `check`:

| Option | Default | Purpose |
|--------|---------|---------|
| `--repo` | `.` | The repository to read |
| `--mode` | `auto` | `stable` for a release check, `warn` for a report, `auto` to choose from `CI_COMMIT_TAG` |
| `--min-age-days` | 7 | Age limit in days (1 or more). `DEP_GATE_MIN_AGE_DAYS` sets the same value. |
| `--allowlist` | `.dependency-allowlist.toml` in the repository | Path to the allowlist |
| `--report-dir` | `dep-gate-report` | Where the reports go |
| `--cache-dir` | `.dep-gate-cache` | Where the tool keeps registry answers for published releases |

## Develop

```sh
uv run ruff check
uv run ruff format --check
uv run mypy
uv run pytest
```

The pipeline of this repository runs the same commands. It builds the image with kaniko. A tag such as `v1.0.0` pushes the image to the container registry of the project. Merge request pipelines build the image without a push and check this repository with the command from source.
