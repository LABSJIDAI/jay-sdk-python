# Contributing

A fault or a wish is an issue; a security fault is not: see [Security](SECURITY.md). Put no key,
address of your company's Jay or company data in an issue, a test or a commit. What you give to
this repository is under the [Apache License 2.0](LICENSE), as its section 5 says.

The files in `contract/` are what the package knows of Jay. They are copied from Jay, not
edited here: a change that needs Jay to do something else starts as an issue.

You need [uv](https://docs.astral.sh/uv/). No Jay is needed for the tests.

```sh
uv sync
uv run pytest
uv run ruff check . && uv run ruff format --check .
uv run mypy --strict
```

The tests take about nine minutes; `uv run --with pytest-xdist pytest -n 8` takes about a
minute and a half.

A change comes with a test that fails without it. The package has no runtime
dependency but what `jay-sdk[cli]` asks for, which `import jay_sdk` never loads,
and it never harms the program it is in: whatever fails inside it, that program's work
runs once and its exceptions come out as they were. Only `strict=True` and a stop from Jay
(`Stopped`) end work, on purpose.

## Release

For maintainers. A version is published once and cannot be published again. Before the first
tag, the `pypi` environment needs a required reviewer and a `v*` tag rule, and version tags a
ruleset; the workflow refuses to start building without the reviewer.

1. On a branch, set `__version__` in `src/jay_sdk/_client.py` and give `CHANGELOG.md` a heading
   for that version. Open a pull request, and merge it when CI is green.
2. On an up-to-date `main`, an owner of the organization tags that commit and pushes the tag
   (only owners may make version tags):

   ```sh
   git switch main && git pull
   git tag -a v0.2.0 -m "jay-sdk 0.2.0"
   git push origin v0.2.0
   ```

3. The `Release` workflow refuses a tag that is not on `main` or is not the package's version,
   and a `pypi` environment that waits for nobody. It runs CI's checks on every system and
   Python that CI has, then builds once and checks the built files.
4. It then waits for the `pypi` environment's reviewer, who opens the run under **Actions**,
   looks that the build passed and the tag is the one meant, and approves it (**Review
   deployments**).
5. Check: `pip install jay-sdk==0.2.0` in an empty environment, and the version's page on PyPI
   shows its files with attestations.

If the run fails before anything reached PyPI, mend it through a pull request, then an owner
deletes the tag and tags the new commit. If the version reached PyPI, release the next one.
