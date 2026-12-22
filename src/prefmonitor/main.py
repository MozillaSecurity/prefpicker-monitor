# This Source Code Form is subject to the terms of the Mozilla Public License,
# v. 2.0. If a copy of the MPL was not distributed with this file, You can
# obtain one at http://mozilla.org/MPL/2.0/.

import os
from argparse import ArgumentParser, Namespace
from collections import defaultdict
from hashlib import sha256
from logging import DEBUG, ERROR, INFO, WARNING, basicConfig, getLogger
from string import Template
from typing import Any, NamedTuple

from bugsy import Bugsy
from github import Auth, Github, GithubException, InputGitTreeElement
from github.ContentFile import ContentFile
from github.GitCommit import GitCommit
from github.Repository import Repository
from yaml import SafeLoader, compose, safe_load
from yaml.nodes import MappingNode, SequenceNode

LOG = getLogger(__name__)

REPO_NAME = "MozillaSecurity/prefpicker"
TEMPLATE_DIR = "src/prefpicker/templates"


class Proposal(NamedTuple):
    """Describe a kind of template change and the text used to propose it."""

    action: str
    title: Template
    body: Template


REMOVE = Proposal(
    "remove",
    Template('[prefmonitor] - Template pref "$pref" can be removed'),
    Template(
        'All entries in the `review_on_close` field for pref "$pref" have been '
        "resolved.  This pref entry can be safely removed."
    ),
)
ENABLE = Proposal(
    "enable",
    Template('[prefmonitor] - Template pref "$pref" can be enabled'),
    Template(
        'All entries in the `disabled` field for pref "$pref" have been resolved.  '
        "The `disabled` field can be removed to enable this pref."
    ),
)


def parse_args(argv: Any = None) -> Namespace:
    """Parse the command-line options and require a GitHub token.

    :param argv: Argument list, or None to read arguments from sys.argv.
    """
    log_level_map = {"ERROR": ERROR, "WARN": WARNING, "INFO": INFO, "DEBUG": DEBUG}

    parser = ArgumentParser("PrefMonitor - Prefpicker bug dependency monitor")
    parser.add_argument(
        "--token",
        default=os.environ.get("GITHUB_TOKEN"),
        help="Github personal access token",
    )
    parser.add_argument(
        "--log-level",
        choices=sorted(log_level_map),
        default="INFO",
        help="Configure console logging (default: %(default)s)",
    )
    parser.add_argument(
        "-d",
        "--dry-run",
        action="store_true",
        help="Perform dry run",
    )

    args = parser.parse_args(argv)
    if not args.token:
        parser.error("You must supply a Github access token!")

    return args


def get_closed_prefs(content: str, bugsy: Bugsy, field: str) -> list[str]:
    """Find prefs whose bugs in the given field are all resolved.

    A pref is eligible only if it lists at least one bug in the field
    and Bugzilla returns every listed bug with status `RESOLVED`.

    :param content: Prefpicker template as YAML text.
    :param bugsy: Bugzilla client used to look up dependencies.
    :param field: Entry field listing bug IDs, `review_on_close` or `disabled`.
    """
    closed = []
    for pref, entry in safe_load(content)["pref"].items():
        bug_ids = set(entry.get(field, []))
        if not bug_ids:
            continue
        result = bugsy.request("bug", params={"id": sorted(bug_ids)})
        resolved = {bug["id"] for bug in result["bugs"] if bug["status"] == "RESOLVED"}
        if bug_ids <= resolved:
            closed.append(pref)
            LOG.info(f'All `{field}` bugs for pref "{pref}" have been resolved.')
        else:
            LOG.info(f'The pref "{pref}" has unresolved `{field}` bugs.')
    return closed


def remove_unused_variants(content: str, unused: set[str]) -> str:
    """Remove the specified variant declarations from a template.

    Use YAML source positions to preserve surrounding formatting and comments.
    Keep the `variant` key as an empty list when its last declaration is removed.

    :param content: Template YAML after the pref was removed.
    :param unused: Names of variants with no remaining references.
    """
    document = compose(content, Loader=SafeLoader)
    assert isinstance(document, MappingNode)
    key, variants = next(pair for pair in document.value if pair[0].value == "variant")
    assert isinstance(variants, SequenceNode)
    lines = content.splitlines(keepends=True)
    for item in reversed(variants.value):
        if item.value in unused:
            end = item.end_mark.line + bool(item.end_mark.column)
            del lines[item.start_mark.line : end]
    if all(item.value in unused for item in variants.value):
        line = key.end_mark.line
        column = key.end_mark.column + 1
        lines[line] = lines[line][:column] + " []" + lines[line][column:]
    return "".join(lines)


def remove_pref(content: str, pref: str) -> str | None:
    """Remove a pref entry from a template.

    Remove the entry's leading comments and any variants used only by that
    entry, then verify that the YAML data changed as expected. Return None if
    removing the pref would leave the template empty.

    :param content: Prefpicker template as YAML text.
    :param pref: Name of the pref to remove.
    """
    document = compose(content, Loader=SafeLoader)
    assert isinstance(document, MappingNode)
    section = next(value for key, value in document.value if key.value == "pref")
    assert isinstance(section, MappingNode)
    lines = content.splitlines(keepends=True)

    for index, (key, _) in enumerate(section.value):
        if key.value != pref:
            continue
        if len(section.value) == 1:
            return None
        start = key.start_mark.line
        end = (
            section.value[index + 1][0].start_mark.line
            if index + 1 < len(section.value)
            else section.end_mark.line + bool(section.end_mark.column)
        )
        comment_prefix = " " * key.start_mark.column + "#"
        while lines[start - 1].startswith(comment_prefix):
            start -= 1
        while end > start and (
            not lines[end - 1].strip()
            or lines[end - 1].startswith((comment_prefix, "#"))
        ):
            end -= 1
        del lines[start:end]
        updated = "".join(lines)
        expected = safe_load(content)
        removed = expected["pref"].pop(pref)
        used_variants = {"default"}
        for entry in expected["pref"].values():
            used_variants.update(entry.get("variants", {}))
        unused = set(removed.get("variants", {})) - used_variants
        if unused:
            expected["variant"] = [v for v in expected["variant"] if v not in unused]
            updated = remove_unused_variants(updated, unused)
        if safe_load(updated) != expected:
            raise ValueError(f'Unexpected YAML changes while removing "{pref}"')
        return updated
    raise ValueError(f'Pref "{pref}" is missing from the template')


def enable_pref(content: str, pref: str) -> str:
    """Remove the `disabled` field from a pref entry.

    Remove the field's leading comments, then verify that the YAML data changed
    as expected.

    :param content: Prefpicker template as YAML text.
    :param pref: Name of the pref to enable.
    """
    document = compose(content, Loader=SafeLoader)
    assert isinstance(document, MappingNode)
    section = next(value for key, value in document.value if key.value == "pref")
    entry = next(value for key, value in section.value if key.value == pref)
    key, bugs = next(pair for pair in entry.value if pair[0].value == "disabled")
    assert isinstance(bugs, SequenceNode)
    lines = content.splitlines(keepends=True)
    start = key.start_mark.line
    comment_prefix = " " * key.start_mark.column + "#"
    while lines[start - 1].startswith(comment_prefix):
        start -= 1
    # A block sequence's end mark is the start of the next token, so use its last item.
    last = bugs if bugs.flow_style else bugs.value[-1]
    del lines[start : last.end_mark.line + 1]
    updated = "".join(lines)
    expected = safe_load(content)
    del expected["pref"][pref]["disabled"]
    if safe_load(updated) != expected:
        raise ValueError(f'Unexpected YAML changes while enabling "{pref}"')
    return updated


def create_pull_request(
    repo: Repository,
    base: str,
    parent: GitCommit,
    *,
    proposal: Proposal,
    pref: str,
    changes: list[InputGitTreeElement],
) -> None:
    """Publish a pref change commit and open its pull request.

    Commit the edits to all affected templates together. If a retry finds the
    branch already published, reuse it only if its tree and parent match.

    :param repo: GitHub repository where the pull request will be opened.
    :param base: Name of the pull request's target branch.
    :param parent: Target branch commit used to prepare the template edits.
    :param proposal: Kind of change being proposed.
    :param pref: Name of the pref being changed.
    :param changes: File edits for all affected templates.
    """
    title = proposal.title.substitute(pref=pref)
    tree = repo.create_git_tree(changes, base_tree=parent.tree)
    commit = repo.create_git_commit(
        f"fix(prefs): {proposal.action} {pref}", tree, [parent]
    )
    pref_hash = sha256(pref.encode()).hexdigest()[:16]
    head = f"prefmonitor/{proposal.action}-{pref_hash}-{parent.sha}"
    ref = f"heads/{head}"
    try:
        repo.create_git_ref(f"refs/{ref}", commit.sha)
    except GithubException as error:
        # A previous attempt may have published the branch before opening its PR.
        if error.status not in (409, 422):
            raise
        existing = repo.get_git_commit(repo.get_git_ref(ref).object.sha)
        if existing.tree.sha != tree.sha or [p.sha for p in existing.parents] != [
            parent.sha
        ]:
            raise error
    try:
        repo.create_pull(
            base=base,
            head=head,
            title=title,
            body=proposal.body.substitute(pref=pref),
        )
    except GithubException as error:
        if error.status != 422 or not list(
            repo.get_pulls(state="open", base=base, head=f"{repo.owner.login}:{head}")
        ):
            raise


def monitor(repo: Repository, dry_run: bool) -> None:
    """Check Prefpicker templates and propose pref removals and enablements.

    Read templates from one default branch commit and group eligible edits
    into one pull request per pref and kind of change. Skip changes with an
    existing open pull request and removals that would leave a template empty.
    Do not propose enabling a pref that is eligible for removal.

    :param repo: Prefpicker's GitHub repository.
    :param dry_run: Whether to log proposed pull requests without publishing them.
    """
    base = repo.default_branch
    base_sha = repo.get_branch(base).commit.sha
    templates = repo.get_contents(TEMPLATE_DIR, ref=base_sha)
    assert isinstance(templates, list)
    bugsy = Bugsy()
    proposals: dict[tuple[Proposal, str], list[InputGitTreeElement]] = defaultdict(list)
    for template in templates:
        if template.type != "file" or not template.name.lower().endswith(".yml"):
            continue
        source = repo.get_contents(template.path, ref=base_sha)
        assert isinstance(source, ContentFile)
        content = source.decoded_content.decode("utf-8")
        obsolete = get_closed_prefs(content, bugsy, "review_on_close")
        for pref in obsolete:
            updated = remove_pref(content, pref)
            if updated is None:
                LOG.warning(
                    f'Skipping "{pref}" because it is the last pref in {template.path}.'
                )
                continue
            proposals[REMOVE, pref].append(
                InputGitTreeElement(template.path, "100644", "blob", updated)
            )
        for pref in get_closed_prefs(content, bugsy, "disabled"):
            if pref not in obsolete:
                updated = enable_pref(content, pref)
                proposals[ENABLE, pref].append(
                    InputGitTreeElement(template.path, "100644", "blob", updated)
                )

    if not proposals:
        return
    open_titles = {pull.title for pull in repo.get_pulls(state="open", base=base)}
    parent = None if dry_run else repo.get_git_commit(base_sha)
    for (proposal, pref), changes in proposals.items():
        title = proposal.title.substitute(pref=pref)
        if title in open_titles:
            LOG.info(f"Pull request already exists: {title}")
        elif parent is None:
            LOG.info(f"Would create pull request: {title}")
        else:
            LOG.info(f"Creating pull request: {title}")
            create_pull_request(
                repo, base, parent, proposal=proposal, pref=pref, changes=changes
            )


def main(argv: list[str] | None = None) -> None:
    """Run Prefmonitor from the command line.

    Configure logging and authenticate to GitHub before checking the templates.

    :param argv: Argument list, or None to read arguments from sys.argv.
    """
    args = parse_args(argv)
    # set output verbosity
    if args.log_level == "DEBUG":
        date_fmt = None
        log_fmt = "%(asctime)s %(levelname).1s %(name)s | %(message)s"
    else:
        date_fmt = "%Y-%m-%d %H:%M:%S"
        log_fmt = "[%(asctime)s] %(message)s"
    basicConfig(
        format=log_fmt,
        datefmt=date_fmt,
        level=WARNING if args.log_level == "WARN" else args.log_level,
    )

    with Github(auth=Auth.Token(args.token)) as github:
        monitor(github.get_repo(REPO_NAME), args.dry_run)
