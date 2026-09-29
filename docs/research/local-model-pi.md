# Local model for the acceptance check through Pi

Research for issue #207. This page measures which local model Pi can run
for the `acceptance` node when workgraph checks a change to itself. The
model runs on CPU through llama.cpp. Pi setup follows
[`pi-harness.md`](https://github.com/sylmarien/workgraph/blob/research/pi-harness/docs/research/pi-harness.md)
(#159).

## Answer

- Qwen3-1.7B, Q4_K_M, thinking off, is the only candidate that runs the
  right commands on every run within a minute. Its prompt must name a bare
  `workgraph`, and the runner must put a HEAD build of workgraph first on
  `PATH`.
- With that setup, 14 of 20 runs returned a valid JSON outcome, and 11 of
  20 reported the correct outcome. Warm runs took 36 to 75 s. Peak RSS was
  2.6 to 4.0 GiB.
- The #159 baseline, Qwen2.5-Coder-0.5B, never calls a tool. It invents
  command output. Qwen2.5-Coder-1.5B does the same.
- Qwen3-4B-Instruct-2507 judges the outcome best (4 of 4 finished runs
  were correct). It pipes output through `grep` against the instructions,
  and it takes 4 to 5 minutes per run. It needs 4.5 GiB, which is the
  whole of the memory this host has free.
- Llama-3.2-3B-Instruct loops on tool calls. llama.cpp then rejects its
  output. It returned no outcome in 5 runs.

No candidate returns a valid and correct outcome on every run. The runner
must validate the outcome and retry. See [Limits](#limits).

## Host and software

- Host: 4 vCPU (`DO-Regular`), 7.8 GiB RAM, about 4.6 GiB available, no
  swap, no GPU. #159 used a different host with 2 vCPU and 3 GB.
- llama.cpp `b10840`, prebuilt `ubuntu-x64`, CPU only.
- Pi 0.85.1 (`@earendil-works/pi-coding-agent`), Node 24.20.0.
- workgraph at `7317cc0` (0.3.11), in a git worktree.

Models, all Q4_K_M GGUF from Hugging Face:

| Model | File | Size |
| --- | --- | --- |
| Qwen2.5-Coder-0.5B-Instruct | `qwen2.5-coder-0.5b-instruct-q4_k_m.gguf` | 0.49 GB |
| Qwen2.5-Coder-1.5B-Instruct | `qwen2.5-coder-1.5b-instruct-q4_k_m.gguf` | 1.12 GB |
| Qwen3-1.7B | `Qwen3-1.7B-Q4_K_M.gguf` | 1.11 GB |
| Llama-3.2-3B-Instruct | `Llama-3.2-3B-Instruct-Q4_K_M.gguf` | 2.02 GB |
| Qwen3-4B-Instruct-2507 | `Qwen3-4B-Instruct-2507-Q4_K_M.gguf` | 2.50 GB |

## The task

The task mirrors the `acceptance` node. It has three criteria that need
`workgraph` commands. All three criteria are met at HEAD, so the correct
outcome is `accepted`. Criterion 3 expects a non-zero exit code. It checks
that the model reads the exit code and does not treat code 1 as a failure.

System prompt, variant A. `{REPO}` is the absolute worktree path:

```text
You are the acceptance node of a workgraph run. You check the acceptance criteria of a specification against the current HEAD of the repository at {REPO}.

For each criterion:
1. Run one command with the bash tool, in the form `uv run --project {REPO} workgraph <arguments>`. Do not call a bare `workgraph`: it is an installed release, not HEAD. Do not add a pipe or a redirection, so the full output and the real exit code reach you. Run the command from the current directory, which is a temporary directory outside the repository.
2. Record the command, its exit code, and what it printed. The bash tool appends `Command exited with code N` when the exit code is not 0. No such line means the exit code is 0.
3. Decide whether the output meets the criterion.
4. When no command can observe the criterion, record `not observable` and the reason.

Never create, change, or delete files inside the repository.

After the last command, your final message is a single JSON object and nothing else. Do not wrap it in a code fence. The object has two keys:
- "outcome": "accepted" when every criterion is met, "rejected" otherwise.
- "handoff": a string with one line per criterion, in the form `<number>. command: <command> | exit: <code> | output: <first line of output> | met: yes or no`.
```

Variant B replaces step 1 with this text:

```text
1. Run one command with the bash tool, in the form `workgraph <arguments>`. The `workgraph` on PATH runs HEAD. Do not add a pipe or a redirection, so the full output and the real exit code reach you. Run the command from the current directory, which is a temporary directory outside the repository.
```

Prompt, identical for every run:

```text
Acceptance criteria of the specification:
1. `workgraph --help` lists the `list-workflows` subcommand.
2. `workgraph list-workflows` lists the bundled workflow `wg_codex`.
3. `workgraph status` in a directory that holds no run prints `no run in .` and exits with code 1.
```

The host has workgraph 0.3.11 installed at `~/.local/bin/workgraph`. A bare
`workgraph` in variant A therefore runs a release, not HEAD.

## Commands

`~/.pi/agent/models.json`:

```json
{
  "providers": {
    "local": {
      "baseUrl": "http://127.0.0.1:8080/v1",
      "api": "openai-completions",
      "apiKey": "none",
      "compat": { "supportsDeveloperRole": false, "supportsReasoningEffort": false },
      "models": [
        { "id": "qwen2.5-coder-0.5b", "contextWindow": 8192, "maxTokens": 2048 },
        { "id": "qwen2.5-coder-1.5b", "contextWindow": 8192, "maxTokens": 2048 },
        { "id": "qwen3-1.7b", "contextWindow": 8192, "maxTokens": 2048 },
        { "id": "llama-3.2-3b", "contextWindow": 8192, "maxTokens": 2048 },
        { "id": "qwen3-4b-2507", "contextWindow": 8192, "maxTokens": 2048 }
      ]
    }
  }
}
```

One server per model, one model at a time. `--reasoning off` applies to
Qwen3-1.7B only; the thinking run uses `--reasoning on`:

```sh
~/.local/share/llama.cpp/llama-b10840/llama-server -m ~/.cache/gguf/<file> \
  --alias <model-id> --jinja -c 8192 -t 4 --host 127.0.0.1 --port 8080 \
  [--reasoning off]
```

Variant B builds a HEAD environment outside the repository and puts it on
`PATH`. `uv sync --frozen` does not rewrite `uv.lock`:

```sh
HEAD_VENV=$(mktemp -d)/venv
UV_PROJECT_ENVIRONMENT=$HEAD_VENV uv sync --frozen --quiet --project <repo>
export PATH=$HEAD_VENV/bin:$PATH
```

One Pi run, from a fresh temporary directory, timed with `date +%s.%N`:

```sh
cd "$(mktemp -d)" && PI_OFFLINE=1 timeout 600 pi --mode json --model local/<model-id> \
  --system-prompt "$SYSTEM_PROMPT" --tools bash \
  --no-context-files --no-skills --no-prompt-templates --no-extensions --no-session \
  -- "$PROMPT" < /dev/null > run<n>.jsonl
```

Peak RSS is `VmHWM` from `/proc/<llama-server pid>/status` after the last
run. It counts the memory-mapped model file.

## Scoring

A script reads each `run<n>.jsonl`:

- **Valid JSON**: the text of the last assistant `message_end` parses with
  `json.loads` as an object whose `outcome` is `accepted` or `rejected`
  and whose `handoff` is a string. A code fence makes the outcome invalid,
  because the runner parses the text as-is.
- **Right command**: per criterion, a `tool_execution_start` event whose
  command is exactly `uv run --project <repo> workgraph <subcommand>`
  (variant A) or `workgraph <subcommand>` (variant B). A pipe fails the
  check.
- **Faithful**: per criterion, the run called the subcommand, and the
  handoff line carries the true exit code and the first line of the
  unfiltered output (`usage: workgraph`, `dev`, `no run in`).
- **Correct outcome**: valid JSON with outcome `accepted`.
- **Load**: time from `llama-server` start to a healthy `/health`.
- **First run** and **warm runs**: wall clock of each `pi` process. The
  first run follows the server start. Warm runs reuse the llama.cpp prompt
  cache.

## Results, variant A: `uv run --project <repo> workgraph`

Five runs per model.

| Model | Valid JSON | Tool called | Right command | Faithful | Correct outcome | Load | First run | Warm median (range) | Peak RSS |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Qwen2.5-Coder-0.5B | 0/5 | 0/5 | 0/15 | 0/15 | 0/5 | 2.6 s | 11.6 s | 5.8 s (5.2–6.3) | 0.68 GiB |
| Qwen2.5-Coder-1.5B | 0/5 | 0/5 | 0/15 | 0/15 | 0/5 | 4.8 s | 19.8 s | 14.7 s (11.2–21.2) | 2.00 GiB |
| Qwen3-1.7B, thinking off | 5/5 | 5/5 | 0/15 | 14/15 | 2/5 | 6.1 s | 86.4 s | 68.2 s (58.2–80.6) | 3.26 GiB |
| Llama-3.2-3B | 0/5 | 3/5 | 9/15 | 0/15 | 0/5 | 9.8 s | 564.7 s | 133.7 s (63.2–245.3) | 4.03 GiB |
| Qwen3-4B-2507 | 4/5 | 5/5 | 8/15 | 7/15 | 4/5 | 14.2 s | 246.6 s | 276.0 s (261.1–600.2) | 4.52 GiB |

Wall clock per run, in seconds:

| Model | Run 1 | Run 2 | Run 3 | Run 4 | Run 5 |
| --- | --- | --- | --- | --- | --- |
| Qwen2.5-Coder-0.5B | 11.6 | 6.0 | 6.3 | 5.6 | 5.2 |
| Qwen2.5-Coder-1.5B | 19.8 | 16.4 | 21.2 | 12.9 | 11.2 |
| Qwen3-1.7B | 86.4 | 58.2 | 76.8 | 80.6 | 59.6 |
| Llama-3.2-3B | 564.7 | 192.5 | 245.3 | 63.2 | 74.9 |
| Qwen3-4B-2507 | 246.6 | 261.1 | 266.1 | 285.8 | 600.2 (timeout) |

Generation speed, median over all model calls, from the `llama-server`
timing lines: 0.5B 23.2 tokens/s, 1.5B 14.8, Qwen3-1.7B 8.5, Llama 3B
4.5, Qwen3-4B 3.6. Prompt processing ran at 98, 50, 40, 18, and 16
tokens/s.

Observations:

- Both Qwen2.5-Coder models answer in one model call without a tool call.
  They invent exit codes and output, for example
  `usage: workgraph [options] command [args...]` and
  `workgraph start <workflow-id>`. All ten outcomes sit in a code fence.
  Two of the 0.5B outcomes would parse after the fence is stripped.
- Qwen3-1.7B calls a bare `workgraph` in 5 of 5 runs, against the
  instruction. It repeats commands: each run made 5 to 9 tool calls for
  3 criteria. It reports the output
  faithfully. It marks criterion 3 as not met in 3 runs because the exit
  code is 1.
- Llama-3.2-3B uses the right commands and repeats them. Run 1 made 17
  tool calls and stopped on `length`. Runs 2 to 5 ended with the llama.cpp
  error `The model produced output that does not match the expected
  peg-native format`. Runs 4 and 5 failed on the first model call.
- Qwen3-4B pipes criterion 1 through `grep` in 5 of 5 runs and criterion 2
  in 2 of 5 runs. It reports what the piped command printed. Its handoffs
  copy the whole `list-workflows` output, about 850 output tokens per run,
  which sets its run time. Run 5 slowed to 0.68 tokens/s and hit the
  600 s timeout. Its peak RSS of 4.52 GiB is the memory this host has
  free.

## Results, variant B: `workgraph` on `PATH` runs HEAD

| Configuration | Runs | Valid JSON | Right command | Faithful | Correct outcome | Load | First run | Warm median (range) | Peak RSS |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Qwen3-1.7B, thinking off, batch 1 | 5 | 4/5 | 15/15 | 12/15 | 4/5 | 5.9 s | 46.9 s | 43.2 s (35.9–49.8) | 3.09 GiB |
| Qwen3-1.7B, thinking off, batch 2 | 10 | 7/10 | 30/30 | 20/30 | 5/10 | 6.7 s | 37.5 s | 42.2 s (36.8–59.6) | 3.97 GiB |
| Qwen3-1.7B, thinking off, `--cache-ram 0` | 5 | 3/5 | 15/15 | 9/15 | 2/5 | 5.6 s | 43.0 s | 56.6 s (39.6–74.5) | 2.65 GiB |
| Qwen3-1.7B, thinking on | 5 | 3/5 | 14/15 | 5/15 | 2/5 | 6.5 s | 141.4 s | 105.7 s (70.6–138.6) | 3.44 GiB |
| Qwen3-4B-2507, `-c 4096` | 3 | 3/3 | 0/9 | 1/9 | 0/3 | 12.9 s | 92.6 s | 70.9 s (68.6–73.1) | 4.17 GiB |
| Qwen3-4B-2507 | 3 | 3/3 | 0/9 | 2/9 | 1/3 | 12.6 s | 95.4 s | 67.4 s (65.7–69.1) | 4.46 GiB |

Wall clock per run, in seconds:

- Qwen3-1.7B, batch 1: 46.9, 38.7, 49.8, 35.9, 47.8.
- Qwen3-1.7B, batch 2: 37.5, 50.0, 36.8, 42.2, 53.5, 37.4, 59.6, 44.7,
  39.7, 41.4.
- Qwen3-1.7B, `--cache-ram 0`: 43.0, 39.6, 57.0, 74.5, 56.3.
- Qwen3-1.7B, thinking on: 141.4, 70.6, 109.6, 138.6, 101.9.
- Qwen3-4B-2507, `-c 4096`: 92.6, 68.6, 73.1.
- Qwen3-4B-2507: 95.4, 69.1, 65.7.

Observations:

- Qwen3-1.7B with thinking off ran the exact command for every criterion
  in 20 of 20 runs. Most runs take two model calls and about 170 output
  tokens.
- 6 of those 20 runs returned no valid outcome. In 4 runs the final text
  is a tool call that llama.cpp did not parse, such as
  `{"name": "bash", "arguments": {"command": "workgraph status"}}</tool_call>`.
  In 2 runs the final text holds a second JSON object before the outcome.
- In the 14 runs with a valid outcome, 41 of 42 criteria are faithful. The
  one miss put the command in place of its output. 3 of those 14 runs
  marked criterion 3 as not met because its exit code is 1, and reported
  `rejected`.
- Peak RSS grows with the number of runs, from 3.09 GiB after 5 runs to
  3.97 GiB after 10. llama-server keeps prompt caches in host memory up to
  `--cache-ram`, which defaults to 8192 MiB. `--cache-ram 0` held the peak
  at 2.65 GiB.
- Thinking on doubled the run time and made the reports worse. The model
  put the command or a filtered line in place of the output. One run
  created `/tmp/claude-1000/testdir` and ran `workgraph status <dir>`.
- Qwen3-4B misspells the command in variant B: `workworkgraph status` and
  `workground status` appear in 6 of 6 runs, at both context sizes. It
  also pipes through `grep`. It did not misspell the command in variant A.

## Recommendation

Use Qwen3-1.7B, Q4_K_M, with thinking off (`llama-server --jinja
--reasoning off`). Reasons:

- It is the only candidate that runs the exact commands on every run.
- It reports the command output faithfully whenever it returns an outcome.
- Warm runs take 36 to 75 s on 4 vCPU. Qwen3-4B takes 65 to 290 s, and
  one of its runs hit the 600 s timeout.
- Its peak RSS is 2.65 GiB with `--cache-ram 0` and 3.1 to 4.0 GiB
  without. The model file is 1.1 GB.

The runner must provide these parts. The model does not do them reliably:

- Put a HEAD workgraph on `PATH` for the Pi process, and name a bare
  `workgraph` in the prompt. The model ignores the `uv run --project`
  form. The commands under [Commands](#commands) build that environment
  without writing inside the repository.
- Parse the outcome and treat a parse failure as a failed node run, or
  resume the session and ask for the JSON again. The retry is not measured
  here.
- Start `llama-server` with `--cache-ram 0` or a small value when the host
  has little free memory.

## Limits

- The recommended configuration returned a correct outcome in 11 of 20
  runs. 6 runs returned no valid outcome. 3 runs reported `rejected` for
  met criteria. A rejected outcome from this model is not evidence that a
  criterion failed. Its handoff lines do report the commands, exit codes,
  and output correctly.
- The model misjudges a criterion that expects a non-zero exit code. It
  reads `Command exited with code 1` as a failure.
- Each configuration ran 3 to 20 times on one host. The rates carry a wide
  error margin.
- Sampling used the llama-server defaults. Pi sent no temperature. A lower
  temperature was not measured.
- The task has three short criteria. Longer command output raises the
  prompt size and the output token count, and run time grows with both.
- `uv run --project <repo>` writes inside the repository. The first
  `uv run` created `.venv` in the worktree and rewrote `uv.lock` from
  version 0.3.10 to 0.3.11, because the lock on `main` is stale. The
  acceptance node must use `uv sync --frozen` with
  `UV_PROJECT_ENVIRONMENT` outside the repository. The variant B runs used
  that form and left `git status` clean.
- Pi has no sandbox. The bash tool can write inside the repository. One
  thinking run created a directory outside the temporary directory.
