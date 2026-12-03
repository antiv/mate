"""Starts the auth server as `python auth_server.py` does, on 127.0.0.1 and the given port:
`python launch.py <port>`, run in the tree to check.

auth_server.py listens on 0.0.0.0:8000. Running its own entry point keeps what it does
before it serves (the member sync, encrypting stored secrets, starting the agent server).
"""

import os
import runpy
import sys


def main() -> None:
    port = int(sys.argv[1])
    root = os.getcwd()
    sys.path[0] = root  # the tree's modules, not this directory's
    import uvicorn
    serve = uvicorn.run

    def on_loopback(app, **kwargs):
        kwargs.update(host="127.0.0.1", port=port)
        serve(app, **kwargs)

    uvicorn.run = on_loopback
    runpy.run_path(os.path.join(root, "auth_server.py"), run_name="__main__")


if __name__ == "__main__":
    main()
