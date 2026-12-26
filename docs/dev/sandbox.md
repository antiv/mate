---
title: The sandbox
summary: The container for code that agents run, how MATE hands it a run, its limits, and how to change it.
audience: dev
order: 221
covers:
  - sandbox/runner.py
  - sandbox/Dockerfile
  - sandbox/requirements.txt
  - shared/utils/sandbox.py
  - shared/utils/tools/sandbox_files.py
  - docker-compose.yml
  - docker-compose.sandbox.yml
---

# The sandbox

`docker compose up` starts a second service beside MATE, `sandbox`: containers for code that
a model wrote, without MATE's environment, files, database or any network.

The [code executor](code-executor.md) and [skills' scripts](skills.md#scripts) run there,
unless the agent's page says **On the server**. Why it is built this way is in
[the design](https://github.com/antiv/mate/blob/main/documents/design/code-sandbox.md).

## A run

```python
from shared.utils import sandbox

sandbox.run({"script.py": b"print(2 + 2)"}, ["python", "script.py"], timeout=30)
# {"status": "success", "stdout": "4\n", "stderr": "", "exit_code": 0, "timed_out": False}
```

`run` blocks until the code ends, and answers in the shape the code executor's tools use. A
run that couldn't happen has `"status": "error"` and an `error_message`.

`run_in(tool_config)` answers where an agent's code runs. `installed()` says whether MATE has a
sandbox at all, which decides if an agent set to it gets its tools, and `available()` whether it
runs: a waiting container touches the file `alive`
in the volume every five seconds. A sandbox that was stopped, or scaled to 0, counts for three
minutes more; after that `run` answers at once that it isn't running.

1. Each idle container keeps a unix socket in the `sandbox` volume, which only MATE and the
   sandbox mount. MATE takes one by renaming it, so two runs never share a container.
2. MATE sends the files, the command and the time limit. The runner (`sandbox/runner.py`)
   puts the files in `/work`, beside an empty folder `out`, and starts the command there.
3. When the command ends or its time is up, the runner kills every other process in the
   container, what the code left in the background too, and answers with the output and the
   files in `/work/out`.
4. The container exits, and Docker starts it again with an empty `/work`.

`sandbox.run` gives those files as `"files"` (name: content), and as `"left_out"` the names of
what it didn't take: a folder, a link, a file that can't be read or one over the limits. A run
that failed or ran out of time returns its files too.

The tools don't call it themselves: `sandbox_files.run`
(`shared/utils/tools/sandbox_files.py`) does, for both runtimes and for skills' scripts. It

- puts the conversation's artifacts that the call names in `/work`. A name with a slash, or `..`,
  is no file of the conversation: the local folder store would read it as a path;
- saves what comes back as artifacts, under names every store and link takes: letters without
  accents, digits, `.`, `_` and `-`. The same name again is a new version of the file;
- gives the model the names only, never the content.

With no free container, `run` waits up to 30 seconds and then answers that the sandbox is
busy. Docker delays the restart of a container that ran for less than ten seconds, so a
container stays until then: four of them take about 24 short runs a minute.
All agents share the containers, with no limit per person: somebody whose runs take the full two
minutes can keep every one of them busy. Runs wait on 32 threads of their own, so a busy
sandbox doesn't hold up conversations that don't use it.

`SANDBOX_REPLICAS` in Compose's environment (its `.env`, or the environment page of a platform such as
Dokploy) sets how many containers there are, 4 by default. One is enough for an installation where
agents rarely run code: runs then wait for each other, about six short ones a minute. Each may
take 1 GB of memory and one CPU while it runs. With 0 there is no sandbox.

## Limits

| | |
|---|---|
| Time | what `run` was given, at most 120 seconds |
| Memory | 512 MB of address space for a process, 1 GB for the container, files in `/work` included |
| Processes | 64 for the code, 128 for the container |
| Disk | 100 MB in `/work` and 64 MB in `/dev/shm`, both in memory and emptied with the container; the rest is read-only |
| Output | 50,000 characters each of stdout and stderr |
| Files sent along | 25 MB together |
| Files returned | 10 files, 20 MB together, directly in `/work/out` |

The container's limits are in `docker-compose.sandbox.yml`, which `docker-compose.yml` takes the
service from; the others are constants in
`sandbox/runner.py` and `shared/utils/sandbox.py`.

## What keeps the code in

- **No network:** `network_mode: none` leaves only `lo`.
- **No rights:** the code runs as a user with no capabilities, picked at random for each
  start of the container, and `no-new-privileges` keeps it from getting any. The runner is
  root with three capabilities: `SETUID` and `SETGID` to become that user, `KILL` to end it.
- **No way to the sockets:** the folder above them is root's alone, so the code can't pose as
  the sandbox to MATE.
- **Files as the code's user:** the runner writes the request's files, and reads those
  the code left, as that user, and follows no links.
- **Nothing is left:** one run per container.

All containers share the host's kernel, so a hole in it is a way out. gVisor puts a kernel of
its own in between.

### Reviewed for 2.7

Every line of [the design's table](https://github.com/antiv/mate/blob/main/documents/design/code-sandbox.md#what-it-stops-and-what-it-doesnt)
was tried from inside, on Docker 29 with `runc` and with gVisor:

| Tried | Result |
|---|---|
| The runner's environment, memory, open files and sockets; becoming root; stopping it | refused |
| Sockets to the network, to a virtual machine's host (`vsock`), raw packets | refused |
| A user namespace, `mount`, `ptrace`, `io_uring`, `bpf`, the kernel's keys, `/proc/sys` | refused, by Docker's seccomp profile and the missing rights |
| Leaving a file, a process, shared memory or a semaphore for the next run | gone |
| A link, a pipe or a device in place of `out`, and odd file names | the runner reads only what the code could, and the names are made safe before they are saved |
| A fork bomb, too much memory, millions of empty files | the run ends, sometimes with its container; the next run works |

The third line needs Docker's default seccomp profile: don't start the service with
`seccomp=unconfined` or `privileged`. `TestService` repeats most of this in CI, on `runc`.

What stays open is in the design: a hole in the host's kernel without gVisor, and a file or an
output that tells the agent to do something.

## With gVisor

On a Linux host, [install `runsc`](https://gvisor.dev/docs/user_guide/install/), register it
in `/etc/docker/daemon.json` with the option that lets MATE see the sockets, and restart
Docker:

```json
{"runtimes": {"runsc": {"path": "/usr/local/bin/runsc", "runtimeArgs": ["--host-uds=create"]}}}
```

Then add `runtime: runsc` to the service in `docker-compose.sandbox.yml`. Two things differ there: `/tmp` is writable
(and emptied with the container), and a fork bomb ends the whole container, so that run is
answered with "The sandbox stopped before it answered".

## Other packages

The code finds Python 3.12 with matplotlib, numpy, openpyxl, pandas, Pillow and pypdf, bash
and Debian's basic tools. It can't install anything. For another package, build an image on
top and use it for the service:

```dockerfile
FROM ghcr.io/antiv/mate-sandbox:2.7
RUN pip install --no-cache-dir scipy
```

What the model is told of the packages is in the docstrings of `_sandbox_tools` in
`shared/utils/tools/code_executor_tools.py`.

To change what everyone gets, edit `sandbox/requirements.txt` and recompile the lock with the
command it names.

## Without Compose

### MATE in a container of its own

MATE started with `docker run`, or by a platform that builds only the `Dockerfile`, finds a
sandbox at `/run/mate-sandbox`. `docker-compose.sandbox.yml` starts the sandbox alone, with its
sockets in a volume named `mate-sandbox`; both have to be on the same host.

```bash
docker compose -f docker-compose.sandbox.yml up -d --build
docker run -v mate-sandbox:/run/mate-sandbox ... ghcr.io/antiv/mate
```

The same in Dokploy, where MATE is an **Application**:

1. In MATE's project, create a **Compose** service of the type Docker Compose, not Stack, from
   the same repository and branch. Its compose path is `./docker-compose.sandbox.yml`.
2. For another number of containers than 4, put `SANDBOX_REPLICAS=2` in its environment.
   Deploy it.
3. In MATE's application, add a **Volume Mount** under **Advanced → Volumes**: the volume name
   `mate-sandbox`, the mount path `/run/mate-sandbox`. Deploy MATE again.
4. An agent's page no longer says that this installation has no sandbox. If it says that the
   sandbox isn't running, check that both services are on the same server and that the volume's
   name is the same.

Deploy both after an upgrade: the sandbox's image comes from the same version.

### MATE outside Docker

A MATE started with `python auth_server.py`, on macOS above all, can't reach the service's
sockets. With `MATE_SANDBOX=docker` it starts a container for each run instead, with
`docker run` and the same limits, and sends the request over stdin. Build the image once, and
again when `sandbox/` changes:

```bash
docker build -t mate-sandbox sandbox
MATE_SANDBOX=docker python auth_server.py
```

A run takes about half a second more than the code, and there is no limit on how many run at
once. In a container the setting gives no sandbox: MATE would need the Docker socket there, and
whoever holds that is root on the host.

## Tests

`shared/test/test_sandbox.py` checks MATE's side against a stand-in on every run. With
`MATE_SANDBOX_TESTS=1` it also starts the service from `docker-compose.yml` and tries, from
inside, what the code must not be able to do. CI does that in the `sandbox` job.

```bash
MATE_SANDBOX_TESTS=1 python -m unittest shared.test.test_sandbox -v
```

On macOS the part with the service can't run: a socket doesn't cross from Docker Desktop to the
Mac.
