# ADR 0002: Test policy

Status: Accepted

## Intent

A test shows that a behavior works. It fails when a later change breaks that behavior. A test that cannot fail goes.

The author reads the code to find cases to add. The author never reads the code to drop a case.

No test asserts on the content or the existence of a file the repository ships. The scripts of `.workgraph/scripts/` have no test.

## Test types

- A unit test drives a public module function with controlled inputs.
- A functional test drives the CLI boundary with real files, processes, and deterministic fake agents. It runs the `workgraph` executable of the project environment as a subprocess, one subprocess per CLI call.

A case that a single public module function decides is a unit test of that function: one input, one error case, or one format.

A unit test of `src/workgraph/cli.py` calls `cli.main()` once, for one case: one argument error, one output format, or one exit code. A functional test chains several CLI calls.

A unit test replaces a deleted functional test only when no remaining test shows the same behavior.

## Test interfaces

A test drives one of two interfaces:

- The CLI boundary. A unit test of `src/workgraph/cli.py` reaches it through `cli.main()`. A functional test reaches it through the `workgraph` executable.
- A public module function.

No change to the code of `src/workgraph/` serves a test. A private function does not become public for a test. A test reaches a private function through the public function that calls it.

No test looks for an internal name of workgraph, such as a thread name. No test replaces a function of workgraph.

Two tests of the same scenario through the same test interface become one test.

## Executables

A unit test may put a fake executable of `tests/fixtures/` on `PATH`: a harness. A unit test reaches the harness spawn code of `src/workgraph/run.py` this way. The fixtures that put a fake executable on `PATH` live in `tests/conftest.py`.

A unit test of container behavior runs real `podman`. The unit suite needs `podman`.

## Assertion rules

- A test asserts on parsed fields, not on the raw text of a record.
- A test asserts the whole text where workgraph writes that text. It does not check a part of it.
- A test runs one scenario. It asserts the exit code, the output, and the record fields the scenario changes. A functional test asserts the exit code and the output of each CLI call of its scenario.
- A test does not compute an expected value with the code under test.
- An expected value holds no name imported from `workgraph.*`. The test writes the path, the message, or the number as a literal.
- A test does not assert an upper bound on a real duration.

## Names

Each source module has one unit test file named after it, such as `tests/unit/test_cli.py`. A large module may split its tests by behavior under the same prefix, such as `test_run_gates.py`.

A test name states the behavior that a user or a caller sees.

## Configuration files

A test reads each workflow file and configuration file from `tests/configs/`. Overrides change the keys that the scenario needs. A test of a file that does not parse as TOML writes the file text itself.

## Coverage

The unit suite alone enforces 100% line and branch coverage. The functional suite enforces only that its scenarios pass.

Coverage is a floor. Full coverage does not show that the tests are sufficient.

## Code that no public function reaches

Code that no public function reaches is likely not needed. A pull request of its own deletes such code after the human confirms the deletion.

A branch that only an environment state reaches, such as a full disk, a signal, or a podman error, counts as reachable: the test sets up that state. No code gets `pragma: no cover`.
