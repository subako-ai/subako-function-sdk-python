# subako-function-sdk

Write Subako function packages in Python. Each tool becomes a function an agent can call.

```python
from dataclasses import dataclass
from typing import Annotated
from urllib.parse import quote

from subako_function_sdk import Param, http, serve, tool


@dataclass
class Stars:
    stars: int


@tool
def repo(owner: Annotated[str, Param("GitHub owner")], name: str) -> Stars:
    """A GitHub repository's stars."""
    # The model chooses owner and name, so quote them: ".." would otherwise reach another path.
    url = f"https://api.github.com/repos/{quote(owner, safe='')}/{quote(name, safe='')}"
    found = http.get(url, headers={"user-agent": "my-function"})
    return Stars(stars=found.json()["stargazers_count"])


serve([repo])
```

- The function's name is the tool's name and its docstring is the description the model reads.
- Type hints become the JSON Schema of the arguments, and arguments are checked against them: `str`, `int`, `float`, `bool`, `list[T]`, `Literal[...]`, `StrEnum`, `X | None`, dataclasses, and `Annotated[T, Param("...")]` for descriptions. A dataclass return, or an `Answer` of one, also becomes the output schema.
- A raised exception becomes a result the model reads with `isError` set. `async def` tools work too.
- `http` is the only way out to the network. The worker sends each request for the function: only https, only to hosts the agent's function grant allows, and with any stored credential the grant names for that origin attached on the way out. A module has no sockets, so database drivers, WebSockets and any other protocol cannot connect. `save_to=` and `VolumeFile` move large or binary bodies through `/volume`.
- `answer(value).with_image_file(path)` shows the model an image from `/volume`. Files are plain `open()` / `pathlib`.
- `print()` goes to the logs; stdout carries only the protocol.

Put a `subako-package.json` (`{"abi": 1, "name": ..., "description": ...}`) beside `main.py`, then:

```sh
uvx subako-function-sdk build   # writes dist/
uvx subako-function-sdk pack    # packs dist/ into <name>.tar.gz
subako function create <name>.tar.gz   # or: subako function push <function-id> <name>.tar.gz
```

Dependencies in `uv.lock` ship with the package; they must be pure Python. Code runs on CPython 3.15 compiled to WebAssembly, so these are unavailable: compiled packages (numpy, pydantic, cryptography), requests/httpx (use `http`), and from the standard library `ssl`, `socket`, `http.client`, `urllib.request`, `zlib`/`gzip`, `sqlite3`, `ctypes`, threads, `subprocess` and `multiprocessing`. Add `tzdata` for `zoneinfo` time zones.

See [examples/github](examples/github).

## Development

```sh
runtime/build.sh       # builds the shared module.wasm and lib.zip (see runtime/README.md)
uv run pytest          # unit, server, packaging and e2e tests
uv run ruff format --check && uv run ruff check && uv run pyright
```

## Releasing

Pushing a tag `vX.Y.Z` runs [release.yml](.github/workflows/release.yml): it reruns CI, builds the package with the runtime CI rebuilt and checked against `runtime/SHA256SUMS`, and publishes it to PyPI through trusted publishing. No PyPI token is stored. It stops before publishing when the tag is not on `main` or does not name the version in `pyproject.toml`.

1. Open a pull request that bumps the version: `uv version --bump patch` (or `minor`, `major`) updates `pyproject.toml` and `uv.lock`.
2. Once it is merged, tag that commit and push the tag:

   ```sh
   git fetch origin && git tag vX.Y.Z origin/main && git push origin vX.Y.Z
   ```

3. Approve the `pypi` deployment if the environment asks for a review, then check <https://pypi.org/project/subako-function-sdk/>.

PyPI never takes the same version twice, so a release that failed after uploading needs the next version.

Set up once, before the first release:

- GitHub: Settings → Environments → create `pypi`, limited to tags matching `v*`. Required reviewers there gate every release.
- PyPI: add a [pending trusted publisher](https://pypi.org/manage/account/publishing/) with project `subako-function-sdk`, owner `subako-ai`, repository `subako-function-sdk-python`, workflow `release.yml`, and environment `pypi`. The first release creates the project and turns it into an ordinary trusted publisher.

## License

Licensed under either of [Apache License, Version 2.0](LICENSE-APACHE) or [MIT license](LICENSE-MIT) at your option.
