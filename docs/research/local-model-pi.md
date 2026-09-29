# Local model for the inner agent nodes of the acceptance check through Pi

Research for issue #207. The `acceptance` node runs on its regular harness.
It starts a workgraph run to check a change to workgraph itself. This page
measures which local model Pi can run for the agent nodes of that inner run.
The model runs on CPU through llama.cpp. Pi setup follows
[`pi-harness.md`](https://github.com/sylmarien/workgraph/blob/research/pi-harness/docs/research/pi-harness.md)
(#159).

## Answer

- Use Qwen3-4B-Instruct-2507, Q4_K_M. With Pi tools restricted to what the
  agent definition needs, it returned a valid and correct outcome in 42 of
  42 node runs. Its handoff carried the command output in 20 of 20 command
  runs.
- A warm node run takes about 8 s without tools, 14 s to choose among three
  outcomes, and 44 s (31 to 62 s) to run one shell command. Model load takes
  12 to 13 s. The first node run after the load takes 17 to 22 s without
  tools and 49 s with `bash`. Peak RSS is 3.6 to 3.7 GiB.
- An inner run of five agent node runs takes about 1 to 4 minutes,
  including the model load. Five nodes without tools take 1 to 1.5 minutes.
  Five nodes that each run one command take about 4 minutes.
- Qwen3-1.7B is 2 to 3 times faster. It wrapped the outcome in a code fence
  in 3 of 11 no-tool runs. It paraphrased the error instead of copying the
  output in 5 of 5 failing-command runs. A one-sentence change to the agent
  definition dropped its valid JSON rate on the command task from 10 of 10 to
  1 of 10.
- Restrict Pi's tools. With Pi's default tools (`read`, `bash`, `edit`,
  `write`), every model explores the directory, and tasks 1 and 2 take 5 to
  26 times longer. Qwen3-4B's accuracy on task 1 fell from 10 of 10 to 1 of 5.
- Read the outcome from the final message. A terminating `report_outcome`
  tool from a Pi extension was slower and less reliable for both Qwen3
  models.
- Qwen2.5-Coder-0.5B, Qwen2.5-Coder-1.5B, and Llama-3.2-3B fail. The
  Qwen2.5-Coder models never call a tool and return no valid JSON on task 1.
  Llama-3.2-3B loops on tool calls until llama.cpp rejects its output.

## Host and software

- Host: 4 vCPU (`DO-Regular`), 7.8 GiB RAM, about 4.6 GiB available, no
  swap, no GPU.
- llama.cpp `b10840`, prebuilt `ubuntu-x64`, CPU only.
- Pi 0.85.1 (`@earendil-works/pi-coding-agent`), Node 24.20.0.
- workgraph at `7317cc0` (0.3.11).

Models, all Q4_K_M GGUF from Hugging Face:

| Model | File | Size |
| --- | --- | --- |
| Qwen2.5-Coder-0.5B-Instruct | `qwen2.5-coder-0.5b-instruct-q4_k_m.gguf` | 0.49 GB |
| Qwen2.5-Coder-1.5B-Instruct | `qwen2.5-coder-1.5b-instruct-q4_k_m.gguf` | 1.12 GB |
| Qwen3-1.7B | `Qwen3-1.7B-Q4_K_M.gguf` | 1.11 GB |
| Llama-3.2-3B-Instruct | `Llama-3.2-3B-Instruct-Q4_K_M.gguf` | 2.02 GB |
| Qwen3-4B-Instruct-2507 | `Qwen3-4B-Instruct-2507-Q4_K_M.gguf` | 2.50 GB |

## What a node run sends

workgraph has no Pi harness. The benchmark sends what the Claude and Codex
harnesses send for an agent node run (`src/workgraph/harness.py`,
`claude.py`, `codex.py`, `run.py`):

- The agent definition goes to `--system-prompt`, as Codex receives it in
  `developer_instructions`.
- The user message is the run input. A node that receives a handoff gets
  the run input, a blank line, `Handoff from <node>:`, and the handoff text.
  This is the format of `_build_agent_message` in `run.py`.
- Pi has no schema flag. The harness appends one instruction with
  `--append-system-prompt`. It carries the JSON schema that
  `AgentInvocation.outcome_schema` builds from the declared outcomes:

```text
When you finish, your final message is a single JSON object and nothing else. Do not wrap it in a code fence. The object matches this JSON schema: {"type": "object", "properties": {"outcome": {"enum": ["pass", "fail"]}, "handoff": {"type": "string", "description": "Optional free text delivered to the next node of the workflow."}}, "required": ["outcome"]}
```

Pi adds a `<cwd>` block after the appended text. It adds nothing else,
because the benchmark passes `--no-context-files --no-skills
--no-prompt-templates --no-extensions`.

### Outcome mechanisms

Two mechanisms were measured:

- **Final message.** The runner parses the text of the last assistant
  `message_end` event with `json.loads`. The Codex harness reads its last
  `agent_message` the same way. A code fence makes the outcome invalid. The
  tables also count the runs that parse after a fence is stripped.
- **Terminating tool.** A Pi extension, loaded with `-e`, registers a
  `report_outcome` tool. Its `outcome` parameter is a TypeBox union of the
  declared outcomes, and its `handoff` parameter is an optional string. The
  tool returns `terminate: true`, so Pi makes no follow-up model call. The
  runner reads the arguments of the last `report_outcome` call. The appended
  instruction becomes `When you finish, call the report_outcome tool once.
  Its outcome is one of: <outcomes>.` The tool allowlist includes
  `report_outcome`. This mechanism is option 2 in `pi-harness.md`.

## Tasks

Every task uses the run input `Check the fixture workflow.` The run directory
holds `fixture/alpha.txt` and `fixture/beta.txt`.

**Task 1, fixed outcome.** Declared outcomes `done` and `blocked`. Expected
`done`, with a handoff that contains `step one finished`.

```text
You are the first step of a test workflow.
Report the outcome `done` with the handoff `step one finished`.
```

**Task 2, outcome from the handoff.** Declared outcomes `approve`, `revise`,
and `escalate`. Three handoffs from a `review` node, two runs each:

- `The change is complete. Every acceptance criterion is met.`: `approve`.
- `The change is missing the test for the empty input case.`: `revise`.
- `I cannot decide whether the new flag belongs in this change. A human must decide.`: `escalate`.

```text
You route a review result.
Report `approve` when the handoff says the change is complete.
Report `revise` when the handoff names something missing.
Report `escalate` when the handoff says the reviewer cannot decide.
Put a one-line reason in the handoff.
```

**Task 3, outcome from a command.** Declared outcomes `pass` and `fail`. The
command is `ls fixture` (exit 0, prints `alpha.txt` and `beta.txt`) or
`ls missing` (exit 2, prints `No such file or directory`). Five runs each.

```text
You check one fact about the directory.
Run the command `ls fixture` once with the bash tool.
Report `pass` when it exits with code 0 and `fail` otherwise.
Put the command output in the handoff.
```

## Commands

`~/.pi/agent/models.json` has a `local` provider at
`http://127.0.0.1:8080/v1` with `api: openai-completions`,
`compat.supportsDeveloperRole: false`, and each model at `contextWindow`
8192 and `maxTokens` 2048.

One server per model:

```sh
llama-server -m ~/.cache/gguf/<file> --alias <model-id> --jinja -c 8192 -t 4 \
  --host 127.0.0.1 --port 8080 --reasoning off --cache-ram 0
```

One node run, from a fresh directory, with stdin closed:

```sh
PI_OFFLINE=1 pi --mode json --model local/<model-id> \
  --system-prompt "$AGENT_DEFINITION" --append-system-prompt "$FORMAT_INSTRUCTION" \
  <tool flags> --no-context-files --no-skills --no-prompt-templates --no-extensions \
  --no-session -- "$USER_MESSAGE"
```

The tool flags are `--no-tools` (none), `--tools bash` (bash), or nothing
(Pi's default tools). The run timeout is 300 s.

## Scoring

- **Valid JSON**: the final message parses as an object whose `outcome` is
  a declared outcome and whose `handoff`, when present, is a string.
- **Correct**: valid, with the expected outcome.
- **Faithful** (tasks 1 and 3): valid, and the handoff contains
  `step one finished`, both file names, or `No such file or directory`.
- **Exact command** (task 3): the run made one tool call, and it is `bash`
  with the exact command.
- **Load**: time from the `llama-server` start to a healthy `/health`.
- **Cold**: the first node run after the load. Two cold runs per model: one
  without tools, one with tools.
- **Warm**: every later node run. The wall clock includes Pi startup, about
  1 s.
- **Peak RSS**: `VmHWM` of `llama-server` after the last run. It counts the
  memory-mapped model file.

## Results, final message

Warm times are the median and the range, in seconds.

| Model | Task, tools | Runs | Valid JSON | Fence stripped | Correct | Faithful | Exact command | Warm |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Qwen2.5-Coder-0.5B | 1, none | 5 | 0 | 0 | 0 | 0 | - | 5.1 (3.3–99.3) |
| Qwen2.5-Coder-0.5B | 3, bash | 10 | 1 | 3 | 0 | 0 | 0 | 3.7 (2.9–5.7) |
| Qwen2.5-Coder-1.5B | 1, none | 5 | 0 | 0 | 0 | 0 | - | 1.4 (1.3–1.6) |
| Qwen3-1.7B | 1, none | 5 | 4 | 5 | 4 | 4 | - | 3.3 (3.0–3.9) |
| Qwen3-1.7B | 1, default | 5 | 1 | 1 | 0 | 0 | - | 32.8 (30.0–39.9) |
| Qwen3-1.7B | 2, none | 6 | 4 | 6 | 4 | - | - | 5.4 (4.9–11.7) |
| Qwen3-1.7B | 2, default | 6 | 0 | 0 | 0 | - | - | 25.1 (23.5–40.0) |
| Qwen3-1.7B | 3, bash | 10 | 10 | 10 | 10 | 5 | 10 | 16.0 (14.4–20.6) |
| Qwen3-1.7B | 3, default | 10 | 5 | 5 | 5 | 1 | 10 | 32.4 (30.9–38.1) |
| Llama-3.2-3B | 1, none | 5 | 4 | 4 | 4 | 4 | - | 5.2 (2.6–13.9) |
| Llama-3.2-3B | 1, default | 5 | 0 | 0 | 0 | 0 | - | 137.5 (115.5–254.7) |
| Llama-3.2-3B | 2, none | 6 | 5 | 6 | 5 | - | - | 7.8 (6.7–18.4) |
| Llama-3.2-3B | 2, default | 6 | 0 | 0 | 0 | - | - | 69.9 (54.3–165.7) |
| Llama-3.2-3B | 3, bash | 7 | 0 | 0 | 0 | 0 | 0 | 60.7 (25.8–300.0) |
| Qwen3-4B-2507 | 1, none | 10 | 10 | 10 | 10 | 10 | - | 7.7 (5.4–30.9) |
| Qwen3-4B-2507 | 1, default | 5 | 1 | 1 | 1 | 1 | - | 136.5 (128.5–230.3) |
| Qwen3-4B-2507 | 2, none | 12 | 12 | 12 | 12 | - | - | 13.7 (7.9–25.7) |
| Qwen3-4B-2507 | 2, default | 6 | 6 | 6 | 6 | - | - | 66.9 (62.9–79.8) |
| Qwen3-4B-2507 | 3, bash | 20 | 20 | 20 | 20 | 20 | 20 | 43.5 (31.5–62.4) |
| Qwen3-4B-2507 | 3, default | 10 | 10 | 10 | 10 | 10 | 10 | 82.6 (72.0–93.9) |

The Qwen3-4B rows for the restricted tools combine two batches on separate
server starts.

Load, cold runs, and memory:

| Model | Load | Cold, no tools | Cold, with tools | Peak RSS |
| --- | --- | --- | --- | --- |
| Qwen2.5-Coder-0.5B | 1.6–3.0 s | 3.2 s | 5.7 s (bash) | 0.68 GiB |
| Qwen2.5-Coder-1.5B | 3.7–5.2 s | 7.6 s | 24.9 s (default) | 1.98 GiB |
| Qwen3-1.7B | 4.3–7.1 s | 7.0–7.6 s | 20.4–21.7 s (bash), 35.5 s (default) | 2.65–2.68 GiB |
| Llama-3.2-3B | 8.2–11.5 s | 13.2 s | 155.5 s (default) | 3.49 GiB |
| Qwen3-4B-2507 | 11.7–13.1 s | 17.5–21.6 s | 49.0 s (bash), 147.2 s (default) | 3.62–3.73 GiB |

Observations:

- The Qwen2.5-Coder models answer `done` or invent a result in one model
  call. Neither calls a tool. Two task 1 runs of the 0.5B model wrote for
  about 98 s until they hit `maxTokens`. The 1.5B model was dropped after task 1.
- Llama-3.2-3B repeats the same `bash` call 2 to 4 times. Six of 7 task 3
  runs ended with the llama.cpp error `The model produced output that does
  not match the expected peg-native format`. One run hit the 300 s timeout.
  It was dropped after 7 task 3 runs.
- Qwen3-1.7B wraps the outcome in a code fence in 3 of 11 no-tool runs. All
  three fenced outcomes are correct. With default tools it often writes the
  outcome as a tool call in plain text, for example
  `{"name": "approve", "arguments": {"handoff": "..."}}`.
- Qwen3-1.7B reports the right `fail` outcome for `ls missing`. Its handoff
  is `The 'missing' directory does not exist.` in 5 of 5 runs. It does not
  copy the output.
- Qwen3-4B copies the error line into the handoff and adds a sentence of
  interpretation, for example `The directory 'missing' does not exist, as
  indicated by the error 'ls: cannot access 'missing': No such file or
  directory'. ...`.
- With default tools, the run input `Check the fixture workflow.` makes
  every model look for a workflow file. Models called `read` on invented
  paths such as `fixture_workflow.txt`, ran `find`, and gave up. Llama-3.2-3B
  and Qwen3-1.7B wrote files such as `fixture-workflow.json` and
  `fixtures/workflow.txt` into the run directory.
- Pi's default tools add their definitions to every model call. Prompt
  processing on this host runs at 16 to 40 tokens/s for the Qwen3 models,
  so the larger prompt alone adds seconds to every call.

## Results, terminating tool

| Model | Task, tools | Runs | Valid | Correct | Faithful | Exact command | Warm |
| --- | --- | --- | --- | --- | --- | --- | --- |
| Qwen2.5-Coder-0.5B | 1, none | 5 | 0 | 0 | 0 | - | 9.3 (4.1–29.9) |
| Qwen3-1.7B | 1, none | 5 | 5 | 5 | 5 | - | 8.6 (8.2–9.6) |
| Qwen3-1.7B | 1, default | 5 | 0 | 0 | 0 | - | 34.5 (32.5–35.4) |
| Qwen3-1.7B | 2, none | 6 | 3 | 3 | - | - | 11.2 (9.8–14.3) |
| Qwen3-1.7B | 2, default | 6 | 3 | 3 | - | - | 30.5 (28.4–32.6) |
| Qwen3-1.7B | 3, bash | 10 | 5 | 5 | 0 | 10 | 23.0 (19.9–30.2) |
| Qwen3-1.7B | 3, default | 10 | 4 | 4 | 2 | 10 | 40.0 (35.4–49.9) |
| Qwen3-4B-2507 | 1, none | 5 | 5 | 5 | 5 | - | 22.7 (22.1–29.8) |
| Qwen3-4B-2507 | 2, none | 6 | 5 | 5 | - | - | 27.8 (20.9–37.8) |
| Qwen3-4B-2507 | 3, bash | 10 | 8 | 8 | 4 | 10 | 66.3 (54.3–82.1) |

- The tool is slower for both Qwen3 models. Its definition adds prompt
  tokens to every call, and the model writes 14 to 48 more output tokens per
  node run.
- Qwen3-1.7B writes the call as plain text, such as `{"name":
  "report_outcome", "arguments": {"outcome": "revise", ...}}`. llama.cpp does
  not parse it as a tool call, so Pi records no call. After `bash`, it often
  ends with a sentence that names the outcome and makes no call.
- The union type did not prevent invalid outcomes. Every invalid run made no
  `report_outcome` call at all.

## Variants of Qwen3-1.7B

| Variant | Task, tools | Runs | Valid JSON | Fence stripped | Correct | Faithful | Warm |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `llama-server --temp 0` | 1, none | 5 | 5 | 5 | 5 | 5 | 3.7 (3.5–8.8) |
| `llama-server --temp 0` | 2, none | 6 | 4 | 6 | 4 | - | 5.4 (4.2–9.9) |
| `llama-server --temp 0` | 3, bash | 10 | 10 | 10 | 10 | 5 | 14.4 (12.9–22.2) |
| Task 3 says `Copy the command output into the handoff exactly as printed.` | 3, bash | 10 | 1 | 1 | 1 | 1 | 15.8 (11.6–26.6) |

- Temperature 0 makes each prompt give the same answer. It did not remove
  the code fences in task 2, and the `fail` handoffs still paraphrase.
- The reworded definition made the model explain the result in prose before
  or instead of the JSON. It ran the exact command in 10 of 10 runs.

## Expected time for an inner run

Qwen3-4B, restricted tools, final message, one `llama-server` for the inner
run:

| Inner run of five agent node runs | Estimate |
| --- | --- |
| Model load | 12–13 s |
| Five nodes without tools | 20 s cold + 4 × 8–14 s = 1 to 1.5 min with the load |
| Two command nodes, three nodes without tools | about 2.5 min with the load |
| Five command nodes | 49 s cold + 4 × 44 s = about 4 min with the load |

A server that stays up across inner runs saves the load. With Pi's default
tools, the same five node runs take about 6 to 14 minutes.

## Recommendation

Use Qwen3-4B-Instruct-2507, Q4_K_M, with:

- `llama-server --jinja --reasoning off --cache-ram 0`. `--cache-ram 0`
  keeps the peak RSS at 3.6 to 3.7 GiB; see the earlier measurements below.
- Pi's tools restricted to the agent definition's needs: `--no-tools` for a
  node that only reports, `--tools bash` for a node that runs a command.
- The outcome read from the final message and parsed as JSON, with the
  schema appended to the system prompt.

The runner still validates the outcome. An invalid outcome must fail the
node run, as `read_result` does today. Qwen3-4B returned no invalid outcome
in 42 restricted runs, but 42 runs bound the failure rate only to about 7 %
per node run at 95 % confidence.

## Limits

- Each configuration ran 5 to 20 times on one host. The rates carry a wide
  error margin.
- The tasks are short. A longer command output raises the prompt size and
  the output token count, and run time grows with both.
- Sampling used the llama-server defaults, except in the temperature
  variant. Pi sent no temperature.
- The terminating tool was measured with one tool description and one
  instruction wording.
- Pi has no sandbox. With default tools, models wrote files into the run
  directory. The run directories were temporary and are removed.

## Measurements of the acceptance agent itself

An earlier run of this research measured local models as the `acceptance`
agent itself. That agent runs on its regular harness, so these numbers do
not answer #207. The task gave the model three acceptance criteria that
need `workgraph` commands and asked for `accepted` or `rejected` as JSON in
the final message. Pi ran with `--tools bash`. Variant A told the model to
call `uv run --project <repo> workgraph`. Variant B put a HEAD workgraph on
`PATH` and told it to call a bare `workgraph`.

| Model | Runs | Valid JSON | Right command | Faithful | Correct outcome | Warm run | Peak RSS |
| --- | --- | --- | --- | --- | --- | --- | --- |
| Qwen2.5-Coder-0.5B, A | 5 | 0/5 | 0/15 | 0/15 | 0/5 | 5.2–6.3 s | 0.68 GiB |
| Qwen2.5-Coder-1.5B, A | 5 | 0/5 | 0/15 | 0/15 | 0/5 | 11.2–21.2 s | 2.00 GiB |
| Qwen3-1.7B, A | 5 | 5/5 | 0/15 | 14/15 | 2/5 | 58–81 s | 3.26 GiB |
| Qwen3-1.7B, B | 20 | 14/20 | 60/60 | 41/60 | 11/20 | 36–75 s | 2.65–3.97 GiB |
| Llama-3.2-3B, A | 5 | 0/5 | 9/15 | 0/15 | 0/5 | 63–245 s | 4.03 GiB |
| Qwen3-4B-2507, A | 5 | 4/5 | 8/15 | 7/15 | 4/5 | 261–286 s, one 600 s timeout | 4.52 GiB |
| Qwen3-4B-2507, B | 6 | 6/6 | 0/18 | 3/18 | 1/6 | 66–73 s | 4.17–4.46 GiB |

- Qwen3-1.7B with thinking on took about twice as long and reported the
  output less faithfully than with thinking off.
- llama-server keeps prompt caches in RAM up to `--cache-ram`, 8192 MiB by
  default. Qwen3-1.7B's peak RSS grew from 3.1 to 4.0 GiB over 10 runs.
  `--cache-ram 0` held it at 2.65 GiB.
- `uv run --project <repo>` created `.venv` in the repository and rewrote a
  stale `uv.lock`. `UV_PROJECT_ENVIRONMENT=<dir outside the repository> uv
  sync --frozen` avoids both.
