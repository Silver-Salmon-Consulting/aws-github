# aws-github

AWS CloudFormation templates, runner images and workflows for running GitHub Actions
on AWS: on-demand ephemeral Fargate runners, and IAM roles for workflows to sign in to
AWS through OIDC. Each template is standalone YAML with no build step. They are
validated in CI with [cfn-lint](https://github.com/aws-cloudformation/cfn-lint).

| Folder | What is in it |
|---|---|
| `hosted-runners/` | The Fargate runners platform (`fargate-runners.yaml`), the per-runner stack (`base-runner.yaml`), the runner images (`runner-images/`) and tests |
| `runners/` | Self-contained runners that are not GitHub runners. `claude-code/`: a task that runs Claude with a GitHub MCP server sidecar for a workflow (`claude-code.yaml`), its image, versions and tests |
| `oidc/` | The IAM role a repository's workflows assume (`github-actions-oidc-role.yaml`) |

## GitHub Actions ephemeral Fargate runners

`hosted-runners/fargate-runners.yaml` deploys on-demand,
single-use GitHub Actions self-hosted runners on AWS Fargate. Idle, nothing runs
(no EC2, no containers); each queued job gets its own fresh task.

```
GitHub workflow_job webhook
  -> API Gateway (REST API, POST /prod/webhook) writes it straight to an SQS
     "ingress" queue, with no Lambda in between
  -> Lambda "webhook" (at most 2 at a time): verifies X-Hub-Signature-256
     (HMAC), filters repo/labels, and queues the job
  -> SQS job queue (+ DLQ): buffers and rate-limits
  -> Lambda "scale-up": confirms the job is still queued, enforces MaxRunners,
     creates a just-in-time (JIT) runner via the GitHub API, calls ecs:RunTask
  -> Fargate task (one container): run.sh --jitconfig  -> runs ONE job -> exits
```

A JIT runner accepts exactly one job and GitHub removes it afterwards, so the
container needs no PAT and no deregistration step; the PAT only lives in
Secrets Manager and the scale-up Lambda. The stack creates a VPC (2 public + 2
private subnets, S3 gateway endpoint, optional ECR/Logs interface endpoints), an
ECR repository, an ECS cluster with `FARGATE` and `FARGATE_SPOT`, and all IAM
roles (separate roles for each Lambda, the task execution role, and a task role
that holds the AWS permissions your jobs get).

```bash
# 1. Deploy (the template has a Lambda and IAM roles, so CAPABILITY_IAM is needed)
aws cloudformation deploy \
  --template-file hosted-runners/fargate-runners.yaml \
  --stack-name gha-fargate-runner --capabilities CAPABILITY_IAM \
  --parameter-overrides GitHubOrg=my-org GitHubRepo=my-repo \
      SsmPrefix=/gha-runner/gha-fargate-runner GitHubPat=<token> DefaultLabel=silversalmon-gh-generic

# 1b. More runners, one stack each (see "Runners" below)
aws cloudformation deploy \
  --template-file hosted-runners/base-runner.yaml \
  --stack-name gha-fargate-runner-small --capabilities CAPABILITY_IAM \
  --parameter-overrides SsmPrefix=<RunnerSsmPrefix output> Label=my-small Cpu=1024 Memory=4096

# 2. Runner image: DefaultImage is the published image, built by the
#    "Build runner images" workflow (no Docker or ECR needed), unless you set it:
#      DefaultImage=ghcr.io/silver-salmon-consulting/gha-aws-fargate-runner:latest
#    (the package must be public, so Fargate can pull it). Set DefaultImage to
#    blank to use the stack's ECR repository instead.
#    A pull request that changes the image publishes it as :pr<number>
#    instead, for trying changes before merging, once it has the label
#    build-image (without it the workflow builds and tests only the amd64
#    ubuntu image, and publishes nothing). Add the label last, before merging.
#    For a fixed version, push a git tag such as v1.2.0 from main; it publishes
#    ...:v1.2.0 (in seconds, by giving the latest images the tag, when the image
#    sources are unchanged since they were built; otherwise it builds them). What goes into the images is pinned in runner-images/versions.env; the
#    "Update runner image versions" workflow opens a pull request to raise them.
#    For browser tests, gha-aws-fargate-runner-playwright (built from runner-images/playwright-image) has the same tags and adds
#    Node.js and Playwright's Chromium for the version in PLAYWRIGHT_VERSION and each version in PLAYWRIGHT_ALSO (a job needs the version its @playwright/test uses). For jobs that send Claude a prompt,
#    gha-aws-fargate-runner-claude adds Node.js and the Claude Code CLI; the job passes
#    ANTHROPIC_API_KEY or CLAUDE_CODE_OAUTH_TOKEN from a GitHub secret.
#    or, with DefaultImage blank, build your own and push it (outputs: RunnerRepositoryUri):
cd hosted-runners/runner-images/ubuntu-image
aws ecr get-login-password | docker login --username AWS --password-stdin <repo-uri-host>
docker buildx build --platform linux/amd64 -t <RunnerRepositoryUri>:latest --push .

# 3. In GitHub: Settings -> Webhooks -> Add webhook
#    Payload URL = WebhookUrl output, content type application/json,
#    Secret = output of the WebhookSecretCommand output, event = "Workflow jobs"

# 4. In workflows
#    runs-on: silversalmon-gh-generic   (or: [self-hosted, linux, x64, silversalmon-gh-generic])
```

| Parameter | Default | Purpose |
|---|---|---|
| `SsmPrefix` | *(required)* | Where this set of runners is registered in SSM, and the IAM path of the runners' task roles: any path, such as `/gha-runner/my-runners` (also the `RunnerSsmPrefix` output). Runner stacks take the same value. Independent of the stack name |
| `GitHubOrg` | *(required)* | Organization or user |
| `GitHubRepo` | blank | Repository name; blank = organization-level runners |
| `GitHubPat` | blank | Token for the scale-up and reuse Lambdas (fine-grained: repo "Administration: write" + "Actions: read", or org "Self-hosted runners: write"). Give this or a GitHub App; see [GitHub App credentials](#github-app-credentials) |
| `GitHubAppId`, `GitHubAppInstallationId`, `GitHubAppPrivateKey` | blank | A GitHub App to use instead of the token; all three are needed together |
| `AlarmEmail` | blank | Email address told when the scale-up Lambda fails; blank = no alarm |
| `RunnerGroupId` | `1` | Runner group (org runners) |
| `DefaultLabel` | `gha-default` | The `runs-on` label of the default runner this stack installs; see [Runners](#runners) |
| `DefaultImage` | `ghcr.io/silver-salmon-consulting/gha-aws-fargate-runner:latest` | The base runner image, also the default of runner stacks; blank = the stack's ECR repository `:latest` |
| `DefaultCpu`, `DefaultMemory` | `2048`, `8192` | Size of the default runner (Fargate allows only some combinations) |
| `CpuArchitecture` | `X86_64` | `X86_64` or `ARM64` for the default runner (must match the image) |
| `EphemeralStorageGiB` | `30` | Task disk of the default runner |
| `UseFargateSpot` | `false` | Default runner on Spot: cheaper, but interruptions fail the running job |
| `MaxRunners` | `10` | Concurrent task cap; extra jobs wait in SQS |
| `WatchdogSeconds` | `120` | How long after starting a runner scale-up looks at the job again; `0` = off. See [The watchdog](#the-watchdog) |
| `MaxRunnerSeconds` | `21600` | Hard per-task time limit (also reaps runners that never get a job) |
| `RunnerManagedPolicyArn` | blank | Managed policy giving jobs AWS permissions |
| `NatMode` | `SingleNat` | `SingleNat` = private subnets + one NAT (~$32/month idle); `PublicIp` = public subnets, no NAT, no idle cost, still no inbound |
| `CreateInterfaceEndpoints` | `false` | ECR/Logs interface endpoints (hourly cost) |
| `ContainerInsights` | `enabled` | ECS Container Insights on the cluster: `disabled`, `enabled` or `enhanced` (billed as CloudWatch metrics/logs) |

### GitHub App credentials

The Lambdas call the GitHub API to read queued jobs and register runners. With a
personal token those calls count against its owner's limit of 5,000 requests an hour,
shared with everything else that person does. When it runs out, the scale-up Lambda
gets 403 "API rate limit exceeded", no runner starts, and queued jobs sit until the
hour resets, with no error on the job. A GitHub App has a limit of its own.

1. Create a GitHub App (organization Settings, Developer settings). Permissions:
   Repository "Actions" read; for organization runners the organization permission
   "Self-hosted runners" read and write; for repository runners the repository
   permission "Administration" read and write. No webhook is needed.
2. Install it on the organization, for every repository the runners serve. The
   installation ID is the number in the URL of its settings page.
3. Generate a private key (a .pem file).
4. Pass `GitHubAppId`, `GitHubAppInstallationId` and `GitHubAppPrivateKey` (the file's
   contents, or the file in base64: `base64 -w0 key.pem`) and leave `GitHubPat` blank.

The Lambdas sign a short-lived token request with the key and keep the installation
token for most of its hour. The key is held in the same Secrets Manager secret the token
used to be in. Switching an existing stack is a parameter update; the old token can then
be revoked.

### Alarms

With `AlarmEmail` set, the stack creates an SNS topic and three CloudWatch alarms. Each sends
an email when it fires and another when it clears. Confirm the subscription in the email AWS
sends first. About $0.10 a month per alarm (a few alarms are free).

| Alarm | Fires when | Read next |
|---|---|---|
| scale-up errors | the scale-up Lambda's `Errors` is 1 or more in five minutes | the Lambda's log group |
| watchdog gave up | a job stayed queued through all [watchdog](#the-watchdog) checks (log line `watchdog gave up on job <id>`) | the scale-up log group; then re-run the job |
| dead letter queue | a message is in the dead letter queue (`DeadLetterQueueUrl` output) | the message, and the scale-up and webhook log groups |

### Runners

A runner here is a size and image that a job picks by label: `runs-on: my-small`.
The hosted-runners stack installs one, the **default runner** (`DefaultLabel`, `DefaultCpu`,
`DefaultMemory`, from the base image). Every other runner is its own stack from
`hosted-runners/base-runner.yaml`, so a project adds, changes or removes runners
without touching the hosted-runners stack, and the hosted-runners stack has no list of them:

```
hosted-runners stack  --writes-->  SSM  <SsmPrefix>/infra/*          roles, log group, base image
                                       <SsmPrefix>/runner/<label>  (the default runner)
runner stack         --reads infra/*, writes-->  <SsmPrefix>/runner/<label>
Lambdas              --read every  <SsmPrefix>/runner/*  (kept for a minute)
```

```bash
for f in "small 1024 4096" "medium 2048 8192" "large 4096 16384"; do
  set -- $f
  aws cloudformation deploy --template-file hosted-runners/base-runner.yaml \
    --stack-name gha-fargate-runner-$1 --capabilities CAPABILITY_IAM \
    --parameter-overrides SsmPrefix=/gha-runner/gha-fargate-runner Label=maa-$1 Cpu=$2 Memory=$3
done
```

The runner stack takes only the same `SsmPrefix` as the hosted-runners stack (its `RunnerSsmPrefix` output).
Its other parameters: `Label`, `Image` (blank = the hosted-runners stack's base image),
`CpuArchitecture`, `Cpu`, `Memory`, `EphemeralStorageGiB`, `UseFargateSpot`,
`MaxRunnerSeconds`, `Reuse`, `IdleLimit` and `ManagedPolicyArns`. It also works as a
StackSet template, one stack instance per runner.

- A job names one runner label, for example `runs-on: maa-large`. A job naming two
  runners is ignored. Runners carry only their own label (plus
  `self-hosted`, `linux` and the architecture).
- A job that names no runner, such as a bare `runs-on: self-hosted`, is ignored and
  stays queued on GitHub: the default runner runs only jobs that name its label.
- Images must match the runner's `CpuArchitecture` and be public or in this
  account's ECR. Runners may share an image.
- Changing a runner stack makes a new task definition revision and rewrites its SSM
  parameter; the Lambdas see it within a minute. Deleting the stack removes the
  runner. The hosted-runners stack keeps working with the runners that are left, and
  nothing stops you deleting the hosted-runners stack while runner stacks still use its roles.
- Each runner stack creates its own task role (the AWS permissions its jobs get), under the
  path `<SsmPrefix>/`, the only roles the scale-up Lambda may pass. It starts
  with no permissions: give it managed policies with `ManagedPolicyArns` (comma-separated
  ARNs). Deploying a runner stack
  needs `CAPABILITY_IAM`.
- Runners share `MaxRunners` and the account's Fargate vCPU quota.
- The Lambda logs say why a job was not picked up: no matching runner, or a runner
  parameter that is not valid (it is skipped). A moving tag such as `:latest` is pulled
  again for every task.

Updating a stack that still has the `Flavors` parameter: install the runner stacks
for each runner in it as soon as the hosted-runners stack update finishes. Between the two,
jobs that name those labels match nothing, and their webhooks are not retried:
re-run those jobs. The parameter `ContainerImage` is now `DefaultImage`.

### The same label in more than one region

You can deploy the same runner label in several regions. Every region gets the webhook
and tries to start a task, but each runner is named after the job (`fargate-<job id>`), and
GitHub allows one runner of a name. The first region registers it and starts a task; the
others are refused and start nothing (the log says `a runner for it is already registered`).
If the first region cannot start its task (for example it is at `MaxRunners`), it removes
the runner again and the job is retried, so a failure does not strand the job. This
needs the regions to use the same GitHub organization or repository and the same runner group.

### The watchdog

GitHub usually hands a queued job to a listening runner within a few seconds, but sometimes
takes 20 to 90 s. A runner that gives up first removes itself, and the queue message that
started it is already gone, so nothing would start another and the job stays queued. So every
runner scale-up starts waits for its first job at least `WatchdogSeconds` (up to 300), even when
`IdleLimit` is shorter; `IdleLimit` applies after a job. As a backstop, after starting a runner
the scale-up Lambda puts a check for the job on the job queue, to arrive
`WatchdogSeconds` later. There is no other Lambda: the checks are delayed messages that the
same scale-up Lambda reads. A check:

- does nothing if the job is running or finished;
- looks at the runners earlier stages registered for the job (`fargate-<job id>`, then
  `fargate-<job id>-c<n>`). One that never connected is deleted: it is at least
  `WatchdogSeconds` old by then. If one is online or busy, it may still take the job, so the
  check starts nothing and looks again later;
- otherwise, with the job still queued, starts a new runner under a name of its own,
  `fargate-<job id>-c<n>`. It never meets an earlier registration, and never deletes the one
  for the stage it is starting: in a multi-region setup the other region may have made it a
  moment ago.

It checks up to 5 times, then stops. The log lines are `job <id> is <status> - check <n> done`,
`removed runner fargate-<id> that never connected` (the previous stage's) and, after the last check, `watchdog gave up on job <id>`, which the alarms table above watches for. In a multi-region setup the region
that was refused (see above) checks too, in case the other region's runner fails.

### Reusing runners

By default every job gets a new task. To skip the start-up time,
set `Reuse` to `true` on a runner stack. Each runner stack decides this for its own runner; the
hosted-runners stack has no reuse setting. The default runner does not reuse tasks.

`IdleLimit` (`1` to `300` seconds, default `30`) is how long an idle task waits for a job before it
stops: with `Reuse`, for each job after the first. The first job is awaited for at least
`WatchdogSeconds` (see the watchdog), whatever `IdleLimit` is. The default runner waits `30` seconds
between jobs.

The stack parameter was called `ReuseIdleSeconds` before. When updating an existing stack
set to this template, drop `ReuseIdleSeconds` and set `IdleLimit` on the runner stack to the same value in the
same update, or CloudFormation rejects the unknown parameter.

- After a job the task stops all other processes, resets the home and temporary
  directories and registers a fresh one-job runner. `~/.npm` and the tool cache
  are kept.
- The task exits instead if the job changed the system (`apt install`, edits
  under `/etc`, `/usr` or `/opt`), after 20 jobs or an hour, or when no job
  arrives in time.
- A runner that gets no job within `IdleLimit` is removed. The reuse Lambda
  deletes it on GitHub first, which GitHub refuses if a job has just been
  assigned.
- Scale-up gives an idle reused runner 20 seconds to take a new job, then starts
  a task if the job is still queued.
- **Not a security boundary.** Jobs can use `sudo`, so a hostile job can defeat
  the clean-up and reach later jobs, from any repository the runners serve. Use
  reuse only where you trust every workflow.
- Needs a runner image from the same release as the template.

Notes and limits:

- **Bursts are buffered, not dropped.** API Gateway writes every delivery to
  SQS itself, so a flood of job events cannot be rejected by the account's
  Lambda concurrency limit (new accounts start at 10). The webhook Lambda then
  drains the queue at its own pace. Signatures are checked after the queue, so
  junk can be queued but never starts a runner.
- The webhook URL is `https://<id>.execute-api.<region>.amazonaws.com/prod/webhook`
  (the `WebhookUrl` output); the content type must be `application/json`.

- **Idle cost** is zero except the NAT gateway in the default `SingleNat` mode
  (Secrets Manager secrets are about $0.80/month). Use `NatMode=PublicIp` for a
  truly pay-per-job setup; runner tasks still have no inbound access.
- Runners reach github.com, so private subnets need the NAT; the endpoints only
  save NAT data charges.
- The image has git, curl, jq, zip, the AWS CLI and `gh`, not everything a
  GitHub-hosted runner has. Rebuild and push it after changing the Dockerfile.
- Jobs with `container:` or `services:` cannot run here (no Docker); keep them
  on a GitHub-hosted runner.
- Fargate cannot run Docker-in-Docker or privileged containers, so jobs that
  build images with the Docker daemon need Kaniko/Buildah or a different runner.
- Jobs wait up to an hour in the queue when `MaxRunners` is reached, then are
  dropped; GitHub fails jobs that stay queued 24 hours anyway.
- The JIT config is passed to the task as an environment override; it is
  single-use and only valid for that one runner.

## GitHub Actions AWS access (OIDC)

`oidc/github-actions-oidc-role.yaml` creates an IAM role that one
repository's workflows assume with short-lived credentials, so no AWS keys are
stored in GitHub. Deploy one stack per repository (or per deployment job). It
works on GitHub-hosted runners and on the Fargate runners above.

```bash
aws cloudformation deploy \
  --template-file oidc/github-actions-oidc-role.yaml \
  --stack-name gha-role-my-repo --capabilities CAPABILITY_IAM \
  --parameter-overrides GitHubOrg=my-org GitHubRepo=my-repo \
      ManagedPolicyArns=<policy-arn>
```

An account holds only one GitHub OIDC provider. The first stack creates it (and
it is kept if that stack is deleted); add `CreateOidcProvider=false` to every
later one. By default only runs on `main` can assume the role; change
`GitHubBranch`, or set `GitHubEnvironment` to trust an environment instead.

```yaml
permissions:
  id-token: write
  contents: read
jobs:
  deploy:
    runs-on: silversalmon-gh-generic
    steps:
      - uses: aws-actions/configure-aws-credentials@v5
        with:
          role-to-assume: <RoleArn output>
          aws-region: <region>
      - run: aws sts get-caller-identity
```

If the sign-in step is refused, check the token's `sub` claim against the role's
trust policy and pass the exact value as `SubjectOverride`.

## Validation

All templates must pass cfn-lint with zero errors and warnings. CI
(`.github/workflows/ci.yml`) lints every template on push and
pull request and runs the tests in `hosted-runners/tests/`; only if that passes does it
build the runner images that changed. To lint locally:

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt
scripts/lint.sh
```
