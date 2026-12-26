# Design: a sandbox for code

Status: step 2.1 of the 2.7 plan (#672), written before the code. The three questions at
the end were settled by the maintainer on 2026-12-25. The first pull request of the work is
described in `docs/dev/sandbox.md`, which is right where the two differ: the container needs
two capabilities fewer than below, and the code runs as a user of its own, not `nobody`.

## Problem

`code_executor` runs what a model wrote as the server's own user. The code sees the server's
environment, files and network: the database, every provider key and `MATE_SECRET_KEY`, the
key all other secrets are encrypted with. A skill's scripts (`run_skill_script`) get no
environment, but they run as the same user, who can read the same files.

That is why only a platform administrator can turn it on, and why an agent with a widget key
or an app key never gets it. From 2.7 the server also keeps the tokens of people's own
accounts ([tools-as-the-user.md](tools-as-the-user.md)), so code that can read the server's
key becomes a larger risk than it was.

It is also less useful than it could be: an agent can compute a chart or a spreadsheet, and
has no way to hand over the file.

## Goals

- Code can't read the server's environment, files or database, or reach any network.
- One run can't see or change another run, of the same agent or a different one.
- MATE doesn't get the Docker socket. Whoever holds it is root on the host.
- It works with `docker compose up` on one host, and in development on macOS.
- gVisor can be put under it without changing MATE.

## Our own runner, or an existing one

| | Our own runner | OpenSandbox 1.3 |
|---|---|---|
| Docker socket | not needed | its server drives Docker; its [example compose file](https://github.com/opensandbox-group/OpenSandbox/blob/main/server/docker-compose.example.yaml) mounts the socket |
| What MATE uses of it | all of it: run code, return files | a small part: it also has long-lived sandboxes, ports, snapshots, pools and Kubernetes |
| To run beside MATE | one image, one service | a server with settings and an API key, and an image per kind of sandbox |
| To maintain | a file of about 200 lines, and the image's packages | version upgrades |
| Grows to Kubernetes | not by itself | yes |

**Proposal: our own.** The socket decides it: MATE wouldn't hold it, but the service that runs its
agents' code would. MATE needs one operation, and the interface below is small enough
that another backend can be added when somebody needs Kubernetes.

E2B, Cube Sandbox and Firecracker need KVM, which most small servers don't offer. A library
inside MATE's process (bubblewrap) needs user namespaces, which Docker's default profile
blocks.

## How it works

A second service, `sandbox`, in `docker-compose.yml`, from its own image:

```yaml
  sandbox:
    image: ghcr.io/antiv/mate-sandbox:2.7
    network_mode: none
    read_only: true
    restart: always
    cap_drop: [ALL]
    cap_add: [SETUID, SETGID, KILL, CHOWN, DAC_OVERRIDE]
    security_opt: ["no-new-privileges:true"]
    mem_limit: 1g
    pids_limit: 128
    cpus: 1
    tmpfs: ["/work:size=100m,mode=1777"]
    volumes: ["sandbox:/sockets"]
    deploy: {replicas: 4}
```

**The connection is a unix socket** in a volume that only MATE and the sandbox share. So the
container has no network at all, not even one to MATE. With an ordinary Docker network, the
code could reach MATE's ports from inside.

**One run per container.** Each container makes a socket, takes one request, runs it, answers
and exits. Docker starts it again, with an empty `/work`. Nothing of a run is left for the
next one, and MATE needs no rights over Docker for that.

1. MATE takes a free socket by renaming it, so two runs never share one, and sends the
   request: the files to put in `/work`, the command, the time limit.
2. The runner starts the command as `nobody`, in `/work`, with an environment of its own and
   limits on memory, processes and core files.
3. When the command ends or its time is up, the runner kills every process of that user, then
   reads the output and the files.
4. It answers and exits.

The runner stays root inside the container, so the code can't take it over and wait for the
next request. It has only the five capabilities above, and the code has none.

**Limits:** output 50,000 characters each for stdout and stderr, 30 seconds by default and 120
at most, as today. New: 512 MB of memory for a process and 1 GB for a run, 64 processes,
100 MB of disk. An administrator changes the container's in the compose file.

**How many at once:** as many as there are replicas. Docker waits longer and longer before it
restarts a container that ran for less than ten seconds, so a runner that finished early
waits until its tenth second before it exits. Four replicas therefore take 24 short runs a
minute. When none is free, MATE waits up to 30 seconds and then answers that the sandbox is
busy. An idle container is a Python process that waits.

**What the code finds inside:** Python with numpy, pandas, matplotlib, openpyxl, pypdf and
Pillow, bash and the usual tools. No `pip install`, since there is no network. An installation that needs another package builds its own image `FROM` ours.

**gVisor** (`runtime: runsc` on the service) puts a kernel of its own between the code and the
host's. It needs no KVM. Without it, all containers share the host's kernel, and a hole in that
kernel is a way out. The guide recommends it on Linux, and says what it needs:
`runtimeArgs: ["--host-uds=create"]`, or the socket never reaches MATE.

## In development

MATE often runs outside Docker, on macOS above all, and a unix socket doesn't cross from Docker
Desktop to the Mac. There MATE starts the same image itself, once per run, with
`docker run --rm -i --network none` and the same limits, and sends the request over stdin. It
uses the developer's own Docker, as the developer does in a terminal.

| `MATE_SANDBOX` | |
|---|---|
| unset | the socket folder, when it is there; otherwise no sandbox |
| `docker` | `docker run` for each run. Refused when MATE itself runs in a container: that would need the socket |

## Where an agent's code runs

A setting of the agent, `code_executor.run_in`, chosen on its page:

| `run_in` | |
|---|---|
| `sandbox` | in the sandbox. Without one on the installation the agent doesn't get the tool, and the log and its page say why |
| `server` | on the server, as in 2.6 |

- **An agent that has `code_executor` at the upgrade gets `server`,** by a migration, so nothing
  changes for it until somebody chooses the sandbox. Its page and the log say what `server`
  means: the code can read the server's keys, and with them people's connected accounts.
- **An agent that gets the tool later** starts with `sandbox`.
- Only a platform administrator changes it, as with the rest of the tool.
- An imported agent, a template or an older version without the field counts as `sandbox`: it
  may come from somebody else. Restoring a version from before the upgrade asks for the choice.

## The tools

- **`execute_python_code`** and **`execute_shell_command`** keep their names, parameters and
  answers. A shell command starts in `/work`, no longer in the server's own folder.
- **`run_skill_script`** sends the skill's files along.
- **Files out:** what the code leaves in `/work/out` is saved as artifacts of the conversation,
  at most 10 files and 20 MB together. The answer names them. The image formats MATE marks as
  AI-generated aren't marked here: a chart isn't a model's image.
- **Files in:** a `files` parameter with the names of the conversation's artifacts, such as a
  spreadsheet the person attached. They are put in `/work`.
- **Nothing is kept between two calls.** An agent that needs a file again names it in `files`.

All three go through one function, `sandbox.run(files, argv, timeout)`, so both runtimes and a
later backend use the same one.

## What stays as it is

- Only a platform administrator turns `code_executor` on, per workspace (`FEATURE_CODE`).
- An agent with a widget key or an app key doesn't get it, sandbox or not. That can be looked
  at again after the sandbox has been in use for a while.
- **An MCP server started as a command (stdio) still runs on the server,** as its user. It is
  code an administrator chose, not code a model wrote. The guide says so.

One rule can become narrower: a tree with `code_executor` can't have a tool that acts as the
user (`tools-as-the-user.md`). In the sandbox the code can't read the key or send anything out,
so the rule is needed only with `server`.

## What it stops, and what it doesn't

| Attempt | What stops it |
|---|---|
| Reading the server's keys, files or database | another container, with none of them |
| Sending data out, or calling an internal address | no network interface but `lo` |
| Reading or changing another run | one run per container, a new `/work` each time |
| Staying after the run | every process of the user is killed, then the container ends |
| Posing as the sandbox to MATE | the socket folder is closed to the code's user |
| A fork bomb, or filling memory or disk | limits per process, user and container |
| A hole in the host's kernel | gVisor, when it is on. Nothing otherwise |

The code still gets what the agent gives it, and its output goes back to the model. A wrong
answer, or text in a file that tells the agent to do something, isn't stopped here.

## Tried

With a prototype of the runner (60 lines) on Docker 29, on runc and on gVisor
`release-20261207.4`:

- the code runs as `nobody`, can't read `/sockets`, `/proc/1/environ` or `/proc/1/mem`, can't
  become root or stop the runner, and has only `lo`;
- on runc: a fork bomb ends at its time limit, 900 MB of memory is refused, a file of 150 MB
  fails, and the next run finds an empty `/work` and no process of the last one;
- a process left in the background held the output open and blocked the first prototype until
  the time limit. Killing the user's processes before reading the output fixes it;
- on gVisor MATE's side finds no socket until `--host-uds=create` is set;
- starting a container per run, as in development, takes 0.2 to 0.3 seconds on Linux;
- with the service, a run takes about 0.02 seconds more than the code when a container is free, and up to ten
  seconds when all are waiting to restart.

Not tried: macOS, the runner over stdin, and files in and out.

## Work, one PR each

1. The image and the runner, the service in both compose files, the build in CI, and
   `sandbox.run` with its tests.
2. `code_executor` and the skills' scripts through it, `MATE_SANDBOX`, `run_in` with its
   migration, and the choice on the agent's page.
3. Files in and out.
4. A security review against the table above, `docs/dev/code-executor.md`, a user guide, the
   gVisor steps, and a check in `release_check`.

## Settled questions

Settled by the maintainer on 2026-12-25:

1. **Network:** none in the first version. The addresses an administrator allows, which the plan
   mentions, need a proxy of our own: the largest single piece, and a way out for data. It
   comes when somebody has a need for it. An agent that needs data from the web has tools for
   that, whose result it can pass on.
2. **An upgrade without a sandbox:** agents that have `code_executor` go on running on the
   server, and the choice is on the agent's page. The proposal was that they lose the tool
   until somebody decides.
3. **Our own runner** instead of OpenSandbox, as proposed.
