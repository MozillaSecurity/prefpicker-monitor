# This Source Code Form is subject to the terms of the Mozilla Public License,
# v. 2.0. If a copy of the MPL was not distributed with this file, You can
# obtain one at http://mozilla.org/MPL/2.0/.
from json import dumps
from pathlib import Path
from types import SimpleNamespace
import runpy

import pytest

from github.Issue import Issue

from prefmonitor.main import get_closed_prefs, create_issues, ISSUE_TITLE, ISSUE_BODY
from prefmonitor.main import main, parse_args

BUG_ID = 123456
TEMPLATE = {
    "pref": {
        "dom.imagecapture.enabled": {
            "review_on_close": [BUG_ID],
            "variants": {"default": [None]},
        }
    }
}


@pytest.mark.parametrize("status, count", [("RESOLVED", 1), ("NEW", 0)])
def test_get_closed_prefs(mocker, status, count):
    """Verify that prefs with resolved dependencies are identified"""
    mocker.patch(
        "prefmonitor.main.PrefPicker.templates", return_value=[Path("/foo/bar.yml")]
    )
    mocker.patch(
        "pathlib.Path.read_bytes", return_value=dumps(TEMPLATE).encode("utf-8")
    )
    mocker.patch(
        "prefmonitor.main.Bugsy.request",
        return_value={"bugs": [{"id": BUG_ID, "status": status}]},
    )
    assert len(get_closed_prefs()) == count


@pytest.mark.parametrize("dry_run", [True, False])
def test_create_issues_success(mocker, dry_run):
    """Verify that issues are created"""
    mock_github_class = mocker.patch("prefmonitor.main.Github")
    mock_github_instance = mock_github_class.return_value
    mock_repo = mock_github_instance.get_repo.return_value

    create_issues(["dom.imagecapture.enabled"], "", dry_run)

    title = ISSUE_TITLE.substitute({"pref": "dom.imagecapture.enabled"})
    body = ISSUE_BODY.substitute({"pref": "dom.imagecapture.enabled"})
    if dry_run:
        mock_repo.create_issue.assert_not_called()
    else:
        mock_repo.create_issue.assert_called_once_with(title=title, body=body)


def test_create_issues_duplicate(mocker):
    """Verify that no duplicate issues are created"""
    pref = "dom.imagecapture.enabled"
    title = ISSUE_TITLE.substitute({"pref": pref})

    mock_github_class = mocker.patch("prefmonitor.main.Github")
    mock_github_instance = mock_github_class.return_value
    mock_repo = mock_github_instance.get_repo.return_value

    issue = mocker.MagicMock(Issue)
    issue.title = title
    mock_repo.get_issues = mocker.MagicMock(return_value=[issue])

    create_issues([pref], "", False)
    mock_repo.create_issue.assert_not_called()


def test_parse_args_token_and_options(monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", "environment-token")
    args = parse_args(["--token", "explicit-token", "--log-level", "DEBUG", "-d"])
    assert (args.token, args.log_level, args.dry_run) == (
        "explicit-token",
        "DEBUG",
        True,
    )
    assert parse_args([]).token == "environment-token"


def test_parse_args_requires_token(monkeypatch, capsys):
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    with pytest.raises(SystemExit) as exc:
        parse_args([])
    assert exc.value.code == 2
    assert "You must supply a Github access token" in capsys.readouterr().err


@pytest.mark.parametrize("prefs", [[], ["example.pref"]])
def test_main_dispatches_resolved_prefs(mocker, prefs):
    mocker.patch("prefmonitor.main.get_closed_prefs", return_value=prefs)
    create = mocker.patch("prefmonitor.main.create_issues")
    main(["--token", "test-token", "--dry-run"])
    if prefs:
        create.assert_called_once_with(prefs, "test-token", True)
    else:
        create.assert_not_called()


def test_module_entry_point(mocker):
    entry = mocker.patch("prefmonitor.main.main")
    runpy.run_module("prefmonitor.__main__", run_name="__main__")
    entry.assert_called_once_with()


@pytest.mark.parametrize(
    "statuses, expected",
    [(["RESOLVED", "RESOLVED"], True), (["RESOLVED", "NEW"], False)],
)
def test_get_closed_prefs_multiple_dependencies(mocker, statuses, expected):
    template = {"pref": {"tracked": {"review_on_close": [1, 2]}, "untracked": {}}}
    mocker.patch(
        "prefmonitor.main.PrefPicker.templates", return_value=[Path("/template.yml")]
    )
    mocker.patch("pathlib.Path.read_bytes", return_value=dumps(template).encode())
    request = mocker.patch(
        "prefmonitor.main.Bugsy.request",
        return_value={"bugs": [{"status": status} for status in statuses]},
    )
    assert get_closed_prefs() == (["tracked"] if expected else [])
    request.assert_called_once_with("bug", params={"id": [1, 2]})


@pytest.mark.parametrize("duplicate", [True, False])
def test_create_issues_with_existing_issues(mocker, duplicate):
    repo = mocker.patch("prefmonitor.main.Github").return_value.get_repo.return_value
    title = ISSUE_TITLE.substitute(pref="example.pref")
    repo.get_issues.return_value = [SimpleNamespace(title="unrelated")]
    if duplicate:
        repo.get_issues.return_value.append(SimpleNamespace(title=title))
    create_issues(["example.pref"], "token", False)
    if duplicate:
        repo.create_issue.assert_not_called()
    else:
        repo.create_issue.assert_called_once_with(
            title=title, body=ISSUE_BODY.substitute(pref="example.pref")
        )
