"""Checks a release on a copy of production: `python -m scripts.release_check <dump>`.

See docs/dev/releases.md.
"""

import argparse
import os
import re
import sys
from typing import Dict, List

from .checks import Clients, Result, check_pages
from .mate import Mate, dashboard_pages, new_workdir, remove_workdir, server_env
from .own_agents import ROOT_AGENT, OwnAgents
from .postgres import Postgres

ENV_NAME = re.compile(r"^[A-Z][A-Z0-9_]*$")
AGENT_NAME = re.compile(r"^[A-Za-z0-9_-]+$")


def parse_args(argv: List[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="python -m scripts.release_check", description=(
        "Restores a production dump into a PostgreSQL container on 127.0.0.1, migrates it with "
        "the release's code, starts MATE on it and checks every dashboard page and the clients' "
        "paths. Removes the container and everything it wrote at the end."))
    parser.add_argument("dump", help="a custom-format dump (pg_dump -Fc) of production's database")
    parser.add_argument("--ref", default="HEAD", help="the commit, branch or tag to check (default: HEAD)")
    parser.add_argument("--model-key", action="append", default=[], metavar="NAME",
                        help="an environment variable to pass to the server, such as OPENROUTER_API_KEY; "
                             "repeat for several. Without one, no model is called")
    parser.add_argument("--agent", action="append", default=[], metavar="NAME",
                        help="an agent to call; repeat for several (default: every agent exposed as a model)")
    parser.add_argument("--widget-agent", default="", metavar="NAME",
                        help="the agent to chat with through the widget (default: the first with a widget key)")
    parser.add_argument("--model", default="", metavar="NAME",
                        help="the model of the check's own agents (default: that of the first agent exposed as a "
                             "model that has no endpoint of its own)")
    parser.add_argument("--image-model", default="", metavar="NAME",
                        help="also edit an image, with this model, such as gemini/gemini-3.1-flash-lite-image")
    parser.add_argument("--postgres-image", default="", help="default: postgres:<the dump's server version>")
    parser.add_argument("--restore-image", default="",
                        help="the image whose pg_restore reads the dump (default: postgres:<pg_dump's major version>)")
    parser.add_argument("--keep", action="store_true",
                        help="keep the folder with the release's files and the server's log (never the database)")
    return parser.parse_args(argv)


def model_keys(names: List[str]) -> Dict[str, str]:
    keys = {}
    for name in names:
        if not ENV_NAME.match(name):
            raise SystemExit(f"--model-key takes the name of an environment variable, not '{name[:12]}...'")
        if not os.environ.get(name):
            raise SystemExit(f"--model-key {name}: it isn't set in this shell")
        keys[name] = os.environ[name]
    return keys


def report(results: List[Result]) -> bool:
    for r in results:
        mark = {True: "ok  ", False: "FAIL", None: "skip"}[r.ok]
        print(f"  {mark} {r.name}" + (f": {r.detail}" if r.detail else ""))
    failed = [r for r in results if r.ok is False]
    skipped = [r for r in results if r.ok is None]
    print(f"\n{len(results) - len(failed) - len(skipped)} passed, {len(failed)} failed, {len(skipped)} skipped")
    return not failed


def main(argv: List[str]) -> int:
    args = parse_args(argv)
    sys.stdout.reconfigure(line_buffering=True)  # each step as it starts, also into a file
    keys = model_keys(args.model_key)
    db = Postgres(args.dump, args.postgres_image, args.restore_image)
    workdir = new_workdir()
    mate = Mate(args.ref, workdir)
    own = None
    try:
        commit = mate.unpack()
        print(f"Checking {args.ref} ({commit[:10]}) on {os.path.basename(args.dump)}, PostgreSQL {db.server_version}")
        print(f"- starting {db.image} on 127.0.0.1:{db.port}")
        db.start()
        print(f"- restoring the dump with {db.restore_image}'s pg_restore")
        skipped = db.restore()
        if skipped:
            print(f"  pg_restore skipped {len(skipped)} statements, such as: {skipped[0][:200]}")
        env = server_env(db.env(), keys, username=mate.username, password=mate.password,
                         adk_port=mate.adk_port, url=mate.url)
        before = db.migrations()
        print(f"- migrating from {before[-1] if before else 'nothing'}")
        took = mate.migrate(env)
        added = [v for v in db.migrations() if v not in before]
        print(f"  {', '.join(added) if added else 'no migration'} in {took:.1f}s")
        for label, count in db.disable():
            print(f"  turned off {count} {label}")
        # Asked before the check's own agents are there: an agent of production's an app key must not reach
        exposed = db.scalar("SELECT name FROM agents_config WHERE expose_as_model AND NOT disabled ORDER BY id LIMIT 1")
        if keys:
            model = args.model or db.scalar(
                "SELECT model_name FROM agents_config WHERE expose_as_model AND NOT disabled AND model_name <> '' "
                "AND model_base_url IS NULL AND model_api_key IS NULL ORDER BY id LIMIT 1")
            if not model:
                raise RuntimeError("No agent exposed as a model to take a model from; name one with --model")
            print(f"- adding the check's own agents, on {model}")
            own = OwnAgents(db.scalar, model, args.image_model)
            own.service.start()
            own.add()
            print("- building the sandbox")
            mate.build_sandbox()
            env["MATE_SANDBOX"] = "docker"  # this MATE runs outside Docker
        print(f"- starting MATE on {mate.url}")
        mate.start(env)

        def project_of(agent: str) -> int:
            if not AGENT_NAME.match(agent):
                raise ValueError(f"not an agent name: {agent!r}")
            return int(db.scalar(f"SELECT project_id FROM agents_config WHERE name = '{agent}'"))

        print("- the clients' paths" + ("" if keys else " (no model key: nothing is sent to a model)"))
        # The widget is checked on an agent that has a key in production: another may refuse its visitors
        widget_agent = args.widget_agent or db.scalar("SELECT agent_name FROM widget_api_keys WHERE is_active ORDER BY id LIMIT 1")
        clients = Clients(mate.url, mate.username, mate.password, project_of).check(
            args.agent, spend=bool(keys), widget_agent=widget_agent, own_agent=ROOT_AGENT)
        if own:
            print("- the check's own agents")
            clients += own.check(mate.url, mate.username, mate.password, "ADK", exposed)
        if not keys:
            clients.append(Result("tools, a hand-off, code in the sandbox, a person's account, an app key and LangGraph",
                                  None, "no model key given (--model-key)"))
        elif not args.image_model:
            clients.append(Result("image editing", None, "no image model given (--image-model)"))
        agent = args.agent[0] if args.agent else db.scalar("SELECT name FROM agents_config ORDER BY id LIMIT 1")
        print("- every dashboard page, signed in")
        pages = check_pages(mate.url, mate.username, mate.password, dashboard_pages(mate.tree), agent)
        if own:
            print("- the check's own agents on LangGraph")
            mate.restart_on_langgraph(env)
            clients += own.check(mate.url, mate.username, mate.password, "LangGraph", exposed)
            clients.append(own.revoke())
        print()
        passed = report(clients + pages)
        if not passed and args.keep:
            print(f"The server's log: {mate.log}")
        return 0 if passed else 1
    except Exception as e:
        print(f"\nFAILED: {e}", file=sys.stderr)
        tail = mate.tail()
        if tail:
            print("\nThe end of the server's log:\n" + tail, file=sys.stderr)
        return 1
    finally:
        mate.stop()
        if own:
            own.service.stop()
        db.remove()
        if args.keep:
            print(f"Kept: {workdir}")
        else:
            remove_workdir(workdir)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
