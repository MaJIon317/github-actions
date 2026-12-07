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

Use a vendored local copy before publishing (`uses: ./.github/actions/telegram`),
or publish this repository and use `uses: YOUR_ORG/github-actions@FULL_COMMIT_SHA`.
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
        uses: ./.github/actions/telegram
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
        uses: ./.github/actions/telegram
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

Inputs: `operation` (`start`, `update`, `final`), `config`, `targets`, `token`,
`state`, `events`. Outputs: `state`, `messages`, `delivered`. `state` carries tasks,
opaque recipient hashes/message IDs and alert delivery markers; transfer it with
**Job Outputs**, no external storage. `messages` and `progress` outputs plus
`adapter-script` support migration of existing project adapters. The trusted adapter
path is passed as one quoted argument and never evaluated as shell code.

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

State is isolated by repository/run_id/run_attempt and plan. A new attempt starts
fresh; replay successful reused task outcomes explicitly. GitHub's Re-run failed
jobs may reuse an old successful startup job, so initialize a current-attempt
message if necessary; never edit a previous attempt's message. An empty `state`
with operation `update` does not silently send a new message.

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

Consumers can then pin the printed `git rev-parse HEAD` as an Action reference.
The current consuming project can keep its vendored copy for deterministic use,
or migrate to the published SHA and explicitly package the same module version
with its deployment tools if it invokes Python callbacks on its deployment runner.
