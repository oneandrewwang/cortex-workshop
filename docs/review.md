# What the workshop reproduces

Two independent code reviews compared the teaching version with a working
Cortex implementation. This is the resulting test plan. It uses fictional
observatory records so you can run every check without a private conversation,
account, agent token or existing database.

Start with the [full local lab](full-stack.md). My first acceptance test is
simple. Ask one agent to record a decision, ask another to find it, correct it
and ask again. Verify the revision each time. A search result alone cannot
tell you whether the writer captured every turn.

## Follow a message through the system

| Try this failure | What to look for | Regression exercise |
| --- | --- | --- |
| Send “continue”, a reply and “continue” from a client without turn IDs | Both user turns survive. A quick duplicate of the latest callback is a retry. | [Capture](../tests/test_capture.py) |
| Lock the database during a privacy command | The recipe pauses that source, emits no conversation text and surfaces a critical alert. | [Host hooks](../tests/test_host_hook.py) |
| Append a final reply after a pinned file offset | The operator-supplied stream contributes one visible reply. Earlier text and tool records stay out. | [Response capture](../tests/test_delta.py) |
| Capture a long multilingual message | Find a word near the end and reconstruct the full text from citation pages. | [Capture and paging](../tests/test_capture.py) |
| Search during reindexing and interrupt an upload | Current words remain searchable. Complete vector receipts still contribute. A retry finishes the interrupted revision. | [Qdrant contracts](../tests/test_qdrant.py) and [real service lab](../examples/vector_lab.py) |
| Change a decision several messages later | Read late corrections, competing threads, evidence dates, ranking support and any omitted coverage. | [Handoffs](../tests/test_continuity.py) |
| Import a conflicting archived turn | The writer requires the exact prior revision. Old keywords leave search. Owner-attribution questions can be withheld. | [History](../tests/test_history.py) |
| Ask one client for another source | A denied read stays denied even with a valid citation. Archive and current keys have distinct permissions. | [Loopback API](../tests/test_search_server.py) |
| Enable optional MCP tools | Resolve a selected thread with neighbors. Test an explicit current fallback after an archive miss. | [Reader tools](../tests/test_readers.py) |
| Replace or retract a reviewed fact | Inspect the audit trail and verify that duplicate active facts are rejected. | [Claims](../tests/test_claims.py) |
| Break indexing for the latest message | Compare missing evidence, capture failures, backlog, point loss and recovery counters. | [Monitor](../tests/test_monitor.py) |
| Open a result, correct it and request the old page | The reader asks for a fresh search. Try a narrow window, lock the reader, then unlock again. | [Search UI](search.md) |

## Native client checks

The [standalone lab](native.md) exercises five real hook launchers with invented inputs. [Verification tests](../tests/test_native.py) catch duplicated or split conversations. [Standalone Antigravity tests](../tests/test_antigravity.py) simulate delayed file creation, malformed replies, workspace changes and recovery.

In an isolated local check, Claude Code 2.1.284 with a named top-level agent and Gemini CLI 0.33.1 each delivered a synthetic prompt and reply from a loopback model stub. No hosted model was needed. A separate Codex CLI check used an isolated profile, a trusted test project and a loopback model stub to verify both hooks and the MCP connection. Cursor, standalone Antigravity and the OpenClaw message handler have fixture coverage here. Test your own client version and surface with a fresh challenge.

## Run the checks

```sh
uv sync --locked --all-extras --python 3.12
.venv/bin/python -m unittest discover -s tests
.venv/bin/python -m examples.automatic
.venv/bin/python -m examples.native
.venv/bin/python -m examples.two_agents
.venv/bin/python -m examples.evaluate
```

Run `.venv/bin/python -m examples.codex_migration` to rehearse [the Codex handoff](codex.md) with a fictional ZIP, generated hooks, simulated events and two MCP configurations.

The [reader lab](search.md#verify-without-a-browser) verifies HTTP authentication, transcript readback and archive isolation without starting a browser.

The optional real Qdrant check needs the [isolated vector lab](qdrant.md).
Use a disposable service and a verified encoder. Only synthetic fixtures
belong in a public test run.

### Integration checks

The [workflow](../.github/workflows/test.yml) runs three more exercises on fresh hosted Ubuntu runners.

| Environment | What gets verified |
| --- | --- |
| [Docker Compose](../deploy/check-compose.sh) | Loopback-only port binding, readiness, projection, keyword fallback, restart and a changed host port with the same volumes |
| [Isolated Ubuntu and SSH](../deploy/check-ssh.sh) | A fresh learner account, archive transfer, remote MCP, authenticated HTTP forwarding, a restricted writer and identical citations at both ends |
| [Firefox](search.md#run-a-real-browser-check) | Desktop and narrow-screen behavior with disposable databases |

The two shell scripts are for hosted CI. The Ubuntu container runs a real SSH server with temporary keys. Provider provisioning, firewall configuration, billing and public networking are outside this check. The [automatic T3 capture guide](t3.md) includes a live two-sided check. Its [fixture tests](../tests/test_t3.py) run without a T3 account. The optional [live T3 test](automatic.md#try-a-real-t3-code-turn) requires the operator's own provider and runs separately from CI.

## Where your installation will differ

- Prefer [local hosting](hosting.md). A [Droplet](hosting.md#optional-droplet)
  can run the same services over SSH. The workshop uses a single trusted
  operator, temporary reader keys and local write commands. Supply your own
  client identities, private network, scheduled jobs and alert destination.
- [Capture](automatic.md) depends on delivered events. Register each source.
  A prompt-only hook needs a companion to collect replies. Export-only apps
  need an approved exporter. A watcher cannot generate a missing export.
- [History](history.md) starts empty. Review imports yourself. Treat stored
  text as evidence. Keep raw files and your private indexes out of Git.
- The [ranking rules](continuity.md) are inspectable heuristics. Exact ordering
  depends on your data, model, language and indexing progress. Measure it on
  your own questions. A small fixture cannot establish production recall.
- The relay sends new events one way. Manage later withdrawals at each copy.
  Preserve backups, per-source hook state and privacy holds together.
