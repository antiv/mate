"""
Server Control Service
Manages ADK server lifecycle (start, stop, restart, status)
"""

import os
import subprocess
import sys
import time
import httpx
from typing import Dict, Any, Optional

from .settings import url_for_log


class ServerControlService:
    """Service for controlling ADK server."""
    
    def __init__(self, adk_host: str = None, adk_port: int = None, session_service_uri: str = None):
        """
        Initialize server control service.
        
        Args:
            adk_host: ADK server host (defaults to environment config)
            adk_port: ADK server port (defaults to environment config)
            session_service_uri: Session service URI (defaults to environment config)
        """
        # Import here to avoid circular imports
        from shared.utils.utils import get_adk_config
        
        adk_config = get_adk_config()
        self.adk_host = adk_host or adk_config["adk_host"]
        self.adk_port = adk_port or adk_config["adk_port"]
        self.session_service_uri = session_service_uri or adk_config["session_service_uri"]
        
        # Get project root (2 levels up from this file: shared/utils/server_control_service.py -> project_root)
        from pathlib import Path
        self.project_root = Path(__file__).parent.parent.parent
    
    def _get_framework(self) -> str:
        """The configured agent runtime framework: 'adk' or 'langgraph'."""
        return os.getenv("AGENT_FRAMEWORK", "adk").lower()

    def _get_framework_label(self) -> str:
        """Human-readable framework name for UI labels and messages."""
        return "LangGraph" if self._get_framework() == "langgraph" else "ADK"

    def get_adk_status(self) -> Dict[str, Any]:
        """Check if the agent server is running."""
        framework = self._get_framework()
        label = self._get_framework_label()
        base = {"framework": framework, "framework_label": label}
        try:
            with httpx.Client(timeout=5.0) as client:
                # Use the /list-apps endpoint to check if the agent server is running
                response = client.get(f"http://{self.adk_host}:{self.adk_port}/list-apps")

                if response.status_code == 200:
                    # Try to get some info about the response
                    try:
                        data = response.json()
                        app_count = len(data) if isinstance(data, list) else "unknown"
                        return {**base, "status": "running", "message": f"{label} server responding ({app_count} apps)"}
                    except:
                        return {**base, "status": "running", "message": f"{label} server is responding"}
                else:
                    return {**base, "status": "stopped", "message": f"{label} server responded with status {response.status_code}"}

        except Exception as e:
            return {**base, "status": "stopped", "message": f"{label} server not responding: {str(e)}"}
    
    def _initialize_agent_folders(self):
        """Create agent folders for all top-level agents (without parent agents) from template."""
        from shared.utils.agent_folder import copy_template_agent
        
        try:
            from shared.utils.database_client import get_database_client
            from shared.utils.models import AgentConfig
            from shared.utils.platform_only import is_agent_name
            
            db_client = get_database_client()
            if not db_client:
                print("⚠️  Cannot initialize agent folders: Database not available")
                return
            
            session = db_client.get_session()
            if not session:
                print("⚠️  Cannot initialize agent folders: Database session failed")
                return
            
            try:
                # Define paths
                template_path = self.project_root / "shared" / "template_agent"
                agents_dir = self.project_root / "agents"
                
                # Check if template exists
                if not template_path.exists():
                    print(f"⚠️  Template agent not found at {template_path}, skipping folder initialization")
                    return
                
                # Query all agents without parent agents (top-level agents) that are NOT hardcoded
                top_level_agents = session.query(AgentConfig).filter(
                    (AgentConfig.parent_agents == None) | (AgentConfig.parent_agents == '[]'),
                    AgentConfig.hardcoded == False
                ).all()
                
                if not top_level_agents:
                    print("ℹ️  No non-hardcoded top-level agents found in database")
                    return
                
                print(f"🔍 Found {len(top_level_agents)} non-hardcoded top-level agent(s) in database")
                
                # Create agents directory if it doesn't exist
                agents_dir.mkdir(parents=True, exist_ok=True)
                
                created_count = 0
                skipped_count = 0
                
                for agent in top_level_agents:
                    agent_name = agent.name
                    # A name ADK refuses could be a path out of agents/ ('..', '/srv')
                    if not is_agent_name(agent_name):
                        print(f"   ⚠️  Skipping agent folder for '{agent_name}': not a valid agent name")
                        skipped_count += 1
                        continue
                    dest_path = agents_dir / agent_name
                    
                    # Check if folder already exists
                    if dest_path.exists():
                        print(f"   ✓ Agent folder '{agent_name}' already exists, skipping")
                        skipped_count += 1
                        continue
                    
                    # Copy template folder
                    try:
                        copy_template_agent(template_path, dest_path)
                        print(f"   ✅ Created agent folder '{agent_name}' from template")
                        created_count += 1
                    except Exception as e:
                        print(f"   ⚠️  Failed to create folder for '{agent_name}': {e}")
                
                if created_count > 0 or skipped_count > 0:
                    print(f"✅ Agent folders initialized: {created_count} created, {skipped_count} already existed")
                
            except Exception as e:
                print(f"⚠️  Error querying agents: {e}")
            finally:
                session.close()
                
        except Exception as e:
            print(f"⚠️  Agent folder initialization error: {e}")
    
    def start_adk_server(self) -> Dict[str, Any]:
        """Start the agent server (ADK or LangGraph, per AGENT_FRAMEWORK)."""
        label = self._get_framework_label()
        try:
            if self.get_adk_status()["status"] == "running":
                return {"success": False, "message": f"{label} server is already running"}
            
            # Initialize agent folders before starting server
            self._initialize_agent_folders()
            
            # Set PYTHONPATH to include the parent directory so agents can find shared modules
            env = os.environ.copy()
            env['PYTHONPATH'] = os.pathsep.join([
                os.path.join(self.project_root, "agents"),  # agents directory
                str(self.project_root)  # Project root (where shared/ is located)
            ])
            
            # Set PORT for adk_main.py to read from environment
            env['PORT'] = str(self.adk_port)
            
            # Pick the runtime script: adk_main.py (default) or langgraph_main.py
            framework = os.getenv("AGENT_FRAMEWORK", "adk").lower()
            script_name = "langgraph_main.py" if framework == "langgraph" else "adk_main.py"
            adk_script_path = os.path.join(self.project_root, script_name)
            print(f"🚀 Starting agent server ({framework}) from project root: {self.project_root}")
            print(f"🚀 Script path: {adk_script_path}")
            print(f"🚀 ADK host: {self.adk_host}, port: {self.adk_port}")
            print(f"🚀 Session DB URL: {url_for_log(self.session_service_uri)}")
            
            # Start from project root so load_dotenv() in adk_main.py finds .env.
            # sys.executable, not "python": the child must run under the interpreter (and virtualenv)
            # that is running this server, whatever happens to be first on PATH.
            cmd = [sys.executable, adk_script_path, "--host", self.adk_host, "--session-db-url", self.session_service_uri, "--a2a"]
            # Don't capture output so it appears in Docker logs
            # Set cwd to project_root so adk_main.py can find .env file
            adk_process = subprocess.Popen(cmd, env=env, cwd=str(self.project_root))
            
            # Check if process started successfully (not terminated immediately)
            time.sleep(1)
            if adk_process.poll() is not None:
                print(f"⚠️  {label} server process terminated immediately (exit code: {adk_process.returncode})")
                print(f"⚠️  Check logs above for error details")
                return {"success": False, "message": f"{label} server process terminated immediately (exit code: {adk_process.returncode})"}

            print(f"✅ {label} server process started (PID: {adk_process.pid})")

            # Give it more time to start up and check multiple times
            for attempt in range(10):  # Try for up to 10 seconds
                time.sleep(1)
                status = self.get_adk_status()
                if status["status"] == "running":
                    print(f"✅ {label} server is responding")
                    return {"success": True, "message": f"{label} server started successfully"}

            # If we get here, server started but isn't responding yet
            print(f"⚠️  {label} server started but not responding yet")
            return {"success": True, "message": f"{label} server started (may still be initializing)"}

        except Exception as e:
            print(f"⚠️  Error starting {label} server: {str(e)}")
            import traceback
            traceback.print_exc()
            return {"success": False, "message": f"Error starting {label} server: {str(e)}"}
    
    def _is_own_agent_server(self, proc: Any) -> bool:
        """Whether a psutil process is this installation's agent server: it runs adk_main.py
        or langgraph_main.py of this project root, on this port. Another installation's
        must be left running, as must any process that only has the name on its command line.
        """
        import psutil

        cmdline = proc.info.get('cmdline') or []
        if not cmdline or not os.path.basename(cmdline[0]).lower().startswith("python"):
            return False
        script = next((arg for arg in cmdline[1:] if not arg.startswith("-")), "")
        if os.path.basename(script) not in ("adk_main.py", "langgraph_main.py"):
            return False
        if not os.path.isabs(script):  # started by hand
            script = os.path.join(proc.cwd(), script)
        if os.path.dirname(os.path.realpath(script)) != os.path.realpath(self.project_root):
            return False
        try:
            port = proc.environ().get("PORT")
        except (psutil.AccessDenied, OSError):
            return True
        return port is None or port == str(self.adk_port)

    def stop_adk_server(self) -> Dict[str, Any]:
        """Stop the agent server (ADK or LangGraph)."""
        label = self._get_framework_label()
        try:
            import psutil
            import signal
            
            # Find and terminate this installation's agent server
            try:
                killed_count = 0
                for proc in psutil.process_iter(['pid', 'name', 'cmdline']):
                    try:
                        if self._is_own_agent_server(proc):
                            proc.send_signal(signal.SIGTERM)
                            killed_count += 1
                    except (psutil.NoSuchProcess, psutil.AccessDenied):
                        continue
                
                if killed_count > 0:
                    # Give processes time to terminate
                    time.sleep(2)
                    
                    # Check if it's actually stopped
                    status = self.get_adk_status()
                    if status["status"] == "stopped":
                        return {"success": True, "message": f"{label} server stopped successfully ({killed_count} process(es) terminated)"}
                    else:
                        return {"success": False, "message": f"{label} server may still be running"}
                else:
                    return {"success": False, "message": f"No {label} server processes found to stop"}

            except Exception as e:
                return {"success": False, "message": f"Error stopping {label} server: {str(e)}"}

        except Exception as e:
            return {"success": False, "message": f"Error stopping {label} server: {str(e)}"}
    
    def restart_adk_server(self) -> Dict[str, Any]:
        """Restart ADK server."""
        stop_result = self.stop_adk_server()
        if stop_result["success"] or "not running" in stop_result["message"]:
            time.sleep(1)  # Brief pause between stop and start
            return self.start_adk_server()
        else:
            return stop_result

