# greenhouses

Greenhouses intends to be a vendor-neutral platform for supervised automations.
The work happens in an isolated execution that holds no credential and no power
to publish; a trusted supervisor then re-reads the current state of the outside
world, validates a structured result against it, and only performs the side
effect under its own identity. The decisions live in a core that imports nothing
but the standard library, so that a vendor never leaks into the platform and the
decisions can be trusted even though the work runs somewhere untrusted.

## Status

The first real workflows exist: `greenhouses triage scan --config <path>` scans
every open issue of one GitHub repository, runs the selected executor without any
GitHub credential, re-reads the issue before publishing, and creates or edits one
App-authored managed comment per issue revision. `greenhouses review scan --config
<path>` reviews every open pull request of one repository under its own Reviewer
App, reads the head, diff, checks, closing issue and `AGENTS.md` at run time,
publishes one `COMMENT` review per head with blocking findings and follow-ups, and
stops after bounded blocking rounds. The executor is either the local process
adapter or an OpenHands conversation. The `greenhouses.core` subpackage holds the
lifecycle, ports and credential boundary, `greenhouses.fakes` implements every
port in memory (including a fake GitHub transport and a scripted executor),
`greenhouses.adapters.sqlite` provides durable run state and fenced leases,
`greenhouses.runtime` holds the shared lifecycle and role plumbing, and
`greenhouses.roles.triage`, `greenhouses.roles.review` and
`greenhouses.roles.implement` hold the roles and their packaged instructions.
`greenhouses.adapters.http` and `greenhouses.adapters.process` are the only owners
of HTTP and processes, and `greenhouses.adapters.github` and
`greenhouses.adapters.openhands` use the HTTP owner for their requests. The HTTP
owner makes one request per call with a mandatory timeout, never retries and never
follows redirects, so an authenticated request is not replayed to another origin.

The offline `greenhouses run` command still walks one built-in sample work item
through the `echo` role with in-memory ports. There is no scheduling or webhook
built in, no secret store, and no role other than `echo`, `triage`, `review` and
`implement` yet.

## Triage scan

### GitHub App permissions

Create a GitHub App installed on the repository and grant it these repository
permissions:

- **Issues: read and write** — read open issues and comments, create and edit the
  managed comment.
- **Metadata: read** — mandatory for every GitHub App installation.

Nothing else is needed: the scan never reads contents, never touches pull request
reviews, and labels no issues. Give the App its private key (PEM file) and use its
App ID and the repository in `owner/name` form.

### Configuration

The configuration is TOML read with `tomllib`. Unknown keys fail with the key
named, invalid values are rejected, and `executor_timeout_seconds` must be finite
and positive. `executor` selects `"process"` (the default when the key is omitted)
or `"openhands"`. The process executor requires `executor_command` and
`executor_env`; the OpenHands executor requires `openhands_url` and
`openhands_api_key_path`, and accepts an optional absolute `openhands_workspace_dir`
(default `/workspace`). Executor-specific keys are rejected when they name the
other executor rather than being silently ignored.

```toml
repository = "owner/name"
app_id = "12345"
private_key_path = "/etc/greenhouses/triage.pem"
state_path = "/var/lib/greenhouses/triage.sqlite3"
executor = "process"
executor_command = ["/opt/greenhouses/triage-executor"]
executor_timeout_seconds = 120
executor_env = ["LANG"]
```

- `repository` — the single GitHub repository to scan.
- `app_id` — the GitHub App ID (string or integer).
- `private_key_path` — path to the App private key PEM file. It never reaches the
  executor.
- `state_path` — SQLite file holding durable run state and fenced leases.
- `executor` — `"process"` for the local process executor, or `"openhands"` to run
  one OpenHands conversation per issue. Omitted means `"process"`.
- `executor_command` — required for the process executor: the local executor command
  as a list of strings. The executor's effective arguments are this command
  followed by any request arguments; if any argument or any part of the request sent
  on stdin contains the App key, its path or the installation token, the executor is
  not started and that issue ends `failed`.
- `executor_timeout_seconds` — the execution budget for one issue. The OpenHands
  adapter's per-request HTTP timeout is separate and defaults to
  `min(executor_timeout_seconds, 30)`.
- `executor_env` — required for the process executor: names of parent environment
  variables passed to the executor; the executor receives `PATH` and exactly these
  names, nothing else. Any entry whose name or value contains the App key, its path
  or the installation token is omitted from the child environment.
- `openhands_url` — required for the OpenHands executor: the base URL of the
  OpenHands agent-server, which must be an `http` or `https` URL without a query or
  fragment. The adapter normalizes the base to its `/api` path; a configured
  `/api` or legacy `/api/v1` suffix is not appended twice.
- `openhands_api_key_path` — required for the OpenHands executor: path to the
  OpenHands session API key file. The key is a supervisor credential: it is read by
  the operator's configured scan and sent only in the HTTP
  `X-Session-API-Key` header, never in the conversation payload.
- `openhands_request_timeout_seconds` — optional for the OpenHands executor: the
  per-request HTTP timeout. When omitted it is `min(executor_timeout_seconds, 30)`,
  so one hanging request does not have to consume the whole execution budget.
- `openhands_workspace_dir` — optional for the OpenHands executor: the absolute
  POSIX directory on the OpenHands host that the conversation's `LocalWorkspace`
  uses as its working directory. It defaults to `/workspace` and must be an
  absolute POSIX path; a relative path such as `.` or a Windows-style path such as
  `C:\workspace` is rejected.

An OpenHands configuration looks like:

```toml
repository = "owner/name"
app_id = "12345"
private_key_path = "/etc/greenhouses/triage.pem"
state_path = "/var/lib/greenhouses/triage.sqlite3"
executor = "openhands"
openhands_url = "https://openhands.example"
openhands_api_key_path = "/etc/greenhouses/openhands.key"
openhands_workspace_dir = "/workspace"
executor_timeout_seconds = 600
openhands_request_timeout_seconds = 30
```

### OpenHands executor

`greenhouses.adapters.openhands` implements the executor port over the OpenHands
agent-server HTTP API, targeting agent-server `1.73.1` (`OPENHANDS_API_VERSION`).
It creates one conversation per run. `start` resolves the server's active agent
profile with `GET /api/agent-profiles`, posts `StartConversationRequest` to
`/api/conversations` with the absolute `openhands_workspace_dir` workspace
(`/workspace` by default), that `agent_profile_id` and an `initial_message`, and
returns the conversation id. `poll` reads the
conversation's `execution_status` and maps every documented enum value explicitly:
`idle`/`running`/`waiting_for_confirmation` to `running`, `finished` to
`succeeded`, `error`/`stuck` to `failed`, and `paused`/`deleting` to `stopped`; an
unknown status fails closed. `result` reads
`GET /api/conversations/{id}/agent_final_response` and returns the `response` text
unchanged. `stop` posts `POST /api/conversations/{id}/interrupt`. Every call goes
through `greenhouses.adapters.http` with the bounded
`openhands_request_timeout_seconds` timeout; a client timeout or non-success state
ends the run `failed` with nothing published. While a conversation is running,
`poll` waits a bounded interval of one second; the wait uses an injected sleeper so
the core runtime stays clock-driven and tests do not wait.

The conversation message carries the work-item snapshot and the selected role's
packaged instructions only. It contains no App key, installation token or OpenHands
API key. Model credentials are configured inside OpenHands by the operator in the
server's active agent profile and never pass through Greenhouses. The role's
instructions require the agent's final message to be exactly the version `"1"`
artifact JSON; the core's strict parser and its 1 MiB limit apply, so a malformed,
oversized, wrong-item or wrong-revision message ends the run `failed` without
publication.

The adapter declares the single capability `network`. A run requiring any other
capability ends `denied` before a conversation is created. When the execution
budget is spent, the runtime calls `stop` once and the run ends `failed`; a
conversation that cannot be stopped is reported in the run log and never becomes a
publication.

Limitations of the OpenHands executor:

- It runs one role per work item (triage or review), one conversation per item,
  with no multi-agent orchestration.
- It does not stream output or perform cost or token accounting.
- The `network` capability is only Greenhouses's own capability gate. The agent
  running in the server's active profile can have terminal, file editor and
  browser tools on the OpenHands host, and the issue title and body are untrusted
  input. The credential boundary protects the GitHub App key, its path and the
  installation token, and the OpenHands API key stays in the supervisor's HTTP
  header, so none of them reaches the conversation; operators should still use a
  restricted profile for triage.
- It targets agent-server `1.73.1` (pinned in
  `tests/fixtures/openhands/openapi.json`) and relies on the operator running and
  configuring OpenHands with an active agent profile, including its model
  credentials. The active profile must be usable as-is: it is selected
  server-side, Greenhouses does not switch profiles, and a profile whose model
  provider or credentials are misconfigured ends the conversation in `error`.
  The live check therefore needs the operator's working active profile (for
  example a `greenhouse-triage` profile) to be active on the server.
- The workspace directory is a path on the OpenHands host, not the Greenhouses
  host. It must be an absolute POSIX path; `/workspace` is the default and the
  operator can set `openhands_workspace_dir` to another absolute path that the
  server can use. Because the implement scan clones the repository on the
  Greenhouses host, `greenhouses implement scan` rejects the OpenHands executor
  until the clone can be placed in the conversation's workspace.
- The polling interval is a fixed one-second constant while a conversation is
  running; there is no per-run polling configuration.
- `stop` is one best-effort `/interrupt` request with no retry; a failed stop is
  reported as a failed run rather than retried.
- `start` requires a server-side active agent profile; it does not send model
  configuration from Greenhouses.

Live verification is opt-in and skipped unless both `OPENHANDS_URL` and
`OPENHANDS_API_KEY` are set in the test environment:

```sh
OPENHANDS_URL=https://openhands.example OPENHANDS_API_KEY=... \
  uv run --locked --group test --no-build pytest -m live -s tests/test_openhands_live.py
```

It creates one conversation using the triage role's instructions and the default
absolute workspace, waits for the terminal status, prints the agent's final
message, and validates it as a version `"1"` triage artifact. The server must have
a working active agent profile with configured model credentials; if the active
profile's model provider is misconfigured the conversation ends `error` and the
check fails, so select or configure a working profile (for example
`greenhouse-triage`) on the OpenHands server before running it.

The ordinary suite replays real request and response
fixtures recorded from agent-server `1.73.1` under `tests/fixtures/openhands/`,
scrubbed of every key and token, and a contract test checks them and the adapter's
payloads and routes against the server's pinned OpenAPI document at
`tests/fixtures/openhands/openapi.json`.

### Command and outcomes

```sh
python -m greenhouses triage scan --config /etc/greenhouses/triage.toml
```

The scan authenticates the App (RS256 JWT signed with the App key, exchanged for
an installation token), lists every open issue across pages (skipping pull
requests), and runs each issue as a core run. It prints one line per issue:

```text
issue 15: published created
issue 16: stale
issue 17: failed
```

Outcomes are the core's terminal outcomes (`published`, `stale`, `superseded`,
`denied`, `failed`, `lease-lost`); a `published` line also says `created` or
`updated`. The command exits non-zero if any issue ended `failed`.

The executor holds no GitHub credential. It receives the request as JSON on stdin:

```json
{
  "snapshot": {
    "title": "Triage open issues of one repository",
    "state": "open",
    "labels": "agent-ready",
    "body": "...",
    "ref": "15",
    "revision": "<sha256 of canonical snapshot content>"
  },
  "instructions": "",
  "environment": {},
  "arguments": [],
  "grants": {}
}
```

It writes a version `"1"` result artifact as JSON on stdout:

```json
{
  "version": "1",
  "summary": "triage",
  "content": {
    "ref": "15",
    "revision": "<the revision from the snapshot>",
    "comment": "The triage comment text."
  }
}
```

A malformed artifact, or one naming another work item or revision, ends that issue
`failed` and publishes nothing. A timeout or non-zero exit also ends that issue
`failed` without publishing, and the scan continues with the remaining issues.

Before publishing, the issue is read again. If it was closed or its content
revision changed since the snapshot, the run ends `stale` and nothing is written.
The managed comment carries the hidden marker
`<!-- greenhouses:triage ref=<ref> revision=<revision> fence=<fence> -->`. Only a
comment authored by the App's bot user counts as managed; a marker in someone
else's comment is ignored. The comment is created once and then edited in place,
and a scan of an unchanged issue is a duplicate trigger that writes nothing. If
an issue returns to a previously seen revision after the managed comment moved to
another revision, the scan runs that revision again as a distinct occurrence and
edits the same comment back to the issue's current revision; the publication key
stays the operation, reference and revision, so the effect remains deduplicated.

### Timer example

Run the scan from a systemd timer:

```ini
# /etc/systemd/system/greenhouses-triage.service
[Unit]
Description=Greenhouses triage scan
Wants=network-online.target
After=network-online.target

[Service]
Type=oneshot
WorkingDirectory=/var/lib/greenhouses
ExecStart=/usr/bin/python -m greenhouses triage scan --config /etc/greenhouses/triage.toml
```

```ini
# /etc/systemd/system/greenhouses-triage.timer
[Unit]
Description=Run the Greenhouses triage scan every 15 minutes

[Timer]
OnBootSec=2min
OnUnitActiveSec=15min
Persistent=true

[Install]
WantedBy=timers.target
```

Enable it with `systemctl enable --now greenhouses-triage.timer`. The equivalent
cron entry is:

```cron
*/15 * * * * cd /var/lib/greenhouses && /usr/bin/python -m greenhouses triage scan --config /etc/greenhouses/triage.toml
```

The lifecycle, its transition table, the port boundaries, the credential
boundary, durable leases and publication idempotency are recorded in
[`docs/adr/`](docs/adr/).

## Review pull requests

`greenhouses.adapters.github` also provides `ReviewProvider`, which reads the
inputs of one pull request at run time — its head revision, diff, check results,
the issue its body closes with `Closes #N` (including that issue's acceptance
criteria and Out of scope), and `AGENTS.md` at the head — and validates and
publishes review artifacts as the Reviewer App. It never checks out or runs the
pull request's code.

### Reviewer App permissions

Create a GitHub App installed on the repository and grant it these repository
permissions:

- **Pull requests: read and write** — read pull requests, diffs and reviews, and
  create one `COMMENT` review or maintainer note.
- **Contents: read** — read `AGENTS.md` at the head revision.
- **Issues: read** — read the closing issue and its comments (`/review`).
- **Checks: read** — read check runs for the head revision.
- **Metadata: read** — mandatory for every GitHub App installation.
- **Administration: read** — read a commenter's effective repository permission
  for `/review` continuation (`GET /repos/{owner}/{repo}/collaborators/{login}/permission`,
  which requires this grant). A comment's `author_association` is not trusted,
  because a read-only organization member can comment with `MEMBER`. If the
  permission cannot be established the role fails closed and the comment does
  nothing, so install the App with this permission whenever `/review`
  continuation is expected to work.

The App's private key (PEM file) is a supervisor credential and never reaches an
execution. Publication is authored by the App's own bot user, resolved from the
App slug.

### Configuration

The review scan uses the same validated TOML keys as the triage scan:
`repository`, `app_id`, `private_key_path`, `state_path`, `executor`,
`executor_command`, `executor_env`, `executor_timeout_seconds`, and the optional
OpenHands keys `openhands_url`, `openhands_api_key_path`,
`openhands_request_timeout_seconds` and `openhands_workspace_dir`. Unknown keys
and executor-specific keys for the other executor are rejected with the key
named; `executor_timeout_seconds` must be finite and positive.

```toml
repository = "owner/name"
app_id = "67890"
private_key_path = "/etc/greenhouses/review.pem"
state_path = "/var/lib/greenhouses/review.sqlite3"
executor = "process"
executor_command = ["/opt/greenhouses/review-executor"]
executor_timeout_seconds = 120
executor_env = ["LANG"]
```

An OpenHands configuration changes `executor` to `"openhands"` and supplies
`openhands_url` and `openhands_api_key_path` instead of the process keys, as for
triage. Executor-specific keys for the other executor are rejected rather than
ignored. The executor never receives the Reviewer App private key, its path or
the installation token.

### Command and outcomes

```sh
python -m greenhouses review scan --config /etc/greenhouses/review.toml
```

The scan authenticates the Reviewer App, lists every open pull request, runs one
core run per pull request and prints one line per pull request:

```text
pull request 1: published created
pull request 2: stale
pull request 3: failed
```

The exit code is non-zero when any pull request ended `failed`. The scan never
approves, never requests changes through GitHub's review state and never edits
the pull request or its description.

### Findings artifact

The executor receives the snapshot read at run time plus the role's packaged
instructions in `greenhouses.roles.review` and writes a version `"1"` artifact
whose `content` has `ref`, `revision` and `findings`, where `findings` is a
JSON-encoded array of finding objects:

```json
{
  "version": "1",
  "summary": "review",
  "content": {
    "ref": "1",
    "revision": "<the revision from the snapshot>",
    "findings": "[{\"severity\":\"blocking\",\"text\":\"Removed the permission check.\",\"category\":\"security-boundary\"},{\"severity\":\"non-blocking\",\"text\":\"Consider a clearer name.\"}]"
  }
}
```

Each finding has a `severity` of `blocking` or `non-blocking` and a non-empty
`text`. Every blocking finding also has a `category` from the closed set
`correctness`, `security-boundary`, `data-loss`, `acceptance-criterion`. An
`acceptance-criterion` finding names the 1-based `criterion_index` of the
closing issue's acceptance criteria. A blocking finding without a category, with
an unknown category, or with an index the issue does not have ends the run
`failed` and publishes nothing. A finding the closing issue's Out of scope
covers is non-blocking and is listed under Follow-ups.

### Publication, rounds and re-check

One published review is a pull-request review with event `COMMENT`, authored by
the Reviewer App, listing blocking findings first and Follow-ups second, with the
hidden marker
`<!-- greenhouses:review ref=<ref> revision=<head> round=<round> blocking=<0|1> -->`.
Blocking findings carry their category and severity; Follow-ups carry the
non-blocking severity. The marker records whether the review carried a blocking
finding from the structured findings, so finding text cannot affect the round
count. The role never approves, never requests changes through GitHub's review
state and never edits the pull request.

A round is a published review with at least one blocking finding. After two such
rounds, the next unreviewed head receives a single note saying the maintainer
decides and no review; further new heads get nothing until a user with write
permission comments `/review` on the pull request, which allows exactly one more
round. Write permission is verified from the commenter's effective repository
permission (`GET /repos/{owner}/{repo}/collaborators/{login}/permission`), not
from `author_association`, which a read-only organization member also holds as
`MEMBER`. If the permission cannot be established the role fails closed and the
comment does nothing. The same comment from a user without write permission does
nothing. A head that was already reviewed is a
duplicate trigger: the second scan writes nothing and reports the recorded
outcome. Before publishing, the head is read again immediately before a review
or maintainer note is submitted; a head that moved ends `stale` with nothing
written.

### Live check

The opt-in live review check is skipped unless the Reviewer App and a test pull
request are supplied; it publishes one review, prints its author and marker, then
publishes the same head again and checks that nothing was written:

```sh
GREENHOUSES_REVIEW_REPOSITORY=owner/test-repo \
GREENHOUSES_REVIEW_APP_ID=12345 \
GREENHOUSES_REVIEW_PRIVATE_KEY_PATH=/etc/greenhouses/review.pem \
GREENHOUSES_REVIEW_PR=1 \
  uv run --locked --group test --no-build pytest -m live -s tests/test_review_live.py
```

## Implement approved issues

`greenhouses.adapters.github.ImplementProvider` reads an issue only when an
explicit approval is bound to its current revision, hands the execution a
credential-free clone, validates the implement artifact and publishes one pull
request on `greenhouses/issue-<number>` under the Developer App's own identity.
`greenhouses implement scan --config <path>` runs it for every open issue of the
configured repository.

### Approval

A run starts only when the issue has a comment `/approve <revision-prefix>`
where:

- the prefix is at least 12 hexadecimal characters and matches the start of the
  issue's current revision (the same revision the triage comment records);
- the comment was not edited after posting; and
- the comment's author has write, maintain or admin permission on the repository
  (read from the effective collaborator permission, not `author_association`).

A label is not approval, an approval for an older revision is not approval, and
an issue without a valid approval ends the run `denied` before an executor starts
or anything is written. A denied result is not cached across a change to the
issue's approval comments: adding, editing or removing an `/approve` command
changes the scan occurrence, so the next scan rechecks approval, while an
unchanged approval keeps the same occurrence and remains idempotent.

### Developer App permissions

Create a GitHub App installed on the repository and grant it these repository
permissions:

- **Contents: read and write** — clone the repository for the execution and push
  the issue branch.
- **Pull requests: read and write** — find, create and update the one pull
  request per issue.
- **Issues: read** — read the issue and its approval comments.
- **Metadata: read** — mandatory for every GitHub App installation.
- **Administration: read** — read an approver's effective repository permission
  for `/approve`. If the permission cannot be established the run fails closed
  and the approval does nothing.

The App's private key (PEM file) is a supervisor credential and never reaches an
execution. The installation token is passed only through the environment of the
supervisor's clone and push commands, as a Basic `x-access-token` authorization
header; the clone handed to the execution has a clean remote URL, no credential
helper and no token in `.git/config` or its environment.

### Configuration

The implement scan uses the same validated TOML keys as the triage and review
scans: `repository`, `app_id`, `private_key_path`, `state_path`, `executor`,
`executor_command`, `executor_env`, `executor_timeout_seconds`, and an optional
`workspace_dir` where the credential-free execution clones are created. Unknown
keys and executor-specific keys for the other executor are rejected with the key
named. The OpenHands executor is not supported for implement scans and is
rejected at scan time: the credential-free clone lives on the Greenhouses host,
outside the conversation's `openhands_workspace_dir` on the OpenHands host, so
the execution could not reach the repository it is instructed to modify.

```toml
repository = "owner/name"
app_id = "24680"
private_key_path = "/etc/greenhouses/implement.pem"
state_path = "/var/lib/greenhouses/implement.sqlite3"
executor = "process"
executor_command = ["/opt/greenhouses/implement-executor"]
executor_timeout_seconds = 600
executor_env = ["LANG"]
workspace_dir = "/var/lib/greenhouses/workspaces"
```

### Command and outcomes

```sh
python -m greenhouses implement scan --config /etc/greenhouses/implement.toml
```

The scan authenticates the Developer App, lists every open issue, runs one core
run per issue and prints one line per issue:

```text
issue 1: published created
issue 2: published updated
issue 3: denied
issue 4: failed
issue 5: exhausted ArtifactError
```

The exit code is non-zero when any issue ended `failed` or `exhausted`. A repeat
scan for the same approved revision reports `existing` and writes nothing. An
approval for a newer issue revision adds a commit to the existing branch and
updates the same pull request rather than opening a second one. Retries for one
item revision are capped at three attempts; once the cap is reached no further
execution starts and the item is reported as `exhausted` with the last failure
type. Failures are counted across every approval occurrence for the revision, so
posting another `/approve` command for the same revision does not reset the cap.

### Implement artifact

The executor receives the issue snapshot, the reference, the revision and the
`workspace` clone path plus the role's packaged instructions in
`greenhouses.roles.implement`. It must write a version `"1"` artifact whose
`content` has `ref`, `revision`, `title`, `body` and `patch`:

```json
{
  "version": "1",
  "summary": "implement",
  "content": {
    "ref": "1",
    "revision": "<the revision from the snapshot>",
    "title": "feat: implement the issue",
    "body": "What was done:\n- ...\n\nWhat was verified:\n- ...\n\nWhat was left unverified:\n- ...",
    "patch": "<git format-patch output>"
  }
}
```

The title must match the repository's Conventional Commits pattern
`type(scope)!: description` with types `feat`, `fix`, `docs`, `refactor`, `perf`,
`test`, `build`, `ci`, `chore`, `revert`. The patch must be in `git format-patch`
form, must apply cleanly and must not touch `.github/`; an artifact defect ends
the run `failed` with nothing pushed. The whole artifact is bounded by the core's
1 MiB limit.

### Publication, branches and credentials

The supervisor applies the patch in its own clean clone on branch
`greenhouses/issue-<number>` and pushes with the installation token only in the
environment of that push command. The clone URL must be the repository's trusted
HTTPS origin (`https://github.com/<owner>/<name>.git`); URLs with userinfo,
non-TLS schemes or any other host or path are rejected before a token-bearing
git command runs, and local test remotes never receive the token. It never
pushes to the default branch, never force-pushes, never merges and never changes
repository settings. Every supervisor commit carries a `Greenhouses-Signature`
HMAC over its tree, parent, title, revision, issue and branch, keyed with the App
private key that never leaves the supervisor. Author name and email are
forgeable by anyone who can push, so a branch carrying a commit by another author
or without a valid App attestation ends the run `denied`. A newer revision
replaces the branch's changes with the new patch applied to the current default
branch and delivers that tree as a new commit on top of the existing branch head
without force-pushing, so files from a superseded implementation are dropped and
any movement of the default branch is included. A closed or merged pull request
for the issue is never updated: the run ends `denied` before pushing or patching
anything. A failed run is retried on a subsequent scan for the same approved
revision up to the attempt cap: a run that failed after pushing leaves the
branch, and the retry reuses it without a second commit. The execution clone is
removed when the run ends, whether it succeeded, failed or timed out, and a
temporary workspace root created when no `workspace_dir` is configured is
removed once empty.

The pull request body contains the execution's report and links the issue with
`Closes #<number>`, followed by the hidden marker
`<!-- greenhouses:implement ref=<ref> revision=<revision> fence=<fence> -->`.
Publication is idempotent per revision: an existing pull request carrying the
same revision is reported as `existing` without any write.

### Live check

The opt-in live implement check is skipped unless the Developer App, a test
repository and an approved test issue are supplied; it publishes one pull
request, prints its title and marker, then publishes the same revision again and
checks that nothing new was written:

```sh
GREENHOUSES_IMPLEMENT_REPOSITORY=owner/test-repo \
GREENHOUSES_IMPLEMENT_APP_ID=24680 \
GREENHOUSES_IMPLEMENT_PRIVATE_KEY_PATH=/etc/greenhouses/implement.pem \
GREENHOUSES_IMPLEMENT_ISSUE=1 \
  uv run --locked --group test --no-build pytest -m live -s tests/test_implement_live.py
```

## Running the lifecycle offline

`greenhouses run` walks the fixed sample work item through all eleven states with
the in-memory ports and prints a JSON summary of the run:

```sh
python -m greenhouses run
```

```json
{"grants":[],"outcome":"published","run_id":"90b8c478c77fbdcc1041035846e0284e767361413d5c00418d5a452f6f90b21b","states":["received","resolved","configured","prepared","leased","granted","executing","artifact-persisted","validated","published","finalized"]}
```

The run id is the sample trigger's idempotency key, so the summary is
deterministic. The command exits `0` only when the outcome is `published` and
exits `2` for any argument other than `run`. The polling loop never sleeps; a real
wait belongs to a future executor adapter.

## Run state and leases

A composition root can wire `SQLiteStore(path)` from `greenhouses.adapters.sqlite`
as both `Ports.runs` and `Ports.leases`, using a caller-supplied database file and a
clock with a common time base across processes.

- The runtime atomically claims a trigger key before doing work. A duplicate
  returns the stored terminal outcome (including `failed`), or `None` if the
  original run is unfinished. It does not start work or alter the record.
- Each finalized event updates the item's sequence high-water mark in the same
  transaction as its outcome. A distinct event at or below that mark is superseded.
  Scans instead use the item reference and revision as their key and start at
  sequence zero; a changed revision is new work, independent of the event mark. A
  scan that must run a previously seen revision again (for example, to converge an
  external effect that moved on) supplies a non-empty occurrence identity in the
  trigger, giving that occurrence its own durable claim while the trigger still
  names the same revision and the publication key is unchanged.
- A higher sequence can take over a live lease. Ownership is checked by run ID and
  fence immediately before publication. The execution budget starts at acquisition,
  must be shorter than the lease duration, and bounds the publisher client's wait.
- A rejected finalization does not return the `finalized` state. A failed release
  does not change a committed outcome; the lease can expire on its own.

See [ADR 0004](docs/adr/0004-run-state-ordering-and-leases.md) for the design and its
limits.

## Publication idempotency and crash recovery

A publication carries the lease fence and a stable idempotency key derived from the
publisher operation, the work-item reference and the item revision — never the run
ID, attempt number or fence. The publisher records the key, result and accepted
fence atomically at its own boundary: a recorded key returns its recorded result
before any fence comparison, a same-key attempt with a different logical payload is
rejected as an idempotency conflict, and a new key requires a positive fence above
the highest already accepted for the item. Effect deduplication for the same key is
required in addition to state convergence; a convergence-only upsert is not enough.

A client-side timeout or interruption leaves the publication outcome uncertain and
is finalized as `failed` without asserting that publication was not applied. On the
next distinct, higher-sequence delivery an expired non-finalized record is recovered
as `failed` and its lease is released when possible; a retry of the same logical
publication reuses the same key, so an already-applied result is returned without a
second external effect. A bounded stale-publication window remains accepted and is
documented with the operator recovery procedure in
[ADR 0005](docs/adr/0005-publication-idempotency-and-recovery.md) and
[`docs/operations/publication-recovery.md`](docs/operations/publication-recovery.md).

## Credentials and redaction

The credential boundary is part of the core, not of whichever adapter comes first
(see [ADR 0003](docs/adr/0003-credential-isolation.md)). Two kinds of credential
are kept apart:

- A **supervisor credential** lets trusted code read and write the outside world.
  It never reaches an execution-facing type.
- An **execution grant** is a named `SecretValue` scoped to one run. It is the only
  credential an execution may hold.

A run's configuration declares the grant names it needs and the executor
capabilities it requires. The `granted` step resolves exactly those grants and hands
the execution one `ExecutionRequest` — the work-item snapshot, the instructions, an
environment mapping, the arguments and the grants — after verifying that the completed
request contains neither the configured supervisor credential's value nor its file
path. A grant the role requests but the run did not declare, a declared grant that
cannot be resolved, and a required capability the executor does not declare each end the run
`denied`, a terminal outcome distinct from `failed`, before the executor is
started. There is no fallback to fewer permissions. Neither a result artifact nor
the run's configuration may name a publishing identity: one that tries is rejected
and the run ends `denied`, and publication otherwise uses the identity the
supervisor resolved for the run's role.

A `SecretValue` renders as `***` through `str`, `repr` and formatting, refuses JSON
and pickle serialization and exposes its value only through `reveal()`; a store
refuses a value shorter than eight characters, and the runtime refuses one too, so
a store that returns a short value cannot corrupt the redactor. The same minimum
covers the supervisor credential before its value arms the redactor: a value too
short to redact safely would match inside unrelated output, so an invalid supervisor
credential ends the run `denied` before the executor is started. One redactor,
built from the supervisor credential's value and every value handed out in the run,
replaces each exact occurrence with `***` in the stored record, the run summary, the
result artifact before it is stored, and every log line the run emits. The summary
includes the run id, so the identifier is passed through the same redactor: a grant
value that happens to equal the run id is replaced rather than disclosed. A finalized
replay arms the current supervisor value before returning its cached finalization:
the returned detail and grant names, and the caller's run-id summary, pass through
the same redactor without rewriting the stored record or repeating the side effect.
If the current supervisor value cannot arm the redactor, the replay returns
`denied` without returning any stored data or changing the stored record.
A record may name a grant and never contains its value; a grant name that carries a
resolved value is redacted the same way, so no value reaches run-visible output
through a name. The recorded failing type name is redacted too, on the walk path, the
run-state-store write path, the failed run-state-store claim and the failed
work-item source read alike, so a credential value that equals an exception type
name is replaced there as well. An execution that echoes a resolved value into
its artifact ends the run `denied` before the artifact is stored, because the
artifact is the one output that leaves the system. Logging is best-effort: a log
sink that raises is swallowed by the runtime, so it cannot change a run's outcome or
leave a published side effect without its record. **Redaction matches exact values only:** it sees only the values
it was built from and does not detect encoded, split or transformed forms such as
base64, URL encoding or substrings, and no effort is made to.

## Setup

Requires Python `>=3.12` and uv `>=0.13.0` (`uv` is pinned in CI). No separate
setup step is required: the canonical command below creates the locked
environment on its first run. To synchronise the environment explicitly, run:

```sh
uv sync --locked
```

## Canonical command

```sh
uv run --locked --group test --no-build pytest
```

This runs the tests and writes `coverage.xml` with `relative_files = true`.

The lint gates are:

```sh
uv run --locked --group lint ruff check
uv run --locked --group lint ruff format --check
uv run --locked --group lint --group test mypy --strict src tests
```

## Core boundary

`greenhouses.core` may import only the standard library and `greenhouses.core`
itself. `tests/test_core_boundary.py` enforces this over the real source files
through the shared walker in `tests/architecture.py`, without ever executing the
code it inspects and without looking inside string literals. The rules are a
closed list:

1. **Static imports.** Every `import` and `from ... import`, including those
   nested in functions or conditional blocks and wildcard imports. The standard
   library is recognised by top-level module name with `sys.stdlib_module_names`;
   relative imports are resolved, and any that leave `greenhouses.core` are
   rejected.
2. **Import machinery.** Importing `importlib` (any submodule) or `builtins`, in
   any form, is rejected even though both are standard library.
3. **Dynamic-import names.** The identifiers and attribute names `__import__`,
   `__builtins__`, `import_module`, `modules`, `eval` and `exec` are rejected
   wherever they appear.

A failure names the source file, the line and the offending construct, and every
violation in a file is reported rather than only the first. Every route outside
these three rules is deliberately left unchecked; the list is closed on purpose.

## Architecture

`tests/architecture.py` walks every module under `src/greenhouses` and every
static import — including imports nested in functions, conditional blocks and
`try` blocks, and wildcard imports — and resolves relative imports before any
rule applies. On top of that walk, the architecture tests enforce a closed list:

- **Areas.** An area is `greenhouses.<name>` for a top-level package, or
  `greenhouses.roles.<name>` and `greenhouses.adapters.<name>` for one role or
  adapter. A module belongs to the deepest area that contains it, and the area
  table says which areas it may import; a role may reach the core and the shared
  `greenhouses.runtime` role plumbing, a module in an area the table does not
  name is rejected.
- **Public face.** Across areas an import may name the area itself or a
  subpackage, never a module file inside the area.
- **Dynamic imports.** The three core-boundary rules above apply to the whole of
  `src/greenhouses`, with no exception.
- **One owner per effect.** Only `greenhouses.adapters.http` may reach for the
  HTTP modules, and only `greenhouses.adapters.process` may reach for the process
  modules, the `os` process functions or the `create_subprocess_exec` /
  `create_subprocess_shell` helpers. A wildcard `from os import *` binds every
  process name at once, so it is rejected at the import outside the process owner
  too, as is any `from ... import` that binds a subprocess helper; a wildcard
  `from asyncio import *` or `from asyncio.subprocess import *` binds those
  helpers without naming them and is rejected the same way; an `os` module
  rebound to a local name is still recognised as `os`. The core may not import the
  process-adjacent standard library or use the bare name `open`.
- **Limits.** No module under `src/` or `tests/` exceeds 600 lines, and
  `pyproject.toml` declares the Ruff complexity and pylint limits explicitly.

Each rule is checked by reading the source, never by executing it, and a failure
names the module, the line and the offending import or name. Like the core
boundary, each rule is a closed list, and every route outside it is deliberately
left unchecked.
