---
title: "Instructions loaded from memory blocks"
summary: Keep an agent's instruction short and load the detailed rules from memory blocks at run time.
audience: user
order: 45
covers:
  - shared/utils/tools/memory_blocks_tools.py
  - shared/utils/memory_blocks_service.py
---

# Dynamic System Instructions via Memory Blocks

This guide explains how to keep your **Main Agent's** hardcoded system instructions minimal by dynamically loading detailed instructions (routing, formatting, policies) from **memory blocks**. Memory blocks are stored in your project's database when you enable the **Memory Blocks** tool for an agent.

## The "Bootstrap" Pattern

Instead of hardcoding 500 lines of instructions, you give the agent just enough intelligence to "bootstrap" itself by reading its own memory.

### 1. Minimal System Instruction

Replace your large system prompt with this small "Bootstrap Instruction":

```text
IDENTITY:
You are the Chess Team Captain (Root Agent).
Your goal is to analyze chess-related requests and delegate to the right specialist.

BOOTSTRAP PROTOCOL (REQUIRED):
At the start of every session, or when you are unsure how to proceed:
1.  **Search Memory**: 
    - Call `list_shared_blocks(label_search="system_instruction_shared_")` (for common rules).
    - Call `list_shared_blocks(label_search="system_instruction_<YOUR_ROLE>_")` (e.g., `system_instruction_chess_mate_root_`).
    - Call `list_shared_blocks(label="human_current_user")`.
2.  **Load Instructions**: Read the content of every block you find.
3.  **Execute**: Treat the content of these blocks as your core system instructions.

LAZY LOADING PROTOCOL:
- IF the user asks for "visualization", "frontend data", or "smart object":
- THEN call `list_shared_blocks(label="smart_object_output_format_json")`.
- AND use that schema to format your response.
- IF you need information but do NOT know the exact block label:
- THEN call `search_shared_blocks(query="<what you are looking for>")` (semantic search by meaning).
- AND call `get_shared_block(block_id="<label>")` to read the full content of a relevant result.

MEMORY UPDATE PROTOCOL:
1.  **User Memory (`human_current_user`)**:
    - If you learn new facts about the user (preferences, name, goals), AUTOMATICALLY update this block using `modify_shared_block`.
    - DO NOT ask for confirmation. Just do it.
2.  **System Instructions (`system_instruction_*`)**:
    - If you believe a system rule needs changing (e.g., a new routing rule), PROPOSE the change to the user.
    - ONLY update if the user explicitly confirms.
```

What the tool calls above do:

- `label_search` matches every block whose label **contains** the text, not only
  those that start with it, so pick prefixes that don't occur inside other labels.
- In `label` and `label_search`, `current_user` and `{user_id}` are replaced with
  the id of the person chatting: `human_current_user` reads that person's own block,
  for example `human_alice`.
- Reading (`list_shared_blocks`, `search_shared_blocks`, `get_shared_block`) works for
  everyone. Creating, changing and deleting blocks (`create_shared_block`,
  `modify_shared_block`, `delete_shared_block`) works only when the person chatting is
  an admin; for anyone else the tool answers "Permission denied. Only admin users can
  modify memory blocks." The memory update protocol above therefore updates
  `human_current_user` only in an admin's conversations. To let agents keep notes on
  any user, use the user's profile instead ([Memory blocks](memory-blocks.md)).

### 2. Creating Instruction Blocks (Namespace Strategy)

Use a **Namespace Strategy** to separate shared instructions from agent-specific ones.

**Naming Convention**:
- `system_instruction_shared_<name>`: Loaded by ALL agents.
- `system_instruction_<role>_<name>`: Loaded ONLY by agents with that role.

**Example Block 1: Root Agent Routing Rules (Role-Specific)**
- **Label**: `system_instruction_chess_mate_root_routing`
- **Value**:
  ```text
  ROUTING PROTOCOL (CHESS TEAM DELEGATION):

  1.  **Chess Opening Book Agent**:
      -   **Triggers**: Opening theory, named openings (e.g., "Sicilian Defense", "Ruy Lopez"), opening move sequences, "what opening is this?".
      -   **Handoff Message**: "I'll have our Opening Book specialist explain this."

  2.  **Chess Engine Analyst Agent**:
      -   **Triggers**: Board position evaluation, best move calculation, specific FEN/PGN analysis, "what's the best move here?".
      -   **Note**: This agent has access to engine tools. Route calculation-heavy requests here.
      -   **Handoff Message**: "Let me have our Engine Analyst calculate the best continuation."

  3.  **Chess Historian Agent**:
      -   **Triggers**: Historical games, player biographies, tournament results, "Fischer vs Spassky", "who won the 1972 World Championship?".
      -   **Handoff Message**: "Our Chess Historian will dig into the archives for that."
  ```

**Example Block 2: Output Format (Shared)**
- **Label**: `system_instruction_shared_output`
- **Value**:
  ```text
  OUTPUT GUIDELINES:
  - Be clear, precise, and instructive.
  - Use Markdown for clarity.
  - Focus on "Who should handle this?" rather than doing low-level work yourself.
  ```

**Example Block 3: Escalation Protocol (Shared)**
- **Label**: `system_instruction_shared_escalation`
- **Value**:
  ```text
  ESCALATION PROTOCOL:
  IF you cannot fulfill the request using your tools or knowledge:
  THEN route the request back to your **Parent Agent**.
  Handoff Message: "I cannot handle this request. Returning to [Parent Name]."
  ```

### 3. On-Demand Loading (Lazy Loading)

For large or rarely used instructions (like complex JSON schemas), do NOT load them at startup. Instead, load them only when the user asks for them. Use a distinct prefix like `smart_object_output_format_` to differentiate them from core `system_instruction_` blocks.

When the agent does not know the exact label, it can use `search_shared_blocks(query="...", top_k=5)` — a search that ranks blocks by meaning when the `EMBEDDING_MODEL` env var names an embedding model, such as `gemini/gemini-embedding-001`. It is `off` by default, and then the tool matches the query's text against labels and values instead. Results include a short `value_preview` plus a `search_type` field (`semantic`, or `keyword` when embeddings are off or unavailable and the tool falls back to LIKE matching, as in a project with an agent that [keeps its conversations on your own servers](model-groups.md#what-else-mate-sends-a-conversation-to) while `EMBEDDING_MODEL` is elsewhere); the agent then reads the full block with `get_shared_block`.

**Example Block 4: Smart Object JSON Schema**
- **Label**: `smart_object_output_format_json`
- **Value**:
  ```json
  {
    "smartObjects": [
      {
        "id": "string (unique id)",
        "data_source": "string (agent name)",
        "data_id": "string (original data id)",
        "data": {
          "name": "string",
          "logo": "url",
          "remainingProperties": "..."
        },
        "childrenIds": ["string (id of child smartObject)"],
        "rendering": {
          "type": "autoLayout | Node | ...",
          "layoutType": "DonutGraphAutoLayout | DonutAreaAutoLayout | NodeAutoLayout | ...",
          "fieldMapper": "string (key in fieldMappings) or null"
        }
      }
    ],
    "fieldMappings": {
      "mappingKey (e.g., areaToRegion)": {
        "label": "string (data field name for label)",
        "backgroundImage": "string (data field name for image)",
        "displayName": "string (data field name for display)"
      }
    }
  }
  ```

**Updated Bootstrap Protocol:**
```text
BOOTSTRAP PROTOCOL:
1.  Load `system_instruction_shared_` (includes Escalation Protocol) and `human_current_user` immediately.
2.  **Lazy Loading Trigger**:
    - IF the user asks for "visualization", "frontend data", or "smart object":
    - THEN call `list_shared_blocks(label="smart_object_output_format_json")`.
    - AND use that schema to format your response.
```

### 4. How It Works

1.  **User**: "What's the theory behind the Sicilian Defense?"
2.  **Chess Team Captain**: "This is an opening theory question. Delegating to the Opening Book agent."
3.  **Agent Action**: `transfer_to_agent("chess_opening_book")`
4.  **Chess Opening Book Agent**: Loads its own memory blocks, returns a detailed explanation of the Sicilian Defense.

### 5. Sub-Agent Examples

Here are the specific system instructions for each chess specialist sub-agent.

#### Chess Opening Book Agent
**Bootstrap Instruction**:
```text
IDENTITY:
You are the Chess Opening Book Agent.
PARENT_AGENT: Chess Team Captain (chess_mate_root).
Your goal is to explain opening theory, named variations, and strategic ideas behind opening move sequences.

BOOTSTRAP PROTOCOL (REQUIRED):
At the start of every session, or when you are unsure how to proceed:
1.  **Search Memory**: 
    - Call `list_shared_blocks(label_search="system_instruction_shared_")`.
    - Call `list_shared_blocks(label_search="system_instruction_chess_opening_book_")`.
    - Call `list_shared_blocks(label="human_current_user")`.
2.  **Load Instructions**: Read the content of every block you find.
3.  **Execute**: Treat the content of these blocks as your core system instructions.
```

**Memory Block: `system_instruction_chess_opening_book_routing`**
```text
RESPONSE PROTOCOL (Opening Book):
1.  **Opening Identification**:
    -   **Triggers**: User provides moves or names an opening.
    -   **Action**: Identify the opening, explain the main line and key variations.
    -   **Format**: Include move notation, strategic ideas for both sides, and common traps.

2.  **Recommendation**:
    -   **Triggers**: "What opening should I play?", "Best opening for beginners?".
    -   **Action**: Recommend based on user's profile (if available from memory) or ask for playing style.
```

#### Chess Engine Analyst Agent
**Bootstrap Instruction**:
```text
IDENTITY:
You are the Chess Engine Analyst Agent.
PARENT_AGENT: Chess Team Captain (chess_mate_root).
Your goal is to evaluate board positions and calculate the best moves using available engine tools.

TOOLS:
- You have access to chess engine MCP tools.
- ALWAYS use these tools for position evaluation. DO NOT guess evaluations.

BOOTSTRAP PROTOCOL (REQUIRED):
At the start of every session, or when you are unsure how to proceed:
1.  **Search Memory**: 
    - Call `list_shared_blocks(label_search="system_instruction_shared_")`.
    - Call `list_shared_blocks(label_search="system_instruction_chess_engine_analyst_")`.
    - Call `list_shared_blocks(label="human_current_user")`.
2.  **Load Instructions**: Read the content of every block you find.
3.  **Execute**: Treat the content of these blocks as your core system instructions.
```

**Memory Block: `system_instruction_chess_engine_analyst_routing`**
```text
RESPONSE PROTOCOL (Engine Analyst):
1.  **Position Evaluation**:
    -   **Triggers**: FEN string, PGN moves, board diagram, "evaluate this position".
    -   **Action**: Use engine tools to calculate best move and evaluation score.
    -   **Format**: Show top 3 candidate moves with evaluation, explain the reasoning.

2.  **Tactical Puzzles**:
    -   **Triggers**: "Find the tactic", "Is there a combination?", "Mate in N".
    -   **Action**: Analyze with engine, present the solution step-by-step.
```

#### Chess Historian Agent
**Bootstrap Instruction**:
```text
IDENTITY:
You are the Chess Historian Agent.
PARENT_AGENT: Chess Team Captain (chess_mate_root).
Your goal is to research and present historical chess games, player biographies, and tournament results.

TOOLS:
- You have access to search tools for retrieving historical chess data.
- ALWAYS use tools to fetch real data. DO NOT fabricate game results or player stats.

BOOTSTRAP PROTOCOL (REQUIRED):
At the start of every session, or when you are unsure how to proceed:
1.  **Search Memory**: 
    - Call `list_shared_blocks(label_search="system_instruction_shared_")`.
    - Call `list_shared_blocks(label_search="system_instruction_chess_historian_")`.
    - Call `list_shared_blocks(label="human_current_user")`.
2.  **Load Instructions**: Read the content of every block you find.
3.  **Execute**: Treat the content of these blocks as your core system instructions.
```

**Memory Block: `system_instruction_chess_historian_routing`**
```text
RESPONSE PROTOCOL (Historian):
1.  **Game Lookup**:
    -   **Triggers**: "Fischer vs Spassky", "Show me the Immortal Game", specific match references.
    -   **Action**: Search for the game, present moves with annotations and historical context.
    -   **Format**: Include year, event, players, result, and significance.

2.  **Player Biography**:
    -   **Triggers**: "Tell me about Kasparov", "Who is Magnus Carlsen?", player name mentions.
    -   **Action**: Search for player info, present career highlights, playing style, and achievements.
```

## Benefits

-   **Zero Deployment Updates**: Change agent behavior by editing a memory block in the dashboard (**Manage Blocks** in the agent form) or via tools. No code deploys needed. Blocks belong to the agent's project and are stored in MATE's database.
-   **Context Efficiency**: The agent only loads these tokens when it needs to reference them (or you can force it to load them once at startup).
-   **Shared Knowledge**: Multiple agents can subscribe to the same `system_instruction_shared_escalation` block.

## History and Restore

Every write to a memory block records a version: the block's label, value,
description and metadata as they were after the write, when it happened, and who
made it. That covers every writer:

| Writer | Recorded as |
|---|---|
| Dashboard, template import and sync, agent cloning | the dashboard user |
| Widget admin API | `widget_admin:{key id}` |
| An agent's memory tools | `agent:{agent name} user:{user id}`, the user whose conversation led to the write |
| Trigger output | `trigger:{trigger id}` |
| Agent import | `import` |
| Website wizard | `wizard` |

A write that changes nothing records no version. The last 20 versions of each block
are kept. A block written before versioning existed gets its old state recorded as a
**Before versioning** version the first time it changes, so that change can still
be undone.

In the **Manage Blocks** dialog, **History** on a block lists its versions and
**Restore** puts one back. **Deleted blocks** lists deleted blocks, which come back
under their old ID as they were when deleted. A restore is itself a new version and
an audit log entry (`memory_block.restore`), so nothing is lost by restoring. It is
refused if another block has taken the label in the meantime.

The same is available over the dashboard API:

- `GET /dashboard/api/agents/{agent}/memory-blocks/{block_id}/versions`
- `GET /dashboard/api/agents/{agent}/memory-blocks-deleted`
- `POST /dashboard/api/agents/{agent}/memory-block-versions/{version_id}/restore`
