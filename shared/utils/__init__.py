"""
Utils module for MATE (Multi-Agent Tree Engine).

Importing it connects to nothing: the agent manager, and with it the database client
that applies migrations, is made by get_agent_manager() when it is first used, so
`python shared/migrate.py status` only reads.
"""

from .utils import create_model, MODEL
from .agent_manager import get_agent_manager

__all__ = ['create_model', 'MODEL', 'get_agent_manager']
