# ADR 0002: Test policy

Status: Accepted

## Intent

A test shows that a behavior works. It fails when a later change breaks that behavior.

The author reads the code to find cases to add. The author never reads the code to drop a case.

No test asserts on the content or the existence of a file the repository ships.

## Test types

- A unit test drives a public module function with controlled inputs.
- A functional test drives the CLI boundary with real files, processes, and deterministic fake agents.

## Test interfaces

A test drives one of two interfaces:

- The CLI boundary, through `cli.main()`. One scenario runs the installed executable instead.
- A public module function.

A private helper that is worth a test of its own loses its leading underscore and becomes a public module function.

## Assertion rules

- A test asserts on parsed fields, not on the raw text of a record.
- A test asserts on the whole output text where that text is the public behavior.
- A test runs one scenario. It asserts the exit code, the output, and the record fields the scenario changes.
- A test does not compute an expected value with the code under test.
- A test does not assert an upper bound on a real duration.

## Configuration files

A test reads each workflow file and user configuration file from `tests/configs/`. Overrides change the keys that the scenario needs. A test of a file that does not parse as TOML writes the file text itself.

## Coverage

The full suite enforces 100% line and branch coverage. A single suite does not enforce it.

Coverage is a floor. Full coverage does not show that the tests are sufficient.
