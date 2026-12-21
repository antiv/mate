"""
The seed of a client's contract test: one agent on the scripted model.

    python -m shared.contract_test.seed --model-url http://127.0.0.1:9000/v1

Run it before the server starts, which builds its agents then. It migrates the
database and makes (or makes again) the root agent contract_bot in the default
project:

- its model is the scripted one (shared/contract_test/fake_model.py) at --model-url;
- it takes client tools ("client_tools": true);
- a call to the client tool write_file with path "secret.txt" asks first, an
  approval card answered in the chat, and one with path "/etc/passwd" is refused.

The person is the server's administrator, AUTH_USERNAME and AUTH_PASSWORD, who signs
an app in through /auth/app/authorize as any person does. Never on a server people use:
the agent answers from a script.
"""

import argparse
import json

AGENT = "contract_bot"
TOOL_CONFIG = {
    "client_tools": True,
    "require_confirmation": {"rules": {"write_file": [
        {"when": "path == 'secret.txt'", "then": "ask"},
        {"when": "path == '/etc/passwd'", "then": "refuse", "reason": "Not that file"}]}},
}


def seed(model_url: str) -> None:
    from shared.utils.database_client import get_database_client
    from shared.utils.models import AgentConfig
    session = get_database_client().get_session()
    if session is None:
        raise SystemExit("The database is not available")
    try:
        values = dict(type="llm", model_name="openai/contract-fake", model_base_url=model_url,
                      model_api_key="contract-test", description="The contract test's agent",
                      instruction="Answer the person.", tool_config=json.dumps(TOOL_CONFIG),
                      parent_agents=None, disabled=False, project_id=1)
        row = session.query(AgentConfig).filter(AgentConfig.name == AGENT).first()
        if row is None:
            session.add(AgentConfig(name=AGENT, **values))
        else:
            for key, value in values.items():
                setattr(row, key, value)
        session.commit()
    finally:
        session.close()
    print(f"Seeded {AGENT} on {model_url}", flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description="Seed a client's contract test")
    parser.add_argument("--model-url", default="http://127.0.0.1:9000/v1",
                        help="the scripted model's OpenAI-compatible address")
    seed(parser.parse_args().model_url)


if __name__ == "__main__":
    main()
