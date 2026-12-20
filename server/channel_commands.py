"""
/memories and /forget from a channel (#587, 0.6): the person sees and deletes what the
agent they talk to keeps about them, its long-term memories and their profile facts,
without an app or an administrator.

- `/memories`: lists them, each with its id.
- `/forget <id>`: deletes one. `/forget all`: deletes every one. `/forget` alone says how.

The channel finds the person as its runs do (the widget by the visitor id, Slack by the
Slack user) and answers with the text this returns, without running the agent. The work
is the person's own routes' (server/memory_routes.py, own_memories and forget_own), so a
deletion has the same audit entry. See docs/dev/memory-per-person.md.
"""

import re
from typing import Any, Optional

COMMANDS = ("/memories", "/forget")
_COMMAND = re.compile(r"^\s*(/memories|/forget)(?:\s+(\S+))?\s*$", re.I)

NOBODY = "I keep nothing about you: this conversation doesn't know who you are."
NONE_KEPT = "I keep nothing about you."
FORGET_HOW = "Send /forget followed by a number from /memories to delete one, or /forget all to delete everything."


def parse(text: Any) -> Optional[tuple]:
    """(command, argument or None) when the whole message is a command, else None."""
    if not isinstance(text, str):
        return None
    match = _COMMAND.match(text)
    if not match:
        return None
    return match.group(1).lower(), match.group(2)


def answer(command: tuple, workspace_id: Optional[int], agent_name: str, person: Optional[str],
           actor: str, request: Any = None) -> str:
    """The reply to a parsed command for the person and the agent, in its workspace.
    person None: a conversation without a known person. Blocking."""
    from server.memory_routes import forget_own, own_memories

    name, argument = command
    if not person or workspace_id is None:
        return NOBODY
    if name == "/memories":
        kept = own_memories(workspace_id, person, agent_name)
        if not kept:
            return NONE_KEPT
        lines = ["What I keep about you (send /forget and a number to delete one):"]
        for item in kept:
            mark = " (profile)" if item.get("kind") == "profile" else ""
            lines.append(f"{item['id']}. {' '.join(str(item['content']).split())}{mark}")
        return "\n".join(lines)
    if argument is None:
        return FORGET_HOW
    if argument.lower() == "all":
        deleted = forget_own(actor, workspace_id, person, request, agent_name)
        return f"Deleted {deleted} {'thing' if deleted == 1 else 'things'} I kept about you." if deleted \
            else NONE_KEPT
    if not argument.isdigit():
        return FORGET_HOW
    if forget_own(actor, workspace_id, person, request, agent_name, int(argument)):
        return f"Deleted {argument}."
    return f"I keep nothing numbered {argument} about you. Send /memories to see the numbers."
