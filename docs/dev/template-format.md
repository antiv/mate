---
title: "Template format"
summary: The JSON format of an agent template, name substitution on import, and remote template sources.
audience: dev
order: 110
covers:
  - shared/utils/template_service.py
  - shared/utils/dashboard/dashboard_server.py
---

# Template Library

Pre-built agent configurations for MATE. One-click import creates a project, agents, and memory blocks.

## Overview

Templates are stored as JSON files in `templates/agent_templates/`. The dashboard gallery at `/dashboard/templates` lists them with search and category filters. Import creates a new project and agent hierarchy with unique names (prefix derived from project name).

## Template JSON Schema

```json
{
  "template_meta": {
    "id": "unique-id",
    "name": "Display Name",
    "description": "Short description for the gallery",
    "category": "support|research|code|content|demo",
    "version": "1.0",
    "compatibility_tags": ["mcp", "memory_blocks"],
    "root_agent": "agent_name",
    "agent_prefix": "prefix"
  },
  "project": {
    "name": "Default Project Name",
    "description": "Project description"
  },
  "agents": [
    {
      "name": "prefix_root",
      "type": "llm",
      "model_name": "openrouter/deepseek/deepseek-chat-v3.1",
      "description": "...",
      "instruction": "...",
      "parent_agents": [],
      "allowed_for_roles": "[\"admin\", \"user\"]",
      "tool_config": "{\"memory_blocks\": true}",
      "mcp_servers_config": null,
      "disabled": false,
      "hardcoded": false
    }
  ],
  "memory_blocks": [
    {
      "label": "system_instruction_prefix_root",
      "value": "...",
      "description": "..."
    }
  ],
  "skills": [
    {
      "name": "support-replies",
      "skill_md": "---\nname: support-replies\ndescription: ...\n---\n...",
      "files": {"references/tone.md": "..."}
    }
  ],
  "knowledge_sources": [
    {
      "id": 7,
      "kind": "site",
      "name": "Help center",
      "config": {"url": "https://help.example.com/", "max_pages": 200},
      "schedule": "0 4 * * *",
      "embedding_model": null
    }
  ],
  "integrations": [
    {
      "platform": "whatsapp",
      "agent_name": "support_root",
      "label": "Support number",
      "config": {"phone_number_id": "1055"}
    }
  ]
}
```

### Fields

- **template_meta.id**: Unique identifier (used in URLs and import). Must match filename without `.json`.
- **template_meta.agent_prefix**: String replaced with slug(project_name) in agent names and memory block labels/values. Prevents name collisions when importing the same template multiple times.
- **agents**: Same structure as `agents_config` table. `parent_agents` references agent names (will be substituted on import).
- **agents[].tool_config.conversations.retention_days**: how many days the agent's conversations are kept, or `"keep"`. A time that is shorter than the workspace's default deletes nothing until someone confirms it on the agent's page.
- **memory_blocks**: `label`, `value`, `description`. Labels and values are substituted for agent name references.
- **skills** (optional): the [skills](../user/skills.md) the agents' `tool_config` names, each whole: its `SKILL.md` and its files by path. Names are not substituted. Importing or syncing the template adds those the workspace lacks; one it has, by name, stays (`skills.carry`).
- **knowledge_sources** (optional): the settings of the [knowledge sources](../user/knowledge.md) the agents search, never a key or a document. `id` is what the agents' `tool_config` `knowledge.source_ids` name in the file. Importing or syncing the template makes those the project lacks, by `kind` and `name`, and gives the agents the project's ids (`knowledge_carry.make_sources`). A `{{KEY}}` placeholder in `config` is filled like any other string, so the wizard can give a site's address.
- **integrations** (optional): the agents' [channel integrations](../user/integrations.md), never a token, secret or the bot they named: `platform`, `agent_name` (substituted on import), `label` and the `config` that is no secret (`integration_carry.CARRIED_CONFIG`). Importing the template makes them switched off, waiting for their tokens (`integration_carry.make`); a token in the file is ignored. Syncing a template doesn't add them.

## Name Substitution

On import, agent names are made unique by replacing `agent_prefix` with the slugified project name:

- `agent_prefix: "support"` -> `support_root` becomes `customer_support_root` when project is "Customer Support"
- `agent_prefix: "chess_"` -> `chess_mate_root` becomes `my_chess_mate_root` when project is "My Chess"

Substitution is applied to: agent names, `parent_agents`, agent instructions, memory block labels, and memory block values.

Import also records template provenance (`template_id`, `template_version`, `template_prefix`) on the created project record in the database for later sync and upgrades.

## API Endpoints

- `GET /dashboard/api/templates?category=&search=` - List templates (supports `category` and `search` filters)
- `GET /dashboard/api/templates/{id}` - Get full template JSON by template ID
- `DELETE /dashboard/api/templates/{id}` - Delete a template JSON file from `templates/agent_templates/`
- `POST /dashboard/api/templates/import` - One-click import. Body: `{"template_id": "...", "project_name?": "..."}`
- `POST /dashboard/api/templates/create-from-agents` - Create template from existing agents. Body: `{"project_id": 1, "root_agent": "...", "template_id": "...", "template_name?": "...", "description?": "...", "category?": "..."}`
- `GET /dashboard/api/templates/sync-status/{project_id}` - Check differences between a project and its source template (returns agents to add, agents to update, memory blocks to add, and memory blocks to update)
- `POST /dashboard/api/templates/sync` - Sync project with its source template. Body: `{"project_id": 1}`

## Creating a Template from Existing Agents

From the Agents page: select a project, filter by root agent (hierarchy), then click **Save as Template**. Fill in template ID, name, description, and category. The template is saved to `templates/agent_templates/{id}.json` and appears in the gallery.

## Adding a Template via GitHub PR

1. Create a new JSON file in `templates/agent_templates/` (e.g. `my-template.json`)
2. Follow the schema above. Use a unique `id` and consistent `agent_prefix`
3. Submit a PR. No migration or code changes needed.

## Remote Templates (Optional)

Set `TEMPLATES_REMOTE_URL` to a URL that returns a JSON array of template objects. Remote templates are merged with local ones; local templates with the same `id` take precedence.

## Built-in templates

The Template Library page lists what is installed. The files are in `templates/agent_templates/`.
