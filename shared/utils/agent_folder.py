"""
The folder agents/<name>/ through which the agent server loads a root agent.

ADK finds an app as a folder under agents/. A root agent configured in the
database gets one: a copy of shared/template_agent, whose agent.py builds the
agent from the database by the folder's name.
"""

import shutil
from pathlib import Path

# A working copy's shared/template_agent/.env (gitignored) holds keys. The agent
# server reads each agent folder's .env into its own environment, so a copy per
# agent would spread the keys and could set ones the server's .env leaves unset.
_NOT_COPIED = shutil.ignore_patterns(".env", ".env.*")


def copy_template_agent(template_path: Path, dest_path: Path) -> None:
    """Copy shared/template_agent to dest_path, without its .env files."""
    shutil.copytree(template_path, dest_path, ignore=_NOT_COPIED)
