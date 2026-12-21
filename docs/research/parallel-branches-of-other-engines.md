# How other workflow engines declare parallel branches of several steps

Research for issue #726, part of the map #725.

## Question

How do AWS Step Functions, LangGraph, Argo Workflows, and GitHub Actions declare parallel branches that hold several steps? How does each engine compute one result from the results of the branches?

Conventions of this file:

- "Branch" means one of the parallel parts. "Step" means one unit of work inside a branch. An engine's own term keeps the spelling of its documentation.
- Text between curly quotation marks is a verbatim quote from the cited page. A quote drops the link markup and the bold markup of the page. It keeps the code markup only where the text needs it.
- A code example is marked as copied, shortened, or assembled.
- The file reports what the documentation states. It holds no recommendation.

## Sources

All pages were read on 2026-12-21.

AWS Step Functions:

- [S1] Amazon States Language (specification). https://states-language.net/spec.html
- [S2] Parallel workflow state. https://docs.aws.amazon.com/step-functions/latest/dg/state-parallel.html
- [S3] Map workflow state. https://docs.aws.amazon.com/step-functions/latest/dg/state-map.html
- [S4] Using Map state in Inline mode in Step Functions workflows. https://docs.aws.amazon.com/step-functions/latest/dg/state-map-inline.html
- [S5] Using Map state in Distributed mode for large-scale parallel workloads in Step Functions. https://docs.aws.amazon.com/step-functions/latest/dg/state-map-distributed.html
- [S6] Handling errors in Step Functions workflows. https://docs.aws.amazon.com/step-functions/latest/dg/concepts-error-handling.html
- [S7] ResultWriter (Map). https://docs.aws.amazon.com/step-functions/latest/dg/input-output-resultwriter.html
- [S8] Viewing a Distributed Map Run execution in Step Functions. https://docs.aws.amazon.com/step-functions/latest/dg/concepts-examine-map-run.html
- [S9] Iterate a loop with a Lambda function in Step Functions. https://docs.aws.amazon.com/step-functions/latest/dg/tutorial-create-iterate-pattern-section.html
- [S10] Step Functions service quotas. https://docs.aws.amazon.com/step-functions/latest/dg/service-quotas.html

LangGraph (Python documentation):

- [S11] Graph API overview. https://docs.langchain.com/oss/python/langgraph/graph-api
- [S12] Build sequences, branches, and loops. https://docs.langchain.com/oss/python/langgraph/graph-api-control-flow
- [S13] Use Send and Command. https://docs.langchain.com/oss/python/langgraph/graph-api-send-command
- [S14] Subgraphs. https://docs.langchain.com/oss/python/langgraph/use-subgraphs
- [S15] Fault tolerance. https://docs.langchain.com/oss/python/langgraph/fault-tolerance
- [S16] Checkpointers. https://docs.langchain.com/oss/python/langgraph/checkpointers
- [S17] INVALID_CONCURRENT_GRAPH_UPDATE. https://docs.langchain.com/oss/python/langgraph/errors/INVALID_CONCURRENT_GRAPH_UPDATE
- [S18] LangGraph runtime. https://docs.langchain.com/oss/python/langgraph/pregel
- [S19] Source file `libs/langgraph/langgraph/pregel/_runner.py`, branch `main` of the first-party repository. https://github.com/langchain-ai/langgraph/blob/main/libs/langgraph/langgraph/pregel/_runner.py

Argo Workflows (version `latest` of the documentation):

- [S20] Steps. https://argo-workflows.readthedocs.io/en/latest/walk-through/steps/
- [S21] DAG. https://argo-workflows.readthedocs.io/en/latest/walk-through/dag/
- [S22] How DAG and Steps Templates Run. https://argo-workflows.readthedocs.io/en/latest/dag-and-steps-execution/
- [S23] Loops. https://argo-workflows.readthedocs.io/en/latest/walk-through/loops/
- [S24] Recursion. https://argo-workflows.readthedocs.io/en/latest/walk-through/recursion/
- [S25] Enhanced Depends Logic. https://argo-workflows.readthedocs.io/en/latest/enhanced-depends-logic/
- [S26] Field Reference. https://argo-workflows.readthedocs.io/en/latest/fields/
- [S27] Workflow Variables. https://argo-workflows.readthedocs.io/en/latest/variables/
- [S28] Retries. https://argo-workflows.readthedocs.io/en/latest/retries/
- [S29] Lifecycle-Hook. https://argo-workflows.readthedocs.io/en/latest/lifecyclehook/
- [S30] Core Concepts. https://argo-workflows.readthedocs.io/en/latest/workflow-concepts/
- [S31] Inline Templates. https://argo-workflows.readthedocs.io/en/latest/inline-templates/
- [S32] Conditional Artifacts and Parameters. https://argo-workflows.readthedocs.io/en/latest/conditional-artifacts-parameters/
- [S33] Exit handlers. https://argo-workflows.readthedocs.io/en/latest/walk-through/exit-handlers/
- [S34] Retrying Failed or Errored Steps. https://argo-workflows.readthedocs.io/en/latest/walk-through/retrying-failed-or-errored-steps/

GitHub Actions:

- [S35] Workflow syntax for GitHub Actions. https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-syntax
- [S36] Running variations of jobs in a workflow. https://docs.github.com/en/actions/how-tos/write-workflows/choose-what-workflows-do/run-job-variations
- [S37] Reuse workflows. https://docs.github.com/en/actions/how-tos/reuse-automations/reuse-workflows
- [S38] Reusing workflow configurations (reference). https://docs.github.com/en/actions/reference/workflows-and-actions/reusing-workflow-configurations
- [S39] Reusing workflow configurations (concept). https://docs.github.com/en/actions/concepts/workflows-and-actions/reusing-workflow-configurations
- [S40] Evaluate expressions in workflows and actions. https://docs.github.com/en/actions/reference/workflows-and-actions/expressions
- [S41] Contexts reference. https://docs.github.com/en/actions/reference/workflows-and-actions/contexts

## AWS Step Functions

Step Functions has two states that run branches. The `Parallel` state runs different branches on the same input. The `Map` state runs one definition once per item. The specification says: “The Parallel State applies multiple different state-machine branches to the same input, while the Map State applies a single state machine to multiple input elements.” [S1]

### Declaration of a branch of several steps

`Parallel` state:

- The `Branches` field is an array. Each element is one branch. “A Parallel State MUST contain a field named "Branches" which is an array whose elements MUST be objects. Each object MUST contain fields named "States" and "StartAt" whose meanings are exactly like those in the top level of a State Machine.” [S1]
- A branch is a whole state machine, so it holds any number of states. The developer guide describes `Branches` as “An array of objects that specify state machines to execute in parallel.” [S2]
- The branch starts at the state that `StartAt` names. [S1]

`Map` state:

- The `ItemProcessor` field holds the definition that runs once per item. “A Map State MUST contain an object field named "ItemProcessor" (or deprecated "Iterator") which MUST contain fields named "States" and "StartAt", whose meanings are exactly like those in the top level of a State Machine.” [S1]
- The specification names each run of the definition an "iteration". [S1]
- `ItemProcessor.ProcessorConfig.Mode` selects the mode. `INLINE` is the default: “This field defaults to INLINE, which uses the Map state in Inline mode.” [S4] The other value is `DISTRIBUTED`: “Mode – Set to DISTRIBUTED to use the Map state in Distributed mode.” [S5]
- In Inline mode, the iterations run inside the execution that holds the `Map` state. The mode “supports up to 40 concurrent iterations”. [S3]
- In Distributed mode, “the Map state runs each iteration as a child workflow execution, which enables high concurrency of up to 10,000 parallel child workflow executions.” [S3]
- `MaxConcurrency` limits the number of iterations that run at the same time. The default is zero, “which places no limit on invocation parallelism”. [S1]

Example of a `Parallel` state. It is assembled from the example of [S1]. The state `CheckAddress` and its `Resource` are added here to show a branch of two states.

```json
"LookupCustomerInfo": {
  "Type": "Parallel",
  "Branches": [
    {
      "StartAt": "LookupAddress",
      "States": {
        "LookupAddress": {
          "Type": "Task",
          "Resource": "arn:aws:lambda:us-east-1:123456789012:function:AddressFinder",
          "Next": "CheckAddress"
        },
        "CheckAddress": {
          "Type": "Task",
          "Resource": "arn:aws:lambda:us-east-1:123456789012:function:AddressChecker",
          "End": true
        }
      }
    },
    {
      "StartAt": "LookupPhone",
      "States": {
        "LookupPhone": {
          "Type": "Task",
          "Resource": "arn:aws:lambda:us-east-1:123456789012:function:PhoneFinder",
          "End": true
        }
      }
    }
  ],
  "Next": "NextState"
}
```

Example of a `Map` state, copied from the JSONPath example of [S1]:

```json
"Validate-All": {
  "Type": "Map",
  "InputPath": "$.detail",
  "ItemsPath": "$.shipped",
  "MaxConcurrency": 0,
  "ItemProcessor": {
    "StartAt": "Validate",
    "States": {
      "Validate": {
        "Type": "Task",
        "Resource": "arn:aws:lambda:us-east-1:123456789012:function:ship-val",
        "End": true
      }
    }
  },
  "ResultPath": "$.detail.shipped",
  "End": true
}
```

### End of a branch

- A branch ends when it reaches a terminal state. “A Parallel State causes the interpreter to execute each branch starting with the state named in its "StartAt" field, as concurrently as possible, and wait until each branch terminates (reaches a terminal state) before processing the Parallel State's "Next" field.” [S1]
- The marker is explicit. “The term "Terminal State" means a state with { "End": true }, or a state with { "Type": "Succeed" }, or a state with { "Type": "Fail" }.” [S1]
- Every other state names its successor. “All non-terminal states MUST have a "Next" field, except for the Choice State.” [S1]
- A `Succeed` state ends only its branch. “Unlike a Fail State, a Succeed State within a Parallel merely terminates its own branch.” [S1] The same sentence exists for the `Map` state: “Unlike a Fail State, a Succeed State within a Map merely terminates its own iteration.” [S1]
- A branch can hold several terminal states. “Parallel branches and Map iterations can return results to the outer scope through the state output of one of its terminal states.” [S1]

### Loop inside a branch

- A state of a branch transitions only to a state of the same branch. “A state in a Parallel State branch "States" field MUST NOT have a "Next" field that targets a field outside of that "States" field. A state MUST NOT have a "Next" field which matches a state name inside a Parallel State branch’s "States" field unless it is also inside the same "States" field.” [S1]
- The specification restates the rule: “Put another way, states in a branch’s "States" field can transition only to each other, and no state outside of that "States" field can transition into it.” [S1]
- The developer guide states the same rule: “Each branch must be self-contained.” [S2]
- The `Map` state has the same rule. “States within the ItemProcessor field can only transition to each other. No state outside the ItemProcessor field can transition to a state within it.” [S4]
- The specification holds no rule that forbids a transition to an earlier state. It requires only that `Next` names a state: “The value of the "Next" field MUST exactly and case-sensitively match the name of another state.” [S1]
- The developer guide shows a loop at the top level of a state machine. The tutorial describes “IsCountReached – A choice state that continues the loop or proceeds to Done state, based on the value returned from your Iterator function.” [S9]
- The documentation does not state in words that a branch may hold a loop. It says only that `States` and `StartAt` of a branch have meanings “exactly like those in the top level of a State Machine”. [S1]
- A quota bounds the length of an execution. The quota is “25,000 events in a single state machine execution history. If the execution history reaches this quota, the execution will fail.” [S10]

### One result from the results of the branches

Data result of a `Parallel` state:

- The result is an array in the order of the declaration. “The Parallel State generates a result which is an array with one element for each branch containing the output from that branch. The elements of the output array correspond to the branches in the same order that they appear in the "Branches" array. There is no requirement that all elements be of the same type.” [S1]
- Fields of the `Parallel` state reshape the array. In JSONata: “A JSONata Parallel State MAY have an "Output" field whose value, if present, will become the state output. If "Output" is not provided, the state output is the result, meaning the output array containing the branch outputs.” [S1] In JSONPath, the fields are `ResultSelector`, `ResultPath`, and `OutputPath`. [S1]

Data result of a `Map` state:

- Without `ResultWriter`, the result is an array in the order of the items. “If a "ResultWriter" field is not specified, the result is a JSON array, whose value is either an array containing one element for each element of the Items Array, in the same order (if an "ItemBatcher" field is not specified), or an array containing one element for each batched sub-array of the Items Array, in the same order (if an "ItemBatcher" field is specified).” [S1]
- With `ResultWriter`, a Distributed Map state writes the results to Amazon S3 and returns a reference. “If you export the child workflow execution results, the Distributed Map state execution returns the Map Run ARN and data about the Amazon S3 export location”. [S7]
- Step Functions groups the exported results by status. The files are `SUCCEEDED_n.json`, `FAILED_n.json`, and `PENDING_n.json`, with a `manifest.json`. [S7]
- `WriterConfig.Transformation` takes `NONE`, `COMPACT`, or `FLATTEN`. `FLATTEN` flattens an array that a child workflow execution returns. [S7]
- The inline result has a size limit. “If the returned output size exceeds 256 KiB, the state machine execution fails and returns a States.DataLimitExceeded error.” [S7]

Status result of a `Parallel` state:

- The `Parallel` state fails when one branch fails. “If any branch fails, due to an unhandled error or by transitioning to a Fail State, the entire Parallel State is considered to have failed and all the branches are terminated.” [S1]
- The predefined error name is `States.BranchFailed`: “A branch of a Parallel State failed.” [S1]
- The specification lists no field of the `Parallel` state that tolerates a failed branch. [S1]

Status result of a `Map` state:

- The default is the same as for the `Parallel` state. “If any iteration fails, due to an unhandled error or by transitioning to a Fail state, the entire Map State is considered to have failed and all the iterations are terminated.” [S1]
- `ToleratedFailurePercentage` sets a threshold. “A Map State MAY have a "ToleratedFailurePercentage" field whose value MUST be a number between zero and 100. Its default value is zero, which means the Map State will fail if any (i.e. more than 0%) of its items fail. A "ToleratedFailurePercentage" value of 100 means the interpreter will continue starting iterations even if all items fail.” [S1]
- `ToleratedFailureCount` sets a second threshold. “A Map State MAY have a non-negative integer "ToleratedFailureCount" field. Its default value is zero, which means the Map State will fail if at least 1 of its items fail. If a "ToleratedFailurePercentage" field and a "ToleratedFailureCount" field are both specified, the Map State will fail if either threshold is breached.” [S1]
- `ToleratedFailurePercentagePath` and `ToleratedFailureCountPath` read the thresholds from the state input. [S1] [S5]
- The developer guide lists the threshold fields only for the Distributed Map state. [S5] For Inline mode it says: “In this mode, the failure of any iteration causes the Map state to fail. All iterations stop when the Map state fails.” [S4]
- Step Functions counts timed-out items as failed. “Step Functions calculates the percentage of failed items as the result of the total number of failed or timed out items divided by the total number of items.” [S5]
- A breached threshold has its own error name. “Step Functions returns a States.ExceedToleratedFailureThreshold error when the Map Run fails because the specified threshold is exceeded.” [S5]

A `Catch` field on the `Parallel` or `Map` state changes what follows a failed state. The next subsection covers it.

### Effect of a failed step

Default:

- An error that no state handles fails the execution. “When a state reports an error, the default course of action for the interpreter is to fail the whole state machine.” [S1]
- An unhandled error in a branch fails the `Parallel` state and stops the other branches. The developer guide says: “If any branch fails, because of an unhandled error or by transitioning to a Fail state, the entire Parallel state is considered to have failed and all its branches are stopped. If the error is not handled by the Parallel state itself, Step Functions stops the execution with an error.” [S2]
- Stopping a branch does not stop work that already runs outside Step Functions. “When a parallel state fails, invoked Lambda functions continue to run and activity workers processing a task token are not stopped.” [S2]

Settings inside a branch:

- A `Task`, `Parallel`, or `Map` state inside the branch can hold `Retry` and `Catch`. “Task States, Parallel States, and Map States MAY have a field named "Retry", whose value MUST be an array of objects, called Retriers.” [S1] “Task States, Parallel States, and Map States MAY have a field named "Catch", whose value MUST be an array of objects, called Catchers.” [S1]
- A Catcher sends the branch to another state, so the branch continues. The interpreter “transitions the machine to the state named in the value of the "Next" field.” [S1]
- `Retry` applies before `Catch`. “When a state has both "Retry" and "Catch" fields, the interpreter uses any appropriate Retriers first and only applies the matching Catcher transition if the retry policy fails to resolve the error.” [S1]

Settings on the `Parallel` or `Map` state:

- The same `Retry` and `Catch` fields exist on the `Parallel` state and on the `Map` state. [S1] [S2]
- Catchers exist only on these states. “Step Functions catchers are available for Task, Parallel and Map states, but not for top-level state machine execution failures.” [S6]
- A retry of a `Map` state runs every iteration again. “If you define Retriers for the Inline Map state, the retry policy applies to all Map state iterations, instead of only failed iterations.” [S4] For Distributed mode: “The retry policy applies to all the child workflow executions and not just the failed execution.” [S5] “When you retry a Map state, it creates a new Map Run.” [S5]
- A tolerated failure threshold lets the other iterations run after a failed item. With `ToleratedFailurePercentage` at 100, the interpreter “will continue starting iterations even if all items fail.” [S1]
- A Distributed Map state can start more iterations after the breach. “Step Functions may continue to run child workflows in a Map Run even after the tolerated failure threshold is exceeded, but before the Map Run fails.” [S5]
- When a Map Run fails, Step Functions stops the running child workflow executions. The status `Aborted` “Indicates that the child workflow execution started processing the item, but either the user cancelled the execution, or Step Functions stopped the execution because the Map Run failed.” [S8]
- Items that did not start stay `Pending`. “If a Map Run stops, fails, or a user cancels the execution before processing of an item starts, the item remains in Pending status.” [S8]

## LangGraph

The Graph API declares a branch by its edges. The documentation uses the word "branch" for a path of nodes after a fan-out, for example in “This matters when branches have different lengths, which is common in map-reduce workflows.” [S12] The engine runs nodes in super-steps: “Nodes that run in parallel share one super-step.” and “Nodes that run in sequence use separate super-steps.” [S11]

### Declaration of a branch of several steps

The documentation shows three ways.

- Several edges leave one node. “A node can have multiple outgoing edges. Destinations on those edges run in parallel in the next super-step.” [S11] A branch of several nodes is a chain of edges after one of the destinations. The example below has the branch `b` then `b_2`. [S12]
- A conditional edge returns several destinations. “The routing function can return a node name, END, a list of names (fan-out), or Send objects for map-reduce.” [S11]
- A conditional edge returns `Send` objects. “Return one or more Send objects from a conditional edge. Each Send names a target node and passes a custom argument as that invocation's input. LangGraph runs those invocations in parallel.” [S11] The number of invocations is known only at run time. [S11]

A subgraph puts several nodes behind one node of the parent graph. “A subgraph is a graph that is used as a node in another graph.” [S14] The parent graph adds the compiled subgraph with `add_node`, or calls it inside a node function. [S14]

Example with a branch of two nodes, shortened from [S12]. The node functions and the state schema are omitted.

```python
builder = StateGraph(State)
builder.add_node(a)
builder.add_node(b)
builder.add_node(b_2)
builder.add_node(c)
builder.add_node(d, defer=True)
builder.add_edge(START, "a")
builder.add_edge("a", "b")
builder.add_edge("a", "c")
builder.add_edge("b", "b_2")
builder.add_edge("b_2", "d")
builder.add_edge("c", "d")
builder.add_edge("d", END)
graph = builder.compile()
```

Example with `Send`, shortened from [S13]:

```python
def continue_to_jokes(state: OverallState):
    return [Send("generate_joke", {"subject": s}) for s in state["subjects"]]

builder.add_conditional_edges("generate_topics", continue_to_jokes, ["generate_joke"])
builder.add_edge("generate_joke", "best_joke")
```

### End of a branch

- The documentation defines no marker for the end of a branch. In the examples of [S12], the last node of a branch has an edge to the node that follows the fan-out, or to `END`.
- `END` ends a path. “END marks a terminal edge. Use it when a path should stop.” [S11]
- The run ends when no node is active. “The run ends when every node is inactive and no messages remain in transit.” [S11]
- The node that follows the branches is declared in one of three forms. The forms differ when the branches have different lengths. [S12]
  - A list of start nodes: “A list of start nodes runs d once, after all of the listed nodes have completed. If one of them never runs (for example, a conditional edge does not select its branch), d never runs and no error is raised.” [S12]
  - Separate edges: “Separate edges run d once per superstep in which any incoming branch completes. With branches of equal length, that is a single run; with branches of different lengths, d runs more than once.” [S12]
  - Separate edges and `defer=True`: “Separate edges with defer=True (the pattern in the example above) run d once, after every selected branch has completed, whether the fan-out selected all of the branches or only some of them.” [S12]
- `defer=True` waits for the whole graph. “defer=True postpones the node until no tasks are pending anywhere in the graph, not only in the branches that feed it.” [S12]

### Loop inside a branch

- The graph can hold loops. “Compose nodes and edges to build sequences, branches, and loops.” [S11]
- A loop is an edge back to an earlier node, with a conditional edge that leaves the loop. “A loop needs a way to stop. The usual pattern is a conditional edge that routes to END when a termination condition is met.” [S12]
- A limit on super-steps bounds every run. “The recursion limit caps how many super-steps one run may execute. When the limit is exceeded, LangGraph raises GraphRecursionError.” [S11] “Starting in version 1.1.4, the default is 10,007 super-steps.” [S11]
- The documentation does not describe a loop inside one of several parallel branches.
- The documentation states no limit on an edge from a node of a branch to a node outside it. Compilation checks only that the nodes exist: “Compilation checks that the graph has an entry point from START and that every edge starts and ends at a node that exists.” [S11]
- A node of a subgraph can route to a node of the parent graph. “From a node inside a subgraph, route to a node in the parent graph with graph=Command.PARENT”. [S13]

### One result from the results of the branches

Data result:

- The documentation defines no result value of a fan-out. Each node returns an update to the shared state, and reducers merge the updates. “Reducers control how node updates merge into state. Each key has its own reducer. With no reducer, updates overwrite the previous value.” [S11]
- “A reducer is a binary function”. Its arguments are the current value of the key and the update of a node. [S11]
- A key without a reducer rejects updates from several nodes of one super-step. The error is `INVALID_CONCURRENT_GRAPH_UPDATE`: “However, if multiple nodes in e.g. a fanout within a single step return values for "some_key", the graph will throw this error because there is uncertainty around how to update the internal state.” [S17]
- The order of the merged updates is not fixed. “Importantly, updates from a parallel superstep may not be ordered consistently.” [S12]
- `Send` invocations merge the same way. “When workers write to shared state keys, reducers merge their updates, for example by concatenating lists.” [S11]
- `Overwrite` replaces a value in spite of a reducer. “To bypass a merging reducer and replace a value (including clearing it), use Overwrite.” [S11]
- A subgraph shares state keys with the parent graph, or a wrapper function maps its output to the parent state. [S14] “When you update a parent key that the subgraph also uses, define a reducer for that key in the parent.” [S11]

Status result:

- The documentation defines no status of a branch. It defines no rule that computes a status of the fan-out from the branches.
- A node returns an update or raises an exception. The recovery table of [S15] lists the default for an unexpected error: “Let the exception bubble up and fail the run”. [S15]
- The form of the edges decides whether the node after the branches runs when a branch is not selected. The three forms are quoted under "End of a branch". [S12]

### Effect of a failed step

Default:

- No update of the super-step is applied. “Parallel branches in a superstep run concurrently, but the superstep is transactional: if any branch raises, none of that superstep's updates apply to state.” [S12]
- The execution phase of a step ends when one node fails. “Execution: Execute all selected actors in parallel, until all complete, or one fails, or a timeout is reached.” [S18]
- The documentation does not state what happens to the nodes that still run when another node fails. The source file settles it. The function `_panic_or_proceed` has the docstring “Cancel remaining tasks if any failed, re-raise exception if panic is True.” [S19]
- A checkpointer keeps the results of the nodes that succeeded. “When a graph node fails mid-execution at a given super-step, LangGraph stores pending checkpoint writes from any other nodes that completed successfully at that super-step. When you resume graph execution from that super-step you don't re-run the successful nodes.” [S16]

Settings:

- `retry_policy` on a node retries only that node. The documentation recommends “A RetryPolicy on the node so LangGraph retries selected exceptions. Only failing branches retry, so successful siblings are not re-run.” [S12]
- `error_handler` on a node runs after the retries. It requires `langgraph>=1.2`. “An error handler runs after a node fails and all retries are exhausted. It receives the current state and can update it or route to a different node using Command.” [S15]
- The order is fixed. “when a node attempt raises any exception (including NodeTimeoutError from a timeout), the retry policy decides whether to retry. Only after retries are exhausted does the error handler run.” [S15]
- A failing handler fails the run. “Handler failures bubble up: if the error handler itself raises, that exception propagates as if the node had no handler.” [S15]
- `timeout` on a node caps one attempt. It requires `langgraph>=1.2` and an async node. [S15]
- `set_node_defaults` sets `retry_policy`, `error_handler`, and `timeout` for all nodes of one graph. “Defaults set on a parent graph are not inherited by subgraphs.” [S15]
- A failure inside a subgraph reaches the node of the parent graph. “If a node wraps a subgraph and the subgraph raises an unhandled exception, that exception surfaces to the parent node. If the parent node has an error handler, the handler fires with the subgraph's exception in error.error.” [S15]
- A node can catch its own exceptions with `try` and `except`. [S12]
- `max_concurrency` in the run configuration limits the number of nodes that run at the same time. [S12]

## Argo Workflows

Argo Workflows has two template types that call other templates: `steps` and `dag`. The page [S22] carries the mark “v4.2 and after”. It says: “DAG templates and Steps templates run on one shared engine. Both template types follow the same rules for nodes, errors, continueOn, timeouts and phases.” [S22]

### Declaration of a branch of several steps

- A `steps` template is a list of lists. “The structure of the template is a "list of lists". Outer lists will run sequentially and inner lists will run in parallel.” [S30] The documentation names one inner list a "step group". [S22]
- A `dag` template lists tasks and their dependencies. “In a DAG, you list all your tasks and set which other tasks must complete before a particular task can begin. Tasks without any dependencies will be run immediately.” [S30] A task names its dependencies with `dependencies` or `depends`. [S25]
- A parallel step holds several steps when the template that it calls is a `steps` or `dag` template. “The templates called from a DAG or steps template can themselves be DAG or steps templates, allowing complex workflows to be split into manageable pieces.” [S21]
- In a `dag` template, a branch of several tasks is also a chain of tasks, each with a dependency on the previous one. [S21]
- `withItems`, `withParam`, and `withSequence` turn one step or task into several parallel items. “WithItems expands a task into multiple parallel tasks from the items in the list”. [S26] The documentation calls such a step or task "expanded". [S22]
- The `inline` field writes the called template in place. “You can inline other templates within DAG and steps.” [S31] It nests one level only: “You can only inline once. Inline a DAG within a DAG will not work.” [S31]
- `parallelism` on a template “limits the max total parallel pods that can execute at the same time within the boundaries of this template invocation.” [S26]

Example with two parallel branches of two steps each. It is assembled from the example of [S20] and the statement of [S21]. The arguments and the template `print-message` are omitted.

```yaml
templates:
- name: main
  steps:
  - - name: prepare
      template: print-message
  - - name: branch-a          # double dash => run after previous step
      template: two-steps
    - name: branch-b          # single dash => run in parallel with previous step
      template: two-steps
- name: two-steps
  steps:
  - - name: first
      template: print-message
  - - name: second
      template: print-message
```

Example of a `dag` template, shortened from [S21]. The arguments are omitted. B and C run in parallel.

```yaml
- name: diamond
  dag:
    tasks:
    - name: A
      template: echo
    - name: B
      dependencies: [A]
      template: echo
    - name: C
      dependencies: [A]
      template: echo
    - name: D
      dependencies: [B, C]
      template: echo
```

Example of an expanded step, shortened from [S23]:

```yaml
steps:
- - name: print-message-loop
    template: print-message
    arguments:
      parameters:
      - name: message
        value: "{{item}}"
    withItems:              # invoke print-message once for each item in parallel
    - hello world           # item 1
    - goodbye world         # item 2
```

### End of a branch

- The documentation defines no terminal marker.
- In a `steps` template, the position in the list decides the end. The last step group comes last. “The outbound nodes of a template (the outboundNodes field on its node) are the nodes that come last in it.” [S22]
- In a `dag` template, the dependencies decide the order. The `target` field selects the tasks to reach: “Target are one or more names of targets to execute in a DAG”. [S26]
- A step that calls a `steps` or `dag` template exposes one phase to what follows. “A task that follows it sees only the phase of that template's node. It does not see the phases of the nodes inside the template.” [S22]

### Loop inside a branch

- The documentation defines a `dag` template as “a directed-acyclic graph (DAG)”. [S21] The pages read do not state what the controller does with a cycle in the dependencies.
- A `steps` template has no syntax for a transition to an earlier step. The order of the list fixes the sequence. [S30]
- Repetition is written as recursion. “Templates can recursively invoke each other!” [S24] In the example of [S24], a step of the template `coinflip` calls `template: coinflip` under a `when` condition.
- The pages read state no limit on the depth of the recursion.
- The features that the documentation calls "Loops" (`withItems`, `withParam`, `withSequence`) run the items in parallel. They do not return to an earlier step. [S23]
- A step or a task refers to templates by name and to tasks of its own template. The field reference describes `dependencies` as “Dependencies are name of other targets which this depends on”. [S26] The pages read do not state in words that a dependency cannot name a task of another template.

### One result from the results of the branches

Data result:

- Parallel steps with different names have no combined output. A later step refers to each one by name, with `steps.<STEPNAME>.outputs.parameters.<NAME>` or `tasks.<TASKNAME>.outputs.parameters.<NAME>`. [S27]
- An expanded step or task has a combined output. “The output of all iterations can be accessed as a JSON array, once the loop is done.” [S23] “Please note: the output of each iteration must be a valid JSON.” [S23]
- The variable reference says the same for parameters: “When the previous step uses withItems or withParams, this contains a JSON array of the output parameter values of each invocation”. [S27]
- A `steps` or `dag` template declares its own outputs from the outputs of its steps. `valueFrom.parameter` is a “Parameter reference to a step or dag task in which to retrieve an output parameter value from (e.g. steps.mystep.outputs.myparam)”. [S26]
- `valueFrom.expression` computes the output. “You can set Step/DAG level artifacts or parameters based on an expression.” [S32]
- `valueFrom.default` gives a value when the step that produces the output was Skipped or Omitted. [S27]

Status result:

- The results that `depends` can test are `.Succeeded`, `.Failed`, `.Errored`, `.Skipped`, `.Omitted`, and `.Daemoned`. [S25]
- A `dag` template fails when a task fails. “By default, DAGs fail fast: when one task fails, no new tasks will be scheduled. Once all running tasks are completed, the DAG will be marked as failed.” [S21]
- Error takes precedence over Failed in a `dag` template. “The DAG ends Error if any of those tasks ended Error. Otherwise, the DAG ends Failed.” [S22]
- A `steps` template ends Failed in both cases. “When a step group ends Error, the Steps template ends Failed with the step group's message.” [S22]
- Error takes precedence over Failed in an expanded step or task. “When the items of an expanded step or task include both Error items and Failed items, the step or task ends Error. The order of the items does not change this result.” [S22]
- The message of a failed `dag` template names one task. “The node ID is the ID of the first failed task in the tasks list, whatever order the tasks failed in.” [S22]

Settings that change the status result:

- `continueOn` on a step or task, with the keys `failed` and `error`. “ContinueOn makes argo to proceed with the following step even if this step fails. Errors and Failed states can be specified”. [S26] In a nested template: “For example, a task inside the nested template fails, but continueOn lets the nested template succeed.” [S22]
- `depends` on a task of a `dag` template. It combines task results with `&&`, `||`, and `!`. [S25] A task without a named result counts as `(task.Succeeded || task.Skipped || task.Daemoned)`. [S25]
- `.AnySucceeded` and `.AllFailed` for an expanded task. “If you depend on a task that uses withItems, you can use .AnySucceeded and .AllFailed.” [S25]
- `depends` and `continueOn` exclude each other. “dag.task.continueOn is not available when using depends; instead you can specify .Failed.” [S25]
- `failFast` on a `dag` template and on a template. The next subsection quotes both.

### Effect of a failed step

In a `steps` template:

- The step groups after a failed step group do not run. “When a step group fails, stops or times out, the step groups after it do not run.” [S22]
- The other steps of the same step group are not stopped in the cases that the documentation describes. For a step that fails before it runs: “The error affects only that step or task. The other steps in its step group still run.” [S22] For a step that times out while Pending: “The step group waits for the other steps in the group to finish.” [S22]
- The documentation has no general sentence for a step that ends Failed while it runs.
- The failure reaches the step that calls the template. “A step or task that uses this Steps template as its template sees Failed, so its continueOn.failed applies, and its continueOn.error does not.” [S22]

In a `dag` template:

- The controller schedules no new task and lets the running tasks finish. The sentence of [S21] is quoted under "Status result".
- `failFast: false` changes this. “If failFast is set to false for a DAG, all branches will run to completion, regardless of failures in other branches.” [S21]

Settings:

- `failFast` on a template: “FailFast, if specified, will fail this template if any of its child pods has failed. This is useful for when this template is expanded with withItems, etc.” [S26]
- `continueOn` on the failed step or task. “continueOn.error on the step or task lets the template continue, in both DAG and Steps templates.” [S22]
- `depends` with `.Failed` or `.Errored` runs a task after a failed task. [S25]
- `retryStrategy` on a template. “You can specify a retryStrategy that will dictate how failed or errored steps are retried”. [S34] The fields are `limit`, `retryPolicy`, `backoff`, and `expression`. [S28] [S34] `retryPolicy` takes `Always`, `OnFailure`, `OnError`, or `OnTransientError`. [S28]
- Hooks. “A step's or task's hook that ends Error, for example because it could not be started or it timed out while still Pending, fails its DAG or Steps template, and continueOn does not cover it. A hook that ends Failed is ignored.” [S29]
- An exit handler runs after the workflow. “An exit handler is a template that always executes, irrespective of success or failure, at the end of the workflow.” [S33]

## GitHub Actions

### Declaration of a branch of several steps

- A job holds several steps in sequence. “A job contains a sequence of tasks called steps.” [S35]
- Jobs run in parallel unless they depend on each other. “A workflow run is made up of one or more jobs, which run in parallel by default. To run jobs sequentially, you can define dependencies on other jobs using the `jobs.<job_id>.needs` keyword.” [S35] Each job is then one branch.
- A chain of jobs joined by `needs` is a branch of several jobs. [S35]
- `strategy.matrix` creates several jobs from one job definition. “A matrix strategy lets you use variables in a single job definition to automatically create multiple job runs that are based on the combinations of the variables.” [S35] Every job of the matrix runs the steps of the definition.
- “A matrix will generate a maximum of 256 jobs per workflow run.” [S35] `strategy.max-parallel` limits the number of matrix jobs that run at the same time. [S36]
- A job can call a reusable workflow, which holds its own jobs. `jobs.<job_id>.uses` is “The location and version of a reusable workflow file to run as a job.” [S35] “When you reuse a workflow, the entire called workflow is used, just as if it was part of the caller workflow.” [S39]
- A matrix can call a reusable workflow. “Jobs using the matrix strategy can call a reusable workflow.” [S37]

The page [S35] also documents parallel steps inside one job. These keys are outside `needs`, `strategy.matrix`, and reusable workflows.

- `parallel` on a step “Runs a group of steps concurrently, then waits for all of them to finish before continuing.” [S35]
- `background: true` on a step “Runs a step asynchronously so the job continues to the next step without waiting for it to finish.” [S35] The steps `wait`, `wait-all`, and `cancel` control background steps. [S35]
- “A maximum of 10 background steps can run concurrently in a single job; additional background steps are queued until a slot is free.” [S35]
- In the example of [S35], each entry of a `parallel` group is one step. The page does not show an entry that holds a sequence of steps.

Example of two parallel jobs of two steps each, with a third job after them. It is assembled from “Example: Requiring successful dependent jobs” of [S35]. The steps are added here.

```yaml
jobs:
  job1:
    runs-on: ubuntu-latest
    steps:
      - run: echo "first step of job1"
      - run: echo "second step of job1"
  job2:
    runs-on: ubuntu-latest
    steps:
      - run: echo "first step of job2"
      - run: echo "second step of job2"
  job3:
    runs-on: ubuntu-latest
    needs: [job1, job2]
    steps:
      - run: echo "runs after job1 and job2"
```

Example of a matrix that calls a reusable workflow, copied from [S37]:

```yaml
jobs:
  ReusableMatrixJobForDeployment:
    strategy:
      matrix:
        target: [dev, stage, prod]
    uses: octocat/octo-repo/.github/workflows/deployment.yml@main
    with:
      target: ${{ matrix.target }}
```

### End of a branch

- The documentation defines no terminal marker. A job ends after the last item of its `steps` list.
- The job outputs are computed at that point. “Job outputs containing expressions are evaluated on the runner at the end of each job.” [S35]
- A job that follows the branches names them in `needs`. In the example of [S35], “job3 waits for both job1 and job2 to complete.” [S35]
- A `parallel` group ends with a wait. “The parallel keyword is shorthand: every step in the group runs as a background step, with an implicit wait at the end of the group.” [S35]
- Background steps end at the latest with the job. “An implicit wait-all runs before any post-job cleanup.” [S35]

### Loop inside a branch

- The pages read document no key that sends a job back to an earlier step, and no key that runs a job again inside the same run.
- Reusable workflows cannot call each other in a cycle. “Loops in the workflow tree are not permitted.” [S37]
- The nesting of reusable workflows has a limit. “You can connect a maximum of ten levels of workflows - that is, the top-level caller workflow and up to nine levels of reusable workflows.” [S37]
- The pages read do not state what GitHub does with a cycle in `needs`.
- A job reads only its direct dependencies. “The needs context contains outputs from all jobs that are defined as a direct dependency of the current job. Note that this doesn't include implicitly dependent jobs (for example, dependent jobs of a dependent job).” [S41]

### One result from the results of the branches

Data result:

- Separate jobs have no combined output. A job declares outputs with `jobs.<job_id>.outputs`. “Job outputs are available to all downstream jobs that depend on this job.” [S35] The job that follows reads `needs.<job_id>.outputs.<output name>` for each job. [S41]
- The jobs of a matrix share one set of outputs. “When using a matrix, job outputs will be combined from all jobs inside the matrix.” [S35]
- Two matrix jobs that set the same output name overwrite each other. “Ensure that the output name is unique, otherwise the last matrix job that runs and sets the output will override the output value. An output with an empty value is not set, so it does not override a value set by another matrix job.” [S35]
- A reusable workflow declares its outputs under `on.workflow_call.outputs`. “The value must be set to the value of a job-level output within the called workflow.” [S37]
- A matrix of reusable workflows keeps one value per output. “If a reusable workflow that sets an output is executed with a matrix strategy, the output will be the output set by the last successful completing reusable workflow of the matrix which actually sets a value.” [S37]
- The outputs of a background step are available after a wait. “Outputs and environment changes from a background step are only available after you run a wait or wait-all step that includes it.” [S35]

Status result:

- Each job has a result. `needs.<job_id>.result` is “The result of a job that the current job depends on. Possible values are success, failure, cancelled, or skipped.” [S41]
- The documentation defines no combined result of several jobs. A job that follows them applies a condition.
- The default condition requires that every needed job succeeded. “Use `jobs.<job_id>.needs` to identify any jobs that must complete successfully before this job will run.” [S35] “A default status check of success() is applied unless you include one of these functions.” [S40]
- The status check functions are `success()`, `always()`, `cancelled()`, and `failure()`. [S40] For jobs: “If you have a chain of dependent jobs, failure() returns true if any ancestor job fails.” [S40]
- An `if` expression on the job replaces the default condition. “If you would like a job to run even if a job it is dependent on did not succeed, use the `always()` conditional expression in `jobs.<job_id>.if`.” [S35]
- `continue-on-error` on a job changes the result of the workflow run. It “Prevents a workflow run from failing when a job fails. Set to true to allow a workflow run to pass when this job fails.” [S35]
- `continue-on-error` on a step changes the result of the job. It “Prevents a job from failing when a step fails. Set to true to allow a job to pass when this step fails.” [S35]
- A step keeps both values. “When a continue-on-error step fails, the outcome is failure, but the final conclusion is success.” [S41]

### Effect of a failed step

On its own job:

- The later steps of the job have the default condition `success()`. “A default status check of success() is applied unless you include one of these functions.” [S40] The function `success()` “Returns true when all previous steps have succeeded.” [S40]
- A later step runs after a failure only when its `if` holds another status check function. The page says of `failure()`: “you must still include failure() to override the default status check of success() that is automatically applied to if conditions that don't contain a status check function.” [S40]
- `continue-on-error` on the step lets the job pass. [S35]
- A failed background step fails the job at the wait. “If a background step fails, the job fails at the next wait or wait-all that includes it (unless continue-on-error is set on that step).” [S35] “If a referenced background step failed, the wait step fails too.” [S35]

On other jobs:

- The jobs that need the failed job are skipped. “If a job fails or is skipped, all jobs that need it are skipped unless the jobs use a conditional expression that causes the job to continue. If a run contains a series of jobs that need each other, a failure or skip applies to all jobs in the dependency chain from the point of failure or skip onwards.” [S35]
- In a matrix, the default cancels the other jobs. “If `jobs.<job_id>.strategy.fail-fast` is set to `true` or its expression evaluates to `true`, GitHub will cancel all in-progress and queued jobs in the matrix if any job in the matrix fails. This property defaults to true.” [S35]
- `continue-on-error` on a matrix job protects the other jobs. “If `jobs.<job_id>.continue-on-error` is `true`, other jobs in the matrix will continue running even if the job with `jobs.<job_id>.continue-on-error: true` fails.” [S35]
- The two settings combine. In the example of [S35]: “If any of the jobs with continue-on-error: false fail, all jobs that are in progress or queued will be cancelled. If the job with continue-on-error: true fails, the other jobs will not be affected.” [S35]
- A job that calls a reusable workflow accepts a fixed list of keys. The list of [S38] holds `strategy`, `needs`, and `if`. It does not hold `continue-on-error`. [S38]
- The page [S35] documents no key that retries a failed step or a failed job.

## Comparison

| Engine | Declaration of a branch of several steps | End of a branch | Loop inside a branch | One result from the results of the branches | Effect of a failed step |
| --- | --- | --- | --- | --- | --- |
| AWS Step Functions | `Branches` array of objects with `StartAt` and `States`. `ItemProcessor` for `Map`. | Explicit: `"End": true`, `Succeed`, or `Fail`. | No rule against it. Transitions stay inside the branch. | Array in declaration order. Any failed branch fails the state. `Map` has tolerated failure thresholds. | The state fails and the other branches stop. `Retry` and `Catch` change it. |
| LangGraph | Chain of edges after a fan-out, `Send`, or a subgraph as a node. | No marker. An edge to the next node or to `END`. | Loops are allowed. The recursion limit bounds the run. | Reducers merge state updates. No status of a branch. | No update of the super-step applies. The exception fails the run. `retry_policy` and `error_handler` change it. |
| Argo Workflows | Inner list of a `steps` template, or `dag` tasks, calling a `steps` or `dag` template. `withItems`, `withParam`, `withSequence`. | No marker. Last step group, or the tasks that `target` names. | `dag` is acyclic. Repetition is template recursion. | JSON array for an expanded step. Named outputs otherwise. Failed or Error if a step fails. `continueOn`, `depends`, `failFast` change it. | No new step is scheduled. Running steps finish. `failFast: false`, `continueOn`, `retryStrategy` change it. |
| GitHub Actions | Jobs with `steps`, chains with `needs`, `strategy.matrix`, reusable workflow called with `uses`. | No marker. Last item of `steps`. | No loop key. Reusable workflows cannot form a loop. | Outputs per job in the `needs` context. Matrix outputs combined by name. `needs.<job_id>.result` per job, tested with `if`. | Later steps and dependent jobs are skipped. A matrix cancels its other jobs. `fail-fast`, `continue-on-error`, `if` change it. |

## Not answered by the documentation

AWS Step Functions:

- The documentation does not state in words that a branch may hold a transition back to an earlier state of the same branch.
- The documentation does not state whether the `Next` field of a Catcher on a state inside a branch must name a state of the same branch. The rule of [S1] is written for the `Next` field of a state.
- The documentation does not state whether a retry of a `Parallel` state runs all branches again. It states this only for the `Map` state. [S4] [S5]
- The specification [S1] defines the tolerated failure thresholds for the `Map` state without a mode. The developer guide lists them only for Distributed mode. [S5] The documentation does not state whether an Inline Map state accepts them.
- The documentation does not state the order in which Step Functions stops the other branches, or how fast.

LangGraph:

- The documentation does not state in words that a node without an outgoing edge ends its path. The subgraph example of [S14] has such a node.
- The documentation does not describe a loop inside one of several parallel branches, or how `defer=True` and the list form of `add_edge` behave with such a loop.
- The documentation does not state what happens to the nodes that still run when another node of the same super-step raises. Only the source file [S19] states the cancellation.
- The documentation does not state whether a `Send` can target a node that holds a subgraph.
- The documentation defines no setting that tolerates a number of failed branches.

Argo Workflows:

- The pages read do not state what the controller does with a cycle in the dependencies of a `dag` template.
- The pages read do not state a limit on the depth of template recursion.
- The pages read do not state in words that `dependencies` and `depends` name only tasks of the same `dag` template.
- The pages read have no general sentence on the other steps of a step group when one step ends Failed while it runs. They cover a step that fails before it runs and a step that times out while Pending. [S22]
- The pages read do not state when a `dag` template ends Succeeded while a task failed and a later task handled the failure with `depends`.
- The pages read do not define in one place when a `steps` or `dag` template is complete.

GitHub Actions:

- The pages read do not state what happens to a running job when a job that it does not need fails.
- The pages read do not state how `needs.<job_id>.result` is computed for a job with a matrix, or for a job that calls a reusable workflow.
- The pages read do not state what GitHub does with a cycle in `needs`.
- The pages read do not state whether a failed step of a `parallel` group stops the other steps of the group.
- The pages read do not state whether an entry of a `parallel` group can hold several steps in sequence.
- The pages read do not state how the conclusion of a workflow run is computed from its jobs, beyond the two `continue-on-error` descriptions.
