from dataclasses import dataclass
from datetime import timedelta
from http import HTTPStatus
from typing import Annotated, cast
from urllib.parse import quote

from subako_function_sdk import Backoff, Occurred, Param, Polled, event, http, serve, tool


@dataclass
class Repo:
    full_name: str
    stars: int
    description: str | None


# GitHub refuses requests without a User-Agent.
HEADERS = {"accept": "application/vnd.github+json", "user-agent": "subako-function-sdk-python-example"}


@tool
def repo(
    owner: Annotated[str, Param("The user or organization, e.g. python")],
    name: Annotated[str, Param("The repository, e.g. cpython")],
) -> Repo:
    """Look up a public GitHub repository's star count and description."""
    # The model chooses owner and name, so quote them: ".." would otherwise reach another path.
    url = f"https://api.github.com/repos/{quote(owner, safe='')}/{quote(name, safe='')}"
    found = http.get(url, headers=HEADERS)
    if found.status != HTTPStatus.OK:
        raise LookupError(f"GitHub answered {found.status} for {owner}/{name}")
    data = found.json()
    if not isinstance(data, dict):
        raise TypeError("GitHub's answer is not an object")
    fields = cast("dict[str, object]", data)
    stars, description = fields.get("stargazers_count"), fields.get("description")
    if not isinstance(stars, int):
        raise TypeError("GitHub's answer has no star count")
    return Repo(
        full_name=f"{owner}/{name}",
        stars=stars,
        description=description if isinstance(description, str) else None,
    )


@dataclass
class Issue:
    number: int
    title: str
    url: str


@event(name="issue.opened", backoff=Backoff.doubling(timedelta(minutes=2), timedelta(hours=1)))
class IssueOpened:
    """A new issue is opened in a public GitHub repository."""

    @staticmethod
    def start(
        owner: Annotated[str, Param("The user or organization, e.g. python")],
        name: Annotated[str, Param("The repository, e.g. cpython")],
    ) -> str:
        """Start from the newest issue there is now, so a subscription never replays older ones."""
        newest = _newest_issues(owner, name)
        return str(newest[0].number if newest else 0)

    @staticmethod
    def poll(owner: str, name: str, cursor: str) -> Polled[Issue]:
        """Report the issues numbered past the cursor, oldest first."""
        since = int(cursor)
        opened = sorted(
            (issue for issue in _newest_issues(owner, name) if issue.number > since), key=lambda i: i.number
        )
        events = [Occurred(f"{owner}/{name}#{issue.number}", issue) for issue in opened]
        return Polled(events, str(opened[-1].number if opened else since))


def _newest_issues(owner: str, name: str) -> list[Issue]:
    """Return the 20 issues most recently opened, newest first, without pull requests."""
    query = "state=all&sort=created&direction=desc&per_page=20"
    url = f"https://api.github.com/repos/{quote(owner, safe='')}/{quote(name, safe='')}/issues?{query}"
    found = http.get(url, headers=HEADERS)
    if found.status != HTTPStatus.OK:
        raise LookupError(f"GitHub answered {found.status} for {owner}/{name}")
    listed = cast("list[dict[str, object]]", found.json())
    return [
        Issue(number=cast("int", item["number"]), title=cast("str", item["title"]), url=cast("str", item["html_url"]))
        for item in listed
        if "pull_request" not in item
    ]


serve([repo], events=[IssueOpened])
