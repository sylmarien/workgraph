# CHANGELOG

<!-- version list -->

## v10.3.0 (2026-12-31)

### Features

- Add the antigravity harness
  ([`5971dbb`](https://github.com/sylmarien/workgraph/commit/5971dbb6554f3678fba4aa4086b53d3c59b1d6c6))


## v10.2.0 (2026-12-31)

### Bug Fixes

- Mount the Copilot agent directory read-write in its container
  ([`3852d0a`](https://github.com/sylmarien/workgraph/commit/3852d0a5121b515787bab0d10373d112649d243c))

### Features

- Block hosts by name on the open network
  ([`efeba7b`](https://github.com/sylmarien/workgraph/commit/efeba7bdc342b124756adbca5f350331fa255b69))

- Check the budgets inside a branch
  ([`3a3e289`](https://github.com/sylmarien/workgraph/commit/3a3e289eca89e84cf637f7889956c29c966a1063))

- Draw one group of rows per branch in show-journal --graph
  ([`d2f7c24`](https://github.com/sylmarien/workgraph/commit/d2f7c2497cf0fc82d1b18fd5f54cb58201e6d248))

- Mount a path relative to the run working tree
  ([`afebc4d`](https://github.com/sylmarien/workgraph/commit/afebc4d9ec623b272056f174f547458ec088ed89))

- Run a prepare command before run and resume
  ([`83224ff`](https://github.com/sylmarien/workgraph/commit/83224ff23bf2148473b07db41bb5bd0791603ac0))

- Show each branch of a map node in status and the views
  ([`f5d9870`](https://github.com/sylmarien/workgraph/commit/f5d9870fa0faf2432d07bd178a6c6ac4026cae31))

- Take over an agent node of a fan-out
  ([`9e820e3`](https://github.com/sylmarien/workgraph/commit/9e820e31cb28484aed6e89289aec5f0bf7150a21))


## v10.1.0 (2026-12-28)

### Features

- Go on with the unfinished fan-out of a map node
  ([`b22fe0f`](https://github.com/sylmarien/workgraph/commit/b22fe0fdb5eafec8bc75885298a3d9fd530774a5))

- Run several nodes one after the other in a branch of a map node
  ([`5927688`](https://github.com/sylmarien/workgraph/commit/5927688e895f4f1c3be7b0d1e493e37685550ce5))


## v10.0.0 (2026-12-27)

### Bug Fixes

- Delete the wg-eco-opus workflow
  ([`831d35c`](https://github.com/sylmarien/workgraph/commit/831d35cf98dd87a1e56f37ebc4a10fbb1b01eca7))

- End a run when an interrupt arrives as its spawn threads start
  ([`333e3ec`](https://github.com/sylmarien/workgraph/commit/333e3ec5d72c0a6c09b6c5838652dcb2b6c2ccdd))

- Ignore each signal after the first interrupt
  ([`9bc8e80`](https://github.com/sylmarien/workgraph/commit/9bc8e804fce79dc4cc63f075800d5ba2f8d66c4f))

- Pass the effort of a Codex node with --effort
  ([`cddbe0a`](https://github.com/sylmarien/workgraph/commit/cddbe0a21d00e69efcb902abdde1dc4876eecfd4))

- Refuse a resume when the workflow file lacks a node of the stopped run
  ([`bfdcf47`](https://github.com/sylmarien/workgraph/commit/bfdcf47f72b4ffaf6bd3f5036fec25ae3d7ac470))

### Features

- Choose the outcome of a map node by its outcome entries
  ([`1e01a97`](https://github.com/sylmarien/workgraph/commit/1e01a97767509056b2bd60be0d0e1383a3bf167c))

- Give the outcome of an agent node with resume --outcome
  ([`e2ef47b`](https://github.com/sylmarien/workgraph/commit/e2ef47ba922ed3c5868ee24ca5ff4c92d031f809))

- Let a gate node declare its decisions
  ([`1d31838`](https://github.com/sylmarien/workgraph/commit/1d31838a86db0658a1062348c81a6c3211b07723))

- Let workflow nodes share settings and slots
  ([`92f9cbb`](https://github.com/sylmarien/workgraph/commit/92f9cbbc96630dbaac0d260e6401c83469f65488))

- Print the take-over line of a stopped run
  ([`ddb17ed`](https://github.com/sylmarien/workgraph/commit/ddb17edb067bb33576ce3898a4f4b8ae38ea0de5))

- Start a take-over with resume --interactive
  ([`d2b5246`](https://github.com/sylmarien/workgraph/commit/d2b5246f3ae0198ccd30431a7cf6cb0a79be9f76))

### Breaking Changes

- Every map node must declare `outcomes`. The loader refuses the key `resolve`. An older build
  refuses the new workflow files.


## v9.2.0 (2026-12-25)

### Bug Fixes

- Refuse keyctl in the containers of the node runs
  ([`8f36500`](https://github.com/sylmarien/workgraph/commit/8f36500ebfe1f16f401bb5b343f9df1725dfc306))

- Run wg-eco-pi on Claude Opus 5.6 and Claude Sonnet 5.6
  ([`5fac5e9`](https://github.com/sylmarien/workgraph/commit/5fac5e9ea643101ff31d19144f5e028c72d96464))

- Show the agent error message when a Claude spawn exits non-zero
  ([`b07b63f`](https://github.com/sylmarien/workgraph/commit/b07b63f664e34add46b05f930b15fdd29da59a10))

### Chores

- Name the Claude Code models of the workflows by family
  ([`7c7f882`](https://github.com/sylmarien/workgraph/commit/7c7f88267de446904bb0e52254adb73b3926130d))

### Features

- Pass the Codex argument list before resume
  ([`fa5aaec`](https://github.com/sylmarien/workgraph/commit/fa5aaec70e09fc28f00c8e271fbf296d28c140ba))


## v9.1.1 (2026-12-21)

### Bug Fixes

- Give the summary node only the StructuredOutput tool
  ([`f3b73df`](https://github.com/sylmarien/workgraph/commit/f3b73dfaa138c65d8c771e9ecceb1e1759854e20))


## v9.1.0 (2026-12-17)

### Features

- Add read-only paths to a read-write mount with a directory source
  ([`ae6206c`](https://github.com/sylmarien/workgraph/commit/ae6206cc5f26b815c37bc567f912f8192da43079))


## v9.0.0 (2026-12-16)

### Features

- Add outcome tones and show node runs by tone
  ([`ed02059`](https://github.com/sylmarien/workgraph/commit/ed02059e25608e239016e14619156eb056780f59))

- Choose the outcome of a command node by its exit code
  ([`2905eb7`](https://github.com/sylmarien/workgraph/commit/2905eb7ee899931193b7a6c017a33025072b34f0))

### Breaking Changes

- Every command node and script node must declare a non-empty `outcomes` list with one catch-all
  entry. A `workgraph` build without this change refuses the migrated workflow files.


## v8.0.0 (2026-12-15)

### Features

- Add the steer node and refuse the target ESCALATE
  ([`718f71e`](https://github.com/sylmarien/workgraph/commit/718f71e677d978c564aeedfbbeb68eae7c93e395))

### Breaking Changes

- The loader refuses `ESCALATE` as the target of an outcome. Target a steer node, `[nodes.<node>]
  steer = "<text>"`. The loader refuses `transitions` on a fanned-out node. Declare no
  `transitions`; an outcome other than `pass` counts as not passing. Exit code 3 no longer occurs;
  the park of a steer node exits 4. `workgraph resume` refuses a run that an older version stopped
  with an escalation. Run `workgraph run --discard`.


## v7.0.0 (2026-12-15)

### Features

- Add the wg-ds workflow that runs every agent node on Pi with DeepSeek V4.1 Flash
  ([`d398d5b`](https://github.com/sylmarien/workgraph/commit/d398d5b6cec425aab647f47297bed257c8b9dc4f))

- Check budgets at the end of a node run and add budget transitions
  ([`1d5515b`](https://github.com/sylmarien/workgraph/commit/1d5515bc37f9e81f861dd9384f7d194ecc5c75b0))

- Route outcomes through transition entries and change run values
  ([`9b30404`](https://github.com/sylmarien/workgraph/commit/9b30404dffca947f8eda17d736fd7163ffa0eac0))

### Breaking Changes

- `[nodes.<node>.limits] visits = <n>` maps to `[nodes.<node>.budget] visits = <n + 1>`, which
  allows the same number of rounds. `limits.reset = "<outcome>"` maps to `set = { <node>.visits = 0
  }` on the transition entry of that outcome. `transitions.LIMIT = "<target>"` maps to
  `[nodes.<node>.budget.transitions] visits = "<target>"`. A reached visit budget without a budget
  transition gives the budget stop (exit 5), and a hard limit kill without one gives the budget stop
  (exit 5). The `budget` event takes the place of the `limit` event. `CONTINUE` is a reserved name,
  and `LIMIT` is none. `workgraph resume` refuses a run that an older version stopped.


## v6.0.3 (2026-12-13)

### Bug Fixes

- Open the Orca viewer in a terminal tab from an Orca chat
  ([`6f492b3`](https://github.com/sylmarien/workgraph/commit/6f492b37d2ea3263ca9156e080d51227ea5b8a43))


## v6.0.2 (2026-12-13)

### Bug Fixes

- Add the GPT-6.3 Astra rates to the Codex price table
  ([`142d6ec`](https://github.com/sylmarien/workgraph/commit/142d6ec252a106080cb2ef537e8996b935113215))

- Document that codex exec resume rejects --approve-for-me
  ([`75f7efb`](https://github.com/sylmarien/workgraph/commit/75f7efbaea94a5a7b2b7327b9d066d220f64ad8c))

- End a proxy connection thread without a traceback when the proxy closes
  ([`0eecb78`](https://github.com/sylmarien/workgraph/commit/0eecb78f214fe4a37c70fc3710d54768921f0a67))

- Expect the budget stop at wait in the pending handoff test
  ([`b1ab0b1`](https://github.com/sylmarien/workgraph/commit/b1ab0b1e422a3846309ea1a9db322336cbd6694e))

- Let implement decide whether and how to use sub-agents
  ([`422aa10`](https://github.com/sylmarien/workgraph/commit/422aa10846735be95b27fc0000f79e9ed63dd244))

- Remove stale and conflicting rules from the agent instructions
  ([`8e37032`](https://github.com/sylmarien/workgraph/commit/8e370320c69d7032c83a82bcc83c8323a69f4c97))

- Show the agent error message when a spawn exits non-zero
  ([`197b617`](https://github.com/sylmarien/workgraph/commit/197b617d83cc7f354fa12c443f0a680544861eda))


## v6.0.1 (2026-12-10)

### Bug Fixes

- Attach provenance attestations to the PyPI upload
  ([`7adec99`](https://github.com/sylmarien/workgraph/commit/7adec99c07da7236f56da529b5a72de8f87e49d3))


## v6.0.0 (2026-12-10)

### Bug Fixes

- Act on a signal that a spawn thread receives
  ([`11e3dac`](https://github.com/sylmarien/workgraph/commit/11e3dac9972e67068627f1f53a59fa01bc6023fe))

- Allow 50 lines in a PR description
  ([`455ac16`](https://github.com/sylmarien/workgraph/commit/455ac1642d72bafcf4e6bad5225f16da3a9f2fca))

- Document the legacy configuration keys of a Codex -c item
  ([`f66a124`](https://github.com/sylmarien/workgraph/commit/f66a1247c7dff01fe1c780cc12b841fd6e316bc8))

- Limit a commit message and a PR description by words
  ([`6290ead`](https://github.com/sylmarien/workgraph/commit/6290ead2c4b546788b05463aea366aeb285860a9))

- Push the release commit with a GitHub App token
  ([`fccbd88`](https://github.com/sylmarien/workgraph/commit/fccbd88379ccefc02bc62dd29e52c10f23557b96))

- Put the Decisions section after the change sections of a PR description
  ([`aa655ec`](https://github.com/sylmarien/workgraph/commit/aa655ec2ecc17ba65afb18de088a1eaf95893995))

- Run pytest in 4 worker processes
  ([`740dab8`](https://github.com/sylmarien/workgraph/commit/740dab85815bcdbf7d1731e678840006e0ebeacc))

- Run the release job in the release environment
  ([`1735918`](https://github.com/sylmarien/workgraph/commit/1735918665b2741ccd00fd3ef8cb46fe57f0d4b2))

### Build System

- **deps**: Bump certifi from 2026.7.22 to 2026.10.18
  ([`2823abf`](https://github.com/sylmarien/workgraph/commit/2823abf686ac7d2813e108145a0a1b05e666f2d7))

- **deps**: Bump the uv group across 1 directory with 2 updates
  ([`f603836`](https://github.com/sylmarien/workgraph/commit/f603836765ac5203eb0a670c2146e60eaa98e207))

### Documentation

- Recommend the Codex argument that bounds connection retries
  ([`2b96f1f`](https://github.com/sylmarien/workgraph/commit/2b96f1fdb59b16884909c6b2e6aadc81454e8cd0))

### Features

- Pass workflow argument lists to the harness of each agent node
  ([`99aae99`](https://github.com/sylmarien/workgraph/commit/99aae9959ea1ae21fc63bc02bbbe3fbde18f6838))

- Publish releases to PyPI as workgraph-cli
  ([`ce3d28a`](https://github.com/sylmarien/workgraph/commit/ce3d28aef6a9f7a25c9debdba3906722a1628761))

- Remove the install and update skills
  ([`68fed4d`](https://github.com/sylmarien/workgraph/commit/68fed4dbb770e71daadcc17836d9deed01a03801))


## v5.1.0 (2026-12-07)

### Bug Fixes

- Cancel a spawn that an interrupt cuts during its start
  ([`4eb775b`](https://github.com/sylmarien/workgraph/commit/4eb775bfde497a99cf6fe7d75895d6a731950eed))

- Cover each harness module with its own unit test file
  ([`8a1e546`](https://github.com/sylmarien/workgraph/commit/8a1e546dcc1978278bef026daa0d13bec0ceaf05))

- Cut every fanned-out node run whose spawn ends during the cancellation
  ([`d004c65`](https://github.com/sylmarien/workgraph/commit/d004c6537a569c8fc5e3e34036e991da841bb5d3))

- Document the tool calls a Copilot agent node runs without allowed_tools
  ([`af1f2aa`](https://github.com/sylmarien/workgraph/commit/af1f2aa445819b4b9f4c9d6c4fbebd64ec09da4d))

- Drive workflow.py and user_configuration.py through public functions in unit tests
  ([`1df3683`](https://github.com/sylmarien/workgraph/commit/1df3683208ab758a3997923760f9fd5bfd3ac758))

- Fail a Codex node run on turn.failed only
  ([`557a11a`](https://github.com/sylmarien/workgraph/commit/557a11ae6678186ffc71889f2c19385732b6713b))

- Make private the module-level names that only their own module uses
  ([`a8ab365`](https://github.com/sylmarien/workgraph/commit/a8ab3652aeea5163b413a36a85324846863fe0a1))

- Move the tests of remove_run_records to unit tests and test validation and git
  ([`f4c0855`](https://github.com/sylmarien/workgraph/commit/f4c085514f11d6b7c6b663d43c480dd4546e4ad6))

- Replace the functional tests of resume and the instruction with unit tests
  ([`8192cf7`](https://github.com/sylmarien/workgraph/commit/8192cf781ef5096f746bc2945e43d2fa5f64d44f))

- Run each functional scenario through the workgraph executable
  ([`5592c7a`](https://github.com/sylmarien/workgraph/commit/5592c7a1c057f2f235e7191a4d53a50de8865698))

- State each reviewer observation on three labeled lines
  ([`697211c`](https://github.com/sylmarien/workgraph/commit/697211c86babd2b614a2b3d2a59df89536e6ebc9))

- State the actor of a test name and the level of a unit test in the test policy and the pipeline
  ([`9142c46`](https://github.com/sylmarien/workgraph/commit/9142c4638873e1fda8b4e045072da02e09e91810))

- State the rules for new tests in the test policy and the pipeline
  ([`5f13f75`](https://github.com/sylmarien/workgraph/commit/5f13f751775342c9d849bf0b1a4fceb033da752a))

- State the settled test policy in ADR 0002
  ([`85365d3`](https://github.com/sylmarien/workgraph/commit/85365d30286ea73396ae58db0dfac288948ddddc))

- Test show.py and graph.py through their public functions in unit tests
  ([`bbbf1d0`](https://github.com/sylmarien/workgraph/commit/bbbf1d024d7a092e70dd87583071827574c4c54b))

- Test the CLI through main() in tests/unit/test_cli.py
  ([`d8b6f7e`](https://github.com/sylmarien/workgraph/commit/d8b6f7ebf3474f529bc3e5e1f79af5a4d3661e9f))

- Test the sandboxing package through its public functions
  ([`b4b8b78`](https://github.com/sylmarien/workgraph/commit/b4b8b780068d228ec65c01e4413e4f9d8b1183f9))

- Test the spawn, the run record, and cancellation of run.py through run_workflow
  ([`d6da83c`](https://github.com/sylmarien/workgraph/commit/d6da83ce6a0526972851507d197bfbf5ed655c9f))

- Test the store, the handoff, and the map nodes as unit tests
  ([`f138b8c`](https://github.com/sylmarien/workgraph/commit/f138b8cb06de7cc4aea84b37070d5f855237cdcd))

- Test visit limits, time budgets, and cost budgets with unit tests
  ([`e9b9248`](https://github.com/sylmarien/workgraph/commit/e9b92483606074b45e3d586b8d089b233262df79))

- Unit test gates, routing, and escalation of a run
  ([`2a84d21`](https://github.com/sylmarien/workgraph/commit/2a84d213a94f319c850e819123857e9844f08824))

### Documentation

- The refine label, its body sections, and its Agent value
  ([`3602658`](https://github.com/sylmarien/workgraph/commit/36026581d6eab51077681c807cfa73e92ea6dd13))

### Features

- Add the wg-eco-opus workflow that runs implement on Opus
  ([`8dac444`](https://github.com/sylmarien/workgraph/commit/8dac444a6a01c3757f7b4154f2975bba573242f8))

- Fail the review on a suggestion and end at summary when implement makes no commit
  ([`3b46dac`](https://github.com/sylmarien/workgraph/commit/3b46dac6654b9656dcadcbbe2f6468a5fb3dbba9))

- Let implement decide four points itself and route blocked to ESCALATE
  ([`23c40d5`](https://github.com/sylmarien/workgraph/commit/23c40d58a8c0a38fb81f6736cbe8e4d8bb77b5f6))

- Print each finished row of the graph follow once
  ([`3b5f5f9`](https://github.com/sylmarien/workgraph/commit/3b5f5f9af1af51dcfc6cc033dae3a6b96efe9b6c))

- Request the outcome once after a spawn that reports none
  ([`3a1bfc5`](https://github.com/sylmarien/workgraph/commit/3a1bfc5af180ba6f16194a5121ed11b0c14d5c2a))

- Route a failed command of the pr node to ESCALATE
  ([`e219fa0`](https://github.com/sylmarien/workgraph/commit/e219fa02cebdd18c3432d675366fb655fcf3e41b))

### Refactoring

- Give each source module a folder of unit tests and split the test helpers by subject
  ([`7ccc0ff`](https://github.com/sylmarien/workgraph/commit/7ccc0ff813f168e200bbc62b672bfb7a7de4274d))


## v5.0.0 (2026-11-30)

### Bug Fixes

- Pass the agent prompt on every Codex resume
  ([`da7527c`](https://github.com/sylmarien/workgraph/commit/da7527cabc43107f41e7db8d54777221b979a2c9))

- Run the gate job of ci.yml before a release
  ([`8ca9705`](https://github.com/sylmarien/workgraph/commit/8ca97059adb0b5468b75f0f7d37ad90119942967))

### Features

- Relay direct TCP connections of a node run with hosts
  ([`abfc462`](https://github.com/sylmarien/workgraph/commit/abfc462e3830f392e7a0c89251ca250796255c77))

### Breaking Changes

- A node run with hosts now needs `ip` on PATH, and it ends with a spawn failure when a host entry
  port equals one of its loopback ports or the proxy port.


## v4.1.0 (2026-11-28)

### Bug Fixes

- Correct the exit code of an Amp error result line
  ([`8bc5962`](https://github.com/sylmarien/workgraph/commit/8bc5962dec53600b79bb60702ae9b79348db47f8))

- Count the cost of a node run that the hard limit kills
  ([`5b16d36`](https://github.com/sylmarien/workgraph/commit/5b16d36c60e7ee1a86578a1c976cfbf049f82232))

- End a container node run with a spawn failure on a podman error
  ([`7b7593c`](https://github.com/sylmarien/workgraph/commit/7b7593ceecd9a4b70c87c8829587870acc1a53a0))

- End a container node run with a spawn failure when catatonit cannot start the command
  ([`744b338`](https://github.com/sylmarien/workgraph/commit/744b3382c76909860d0683a58c65a93ba72511d4))

### Features

- Render a Codex MCP tool call as a transcript row
  ([`f02799b`](https://github.com/sylmarien/workgraph/commit/f02799bc8eecadf0260a23d6ad6db2200a554351))


## v4.0.0 (2026-11-27)

### Bug Fixes

- Disable Codex web search through the web_search key and the search app
  ([`d7a16e5`](https://github.com/sylmarien/workgraph/commit/d7a16e5eb867d791fe0849a99760db2deaa134de))

- Keep the agent session of a failed agent node run
  ([`955d7f6`](https://github.com/sylmarien/workgraph/commit/955d7f68538d79c7a5d4e1c077b094276262b347))

### Features

- Add the remove-run-records command
  ([`ba5ef48`](https://github.com/sylmarien/workgraph/commit/ba5ef484a31f2093016bc0750be1c9a4b26ce417))

- Spawn a script node's file through its shebang
  ([`e2cc38a`](https://github.com/sylmarien/workgraph/commit/e2cc38a7698932ac0fe72cd936985ef99354f053))

### Breaking Changes

- `script` takes the file name with its extension, such as `script = "check.sh"`. A script needs a
  shebang and the executable bit, and the load rejects a workflow file whose script lacks either.


## v3.0.0 (2026-11-27)

### Features

- Refuse the harness setting trust on a Copilot node
  ([`b7588e8`](https://github.com/sylmarien/workgraph/commit/b7588e8f1e8f0bb2e9aa527cc10efa936e52c22b))

### Breaking Changes

- A workflow whose Copilot node declares trust fails to load, and a trust default no longer reaches
  Copilot nodes.


## v2.0.0 (2026-11-27)

### Bug Fixes

- Release weekly and install the CLI from the Git repository
  ([`535644c`](https://github.com/sylmarien/workgraph/commit/535644cb754f0781cdee817197ebdf82167706fd))

- Resume a Codex session in the directory of the spawn
  ([`b4e4d66`](https://github.com/sylmarien/workgraph/commit/b4e4d669bf15e1f1240ce6e37151c2ce39080500))

### Features

- Follow the issue workflow of the automation pipeline
  ([`df098ba`](https://github.com/sylmarien/workgraph/commit/df098ba5756dd27985d9c34a9e60e644f56cb41d))

- Keep run records outside the target directory
  ([`b032d1e`](https://github.com/sylmarien/workgraph/commit/b032d1eca7af37892b2d06ac21edda83f0a8be69))

### Breaking Changes

- `.workgraph/run/` no longer exists, so a workflow file or an agent definition that names a path
  under it must name the new path, and a run that stopped before the upgrade does not resume.


## v1.4.0 (2026-11-24)

### Features

- Support the Amp CLI as a harness
  ([`adbb04b`](https://github.com/sylmarien/workgraph/commit/adbb04bd2a30cc8f40a3c8cd1aa585e2e56cdc2f))


## v1.3.0 (2026-11-24)

### Documentation

- Document the Copilot home login in the catalog
  ([`27400f7`](https://github.com/sylmarien/workgraph/commit/27400f71e0cb10400c7e65bd960e32143bd7e328))

### Features

- Add the GitHub Copilot CLI harness
  ([`993ed5a`](https://github.com/sylmarien/workgraph/commit/993ed5a7b322c1ddff5f7eaef619aeef54931150))

### Testing

- Check the outcome schema of every harness
  ([`f70ed04`](https://github.com/sylmarien/workgraph/commit/f70ed0489365d05b6337d307d95e29fd69c0a4d4))


## v1.2.0 (2026-11-24)

### Bug Fixes

- Stop a run on SIGINT when the process starts with SIGINT ignored
  ([`97bec44`](https://github.com/sylmarien/workgraph/commit/97bec440b43da4289b455ab81a6356f284fa5249))

### Features

- Add the wg-eco-pi workflow that runs every agent node on Pi
  ([`fc47f3f`](https://github.com/sylmarien/workgraph/commit/fc47f3f7f2f23b023acc57919d468b5268270143))

- Add the wg-pi workflow that runs every agent node on Pi
  ([`d3695fe`](https://github.com/sylmarien/workgraph/commit/d3695fe2603105ed6f96d061179fbad33df5feb1))


## v1.1.0 (2026-11-24)

### Features

- Resolve definitions from the levels only
  ([`e831729`](https://github.com/sylmarien/workgraph/commit/e8317296cf65dd48ad3872a77243d48ec5486779))


## v1.0.0 (2026-11-23)

### Features

- Pass entry variables to the container through an env file
  ([`91d7f4c`](https://github.com/sylmarien/workgraph/commit/91d7f4c02518d31ba4d5a481baeb6954c58b2292))

### Breaking Changes

- A variable entry whose value holds a line break, or whose line `<variable>=<value>` exceeds 65535
  bytes, now fails the start check. The user must change the user configuration file.


## v0.22.0 (2026-11-23)

### Features

- Quote --mount fields that hold a comma or a double quote
  ([`dc015b1`](https://github.com/sylmarien/workgraph/commit/dc015b170d88af54ad357ddee405ccd2bd4c14d7))


## v0.21.1 (2026-11-23)

### Bug Fixes

- Group the harness, view, and sandboxing modules into subpackages
  ([`044a98e`](https://github.com/sylmarien/workgraph/commit/044a98ece83aa1df1f7aba1847bef12fda5188ae))


## v0.21.0 (2026-11-23)

### Features

- Resolve files and configuration from the target, invocation, and home levels
  ([`6278d21`](https://github.com/sylmarien/workgraph/commit/6278d21d3e32fbd12295d32718cb11a5ad5147a1))


## v0.20.1 (2026-11-23)

### Bug Fixes

- Name docs/sandboxing.md among the reference pages in AGENTS.md
  ([`1bd9c64`](https://github.com/sylmarien/workgraph/commit/1bd9c649d06ac4848cb5ac27a2e17a1cdbc97a25))

### Documentation

- List the permissions of the GitHub tokens in the sandboxing setup
  ([`96d6ba4`](https://github.com/sylmarien/workgraph/commit/96d6ba4f92df46f0322212de9c06fd65884d24b9))


## v0.20.0 (2026-11-23)

### Documentation

- Give the pull request token of the catalog Issues read
  ([`4dafdab`](https://github.com/sylmarien/workgraph/commit/4dafdabffc22114bf30ba830ab3cee93165f684f))

- Name the container settings in the glossary and the catalog pages
  ([`04bbb18`](https://github.com/sylmarien/workgraph/commit/04bbb18f4b6ff4bcd177e6c9ad4524602d0f3baf))

### Features

- Declare the access of the bundled workflows with a documented catalog
  ([`a638ff8`](https://github.com/sylmarien/workgraph/commit/a638ff8fca737ecf22e25bbf6c6f3d63b298402e))

- Run nested containers in the test nodes of the bundled workflows
  ([`72ffe92`](https://github.com/sylmarien/workgraph/commit/72ffe92adb95000684f7dfc230c267bef3fa3db9))


## v0.19.0 (2026-11-22)

### Features

- Remove leftover containers before run and resume start a spawn
  ([`35e7539`](https://github.com/sylmarien/workgraph/commit/35e75394b387484d74f6cd0af01e68e709f09e53))


## v0.18.0 (2026-11-22)

### Features

- Pass variable entries of the access to the container of a node run
  ([`67408cb`](https://github.com/sylmarien/workgraph/commit/67408cb1ea461fb9e5177d35de4e7440b2020f83))


## v0.17.0 (2026-11-21)

### Features

- Forward loopback ports and open the network from a network rule
  ([`531bbbb`](https://github.com/sylmarien/workgraph/commit/531bbbbd1007e272dbbc7c048d939b498a12095d))


## v0.16.1 (2026-11-21)

### Bug Fixes

- Disallow the Monitor tool and send a non-empty description on every Claude spawn
  ([`58d236b`](https://github.com/sylmarien/workgraph/commit/58d236bdecc72a54b52887eb4a22327b44dd24e9))


## v0.16.0 (2026-11-21)

### Features

- Restrict node run egress to allowed hosts through a CONNECT proxy
  ([`987e0d0`](https://github.com/sylmarien/workgraph/commit/987e0d089a3c638a34c837509beca23403aa75c9))


## v0.15.2 (2026-11-20)

### Bug Fixes

- Add the GPT-6.2 Sol and GPT-6.2 Astra rates to the Codex price table
  ([`bc2a6fb`](https://github.com/sylmarien/workgraph/commit/bc2a6fbc533db30273bfd93a969c8a74fed34fa1))


## v0.15.1 (2026-11-20)

### Bug Fixes

- Make the working tree git directory writable for Codex in a linked worktree
  ([`d62dc17`](https://github.com/sylmarien/workgraph/commit/d62dc17e90ae897a8058ca05084563286ba13de0))


## v0.15.0 (2026-11-18)

### Features

- Add prepared mounts with include, exclude, and copy
  ([`f4f1e05`](https://github.com/sylmarien/workgraph/commit/f4f1e050437e0991f02655651da04ec06765f66e))


## v0.14.0 (2026-11-17)

### Features

- Run agent node spawns in podman containers with harness homes
  ([`5b57ed0`](https://github.com/sylmarien/workgraph/commit/5b57ed0e076091d24395c36f70025361d595388b))


## v0.13.0 (2026-11-16)

### Features

- Add the workflow-wt-orca skill
  ([`bb759ba`](https://github.com/sylmarien/workgraph/commit/bb759ba2b2aa63e4f67dfcea6e5304d8a20e6c32))


## v0.12.0 (2026-11-16)

### Features

- Add the workflow-view skill that opens the viewer pane by environment
  ([`9899d5a`](https://github.com/sylmarien/workgraph/commit/9899d5a2dcb404b0d6d801d87dd2c52658c553f3))


## v0.11.1 (2026-11-15)

### Bug Fixes

- Report the PR link when a run reaches END
  ([`241e513`](https://github.com/sylmarien/workgraph/commit/241e513e3f427067fbb09c51e2c28424824165fd))


## v0.11.0 (2026-11-15)

### Features

- Add the Codex harness setting trust
  ([`a0abfeb`](https://github.com/sylmarien/workgraph/commit/a0abfeb037ff84ddb54b3216f2bd7b38d4222517))


## v0.10.0 (2026-11-15)

### Documentation

- State the SELinux types of the paths that workgraph provides
  ([`5821817`](https://github.com/sylmarien/workgraph/commit/5821817f76a4d6f7f773960a4da9a30354c340f3))

### Features

- Run the wg workflow on claude-fable-5-2 by default
  ([`a606947`](https://github.com/sylmarien/workgraph/commit/a60694740105169e0a51904999434b7515afbf13))


## v0.9.0 (2026-11-15)

### Features

- Add the [groups] table to the catalog
  ([`c1af268`](https://github.com/sylmarien/workgraph/commit/c1af268a5c82373ca4059da3d255707ad5229de4))

### Testing

- Share the pass assertions of the container tests
  ([`9ede21d`](https://github.com/sylmarien/workgraph/commit/9ede21dd01239561b1130cd2e3f01dd172acf74d))


## v0.8.1 (2026-11-15)

### Bug Fixes

- Count the cost of each Pi cache warm
  ([`a7c448a`](https://github.com/sylmarien/workgraph/commit/a7c448a80be243d71aa3d9748d668f0528eb582d))


## v0.8.0 (2026-11-14)

### Features

- Mount the run working tree and the run git directory, and skip optional mounts
  ([`088e967`](https://github.com/sylmarien/workgraph/commit/088e967ea75740e8cd09d0dec6420a74b41ddbb9))


## v0.7.0 (2026-11-14)

### Features

- Run command and script nodes in podman containers
  ([`0776381`](https://github.com/sylmarien/workgraph/commit/0776381915d14b0773f0a150db453f78a2b73ccc))


## v0.6.10 (2026-11-14)

### Bug Fixes

- Make the run git directory writable for Codex agent nodes
  ([`c48ee22`](https://github.com/sylmarien/workgraph/commit/c48ee2291640a83b564cf6aba8e846cf4fd700a3))


## v0.6.9 (2026-11-14)

### Bug Fixes

- Ask Claude Code to run workgraph outside the sandbox
  ([`5a742b3`](https://github.com/sylmarien/workgraph/commit/5a742b3484138d5e26825cad415fa911a94a33a7))


## v0.6.8 (2026-11-14)

### Bug Fixes

- Count only the new cost of a resumed Codex spawn
  ([`21b2d32`](https://github.com/sylmarien/workgraph/commit/21b2d3276cdc3a1f67d4345176ba30aa185b1513))

### Refactoring

- Share the resumed-session cost rule through AgentInvocation
  ([`3d27188`](https://github.com/sylmarien/workgraph/commit/3d27188817e91375a0925094f3fec15d13a6202e))


## v0.6.7 (2026-11-14)

### Bug Fixes

- Install the Claude Code plugin with one shell command
  ([`6b617e9`](https://github.com/sylmarien/workgraph/commit/6b617e904888211a24422b5b2d9718051ed8c820))


## v0.6.6 (2026-11-13)

### Bug Fixes

- Disallow ScheduleWakeup on every Claude spawn
  ([`2b7bf87`](https://github.com/sylmarien/workgraph/commit/2b7bf87492623162e93e903bae0e5dc7cd28b35e))


## v0.6.5 (2026-11-13)

### Bug Fixes

- Run every Claude agent node with background tasks off
  ([`8f347e9`](https://github.com/sylmarien/workgraph/commit/8f347e98795f93636b8956314e3ac4b959cdb969))


## v0.6.4 (2026-11-13)

### Bug Fixes

- Remove the Claude Code timeout handling from the workflow skill
  ([`81c66d8`](https://github.com/sylmarien/workgraph/commit/81c66d853ac79079baff369634fc397ed4df033c))


## v0.6.3 (2026-11-13)

### Bug Fixes

- Add the GPT-6.1 Sol and GPT-6.1 Terra rates to the Codex price table
  ([`e7af95c`](https://github.com/sylmarien/workgraph/commit/e7af95c1a30391036ee3476ee177ee0651dde469))


## v0.6.2 (2026-11-09)

### Bug Fixes

- Make the bundled agent instructions work with a read-only run git directory
  ([`104664e`](https://github.com/sylmarien/workgraph/commit/104664e6f5c57a02367592d2dc877de8c681cd87))


## v0.6.1 (2026-11-09)

### Bug Fixes

- Write the Codex outcome schema into the run record
  ([`d84b0b9`](https://github.com/sylmarien/workgraph/commit/d84b0b954473c26c7c969da78462837cc2bb44df))


## v0.6.0 (2026-11-08)

### Features

- Pass a text to the node that a resume enters
  ([`bcc6a6e`](https://github.com/sylmarien/workgraph/commit/bcc6a6e5bc02a67ceb115dea0cd75249438bd482))


## v0.5.1 (2026-11-06)

### Bug Fixes

- Split agent stdout at newlines only ([#373](https://github.com/sylmarien/workgraph/pull/373),
  [`aad235d`](https://github.com/sylmarien/workgraph/commit/aad235d33067bdb231837f01158c037007dc942b))


## v0.5.0 (2026-11-02)

### Features

- Derive the release version from Conventional Commits prefixes
  ([`3ca1be3`](https://github.com/sylmarien/workgraph/commit/3ca1be343f81427a9fbc662f02ac207377328a6e))


## v0.4.11 (2026-11-02)

### Patch

- Add the sandboxing terms to the glossary
  ([`c0c2094`](https://github.com/sylmarien/workgraph/commit/c0c20948b7a4a9dc4e80628dea853fe054dd2040))


## v0.4.10 (2026-10-29)

### Patch

- Show sub-agent messages, permission denials, and web searches in show-node
  ([`e29a1f2`](https://github.com/sylmarien/workgraph/commit/e29a1f2af2202cfa77c4d2267b050784944d09d1))


## v0.4.9 (2026-10-29)

### Patch

- Kill every descendant of a cancelled spawn
  ([`02a58af`](https://github.com/sylmarien/workgraph/commit/02a58af58b77b489a265be6a9cabe72c92120cea))


## v0.4.8 (2026-10-27)

### Patch

- Document that a Claude resume keeps the agent definition of its first spawn
  ([`6ea3c42`](https://github.com/sylmarien/workgraph/commit/6ea3c42db704c4d992380daf7fe22aee4685740b))

- Remove the wg_codex workflow
  ([`f0269ce`](https://github.com/sylmarien/workgraph/commit/f0269cef5f859e55fcbcc217f21903166c428ffb))


## v0.4.7 (2026-10-26)

### Patch

- Deliver the agent prompt on stdin from a file
  ([`9eb2167`](https://github.com/sylmarien/workgraph/commit/9eb2167988a7a1f9e61c39d6aeb640b8248be702))


## v0.4.6 (2026-10-25)

### Patch

- Add a user configuration file with harness commands
  ([`9e6e66d`](https://github.com/sylmarien/workgraph/commit/9e6e66da5df23d8bd2cda0fcb85f47327dd264e2))


## v0.4.5 (2026-10-24)

### Patch

- Store the session cost of every agent node, whatever its harness
  ([`05b3a4a`](https://github.com/sylmarien/workgraph/commit/05b3a4ae36c61ac684e95ec7e2eb0cca7a5cc1ba))


## v0.4.4 (2026-10-24)

### Patch

- Pass a run context through the node run chain of run.py
  ([`902ab35`](https://github.com/sylmarien/workgraph/commit/902ab35057b6cdea2cdb709e3f46d82f4945fb65))


## v0.4.3 (2026-10-24)

### Patch

- Split long functions in src/workgraph into named functions
  ([`1623c59`](https://github.com/sylmarien/workgraph/commit/1623c591a148f9ce5761447a0889dd63cdd0fcfd))


## v0.4.2 (2026-10-23)

### Patch

- Wait for a starting run in show-journal and show-node
  ([`0ae6461`](https://github.com/sylmarien/workgraph/commit/0ae646173b492f00b21bff1887b65a14de7d2654))


## v0.4.1 (2026-10-23)

### Patch

- Run this repository's acceptance runs on Haiku 5.5 through Pi
  ([`647b714`](https://github.com/sylmarien/workgraph/commit/647b714a01ce3caa1e6f6968d50e532017fdf259))


## v0.4.0 (2026-10-23)


## v0.3.45 (2026-10-23)

### Patch

- Run this repository's acceptance runs on a local model
  ([`178f868`](https://github.com/sylmarien/workgraph/commit/178f868d5365ed882dd1e2628dc39b3d770d6cb3))


## v0.3.44 (2026-10-22)

### Patch

- Publish by squashing onto the merge base without a rebase
  ([`6810fdb`](https://github.com/sylmarien/workgraph/commit/6810fdb01fd70e73005b42533fdb200b2a7b1ab0))


## v0.3.43 (2026-10-22)

### Patch

- Replace code-review with four reviewers: spec, standards, overengineering, test
  ([`5dc6b75`](https://github.com/sylmarien/workgraph/commit/5dc6b753b1fda78bbefc3a3d6fe6b0dee1da1726))


## v0.3.42 (2026-10-22)

### Patch

- Add the acceptance check and validate its evidence
  ([`31bf914`](https://github.com/sylmarien/workgraph/commit/31bf9147554a1fc7c2988b5342b9175135287b6f))


## v0.3.41 (2026-10-22)

### Patch

- Run implement as task cycles of fresh test and implement sub-agents
  ([`d13f5dc`](https://github.com/sylmarien/workgraph/commit/d13f5dcfc05a30b8c839d05ad1115eefe04d3963))


## v0.3.40 (2026-10-21)

### Patch

- Keep uv.lock current in the release commit and require it in CI
  ([`bde04ab`](https://github.com/sylmarien/workgraph/commit/bde04ab5568867e1b627afc4401a63eb6e5e05ff))


## v0.3.39 (2026-10-21)

### Patch

- Route a defect through diagnose before design
  ([`29acf2c`](https://github.com/sylmarien/workgraph/commit/29acf2c04575922dd6d27187728b063a1f087882))


## v0.3.38 (2026-10-19)

### Patch

- Chain the plan to a numbered specification and validate it before implement
  ([`75aa3a5`](https://github.com/sylmarien/workgraph/commit/75aa3a5c5dd3920387cb63ce24fe8279bff3ef53))


## v0.3.37 (2026-10-19)

### Patch

- Run a script node's script resolved from the definition directories
  ([`4ce65b1`](https://github.com/sylmarien/workgraph/commit/4ce65b1b257e20fe1281957e6ba4b7c4eceacf9f))


## v0.3.36 (2026-10-19)

### Patch

- Render history from the facts the run record carries
  ([`71bdbe7`](https://github.com/sylmarien/workgraph/commit/71bdbe77a4b50c8d8185e1342de00480769975b4))


## v0.3.35 (2026-10-18)

### Patch

- Report a handoff from a failed command node run
  ([`39a0a03`](https://github.com/sylmarien/workgraph/commit/39a0a030835c11b5507c6ff3efa94e71f67605ee))


## v0.3.34 (2026-10-18)

### Patch

- Stop the run when an outcome routes to ESCALATE
  ([`a41aa00`](https://github.com/sylmarien/workgraph/commit/a41aa00b0f7e60a67ceb956793dcc324975ad107))


## v0.3.33 (2026-10-18)

### Patch

- Add store slots that deliver agent handoffs to later nodes
  ([`25b659c`](https://github.com/sylmarien/workgraph/commit/25b659c2ea3c1fb02e508e6a8b04e329fe08118d))


## v0.3.32 (2026-10-18)

### Patch

- Validate workflow shapes, closed key sets, and agent definitions at load
  ([`437878a`](https://github.com/sylmarien/workgraph/commit/437878a12b80a435cfab776ee3a0b8bf94ae38d3))


## v0.3.31 (2026-10-18)

### Patch

- Take the run lock before loading state and guard a stopped run
  ([`8d1734c`](https://github.com/sylmarien/workgraph/commit/8d1734ca1240e0006f8799cc90672c1b93185a4a))


## v0.3.30 (2026-10-18)

### Patch

- Own spawned process groups and record interrupts with their active time
  ([`7791533`](https://github.com/sylmarien/workgraph/commit/7791533c2df99d372dc7ecbcf4409123e50be3d7))


## v0.3.29 (2026-10-17)

### Patch

- Count the cost of every completed agent attempt and reject non-finite costs
  ([`c18c146`](https://github.com/sylmarien/workgraph/commit/c18c1461186323f77235cff5844a89c384430d6a))


## v0.3.28 (2026-10-17)

### Patch

- Parse an empty commit message in the release parser
  ([`1b3141c`](https://github.com/sylmarien/workgraph/commit/1b3141c44df72bb260508682dd0fb4c5bc43c820))


## v0.3.27 (2026-10-16)

### Patch

- Pass the PR body on stdin with --body-file -
  ([`67d8c49`](https://github.com/sylmarien/workgraph/commit/67d8c490becbb807738c46c1870635cb02357205))

- Replace state.json atomically and reject a malformed run state
  ([`2efcc1e`](https://github.com/sylmarien/workgraph/commit/2efcc1e25ce7ce6d1dd7ed330769693bfa26fe68))


## v0.3.26 (2026-10-16)

### Patch

- Add Pi as a third harness
  ([`8ebb1c4`](https://github.com/sylmarien/workgraph/commit/8ebb1c4a613bde92b692a8ef54d34230950de00c))


## v0.3.25 (2026-10-16)

### Patch

- Record head on the start and end events of every node run
  ([`2f8ce63`](https://github.com/sylmarien/workgraph/commit/2f8ce635d6e4c518c739469b4cad3e4f2132901d))


## v0.3.24 (2026-10-16)

### Patch

- Remove the plan gate from the bundled workflows
  ([`38129fc`](https://github.com/sylmarien/workgraph/commit/38129fcc0042b77f2497670406e5c9b738ce07fa))


## v0.3.23 (2026-10-16)

### Patch

- Report every fanned-out node's outcome and failure in the map node handoff
  ([`f9dbbae`](https://github.com/sylmarien/workgraph/commit/f9dbbaef4ec20005a17eee53f64326962e919874))


## v0.3.22 (2026-10-15)

### Patch

- Add workflow sanity checks and count the cost of failed agent spawns
  ([`85ba2c5`](https://github.com/sylmarien/workgraph/commit/85ba2c5bca878b8461edaf9943d94c369d3696bf))


## v0.3.21 (2026-10-14)

### Patch

- Assert on parsed record fields and fix the test environment
  ([`89c2a5a`](https://github.com/sylmarien/workgraph/commit/89c2a5aa9f3dd195c9793a2a84819b3e85d842d9))


## v0.3.20 (2026-10-14)

### Patch

- Split the tests into unit and functional suites
  ([`8828425`](https://github.com/sylmarien/workgraph/commit/882842523771582ec3f29f7b5c42be1aaee08a1d))


## v0.3.19 (2026-10-14)

### Patch

- Make targeted test runs pass and enforce the test interface policy
  ([`348c6a0`](https://github.com/sylmarien/workgraph/commit/348c6a0635996ae8f17a7e5ab52d943a7198251f))


## v0.3.18 (2026-10-03)

### Patch

- Request escalation for Codex workflow runs
  ([`3c48859`](https://github.com/sylmarien/workgraph/commit/3c488595c891c5d73df7a2d59c43e779b10163e5))


## v0.3.17 (2026-10-01)

### Patch

- Resume the agent session of a cut node run
  ([`b94880f`](https://github.com/sylmarien/workgraph/commit/b94880fdadfd41d23033141ba80e7281ed059d21))


## v0.3.16 (2026-10-01)

### Patch

- Release the run lock when the run process dies
  ([`b26c479`](https://github.com/sylmarien/workgraph/commit/b26c4792a76df435713b02dd5723392aec11242b))


## v0.3.15 (2026-10-01)

### Patch

- Store the agent session of an interrupted agent node run
  ([`8c93645`](https://github.com/sylmarien/workgraph/commit/8c936453084eff65243e81937a9b1699e331550a))


## v0.3.14 (2026-10-01)

### Patch

- Add a CLI version flag
  ([`3a076b6`](https://github.com/sylmarien/workgraph/commit/3a076b6d31550142a849079b867696950cb96056))

- Count only new Claude session cost
  ([`8fc5c02`](https://github.com/sylmarien/workgraph/commit/8fc5c0267652554a9d40a9542507904f47a6427a))


## v0.3.13 (2026-09-30)

### Patch

- Resume a run that the harness stops at its background time limit
  ([`3d09e7c`](https://github.com/sylmarien/workgraph/commit/3d09e7c0cc264e9fe862761dcc16f6343aaf72c7))


## v0.3.12 (2026-09-29)

### Patch

- Add a workflow-tmux skill with one viewer pane
  ([`fde0d1a`](https://github.com/sylmarien/workgraph/commit/fde0d1a6682e1485571c5c02eb8e8eb4cd9bf127))


## v0.3.11 (2026-09-29)

### Patch

- Add a wg-eco workflow that runs on Opus and Sonnet
  ([`dfedb7a`](https://github.com/sylmarien/workgraph/commit/dfedb7a4bc622ca90309b8cc56c87cdf3ad23379))


## v0.3.10 (2026-09-28)

### Patch

- State the minimum harness versions in the README
  ([`aa7363e`](https://github.com/sylmarien/workgraph/commit/aa7363ef5a305d9a21b23edb3a11b01425dfd7ce))


## v0.3.9 (2026-09-27)

### Patch

- Split the workflow-orca pane vertically
  ([`2d908d2`](https://github.com/sylmarien/workgraph/commit/2d908d2f4eefac89bf6d2bcc341e573133c4164e))


## v0.3.8 (2026-09-27)

### Patch

- Add the workflow-orca skill that follows the run in an Orca split pane
  ([`9b85e47`](https://github.com/sylmarien/workgraph/commit/9b85e47dae94236f3e3477bcd6f584de71c7bc3c))


## v0.3.7 (2026-09-27)

### Patch

- Add the list-workflows command
  ([`1d9e134`](https://github.com/sylmarien/workgraph/commit/1d9e1347637481d2f8cef4b49703870b9a62b29c))


## v0.3.6 (2026-09-27)

### Patch

- Rename the workgraph skill to workflow and stop relaying progress lines
  ([`6580fab`](https://github.com/sylmarien/workgraph/commit/6580fababc6549f39723f35fad57f5c5a603e25f))


## v0.3.5 (2026-09-26)

### Patch

- Rebase onto origin/main before squashing in the pr agent
  ([`a3793ec`](https://github.com/sylmarien/workgraph/commit/a3793eccfd4d1fec97bc3cbcd1de56345bbcc05b))


## v0.3.4 (2026-09-23)

### Patch

- Update the model names in the bundled wg and wg_codex workflows
  ([`7b4bdce`](https://github.com/sylmarien/workgraph/commit/7b4bdce35c3cd3d19df4ce5bb5c1ccd59fd5ce77))


## v0.3.3 (2026-09-20)

### Patch

- Publish releases to PyPI from the bump workflows
  ([`dc997f6`](https://github.com/sylmarien/workgraph/commit/dc997f6c3835568eb695ad09b1b4f11a73b37034))


## v0.3.2 (2026-09-07)

### Patch

- Add a wg_codex workflow that runs implement, summary, and pr on Codex
  ([`359ecf2`](https://github.com/sylmarien/workgraph/commit/359ecf2fdf87cf6bb0dbc82d6d4c303f5a0698af))


## v0.3.1 (2026-09-07)

### Patch

- Consolidate event recording and progress output
  ([`42d5446`](https://github.com/sylmarien/workgraph/commit/42d544646aaa8525aecd49232653c1ff9fccd82d))


## v0.3.0 (2026-09-07)

### Patch

- Bundle the wg workflow and agents in the package [skip release]
  ([`208290e`](https://github.com/sylmarien/workgraph/commit/208290e4f1ddc88cb51eb4cfddf53863b5ad84cb))


## v0.2.16 (2026-09-07)

### Patch

- Make the pr agent reference the issue in the commit message and PR body
  ([`6ff179f`](https://github.com/sylmarien/workgraph/commit/6ff179f613409ec257f2c9d65482074199cc5bdc))


## v0.2.15 (2026-09-07)

### Patch

- Show resumed sessions and fallbacks in show-node, show-journal, and --graph
  ([`c9005e5`](https://github.com/sylmarien/workgraph/commit/c9005e50963d10b82169cd2634b853e433991ce7))


## v0.2.14 (2026-09-07)

### Patch

- Add install and update skills to set up workgraph in the home directory
  ([`77e4ed1`](https://github.com/sylmarien/workgraph/commit/77e4ed1881d2e1c5671664f86698a0935eb10335))


## v0.2.13 (2026-09-07)

### Patch

- Define spawn in the glossary
  ([`51b409a`](https://github.com/sylmarien/workgraph/commit/51b409a717f699b27b7539b06a9e2ddcf69e1031))


## v0.2.12 (2026-09-06)

### Patch

- Resume the latest agent session of a node when the run re-enters it
  ([`800e6a5`](https://github.com/sylmarien/workgraph/commit/800e6a53af0d4b59c2289aecc2cf7d22fb5716bf))


## v0.2.11 (2026-09-06)

### Patch

- Post the implementation plan to the issue and read it from there
  ([`9f71cf3`](https://github.com/sylmarien/workgraph/commit/9f71cf386e3b69eacdea1bd42dd3bb9841b2b3a5))


## v0.2.10 (2026-09-06)

### Patch

- Report missing node run output files instead of tracebacks
  ([`b4c87ca`](https://github.com/sylmarien/workgraph/commit/b4c87ca49714a6f727232728e42c82911b0e12e6))


## v0.2.9 (2026-09-05)

### Patch

- Start the dev workflow at a design node that owns the agent brief
  ([`51f6f31`](https://github.com/sylmarien/workgraph/commit/51f6f31beef21a7f88b7251a360ba6076b715da3))


## v0.2.8 (2026-09-05)

### Patch

- Add the Daybreak models and aliases to the Codex price table
  ([`2436f1b`](https://github.com/sylmarien/workgraph/commit/2436f1bc2cbfd13c44019455cc80a1e756fd8442))


## v0.2.7 (2026-09-05)

### Patch

- Persist the state before a node run starts
  ([`f6b2162`](https://github.com/sylmarien/workgraph/commit/f6b2162651e14f64d909f2074d1f50effdf28ecc))


## v0.2.6 (2026-09-05)

### Patch

- Add per-harness settings to agent nodes
  ([`3c2413a`](https://github.com/sylmarien/workgraph/commit/3c2413a0debbd693dfb528407d26c6856303e871))


## v0.2.5 (2026-09-05)

### Patch

- Define harness setting in the glossary
  ([`a950467`](https://github.com/sylmarien/workgraph/commit/a95046787ebc71ea105af72437bb0101eb19f6c7))


## v0.2.4 (2026-09-05)

### Patch

- Package workgraph as a Codex plugin
  ([`0b47edd`](https://github.com/sylmarien/workgraph/commit/0b47eddb3cd9e10e6b37a6a7d556c2b268baf48c))


## v0.2.3 (2026-09-04)

### Patch

- Add Codex agent harness
  ([`7977c7c`](https://github.com/sylmarien/workgraph/commit/7977c7c2205ccf974ee2722d0ca43cf367bed760))


## v0.2.2 (2026-09-04)

### Patch

- Freeze the clock in the tests that measure a running duration
  ([`4ecf9d2`](https://github.com/sylmarien/workgraph/commit/4ecf9d2d179132ac917862191958a7b575b9a991))


## v0.2.1 (2026-09-03)

### Patch

- Split the README reference sections into one page per topic under docs/
  ([`8eb574b`](https://github.com/sylmarien/workgraph/commit/8eb574b9651deaf8523e168dec3dd5e10c21b37a))


## v0.2.0 (2026-09-03)


## v0.1.1 (2026-09-03)

### Patch

- Add manual-only workflows for minor and major version bumps
  ([`ee44eb6`](https://github.com/sylmarien/workgraph/commit/ee44eb64974b2b99ce97febd0eb6977a880fc15f))

- Allow triggering the patch-bump release manually
  ([`80766b8`](https://github.com/sylmarien/workgraph/commit/80766b8eefef165f9b0f4a3567060a25d3046504))

- Auto-bump the version on every merge to main
  ([`27e7b75`](https://github.com/sylmarien/workgraph/commit/27e7b75845efc9730db68817993cc0e6ec168f70))

- Rename the release workflow to bump-patch, matching its siblings
  ([`0d6fbce`](https://github.com/sylmarien/workgraph/commit/0d6fbced7c41d40f660417eded3972a0a875c790))

- Skip the automatic patch bump when the merge commit says [skip release]
  ([`48f2d58`](https://github.com/sylmarien/workgraph/commit/48f2d587aeab7bd7b9090a41bc08a5844c767853))


## v0.1.0 (2026-09-03)

- Initial Release
