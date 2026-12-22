# prefpicker-monitor

[![CI](https://github.com/MozillaSecurity/prefpicker-monitor/actions/workflows/ci.yml/badge.svg)](https://github.com/MozillaSecurity/prefpicker-monitor/actions/workflows/ci.yml)
[![Ruff](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/ruff/main/assets/badge/v2.json)](https://github.com/astral-sh/ruff)
[![codecov](https://codecov.io/gh/MozillaSecurity/prefpicker-monitor/branch/main/graph/badge.svg)](https://codecov.io/gh/MozillaSecurity/prefpicker-monitor)

Prefpicker bug dependency monitor

## Overview

Prefpicker-monitor checks the pref templates on Prefpicker's default branch. When all bugs listed in a pref entry's `review_on_close` field are resolved, it opens a pull request that removes the entry. When all bugs listed in a pref entry's `disabled` field are resolved, it opens a pull request that removes the field, which enables the pref.

Maintainers can edit open removal PRs to resolve conflicts or remove a variant that became unused after another PR merged. A template's last pref requires manual review because Prefpicker rejects an empty template.

## Installation

```shell
git clone https://github.com/MozillaSecurity/prefpicker-monitor
cd prefpicker-monitor
 uv sync --group dev
```

## Basic Usage

```shell
export GITHUB_TOKEN="your-github-token"
uv run prefmonitor
[2022-04-20 09:17:50] The pref "dom.imagecapture.enabled" has unresolved `review_on_close` bugs.
[2022-04-20 09:17:53] All `review_on_close` bugs for pref "foo.bar.pref" have been resolved.
[2022-04-20 09:17:53] Creating pull request: [prefmonitor] - Template pref "foo.bar.pref" can be removed
```

Use `uv run prefmonitor --dry-run` to preview which pull requests would open without writing to GitHub.

The GitHub token needs `contents: write` and `pull-requests: write` on `MozillaSecurity/prefpicker`. When the Prefpicker workflow uses `GITHUB_TOKEN`, enable **Allow GitHub Actions to create and approve pull requests** in the [repository's Actions settings](https://docs.github.com/en/repositories/managing-your-repositorys-settings-and-features/enabling-features-for-your-repository/managing-github-actions-settings-for-a-repository#preventing-github-actions-from-creating-or-approving-pull-requests).

## Contributing

Before submitting commits, install the pre-commit and commit-message hooks:

```shell
uv run pre-commit install
uv run pre-commit install --hook-type commit-msg
```
