# This Source Code Form is subject to the terms of the Mozilla Public License,
# v. 2.0. If a copy of the MPL was not distributed with this file, You can
# obtain one at http://mozilla.org/MPL/2.0/.
import runpy

import pytest
from github import GithubException
from github.ContentFile import ContentFile

from prefmonitor.main import (
    REPO_NAME,
    TEMPLATE_DIR,
    enable_pref,
    get_closed_prefs,
    main,
    monitor,
    parse_args,
    remove_pref,
)

PREF = "example.pref"
TITLE = '[prefmonitor] - Template pref "example.pref" can be removed'
BODY = (
    'All entries in the `review_on_close` field for pref "example.pref" '
    "have been resolved.  This pref entry can be safely removed."
)
TEMPLATE = """# Template header
pref:
  # Explanation of the tracked pref
  example.pref:
    review_on_close:
    - 1
    - 2
    variants:
      default:
      - null
  # Explanation of the other pref
  other.pref:
    variants:
      default:
      - true
variant: []
"""
UPDATED = """# Template header
pref:
  # Explanation of the other pref
  other.pref:
    variants:
      default:
      - true
variant: []
"""


DISABLED = TEMPLATE.replace("review_on_close:", "disabled:")
ENABLED = TEMPLATE.replace("    review_on_close:\n    - 1\n    - 2\n", "")


@pytest.mark.parametrize("field", ["review_on_close", "disabled"])
@pytest.mark.parametrize(
    "bugs, expected",
    [
        ([(1, "RESOLVED"), (2, "RESOLVED")], [PREF]),
        ([(1, "RESOLVED"), (2, "NEW")], []),
        ([(1, "RESOLVED")], []),
        ([], []),
    ],
)
def test_get_closed_prefs(mocker, bugs, expected, field):
    """Require a resolved response for every listed bug.

    :param mocker: Pytest fixture for creating mocks.
    :param bugs: Bug IDs and statuses returned by the mocked Bugzilla client.
    :param expected: Pref names expected to be eligible.
    :param field: Entry field that lists the bugs.
    """
    bugsy = mocker.Mock()
    bugsy.request.return_value = {
        "bugs": [{"id": bug_id, "status": status} for bug_id, status in bugs]
    }
    template = TEMPLATE.replace("review_on_close", field)
    assert get_closed_prefs(template, bugsy, field) == expected
    bugsy.request.assert_called_once_with("bug", params={"id": [1, 2]})


def test_remove_pref_preserves_surrounding_comments():
    """Verify that removing a pref preserves comments outside its entry."""
    assert remove_pref(TEMPLATE, PREF) == UPDATED


def test_remove_pref_removes_only_its_unused_variant():
    """Remove a variant declaration only when its last reference is removed."""
    template = TEMPLATE.replace(
        "      - null\n", "      - null\n      extra:\n      - true\n"
    )
    template = template.replace("variant: []", "variant:\n- extra")
    assert remove_pref(template, PREF) == UPDATED

    template = template.replace(
        "variant:\n- extra", "      extra:\n      - false\nvariant:\n- extra"
    )
    expected = UPDATED.replace(
        "variant: []", "      extra:\n      - false\nvariant:\n- extra"
    )
    assert remove_pref(template, PREF) == expected


@pytest.mark.parametrize(
    "template, expected",
    [
        (DISABLED, ENABLED),
        # flow style list
        (
            DISABLED.replace("disabled:\n    - 1\n    - 2\n", "disabled: [1, 2]\n"),
            ENABLED,
        ),
        # comments on the field are removed, comments on the next field are kept
        (
            DISABLED.replace("    disabled:", "    # crashes\n    disabled:").replace(
                "    - 2\n", "    - 2  # intermittent\n    # values\n"
            ),
            ENABLED.replace("    variants:", "    # values\n    variants:", 1),
        ),
        # last field in the entry, followed by another pref's comment
        (
            ENABLED.replace("      - null\n", "      - null\n    disabled:\n    - 1\n"),
            ENABLED,
        ),
        # last field in the file, without a trailing newline
        (
            "variant: []\npref:\n  example.pref:\n    variants:\n      default: [1]\n"
            "    disabled:\n    - 1",
            "variant: []\npref:\n  example.pref:\n    variants:\n      default: [1]\n",
        ),
        # review_on_close is not affected
        (
            TEMPLATE.replace(
                "    variants:", "    disabled:\n    - 3\n    variants:", 1
            ),
            TEMPLATE,
        ),
    ],
)
def test_enable_pref(template, expected):
    """Verify that only the `disabled` field and its comments are removed.

    :param template: Template containing a disabled pref.
    :param expected: Template expected after enabling the pref.
    """
    assert enable_pref(template, PREF) == expected


@pytest.fixture
def repo(mocker):
    """Provide a mock Prefpicker repository with two templates.

    Both templates contain the same tracked pref, and the mocked Bugzilla
    client reports that all of its dependencies are resolved.

    :param mocker: Pytest fixture for patching clients and creating mocks.
    """
    bugsy = mocker.patch("prefmonitor.main.Bugsy").return_value
    bugsy.request.return_value = {
        "bugs": [{"id": 1, "status": "RESOLVED"}, {"id": 2, "status": "RESOLVED"}]
    }
    repository = mocker.Mock()
    repository.default_branch = "master"
    repository.get_branch.return_value.commit.sha = "base-sha"
    parent = repository.get_git_commit.return_value
    parent.sha = "base-sha"
    repository.create_git_commit.return_value.sha = "commit-sha"
    repository.get_pulls.return_value = []
    templates = []
    for name in ("first.yml", "second.yml"):
        template = mocker.Mock(
            spec=ContentFile, type="file", path=f"{TEMPLATE_DIR}/{name}"
        )
        template.name = name
        template.decoded_content = TEMPLATE.encode()
        templates.append(template)
    contents = {
        TEMPLATE_DIR: templates,
        **{template.path: template for template in templates},
    }
    repository.get_contents.side_effect = lambda path, *, ref: contents[path]
    return repository


def test_monitor_creates_pull_request_with_removals(repo):
    """Verify that one pull request removes a pref from both templates.

    Check that template reads use the same base revision as the removal commit
    and that the pull request uses the expected title and body.

    :param repo: Mock Prefpicker repository containing both templates.
    """
    monitor(repo, False)
    repo.get_branch.assert_called_once_with("master")
    assert all(
        call.kwargs == {"ref": "base-sha"} for call in repo.get_contents.call_args_list
    )
    changes = repo.create_git_tree.call_args.args[0]
    assert [change._identity for change in changes] == [
        {
            "path": f"{TEMPLATE_DIR}/{name}",
            "mode": "100644",
            "type": "blob",
            "content": UPDATED,
        }
        for name in ("first.yml", "second.yml")
    ]
    parent = repo.get_git_commit.return_value
    repo.create_git_tree.assert_called_once_with(changes, base_tree=parent.tree)
    repo.create_git_commit.assert_called_once_with(
        f"fix(prefs): remove {PREF}", repo.create_git_tree.return_value, [parent]
    )
    head = repo.create_pull.call_args.kwargs["head"]
    repo.create_git_ref.assert_called_once_with(f"refs/heads/{head}", "commit-sha")
    repo.create_pull.assert_called_once_with(
        base="master", head=head, title=TITLE, body=BODY
    )


def test_monitor_creates_pull_request_to_enable_pref(repo):
    """Verify that one pull request enables a pref in both templates.

    :param repo: Mock Prefpicker repository that will serve disabled prefs.
    """
    for source in repo.get_contents(TEMPLATE_DIR, ref="base-sha"):
        source.decoded_content = DISABLED.encode()
    monitor(repo, False)
    changes = repo.create_git_tree.call_args.args[0]
    assert [change._identity["content"] for change in changes] == [ENABLED, ENABLED]
    assert repo.create_git_commit.call_args.args[0] == f"fix(prefs): enable {PREF}"
    repo.create_pull.assert_called_once()
    pull = repo.create_pull.call_args.kwargs
    assert pull["head"].startswith("prefmonitor/enable-")
    assert pull["title"] == f'[prefmonitor] - Template pref "{PREF}" can be enabled'
    assert "`disabled` field" in pull["body"]


def test_monitor_prefers_removal_over_enabling(repo):
    """Verify that a pref eligible for both changes is only proposed for removal.

    :param repo: Mock Prefpicker repository that will serve disabled prefs.
    """
    template = TEMPLATE.replace(
        "    variants:", "    disabled:\n    - 1\n    variants:", 1
    )
    for source in repo.get_contents(TEMPLATE_DIR, ref="base-sha"):
        source.decoded_content = template.encode()
    monitor(repo, False)
    repo.create_pull.assert_called_once()
    assert repo.create_pull.call_args.kwargs["title"] == TITLE


@pytest.mark.parametrize("dry_run, duplicate", [(True, False), (False, True)])
def test_monitor_skips_writes(repo, mocker, dry_run, duplicate):
    """Verify that dry runs and existing pull requests cause no GitHub writes.

    :param repo: Mock Prefpicker repository.
    :param mocker: Pytest fixture for creating the existing pull request mock.
    :param dry_run: Whether the monitor runs in preview mode.
    :param duplicate: Whether an open pull request already covers the pref.
    """
    if duplicate:
        pull = mocker.Mock()
        pull.title = TITLE
        repo.get_pulls.return_value = [pull]
    monitor(repo, dry_run)
    repo.create_git_tree.assert_not_called()
    repo.create_git_commit.assert_not_called()
    repo.create_git_ref.assert_not_called()
    repo.get_git_ref.assert_not_called()
    repo.create_pull.assert_not_called()


def test_monitor_skips_last_pref(repo, caplog):
    """Verify that the monitor logs and skips removals that would empty a template.

    :param repo: Mock Prefpicker repository that will serve single-pref templates.
    :param caplog: Pytest fixture that captures the skip warning.
    """
    template = TEMPLATE.replace(
        "  # Explanation of the other pref\n  other.pref:\n"
        "    variants:\n      default:\n      - true\n",
        "",
    )
    for source in repo.get_contents(TEMPLATE_DIR, ref="base-sha"):
        source.decoded_content = template.encode()
    monitor(repo, False)
    repo.create_git_tree.assert_not_called()
    repo.create_pull.assert_not_called()
    assert "it is the last pref" in caplog.text


def test_monitor_retries_after_branch_creation(repo, mocker):
    """Verify that a retry can open a pull request from a matching branch.

    :param repo: Mock Prefpicker repository where the branch already exists.
    :param mocker: Pytest fixture for creating the existing commit mock.
    """
    parent = repo.get_git_commit.return_value
    existing = mocker.Mock(tree=repo.create_git_tree.return_value, parents=[parent])
    repo.get_git_commit.side_effect = [parent, existing]
    repo.create_git_ref.side_effect = GithubException(422)
    monitor(repo, False)
    repo.create_pull.assert_called_once()


def test_monitor_rejects_branch_with_unexpected_changes(repo, mocker):
    """Verify that a retry rejects an existing branch with a different tree.

    :param repo: Mock Prefpicker repository where the branch already exists.
    :param mocker: Pytest fixture for creating the unexpected commit mock.
    """
    parent = repo.get_git_commit.return_value
    repo.get_git_commit.side_effect = [parent, mocker.Mock()]
    repo.create_git_ref.side_effect = GithubException(422)
    with pytest.raises(GithubException):
        monitor(repo, False)
    repo.create_pull.assert_not_called()


def test_parse_args_token_and_options(monkeypatch):
    """Verify that the CLI parses options and gives the explicit token precedence.

    :param monkeypatch: Pytest fixture used to set the fallback token.
    """
    monkeypatch.setenv("GITHUB_TOKEN", "environment-token")
    args = parse_args(["--token", "explicit-token", "--log-level", "DEBUG", "-d"])
    assert (args.token, args.log_level, args.dry_run) == (
        "explicit-token",
        "DEBUG",
        True,
    )
    assert parse_args([]).token == "environment-token"


def test_parse_args_requires_token(monkeypatch, capsys):
    """Verify that the CLI exits with an error when no token is available.

    :param monkeypatch: Pytest fixture used to clear the fallback token.
    :param capsys: Pytest fixture that captures the CLI error output.
    """
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    with pytest.raises(SystemExit) as exc:
        parse_args([])
    assert exc.value.code == 2
    assert "You must supply a Github access token" in capsys.readouterr().err


def test_main_monitors_prefpicker(mocker):
    """Verify that the CLI runs the monitor against Prefpicker in dry-run mode.

    :param mocker: Pytest fixture used to patch the GitHub client and monitor.
    """
    github = mocker.patch("prefmonitor.main.Github").return_value.__enter__.return_value
    run_monitor = mocker.patch("prefmonitor.main.monitor")
    main(["--token", "test-token", "--dry-run"])
    github.get_repo.assert_called_once_with(REPO_NAME)
    run_monitor.assert_called_once_with(github.get_repo.return_value, True)


def test_module_entry_point(mocker):
    """Verify that running the package as a module invokes the CLI.

    :param mocker: Pytest fixture used to patch the CLI entry point.
    """
    entry = mocker.patch("prefmonitor.main.main")
    runpy.run_module("prefmonitor.__main__", run_name="__main__")
    entry.assert_called_once_with()
