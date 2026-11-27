# Reading keys and drawing an interactive list in the terminal

Research for issue #536, part of the map "Observe a run from its run record" (#534).

## Question

Which way to read keys and draw an interactive list in the terminal fits workgraph?
The list is the run picker: the user selects a run, and perhaps a node run of it.

The ticket asks four points for each option:

1. Whether it reads single keys and arrow keys, and whether it filters a list as the user types.
2. How a pytest test drives it without a human, within the 30 s limit of a test.
3. What it adds to the dependencies of workgraph.
4. How it combines with the `rich` output that the observe commands print after the selection.

## Method

The answers come from the official documentation and from the source of each installed package.
Each option was also run in a probe under pytest with `pytest-timeout` at 30 s.

The probes ran on Linux x86_64 with the uv-managed CPython 3.12.14, in a throwaway virtual
environment. The environment held `rich` 15.0.0, `textual` 8.2.8, `prompt_toolkit` 3.0.53,
`questionary` 2.1.1, `wcwidth` 0.9.5, `pytest` 9.2.0, and `pytest-timeout` 2.4.0. The `fzf` probe
used the release binary 0.75.0. The value of `TERM` was `xterm-256color`.

Each probe is the same picker: a query line, four rows, the arrow keys, typed text as a filter,
Enter to select. Every duration below is one measurement on one host.

## Sources

- [PY-tty] Python 3.12 documentation, `tty`: <https://docs.python.org/3.12/library/tty.html>.
- [PY-termios] Python 3.12 documentation, `termios`: <https://docs.python.org/3.12/library/termios.html>.
- [PY-curses] Python 3.12 documentation, `curses`: <https://docs.python.org/3.12/library/curses.html>.
- [PY-pty] Python 3.12 documentation, `pty`: <https://docs.python.org/3.12/library/pty.html>.
- [PBS] python-build-standalone documentation, "Behavior Quirks":
  <https://gregoryszorc.com/docs/python-build-standalone/main/quirks.html>.
- [UV] uv documentation, "Python versions": <https://docs.astral.sh/uv/concepts/python-versions/>.
- [XT] XTerm Control Sequences, section "PC-Style Function Keys":
  <https://invisible-island.net/xterm/ctlseqs/ctlseqs.html>.
- [R-console] rich documentation, "Console API": <https://rich.readthedocs.io/en/stable/console.html>.
- [R-prompt] rich documentation, "Prompt": <https://rich.readthedocs.io/en/stable/prompt.html>.
- [R-src] rich 15.0.0 source: `rich/console.py` (`Console.input`), `rich/live.py`.
- [T-test] Textual documentation, "Testing": <https://textual.textualize.io/guide/testing/>.
- [T-inline] Textual documentation, "Style and run inline apps":
  <https://textual.textualize.io/how-to/style-inline-apps/>.
- [T-src] textual 8.2.8 source and package metadata: `textual/app.py` (`App.run`, `App.run_test`).
- [PT-test] prompt_toolkit documentation, "Unit testing":
  <https://python-prompt-toolkit.readthedocs.io/en/stable/pages/advanced_topics/unit_testing.html>.
- [PT-src] prompt_toolkit 3.0.53 source and package metadata:
  `prompt_toolkit/shortcuts/choice_input.py`, `prompt_toolkit/application/application.py`,
  `prompt_toolkit/input/posix_utils.py`.
- [Q-types] questionary documentation, "Question Types":
  <https://questionary.readthedocs.io/en/stable/pages/types.html>.
- [Q-src] questionary 2.1.1 source and package metadata: `questionary/prompts/select.py`,
  `questionary/question.py`.
- [F-man] fzf 0.75.0 manual, printed by `fzf --man`.
- [F-readme] fzf README, sections "Linux packages" and "Binary releases":
  <https://github.com/junegunn/fzf/blob/master/README.md>.
- [WG] workgraph at `5c9378d`: `pyproject.toml`, `uv.lock`, `src/workgraph/cli.py`,
  `docs/adr/0002-test-policy.md`.
- [Probe] The probes of this research.

## Facts about workgraph that the comparison uses

- The runtime dependencies in `uv.lock` are six packages: `termaid`, `rich`, `markdown-it-py`,
  `mdurl`, `pygments`, and `tomlkit` [WG].
- `cli.py` already redraws frames in place for `show-journal --graph --follow`. The function
  `_print_frames` writes cursor escape sequences and prints each line through a `rich` `Console`.
  The command refuses to start when `sys.stdout.isatty()` is false [WG].
- A test drives `cli.main()` or a public module function. The full suite enforces 100% line and
  branch coverage [WG]. The coverage configuration does not measure child processes [WG]. A picker
  that only a child process can run is therefore not covered.

## Comparison

| Option | 1. Keys and filter | 2. Test without a human | 3. Dependencies | 4. With the `rich` output |
|---|---|---|---|---|
| `termios` with `tty` | Single keys and arrow keys: yes, workgraph decodes the escape sequences. Filter: yes, workgraph writes it. The probe is 62 lines. | In-process. The test puts a pseudo-terminal of `pty.openpty()` on `sys.stdin` and writes the keys. Under 0.1 s. | None. | `rich` draws the list and the output after it, with the same `Console` and the same styles. |
| `curses` | Single keys and arrow keys: yes, through terminfo. Filter: yes, workgraph writes it. The probe is 41 lines. | In-process only when the test body puts the pseudo-terminal on file descriptors 0 and 1. Otherwise a child process of `pty.fork()`. Under 0.1 s. | None. It needs a terminfo entry for the value of `TERM`. | `curses` draws on the alternate screen with its own attributes. It does not draw `rich` renderables. `rich` prints normally after `curses` ends. |
| `rich` alone | No. `rich` reads lines only. A numbered list and `IntPrompt.ask` need a number and Enter. | In-process. `IntPrompt.ask(stream=...)` reads a `StringIO`. Under 0.1 s. | None. | Same library. |
| `textual` | Yes. `Input` and `OptionList` give the filter with three handlers. | In-process. `App.run(headless=True, auto_pilot=...)` or `App.run_test()` with a `Pilot`. 0.3 s to 0.4 s per test. | 5 packages, about 3.8 MiB. | Textual depends on `rich`. The application ends before `rich` prints. |
| `prompt_toolkit` | Arrow keys: yes, with `choice()`. Filter: no ready widget. workgraph builds it from key bindings and a layout. | In-process. `create_pipe_input()` and `DummyOutput()`. Under 0.1 s. | 2 packages, about 4.9 MiB. | It draws with its own style system. `rich` prints normally after the prompt returns. |
| `questionary` | Yes. `select(..., use_search_filter=True)` moves with the arrow keys and filters as the user types. | In-process. The question takes `input=` and `output=` of prompt_toolkit. Under 0.1 s. | 3 packages, about 5.0 MiB. | Same as `prompt_toolkit`. |
| `fzf` | Yes. Fuzzy filter as the user types. | A child process only. The keys go through a controlling pseudo-terminal and depend on timing. 1.3 s to 3 s per test. The suite would use a fake `fzf` executable instead. | An external binary that the user installs. No Python package. | `fzf` prints the selected line on stdout. workgraph reads it and then prints with `rich`. |

## Standard library: `termios` with `tty`

### Keys and filter

`tty.setcbreak(fd)` clears the `ECHO` and `ICANON` flags and sets the minimum input to 1 byte
[PY-tty]. A read then returns each key when the user presses it. Since Python 3.12 the function
returns the saved terminal attributes [PY-tty]. `termios.tcsetattr` restores them [PY-termios].

An arrow key arrives as an escape sequence. The up key sends `ESC [ A` in normal mode and
`ESC O A` in application mode [XT]. The Escape key sends the single byte `ESC`. The reader
distinguishes them by waiting a short time for the next byte. The probe waits 0.05 s with
`select.select` [Probe].

The standard library has no list widget. workgraph writes the loop: filter the rows by the typed
text, clamp the cursor, redraw, read a key. The probe does it in 62 lines, of which about ten
decode the keys [Probe].

Three details matter:

- The picker uses cbreak mode, not raw mode. `tty.setraw` clears `OPOST` and `ISIG`.
  `tty.setcbreak` keeps both [Probe]. With `OPOST` the output of `rich` keeps its line ends. With
  `ISIG` the terminal still turns Ctrl+C into the interrupt signal.
- The picker passes `termios.TCSADRAIN` to `tty.setcbreak`. The default `termios.TCSAFLUSH`
  discards all queued input [PY-termios]. The probe confirms it: keys written before the mode
  change were lost with the default and were read with `TCSADRAIN` [Probe].
- The picker restores the attributes in a `finally` block, as the example of the `termios`
  documentation does [PY-termios].

The probe does not handle these cases. Each one is more code:

- A list longer than the terminal height. The picker must draw a window of rows.
- A change of the terminal size while the picker is open.
- A key that is a multi-byte UTF-8 character. The probe reads one byte at a time.

### Test

`pty.openpty()` returns the two file descriptors of a pseudo-terminal [PY-pty]. The test replaces
`sys.stdin` with a file on the terminal end, writes the key bytes to the other end, and calls the
function. The pseudo-terminal queues the bytes, so the test needs no thread and no wait.

```python
@pytest.fixture
def terminal(monkeypatch):
    controller, terminal_end = pty.openpty()
    monkeypatch.setattr(sys, "stdin", os.fdopen(terminal_end, "r", closefd=False))
    yield controller
    os.close(controller)
    os.close(terminal_end)


def test_typing_filters(terminal):
    os.write(terminal, b"bet\r")
    assert stdlib_picker.pick(ITEMS) == "run-beta"
```

Five probe tests passed in 0.15 s in total. They cover the arrow keys, the filter, Backspace,
Escape, and one child process started with `subprocess.Popen` on the pseudo-terminal [Probe].
`capsys` captured the drawn list in the in-process tests [Probe].

The slowest in-process test took 0.05 s. That test presses Escape, and the duration is the wait
that separates Escape from an arrow key [Probe].

The key decoder takes a file descriptor. It decoded an arrow key, a letter, and Escape from an
`os.pipe()` with no terminal [Probe]. A unit test can drive it that way.

### Dependencies

None. `tty` and `termios` are available on Unix only [PY-tty] [PY-termios]. workgraph targets
Linux only.

### With the `rich` output

`rich` draws the list. Two ways work:

- The cursor escape sequences that `_print_frames` already writes, with each row printed through
  the `Console` [WG]. The probe uses this way [Probe].
- `rich.live.Live`. In cbreak mode a `Live` with `transient=True` drew the list, erased it on exit,
  and the next `Console.print` took its place [Probe].

Each row is a `rich` `Text`, like the lines of the observe commands. After the picker restores the
terminal attributes, the observe command prints as it does today.

## Standard library: `curses`

### Keys and filter

`curses.wrapper` turns on cbreak mode, turns off echo, and enables the keypad [PY-curses]. With the
keypad enabled, `window.get_wch()` returns a character for most keys and an integer such as
`curses.KEY_UP` for a special key [PY-curses]. The filter loop is workgraph's own code, as with
`termios`. The probe is 41 lines [Probe].

`curses` maps the escape sequences through the terminfo entry of `TERM`. The entry of
`xterm-256color` declares `ESC O B` for the down key. The probe sent `ESC [ B` and `curses` did not
return `KEY_DOWN`. It returned `KEY_DOWN` for `ESC O B` [Probe].

`curses.setupterm` raised `could not find terminal` for a `TERM` value without a terminfo entry
[Probe]. uv installs the python-build-standalone distributions of CPython [UV]. These
distributions do not use the system libraries to read the terminfo database. They look for it at
fixed paths: `/etc/terminfo`, `/lib/terminfo`, and `/usr/share/terminfo` on Linux [PBS].

The default delay that separates Escape from an escape sequence was 1000 ms [Probe].
`curses.set_escdelay` changes it [PY-curses].

### Test

`curses` reads file descriptor 0 and writes file descriptor 1. Replacing `sys.stdin` is not enough:
`curses.wrapper` raised a `curses.error` [Probe].

Two ways passed:

- A child process of `pty.fork()`, which connects the standard input and output of the child to a
  pseudo-terminal [PY-pty]. Each test took 0.04 s [Probe]. The coverage of workgraph does not
  measure it.
- In-process, when the test body copies the pseudo-terminal onto file descriptors 0 and 1 with
  `os.dup2` and restores them. Two tests passed in 0.02 s [Probe]. The same code in a fixture
  failed with `cbreak() returned ERR` under the output capture of pytest, and passed with
  `pytest -s` [Probe]. The probe did not confirm the cause.

### Dependencies

None in Python. The host needs a terminfo entry for the value of `TERM`.

### With the `rich` output

`curses` switched to the alternate screen and cleared it [Probe]. It draws with its own attributes
and color pairs. It does not draw a `rich` `Text`, so the picker would restate the styles of the
observe commands. After `curses.endwin` the terminal returned to the normal screen, and `rich`
printed the result there [Probe].

## `rich`

### Keys and filter

`rich` reads no single key. `Console.input` calls the built-in `input()`, `getpass.getpass`, or
`stream.readline()` [R-src]. No file of the package imports `termios`, `tty`, `curses`, or
`msvcrt` [R-src]. The documentation describes `Console.input` as working like the built-in
`input()` [R-console]. The prompt classes loop until the user enters one of the choices
[R-prompt]. The assumption of the ticket holds.

With `rich` alone the picker is a numbered list and `IntPrompt.ask`. The user types a number and
Enter. There are no arrow keys and no filter as the user types.

### Test

`IntPrompt.ask(..., stream=io.StringIO("9\n3\n"))` rejected `9`, accepted `3`, and took 0.01 s
[Probe].

### Dependencies and output

None. The prompt and the output use the same `Console`.

## `textual`

### Keys and filter

Textual is an application framework with widgets. An `Input` and an `OptionList` with three
handlers gave the arrow keys and the filter [Probe]. `App.run(inline=True)` runs the application
below the prompt instead of on the full screen [T-inline] [T-src].

### Test

`App.run_test()` is an async context manager that returns a `Pilot`. It runs the application in
headless mode with a simulated size of (80, 24). `pilot.press` sends keys [T-test]. The
documentation uses `pytest-asyncio`, which is a new development dependency [T-test].

`App.run(headless=True, auto_pilot=...)` is synchronous and needs no plugin [T-src]. Two probe
tests passed this way. They took 0.44 s and 0.33 s [Probe].

### Dependencies

Textual requires `rich`, `markdown-it-py[linkify]`, `mdit-py-plugins`, `platformdirs`, `pygments`,
and `typing-extensions` [T-src]. Five packages are new for workgraph: `textual`, `linkify-it-py`,
`mdit-py-plugins`, `platformdirs`, and `typing-extensions`. Their installed size is about 3.8 MiB
without bytecode [Probe]. `import textual.app` took 106 ms, against 23 ms for `import rich.console`
[Probe].

### With the `rich` output

`App.run` returns the value given to `App.exit`. The observe command then prints with `rich` as it
does today. The probe did not run Textual on a real terminal.

## `prompt_toolkit`

### Keys and filter

`prompt_toolkit.shortcuts.choice` shows a list of options and selects with the arrow keys and
Enter [PT-src] [Probe]. It has no filter parameter [PT-src]. A filter as the user types needs a
custom `Application` with key bindings and a layout. The probe did not build one.

### Test

The documentation gives the way: `create_pipe_input()` for the keys, `DummyOutput()` for the
output, and `create_app_session(input=..., output=...)` when the code cannot pass them down
[PT-test]. A `choice` test passed in 0.02 s [Probe].

### Dependencies

Two new packages: `prompt_toolkit` and `wcwidth` [PT-src]. Their installed size is about 4.9 MiB
without bytecode, of which `wcwidth` is 3.6 MiB [Probe].

prompt_toolkit handles a change of the terminal size through `SIGWINCH`, and it decodes the input
as UTF-8 with an incremental decoder [PT-src].

### With the `rich` output

prompt_toolkit draws with its own formatted text and styles, not with `rich`. `choice` does not use
the full screen [PT-src]. After it returns, `rich` prints normally.

## `questionary`

### Keys and filter

`questionary.select` selects one item of a list with the arrow keys [Q-types]. With
`use_search_filter=True`, typed text keeps only the choices that contain it. The option requires
`use_jk_keys=False` [Q-src]. This is the only library of the comparison that gives the whole
picker in one call.

### Test

The question accepts `input=` and `output=` and passes them to prompt_toolkit. `unsafe_ask()`
raises `KeyboardInterrupt` on Ctrl+C. `ask()` catches it, prints a message, and returns `None`
[Q-src]. Three probe tests with `create_pipe_input()` and `DummyOutput()` passed in 0.01 s each
[Probe].

### Dependencies

Three new packages: `questionary`, `prompt_toolkit`, and `wcwidth` [Q-src]. Their installed size is
about 5.0 MiB without bytecode [Probe]. `import questionary` took 60 ms [Probe].

### With the `rich` output

The same as `prompt_toolkit`. The styles of the list are prompt_toolkit styles, so the picker does
not reuse the `rich` styles of the observe commands.

## `fzf`

### Keys and filter

`fzf` is an interactive filter program for any kind of list [F-man]. It reads the list on stdin,
reads the keys on `/dev/tty` by default, and prints the selected line on stdout [F-man] [Probe].
`--height` draws it below the cursor instead of on the full screen, and `--ansi` processes color
codes in the list [F-man]. The exit status is 0 for a selection, 1 for no match, 2 for an error,
and 130 for Ctrl+C or Escape [F-man].

### Test

`fzf --filter` does not start the interactive finder [F-man]. It returned the matching line with no
terminal [Probe]. That mode does not exercise the keys.

The interactive finder needs a controlling terminal. Without one it printed
`inappropriate ioctl for device` [Probe]. A child of `pty.fork()` has one [PY-pty]. The result of
the probe depended on timing [Probe]:

- Keys written before `fzf` started were lost. `fzf` waited until the probe killed it after 5 s.
- The query and Enter in one write selected the first row, not the match, in every run.
- The query, a pause of 1.5 s, then Enter selected the match in three runs of three.
- Arrow keys written 0.3 s after the start selected the right row in one run of two. Written
  1.5 s after the start, they selected it in three runs of three.
- A test took 1.3 s to 3 s.

`--listen` starts an HTTP server that accepts actions [F-man]. The probe did not try it.

workgraph's own test would not run the real `fzf`. It would put a fake `fzf` executable on `PATH`.
That test covers the call and the handling of the exit status. It does not cover the interaction.

### Dependencies

`fzf` is a Go binary, not a Python package. The user installs it with the package manager of the
distribution or from a binary release [F-readme]. The release binary is 5.3 MiB [Probe]. workgraph
needs a behavior for a host without `fzf`: an error, or a second picker.

### With the `rich` output

workgraph formats one line per run, starts `fzf`, and maps the selected line back to the run. The
list is drawn by `fzf`, with colors only through ANSI codes and `--ansi`. After `fzf` exits, `rich`
prints normally.

## Recommendation

Read the keys with `termios` and `tty` from the standard library, and draw the list with `rich`.

The reasons:

- It adds no dependency. The whole probe is 62 lines, and workgraph avoids a dependency for that
  amount of code.
- A test drives it in-process through a pseudo-terminal on `sys.stdin`, in under 0.1 s, with no
  wait on a child process. The 100% coverage floor holds without a new coverage setup.
- The rows are `rich` `Text` objects, drawn with the `Console` and the escape sequences that
  `_print_frames` already uses. The picker and the observe output share their styles.
- `termios` is always present on Linux, and it does not read terminfo.

`curses` is also in the standard library, but it does not draw `rich` renderables, it needs a
terminfo entry, and its in-process test must replace file descriptors 0 and 1.

`questionary` is the alternative when workgraph does not want to own the key handling. It gives the
arrow keys and the filter in one call, and prompt_toolkit under it handles the terminal size change
and multi-byte keys. It costs three packages and its own styles.

`rich` alone is the fallback that needs no key reading: a numbered list and a typed number. It does
not meet the first point of the ticket.

## Not verified

- No probe ran on a real terminal emulator with a human. Every probe ran on a pseudo-terminal.
- The Textual inline mode and the appearance of each library on screen were not observed.
- The handling of the terminal size change and of multi-byte keys in prompt_toolkit comes from its
  source, not from a probe.
- Whether `questionary.select` scrolls a list longer than the terminal height was not checked.
- Why the `curses` fixture failed under the output capture of pytest was not confirmed.
- The `fzf` option `--listen` was not tried as a way to drive a test.
- The durations and sizes are single measurements on one host.
