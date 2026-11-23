from dataclasses import dataclass
from http import HTTPStatus
from typing import Annotated, cast
from urllib.parse import quote

from subako_function_sdk import Param, http, serve, tool


@dataclass
class Repo:
    full_name: str
    stars: int
    description: str | None


@tool
def repo(
    owner: Annotated[str, Param("The user or organization, e.g. python")],
    name: Annotated[str, Param("The repository, e.g. cpython")],
) -> Repo:
    """Look up a public GitHub repository's star count and description."""
    # GitHub refuses requests without a User-Agent.
    headers = {"accept": "application/vnd.github+json", "user-agent": "subako-function-sdk-python-example"}
    # The model chooses owner and name, so quote them: ".." would otherwise reach another path.
    url = f"https://api.github.com/repos/{quote(owner, safe='')}/{quote(name, safe='')}"
    found = http.get(url, headers=headers)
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


serve([repo])
