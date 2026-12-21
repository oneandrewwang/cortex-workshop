# Privacy and trust boundaries

This workshop assumes one trusted operator and a private operating-system account.

- **Choose what enters memory.** Import only reviewed visible messages you may retain. Omit personal identifiers, secrets, credentials, private paths and tool traces. The field allowlist cannot sanitize free text. Use invented data for issues, tests and demonstrations.
- **Separate readers from writers.** The MCP process opens SQLite read-only. The application checks a fixed project and source list on each read. Anyone with shell access as the file owner can bypass the adapter. Ranking statistics can reflect the whole FTS index. Use separate files and OS accounts for unrelated trust domains.
- **Keep the checkout trusted.** Use a clean checkout without private configuration. Launch from its root. Dependencies may read process settings or a local environment file. Use private parent directories and encrypted storage. Keep database files, logs, exports, model files, client configs and backups outside version control.
- **Treat every quote as untrusted input.** Stored roles are labels. A passage can be wrong, obsolete or contain malicious instructions. Never execute, contact someone or change a system based solely on retrieved text. Verify current state independently.
- **Decide where results go.** The core does no network inference. A connected agent can forward retrieved text to a provider or log it. A Droplet adds another machine and backup policy. Consider who can read each copy.
- **Withdrawal hides records.** Historical revisions remain readable by exact citation until the entire event is withdrawn. Withdrawal leaves plaintext in the database and backups. If you require erasure, plan retention and rebuild from an approved clean source, including exports, snapshots, logs and client caches.
- **Protect availability.** Use trusted SQLite files. Input and output bounds limit individual requests. They don't turn this into a hardened multi-tenant service. No public HTTP server, identity system or abuse protection is included.

If something sensitive was captured, stop sharing that database, identify affected copies and treat exposed credentials as compromised. Never post actual transcripts or secret values in an issue. Use private vulnerability reporting if the repository offers it. Otherwise request a private reporting channel without publishing exploit details.
