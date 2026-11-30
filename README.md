# Once Upon Agentic AI: A Developer's Epic Journey into the Strands SDK

![Header Image](images/home.png)

_"Roll for Initiative... in Python!"_

A hands-on workshop that teaches the [Strands Agents SDK](https://strandsagents.com/) by building a Game Master for a fantasy role-playing game: one agent first, then tools, an MCP server, remote agents over A2A, a web interface, the same system rebuilt with Strands harness, and finally the whole party deployed to Amazon Bedrock AgentCore.

**The instructions live in the AWS workshop: [Once Upon Agentic AI](https://catalog.us-east-1.prod.workshops.aws/workshops/e1493217-4bc7-42f4-87d9-e231acd743bc/en-US/0-pre-requisites).** This repository holds the code you complete along the way: each chapter folder contains files with `# TODO` markers that the workshop walks you through.

## Quick Start

```bash
git clone https://github.com/aws-samples/sample-once-upon-agentic-ai.git
cd sample-once-upon-agentic-ai
uv python install          # if you don't have Python yet (3.10+)
uv sync                    # creates .venv/ with every dependency
source .venv/bin/activate  # .venv\Scripts\activate on Windows
```

No `uv`? Install it from [docs.astral.sh/uv](https://docs.astral.sh/uv/getting-started/installation/), or use plain pip: `pip install .` from the repository root.

The agents run on Amazon Bedrock by default (Claude Sonnet 4.6). You need AWS credentials with access to that model, see [Chapter 0](https://catalog.us-east-1.prod.workshops.aws/workshops/e1493217-4bc7-42f4-87d9-e231acd743bc/en-US/0-pre-requisites). Chapter 8 deploys to AgentCore: in the workshop Code Editor everything it needs is already set up; in an AWS account of your own, it also needs Node.js 20+ and the [AgentCore CLI](https://github.com/aws/agentcore-cli), which its instructions install.

## The Adventure Map

| Chapter | Folder | What you build |
|---|---|---|
| 0. An Unexpected Adventure | [instructions](https://catalog.us-east-1.prod.workshops.aws/workshops/e1493217-4bc7-42f4-87d9-e231acd743bc/en-US/0-pre-requisites) | Set up Python, uv and this repository |
| 1. The Art of Agent Summoning | [`1_strands_basics/`](1_strands_basics/) | Your first agent, a system prompt, debug logs |
| 2. The Adventurer's Arsenal - Vended Tools | [`2_vended_tools/`](2_vended_tools/) | Tools that ship with the SDK (vended tools): `http_request` on the Open5e API; bonus: `shell` + `file_editor` gated by `HumanInTheLoop` |
| 3. The Art of Magical Forging | [`3_custom_tools/`](3_custom_tools/) | Your own `@tool`: the dice roller |
| 4. Planar Portals - MCP | [`4_mcp_integration/`](4_mcp_integration/) | The same dice roller served over MCP, and an agent that consumes it |
| 5. The Grand Alliance - A2A | [`5_a2a_integration/`](5_a2a_integration/) | Rules Agent + Character Agent over A2A, a Game Master orchestrator with structured output |
| 6. Web Interface Testing | [web UI](https://aws-samples.github.io/sample-once-upon-agentic-ai/) | Play with your Game Master through the browser |
| 7. The Enchanted Armour - Strands harness (optional) | [`7_strands_harness/`](7_strands_harness/) | The Game Master API rebuilt with `create_harness()` |
| 8. Push to Production with AgentCore | [`8_agentcore_production/`](8_agentcore_production/) | The dice server, the Character Agent, the Rules Agent and the Game Master deployed to AgentCore Runtime with the `agentcore` CLI, IAM-signed MCP and A2A calls, characters and conversation in AgentCore Memory, rules in a managed knowledge base |
| 9. A Shared Adventure - Multiplayer (optional extension) | [`9_multiplayer_production/`](9_multiplayer_production/) | A shared multiplayer campaign backend that reuses the Chapter 8 Game Master Runtime and Characters Memory |
| Final cleanup | [instructions](https://catalog.us-east-1.prod.workshops.aws/workshops/e1493217-4bc7-42f4-87d9-e231acd743bc/en-US/cleanup) | Stop your services, remove the chapter 8 AWS resources and delete the generated files |

Complete the chapters in order: each one reuses what the previous one built. Chapter 7 is optional: chapter 8 starts again from the chapter 5 code.

## Branches

- `main`: the skeleton you clone, with `# TODO` markers to fill in.
- `solution-*`: the same files with the answers written below each TODO. Use the latest one if you get stuck.

## Dependencies

The workshop ships no lockfile (`uv.lock` is gitignored), so `uv sync` installs the latest compatible releases. Three bounds are pinned in `pyproject.toml`, each with a comment explaining why: a floor on `strands-agents` (the release the instructions were written against), `strands-harness` for chapter 7, and a `mcp<2` ceiling because mcp 2.0 renamed the `FastMCP` server class chapter 4 teaches. If a chapter breaks against a newer release, please open an issue.

## Tests

```bash
uv run pytest tests/
```

The tests cover the chapter 5 A2A servers: module imports, the per-context `agent_factory` isolation, and the agent card served over HTTP.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md) and [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md).

---

_"The best way to predict the future is to build the agents that will create it."_ - Modern Developer Wisdom

_Happy coding, Agent Master! 🐉⚔️🧙‍♂️_
