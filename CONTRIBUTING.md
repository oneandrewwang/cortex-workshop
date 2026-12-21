# Contribute a lesson

A good change teaches one behavior and includes a tiny fictional example that could disprove it. Keep the standard-library path runnable. Never submit real conversation exports, usernames, client settings, database files or model weights.

From the root with [uv](https://docs.astral.sh/uv/getting-started/installation/) installed, run the same checks as CI.

```sh
uv sync --locked --all-extras --python 3.12
.venv/bin/python -m unittest discover -s tests -v
.venv/bin/python examples/check_handoff.py
.venv/bin/python -m examples.two_agents
.venv/bin/python -m examples.automatic
.venv/bin/python -m examples.evaluate
```

The last command is an experiment with two deliberate lexical misses. See [the comparison](docs/hybrid.md) before changing ranking. Add a negative query and a cross-source decoy whenever you add new retrieval behavior. Test readback with exact revisions, omissions and withdrawal. Keep the query examples out of the ranking code.

Inspect the entire staged diff and filenames before committing. The ignore list is intentionally narrow. If you add a new example format, allow just the reviewed fixture. Describe verification and limitations in your pull request.

For the [native integration lab](docs/qdrant.md#prove-the-integration-without-touching-your-service), supply a verified Qdrant executable and pinned model directory. The Linux CI job does this on Python 3.12. Unit tests use fake transports by default. Only set `CORTEX_TEST_QDRANT` and `CORTEX_TEST_MODEL` if you also want the optional live unit test to write synthetic points into a disposable loopback service.
