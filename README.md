# GitHub Actions · Telegram notifications

A portable Composite GitHub Action and Python library. Python 3.9+ standard library
only. No application framework, database, service, polling or deployment commands.

One initial message per chat/topic and run attempt, then `editMessageText` updates.
A real 20-character `█`/`░` progress bar counts successful required tasks. Failed,
cancelled and skipped tasks do not increase progress. Shared tasks count once;
environment tasks count once for each environment visible to the recipient.

Headers: Deploying, Deployed, Partially deployed, Deployment failed, Cancelled,
Skipped. Successful messages stay compact; errors add a checklist and curated
reason. Each final error sends one additional `Action required` alert. Failed edits
never create success/cancellation/skip messages. `message is not modified` is success.

## Local simulation (no GitHub, commit, push or deployment)

```bash
python3 cli.py simulate --mode dry-run --project 'My Project' \
  --environment development,sandbox --scenario partial --delay 0
```

Scenarios: `success`, `tests-failure`, `build-failure`, `deployment-failure`,
`health-failure`, `partial` (two or more environments), `cancelled`, `skipped`.
Environment IDs are arbitrary. `--config examples/project.json` loads custom names
and stages. Success/cancelled/skipped work with arbitrary stage IDs; the named
failure scenarios require the corresponding stage IDs from the example. The delay
only paces **local simulated events**; it never calculates progress.

Every rendered message is explicitly marked **Simulation**. Dry Run does not
construct a Telegram client request or read production credentials.

Real Telegram simulation requires a dedicated test bot and an explicit test-only
recipient file. The simulator never reads `TELEGRAM_DEPLOY_BOT_TOKEN`,
`TELEGRAM_DEPLOY_TARGETS`, GitHub outputs or application `.env` files.

```bash
cp examples/simulation-recipient.example.json simulation-recipient.local.json
# Edit the file: set the test chat ID, remove message_thread_id if no topic is used.
read -rs TELEGRAM_SIMULATION_BOT_TOKEN
export TELEGRAM_SIMULATION_BOT_TOKEN
python3 cli.py simulate --mode send \
  --test-recipient simulation-recipient.local.json \
  --environment production --scenario health-failure --delay 1
unset TELEGRAM_SIMULATION_BOT_TOKEN
```

The file must contain `"simulation": true` and a single `"recipient"` object.
All simulated environments are routed to this test recipient. No CLI token argument
is provided, so secrets need not appear in shell history or the process argument list.
`.env` and `*.local.json` are gitignored. Add the test bot to the group/topic or start
its private chat. A successful simulation creates one message and edits it; an error
adds exactly one separate alert.

## Composite Action

Use `uses: YOUR_ORG/github-actions@FULL_COMMIT_SHA` after publishing this repository.
Pin a full reviewed SHA. The action never checks out or executes your application.
The workflow must explicitly report actual task outcomes after executing them.

Config:

```json
{
  "project": "My Project",
  "environments": {"preview": "Preview", "production": "Production"},
  "stages": [
    {"id": "lint", "label": "Lint", "scope": "shared"},
    {"id": "publish", "label": "Publish", "scope": "environment"}
  ]
}
```

Recipients are compatible with existing environment-keyed Telegram configurations:

```json
{
  "preview": [{"chat_id": "-1001111111111", "message_thread_id": 42}],
  "production": [{"chat_id": "-1002222222222"}, {"chat_id": "123456789"}]
}
```

Identical chat/topic pairs are grouped and see a single message with their own
environments. Numeric chat IDs can be strings or integers. Topic IDs are positive
integers and optional. Raw targets and tokens are never included in state outputs.

```yaml
jobs:
  start:
    runs-on: ubuntu-latest
    outputs:
      notification: ${{ steps.telegram.outputs.state }}
    steps:
      - uses: actions/checkout@v4
      - id: telegram
        uses: YOUR_ORG/github-actions@FULL_COMMIT_SHA
        with:
          operation: start
          token: ${{ secrets.TELEGRAM_DEPLOY_BOT_TOKEN }}
          targets: ${{ secrets.TELEGRAM_DEPLOY_TARGETS }}
          config: >-
            {"project":"My Project","environments":{"preview":"Preview"},
             "stages":[{"id":"publish","label":"Publish","scope":"environment"}]}

  publish:
    needs: start
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      # Run your real deployment here, in a step with id: publish.
      # Do not continue-on-error on the real deployment.
      - id: telegram
        if: always()
        uses: YOUR_ORG/github-actions@FULL_COMMIT_SHA
        with:
          operation: final
          token: ${{ secrets.TELEGRAM_DEPLOY_BOT_TOKEN }}
          targets: ${{ secrets.TELEGRAM_DEPLOY_TARGETS }}
          state: ${{ needs.start.outputs.notification }}
          config: >-
            {"project":"My Project","environments":{"preview":"Preview"},
             "stages":[{"id":"publish","label":"Publish","scope":"environment"}]}
          events: >-
            [{"stage":"publish","environment":"preview","status":"${{ steps.publish.outcome }}"}]
```

The example's commented deployment step must be replaced with your real command
before use. Keep the same config across all calls in a run. Do not copy it with a
new environment/stage plan midway through a run.

Inputs: `operation` (`prepare`, `start`, `ensure`, `update`, `checkpoint`, `final`), `config`
or `config-file`, `environments`, `disabled-environments`, `targets`, `token`,
`state`, `events`, optional `checkpoint-file` and overall `result`. Outputs: `state`,
`messages`, `delivered`, `cli-path`, `runtime-path`, `module-path`, `action-ref`.
`state` carries tasks, opaque recipient hashes/message IDs and alert delivery markers.
Transfer the output unchanged between jobs with **Job Outputs**.
`start` creates the initial message. Use `update` for all intermediate stages: if
message state is missing, it warns and never creates a replacement. A valid state
from an older attempt of the same repository/run starts the current attempt's own
message rather than editing the old one. `ensure` is available only for intentional
initialization when no message exists; do not use it as progress fallback.
`checkpoint` applies events and exports state without Telegram
requests. All entry points use universal events; project-specific Python is unnecessary.

Task events:

```json
[
  {"stage":"lint","status":"success"},
  {"stage":"publish","environment":"preview","status":"running"},
  {"stage":"publish","environment":"preview","status":"failure","reason":"Readiness check failed"}
]
```

Valid task states: pending, running, success, failure, cancelled, skipped.
Use `required: false` only when a task is excluded **before** execution by policy.
A skipped required task remains in the denominator and never counts as success.
Optional environment events (`environment`, `status`) explicitly mark deploying,
deployed, failed, cancelled or skipped, e.g. while finalizing a release. `deployed`
cannot hide incomplete required tasks. Task failures cannot be hidden by an explicit
successful/skipped environment state. Reasons must be short, safe summaries, never
raw stderr, credentials or application logs. The known bot token is redacted from
reason inputs; the API client never logs its URL, exceptions or response descriptions.

Serialize notification edits: later calls depend on earlier notification state.
Use `if: always()` for the final notifier. Never let a notification-only job gate
successful deployment: if such a job is a dependency, explicitly check actual
build/test results with a status function rather than implicit dependency success.
The Composite Action is fail-soft and preserves the real deployment's failure.

### State transfer and GitHub secret masking

The `state` and `messages` outputs are versioned opaque strings (`ntf1_...`). They
contain compressed, encoded **non-secret metadata**, not bot tokens or raw chat IDs.
This avoids JSON delimiters colliding with GitHub's masks: multiline JSON secrets
can register a standalone `}` and make GitHub drop otherwise harmless JSON outputs
with `Skip output 'state' since it may contain secret`.

Pass outputs unchanged via job outputs and the `state` input. The module decodes
them automatically; legacy JSON inputs still work. Python integrations can use
`state.decode_output` to inspect a value. This encoding is a transport format,
not encryption, and must never be used to pass credentials or raw application logs.
Checkpoints within one job remain ordinary scoped JSON files.

### Synchronous stage callbacks inside a job

The Action prepares its own CLI on every invocation, before Telegram delivery.
It copies only cli.py and the Python package from `github.action_path` into an
isolated runner.temp directory. It never parses the consumer workflow, resolves
branches through the network, clones repositories or copies application files.
`action-ref` comes from `github.action_ref`: a full SHA if `uses` pins one, a ref
name otherwise. Pin a full SHA for immutable versions.

For callbacks, use the same initialization Action's `cli-path` output. No resolver,
version manifest, second checkout, runtime artifact or helper script belongs in the
consuming project:

```yaml
- id: notifications
  uses: YOUR_ORG/github-actions@FULL_COMMIT_SHA
  with:
    operation: ensure
    config-file: .github/telegram-notifications.json
    token: ${{ secrets.TELEGRAM_DEPLOY_BOT_TOKEN }}
    targets: ${{ secrets.TELEGRAM_DEPLOY_TARGETS }}
    state: ${{ needs.previous.outputs.state }}
    checkpoint-file: ${{ runner.temp }}/notification-state.json
- name: Deploy application
  env:
    NOTIFY_CLI: ${{ steps.notifications.outputs.cli-path }}
    NOTIFY_CONFIG_FILE: .github/telegram-notifications.json
    NOTIFY_CHECKPOINT_FILE: ${{ runner.temp }}/notification-state.json
    NOTIFY_TOKEN: ${{ secrets.TELEGRAM_DEPLOY_BOT_TOKEN }}
    NOTIFY_TARGETS: ${{ secrets.TELEGRAM_DEPLOY_TARGETS }}
  run: bash scripts/deploy.sh
```

The script owns its real deployment commands and emits universal stage events
through the prepared CLI. Pass the same environment selection/policy when used.
All path outputs are **same-job paths**; initialize/prepare on each runner.
Continue transferring only `state` between jobs using Job Outputs. If an unusual
integration must transfer runtime files, `runtime-path` is a minimal standalone
artifact directory; a plain path from one runner is not portable to another.
The runtime never contains tokens, recipients, checkpoints, .git, tests or .env.
A failed Telegram request does not remove already prepared outputs.

For CI/module tests without notifications or secrets:

```yaml
- id: notification-runtime
  uses: YOUR_ORG/github-actions@FULL_COMMIT_SHA
  with:
    operation: prepare
- env:
    NOTIFY_MODULE_PATH: ${{ steps.notification-runtime.outputs.module-path }}
  run: python3 -m unittest discover -s "$NOTIFY_MODULE_PATH/tests" -v
```

`prepare` does not read project config or Telegram credentials and makes no API
calls. Its module-path output points to this installed Action, including tests.

```bash
# Environment: NOTIFY_CONFIG_FILE, NOTIFY_ENVIRONMENTS (JSON array),
# NOTIFY_DISABLED_ENVIRONMENTS (JSON array), NOTIFY_CHECKPOINT_FILE,
# NOTIFY_TOKEN, NOTIFY_TARGETS and the standard GITHUB_* run context.
python3 "$NOTIFY_CLI" notify --operation update --environment preview \
  --stage publish --status running --environment-status deploying
# Execute the application's own real command outside this notification library.
python3 "$NOTIFY_CLI" notify --operation update --environment preview \
  --stage publish --status success --next-stage readiness
python3 "$NOTIFY_CLI" notify --operation update --environment preview \
  --stage readiness --status success
python3 "$NOTIFY_CLI" notify --operation update --environment preview \
  --environment-status deployed
```

Stage IDs are arbitrary and must exist in the configured plan. `--next-stage`
atomically completes one stage and marks the next running. Keep the environment
`deploying` through release finalization, then explicitly report `deployed`.
Protect CLI invocations with `|| ...` inside a script using `set -e` so delivery
errors cannot change application behavior. The Composite Action is already fail-soft.
State is saved before API calls, so transport failure does not lose completed work.

An always-run `checkpoint` action can reconcile the actual outcome of a whole
environment step, including observed stage outputs if a callback did not run:

```json
[
  {"environment":"preview","result":"failure",
   "tasks":{"publish":"success","readiness":"running"}}
]
```

An environment `result` must be success/failure/cancelled/skipped. Use this event
only when the real step covers all configured environment-scoped stages: success
confirms those stages, failure marks its currently running/first unfinished stage,
and skipped/cancelled retain confirmed successes. Optional `tasks` values use the
same task status enum; empty values from unavailable outputs are ignored. A failed
release finalization remains a failure even if all planned stages completed.

Pass this step's `state` output to the next job, never the temporary file path.
`final` also accepts an overall `result` to reconcile missing/cancelled steps or a
setup failure before callbacks started. It never turns an unreported environment
into successful deployment. Common task outcomes should be explicitly reported
as final JSON events from the workflow's actual test/build job results.

State is isolated by repository/run_id/run_attempt and plan. A new attempt starts
fresh; replay successful reused task outcomes explicitly. For Re-run failed jobs,
pass the latest available state: old-attempt IDs are discarded and a new initial
message is created for the new attempt. Subsequent callbacks edit only that attempt's ID.
Empty `state` with `update` does not silently send a new message. For a disabled
environment, select it in `disabled-environments` before execution; its environment
stages are excluded from the plan while shared stages still count.

Telegram calls use a 10-second timeout, at most three attempts, bounded exponential
backoff and retry_after up to 15 seconds for 429; permanent 4xx are not retried.
A lost sendMessage response can lead to a duplicate because Telegram has no
idempotency key. Cancellation/runner loss/network outages cannot guarantee delivery.
Required service availability monitoring belongs outside deployment notifications.

## Library layout and tests

- `telegram.py`: Telegram API transport.
- `routing.py`: recipients grouped by chat/topic.
- `rendering.py`: the only notification template.
- `state.py`: explicit task events, scoped state and ephemeral checkpoint helpers.
- `progress.py`: successful required task counts.
- `engine.py`, `delivery.py`: orchestration, editing and final error alerts.
- `simulation.py`: fake task events only, using the same engine/template/transport.
- `runtime.py`: same-version CLI preparation and paths exported by the Action.

```bash
python3 -m unittest discover -s tests -v
```

Tests use Mock Telegram API; no Telegram credentials, network or deployment required.

## Publish this repository

This directory is an independent Git repository. Publishing it does not push or
deploy the consuming application. Create an empty **public** GitHub repository
named `github-actions`, then:

```bash
git remote add origin git@github.com:YOUR_ORG/github-actions.git
git push -u origin main
```

Consumers pin the published `git rev-parse HEAD` and obtain callbacks through
cli-path outputs.
No runtime code, version resolver or extra repository checkout is copied into
application repositories.
