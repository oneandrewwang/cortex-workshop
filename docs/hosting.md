# Host Cortex locally or on a DigitalOcean Droplet

**I recommend local hosting.** One computer runs the agent clients, the reader processes and SQLite. Your database can stay on disk outside cloud sync. You avoid an extra server bill and have one machine to maintain.

A Droplet can make sense when several of your computers need the same always-available history. Each client uses SSH to start its reader beside the database. Keep SQLite on the Droplet's local disk. Never put a live database on a shared network drive or open a Cortex port.

| | Local · preferred | Droplet · optional |
| --- | --- | --- |
| Reader transport | Child process over stdio | SSH command over stdio |
| Data location | Your computer | Your cloud server and its backups |
| Extra work | Secure and back up one directory | SSH access, firewall, updates, backups, monitoring and billing |
| Rollback | Remove the client registration | Repoint clients at the last verified local copy |

Both examples assume one trusted operator. A cloud model can still receive returned quotes in either setup. See [the trust boundaries](../SECURITY.md).

## Local first

Use a trusted checkout and [install uv](https://docs.astral.sh/uv/getting-started/installation/). These commands assume the checkout is at `~/cortex-workshop`. [Locked sync](https://docs.astral.sh/uv/concepts/projects/sync/) checks that the dependency lock matches the project.

```sh
cd "$HOME/cortex-workshop"
umask 077
uv sync --locked --extra mcp --inexact --python 3.12
mkdir -p "$HOME/cortex-data"
DB="$HOME/cortex-data/sky.db"
.venv/bin/python -m cortex --db "$DB" ingest examples/sky.jsonl
.venv/bin/python -m cortex --db "$DB" status --project sky --source planner --source builder
.venv/bin/python -m examples.two_agents
```

Expect five planner and three builder records. The last command runs a separate temporary MCP test. Use [the agent guide](agents.md) to wire your persistent database into a client. There is no daemon to install.

**Risk — low with synthetic records.** To roll back, stop the client and remove its reader registration. Preserve the database.

## Optional Droplet

**Risk — medium.** Hosting creates billable infrastructure and moves any data you import into a second trust boundary. Start with fictional data. To roll back, disconnect the SSH reader and return to a verified local snapshot. Account for newer writes before switching. Removing the client registration leaves the Droplet and its billing in place.

1. [Create a Droplet](https://docs.digitalocean.com/products/droplets/how-to/create/) with a supported Ubuntu LTS image. Choose a region and plan appropriate for your data and budget. Attach your **public** SSH key during creation.
2. Configure a [cloud firewall](https://docs.digitalocean.com/products/networking/firewalls/how-to/configure-rules/) allowing inbound SSH only from trusted administration addresses. Retain outbound access needed for installation and updates. Keep recovery console access while verifying the rule.
3. Follow [DigitalOcean's SSH guide](https://docs.digitalocean.com/products/droplets/how-to/connect-with-ssh/) and [initial server setup](https://www.digitalocean.com/community/tutorials/initial-server-setup-with-ubuntu) to verify the host, apply updates, and create a regular account. Here I call it `learner`. Enable key login for that account. Keep the private key on the client. Confirm a second login before closing your recovery session.
4. Install [uv](https://docs.astral.sh/uv/getting-started/installation/) as `learner`. The examples assume `/home/learner/.local/bin/uv`. Use that account for Cortex. Keep the OS and dependencies updated.

For convenience, configure this alias in your **local** SSH client. Replace the example address and user. Verify the host key through an independent trusted channel on first use.

```sshconfig
Host skybox
    HostName DROPLET_IP
    User learner
    ForwardAgent no
```

From your computer, confirm that `ssh -T skybox 'whoami'` prints only `learner`. Unexpected output from remote startup scripts can break MCP. From a reviewed, committed checkout, send the tracked source to a fresh directory. The first command deliberately stops if that directory already exists.

```sh
git archive --format=tar HEAD | ssh -T skybox \
  'umask 077 && mkdir "$HOME/cortex-workshop" && tar -xf - -C "$HOME/cortex-workshop"'
ssh -T skybox 'cd ~/cortex-workshop && ~/.local/bin/uv sync --locked --extra mcp --inexact --python 3.12'
ssh -T skybox 'umask 077 && mkdir -p ~/cortex-data && cd ~/cortex-workshop &&
  .venv/bin/python -m cortex --db ~/cortex-data/sky.db ingest examples/sky.jsonl'
ssh -T skybox 'cd ~/cortex-workshop &&
  .venv/bin/python -m cortex --db ~/cortex-data/sky.db status --project sky --source planner --source builder'
ssh -T skybox 'cd ~/cortex-workshop && .venv/bin/python -m examples.two_agents'
```

Run each step only after the previous one succeeds. The source archive contains everything committed at `HEAD`, so inspect your tracked files before transferring a fork. The example uses only the synthetic data on the server. No personal database is copied from the client.

For the complete vector setup and web reader, continue with [the full lab on the server](full-stack.md#optional-droplet-access). Its SSH tunnel needs the **same port** on the local and remote ends. Keep the database, model and Qdrant on the server.

### Remote MCP configuration

Use `ssh` as the client command with the following arguments. `-T` avoids allocating a terminal. `BatchMode=yes` prevents an interactive password prompt from blocking startup. Verify key-based login first.

```json
{
  "command": "ssh",
  "args": [
    "-T", "-o", "BatchMode=yes", "skybox",
    "cd /home/learner/cortex-workshop && exec /home/learner/cortex-workshop/.venv/bin/python -m cortex --db /home/learner/cortex-data/sky.db serve --project sky --source planner --source builder"
  ]
}
```

Test `cortex_status`, ask `cortex_context` for `wet restart`, then read back `next-check` with `cortex_evidence`. If a client can run arbitrary commands with this SSH identity it can also bypass the reader. Use a separate restricted account or an enforced SSH command before giving access to a less trusted client.

For automatic delivery from another computer, use the [scoped SSH writer and recovery instructions](operations.md#optional-one-way-delivery-to-a-droplet). The writer uses a different identity from your MCP reader.

## Backup and restore drill

Run this in the checkout on the machine holding the database, as its owner. Use a fresh destination for each snapshot.

```sh
umask 077
DB="$HOME/cortex-data/sky.db"
COPY="$HOME/cortex-data/sky-$(date -u +%Y%m%dT%H%M%SZ).db"
.venv/bin/python -m cortex --db "$DB" backup "$COPY"
.venv/bin/python -m cortex --db "$COPY" status --project sky --source planner --source builder
.venv/bin/python -m cortex --db "$COPY" search 'wet restart' --project sky --source builder
```

The backup uses SQLite's [online backup API](https://sqlite.org/backup.html), refuses overwrite and checks database integrity. Compare counts and read a known citation from the copy. Keep a separate encrypted off-machine copy according to your retention policy. A second file on the same disk won't protect you from disk loss.

To recover, pause writers, preserve the current file and test a separate working copy of a known-good snapshot. Point one reader at it first. Check for changes since the snapshot, especially withdrawals. Reconcile approved updates and verify counts and citations before reconnecting other clients.
