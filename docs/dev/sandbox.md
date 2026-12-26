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
  - docker-compose.yml
---

# The sandbox

`docker compose up` starts a second service beside MATE, `sandbox`: containers for code that
a model wrote, without MATE's environment, files, database or any network.

**Nothing uses it yet.** The [code executor](code-executor.md) and
[skills' scripts](skills.md#scripts) still run on the server. They move to the sandbox in the
next step of the 2.7 plan. Why it is built this way is in
[the design](https://github.com/antiv/mate/blob/main/documents/design/code-sandbox.md).

## A run

```python
from shared.utils import sandbox

sandbox.run({"script.py": b"print(2 + 2)"}, ["python", "script.py"], timeout=30)
# {"status": "success", "stdout": "4\n", "stderr": "", "exit_code": 0, "timed_out": False}
```

`run` blocks until the code ends, and answers in the shape the code executor's tools use. A
run that couldn't happen has `"status": "error"` and an `error_message`. `available()` says
whether the installation has a sandbox that runs: a waiting container touches the file `alive`
in the volume every five seconds. A sandbox that was stopped, or scaled to 0, counts for three
minutes more; after that `run` answers at once that it isn't running.

1. Each idle container keeps a unix socket in the `sandbox` volume, which only MATE and the
   sandbox mount. MATE takes one by renaming it, so two runs never share a container.
2. MATE sends the files, the command and the time limit. The runner (`sandbox/runner.py`)
   puts the files in `/work` and starts the command there.
3. When the command ends or its time is up, the runner kills every other process in the
   container, what the code left in the background too, and answers.
4. The container exits, and Docker starts it again with an empty `/work`.

With no free container, `run` waits up to 30 seconds and then answers that the sandbox is
busy. Docker delays the restart of a container that ran for less than ten seconds, so a
container stays until then: four of them take about 24 short runs a minute.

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
| Disk | 100 MB in `/work`; the rest of the file system is read-only |
| Output | 50,000 characters each of stdout and stderr |
| Files sent along | 25 MB together |

The container's limits are in `docker-compose.yml`; the others are constants in
`sandbox/runner.py` and `shared/utils/sandbox.py`.

## What keeps the code in

- **No network:** `network_mode: none` leaves only `lo`.
- **No rights:** the code runs as a user with no capabilities, picked at random for each
  start of the container, and `no-new-privileges` keeps it from getting any. The runner is
  root with three capabilities: `SETUID` and `SETGID` to become that user, `KILL` to end it.
- **No way to the sockets:** the folder above them is root's alone, so the code can't pose as
  the sandbox to MATE.
- **Files as the code's user:** the runner writes the request's files as that user.
- **Nothing is left:** one run per container.

All containers share the host's kernel, so a hole in it is a way out. gVisor puts a kernel of
its own in between.

## With gVisor

On a Linux host, [install `runsc`](https://gvisor.dev/docs/user_guide/install/), register it
in `/etc/docker/daemon.json` with the option that lets MATE see the sockets, and restart
Docker:

```json
{"runtimes": {"runsc": {"path": "/usr/local/bin/runsc", "runtimeArgs": ["--host-uds=create"]}}}
```

Then add `runtime: runsc` to the `sandbox` service. Two things differ there: `/tmp` is writable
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

To change what everyone gets, edit `sandbox/requirements.txt` and recompile the lock with the
command it names.

## Without Compose

MATE started with `docker run` or `python auth_server.py` has no sandbox: `available()` is
false.

## Tests

`shared/test/test_sandbox.py` checks MATE's side against a stand-in on every run. With
`MATE_SANDBOX_TESTS=1` it also starts the service from `docker-compose.yml` and tries, from
inside, what the code must not be able to do. CI does that in the `sandbox` job.

```bash
MATE_SANDBOX_TESTS=1 python -m unittest shared.test.test_sandbox -v
```

On macOS that part can't run: a socket doesn't cross from Docker Desktop to the Mac.
