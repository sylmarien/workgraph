"""The prepared journals of the view tests, and the output that the views print for them."""

from typing import Any

from tests.util.harness_output import PLAN_TRANSCRIPT
from tests.util.journal_events import (
    build_branch_end_event,
    build_branch_start_event,
    build_end_event,
    build_event,
    build_start_event,
    read_journal_fixture,
)

PLAN_1_NODE_RUN_OUTPUT = f"""plan#1
started  2026-08-31T12:00:01+02:00
ended    2026-08-31T12:00:31+02:00  30s
cost     $0.42  spent $0.42
session  plan-1

── input ──
issue #5

── stdout ──
{PLAN_TRANSCRIPT}
── stderr ──
(empty)

── permission denials ──
(none)

── outcome ──
done → checks

── handoff ──
Plan.
Two steps.

"""


# A loop through plan and checks, a budget transition into the ship gate, which parks, a reject
# with an add on the cost limit, one more loop, an accept, then END.
ENDED_EVENTS = read_journal_fixture("observed_ended")


PARKED_EVENTS = ENDED_EVENTS[:13]


PLAN_2_ENDED_EVENTS = PARKED_EVENTS[:11]


BUDGET_EVENTS = PARKED_EVENTS[:12]


# The budget stop at ship, after BUDGET_EVENTS.
BUDGET_STOP_EVENT = build_event(
    "stop",
    100,
    reason="budget",
    node="ship",
    spent_time=99,
    spent_cost=1.0213,
    message="node 'ship': cost limit of 1 USD reached",
)


# The run of the steer workflow parks at ask-human, a steer node, after two failed commands.
STEER_PARK_EVENTS = [
    build_event("run", 0, workflow="steer", input="issue #9", start="first"),
    build_start_event("first#1", 0, kind="command"),
    build_end_event(
        "first#1",
        1,
        outcome="fail",
        tone="failure",
        handoff="first failed",
        target="check",
        cost=0.0,
        spent_time=1,
        spent_cost=0,
    ),
    build_start_event("check#1", 1, {"source": "first", "text": "first failed"}, kind="command"),
    build_end_event(
        "check#1",
        2,
        outcome="fail",
        tone="failure",
        handoff="check failed",
        target="ask-human",
        cost=0.0,
        spent_time=2,
        spent_cost=0,
    ),
    build_event(
        "stop",
        2,
        reason="steer",
        node="ask-human",
        sender="check",
        steer="Fix it, then resume.",
        spent_time=2,
        spent_cost=0,
    ),
]


# The resume of STEER_PARK_EVENTS 60 s after the park runs check again, which passes into END.
STEER_RESUMED_EVENTS = [
    *STEER_PARK_EVENTS,
    build_event("resume", 62, instruction="retry"),
    build_start_event("check#2", 62, {"source": "first", "text": "first failed"}, kind="command"),
    build_end_event(
        "check#2",
        63,
        outcome="pass",
        tone="success",
        target="END",
        cost=0.0,
        spent_time=3,
        spent_cost=0,
    ),
    build_event("stop", 63, reason="end", node="check", spent_time=3, spent_cost=0),
]


# The resume at 780 s that gives implement the outcome done, then review#1, which ends the run.
_GIVEN_OUTCOME_EVENTS = [
    build_event(
        "resume",
        780,
        node="implement",
        outcome="done",
        tone="success",
        handoff="Implemented with the v2 API.",
        target="review",
        changed_values={"implement.budget.visits": 4},
    ),
    build_start_event(
        "review#1",
        780,
        {"source": "implement", "text": "Implemented with the v2 API."},
        kind="agent",
        harness="claude",
    ),
    build_end_event(
        "review#1",
        840,
        outcome="approve",
        tone="neutral",
        target="END",
        cost=0.1,
        spent_time=780,
        spent_cost=0.45,
    ),
    build_event("stop", 840, reason="end", node="review", spent_time=780, spent_cost=0.45),
]


# implement#1 ends with blocked, the run parks at ask-human, and a resume gives the outcome done.
OUTCOME_AFTER_STEER_EVENTS = [
    build_event("run", 0, workflow="implement_review", input="issue #9", start="implement"),
    build_start_event("implement#1", 0, kind="agent", harness="claude"),
    build_end_event(
        "implement#1",
        720,
        outcome="blocked",
        tone="attention",
        handoff="The database is down.",
        target="ask-human",
        cost=0.35,
        session="implement-1",
        spent_time=720,
        spent_cost=0.35,
    ),
    build_event(
        "stop",
        720,
        reason="steer",
        node="ask-human",
        sender="implement",
        steer="What next?",
        spent_time=720,
        spent_cost=0.35,
    ),
    *_GIVEN_OUTCOME_EVENTS,
]


# An interrupt cuts implement#1, and a resume gives the outcome done.
OUTCOME_AFTER_INTERRUPT_EVENTS = [
    build_event("run", 0, workflow="implement_review", input="issue #9", start="implement"),
    build_start_event("implement#1", 0, kind="agent", harness="claude"),
    build_event(
        "stop",
        720,
        reason="interrupted",
        node="implement",
        spent_time=720,
        spent_cost=0,
        message="node 'implement': interrupted",
    ),
    *_GIVEN_OUTCOME_EVENTS,
]


JOURNAL_ENDED_OUTPUT = """2026-08-31T12:00:00+02:00  run: observed "issue #5"
2026-08-31T12:00:01+02:00  plan#1: started
2026-08-31T12:00:31+02:00  plan#1: done → checks  30s  $0.42
2026-08-31T12:00:31+02:00  checks#1: started
2026-08-31T12:00:31+02:00  checks/lint#1: started
2026-08-31T12:00:31+02:00  checks/test#1: started
2026-08-31T12:00:33+02:00  checks/lint#1: pass  2s
2026-08-31T12:01:31+02:00  checks/test#1: failure: node 'test': agent reported an error  1m00s
2026-08-31T12:01:31+02:00  checks#1: fail → plan  1m00s
2026-08-31T12:01:31+02:00  plan#2: started
2026-08-31T12:01:40+02:00  plan#2: done → checks  9s  $0.10
2026-08-31T12:01:40+02:00  plan: budget.cost → ship
2026-08-31T12:01:40+02:00  parked at ship: Ship it? · spent 1m39s · $1.02
2026-08-31T12:03:20+02:00  ship: reject  budget.cost=2
2026-08-31T12:03:20+02:00  plan#3: started
2026-08-31T12:03:50+02:00  plan#3: done → checks  30s  $0.50
2026-08-31T12:03:50+02:00  checks#2: started
2026-08-31T12:03:50+02:00  checks/lint#2: started
2026-08-31T12:03:50+02:00  checks/test#2: started
2026-08-31T12:03:51+02:00  checks/lint#2: pass  1s
2026-08-31T13:03:50+02:00  checks/test#2: pass  1h00m  $0.75
2026-08-31T13:03:50+02:00  checks#2: pass → ship  1h00m
2026-08-31T13:03:50+02:00  parked at ship: Ship it? · spent 1h02m · $2.27
2026-08-31T13:06:40+02:00  ship: accept
2026-08-31T13:06:40+02:00  pr#1: started
2026-08-31T13:06:50+02:00  pr#1: done → END  10s  $0.20
2026-08-31T13:06:50+02:00  END · spent 1h02m · $2.47
"""


GRAPH_ENDED_OUTPUT = """· plan#1    30s  $0.42
│ done
✗ checks#1  1m00s ─────┬ ✓ lint#1  2s  pass
│ fail                 └ ✗ test#1  1m00s  $0.50  failure
· plan#2    9s  $0.10
│ done
┆ plan → budget.cost
⬡ ship      1m40s
│ reject
· plan#3    30s  $0.50
│ done
✓ checks#2  1h00m ─────┬ ✓ lint#2  1s  pass
│ pass                 └ · test#2  1h00m  $0.75  pass
⬡ ship      2m50s
│ accept
· pr#1      10s  $0.20
│ done
END

run: observed "issue #5" · spent 1h02m · $2.47 · END
"""


FAILED_EVENTS = read_journal_fixture("observed_failed")


# checks#2 in progress: lint#2 has ended, test#2 is running.
IN_PROGRESS_EVENTS = read_journal_fixture("observed_in_progress")


# The run stopped as interrupted at checks, with the spent amounts of its stop event.
INTERRUPTED_STOP_EVENT = build_event(
    "stop",
    160,
    reason="interrupted",
    node="checks",
    spent_time=159,
    spent_cost=1.5,
    message="node 'checks': interrupted",
)


INTERRUPTED_EVENTS = [*IN_PROGRESS_EVENTS, INTERRUPTED_STOP_EVENT]


# The plan#2 node run resumed the session of plan#1 and ended with it.
RESUMED_EVENTS = read_journal_fixture("observed_resumed")


# The plan#2 node run resumed a session no end event carries.
UNMATCHED_SESSION_EVENTS = read_journal_fixture("observed_unmatched_session")


# The plan#2 node run resumed the session of plan#1, then fell back to a fresh spawn.
FALLBACK_EVENTS = read_journal_fixture("observed_fallback")


# The run in progress at plan#2, which resumed the session of plan#1.
RESUMED_EVENTS_AT_PLAN_2 = RESUMED_EVENTS[:10]


# The fallback of plan#2 to a fresh spawn, after RESUMED_EVENTS_AT_PLAN_2.
FALLBACK_EVENT = build_event("fallback", 95, node="plan#2", error="boom")


# The plan#1 node run made an outcome request, and the plan#2 node run resumed its session.
OUTCOME_REQUEST_EVENTS = read_journal_fixture("observed_outcome_request")


# The plan#2 node run resumed the session of plan#1, fell back, then made an outcome request.
PLAN_2_FELL_BACK_AND_REQUESTED_OUTCOME_EVENTS = read_journal_fixture(
    "observed_plan_2_fell_back_and_requested_outcome"
)


# The run through checks#2, which passes into END.
TEST_2_ENDED_EVENTS = read_journal_fixture("observed_checks_2_ended")


# checks#2 in progress: lint#2 and test#2 are running.
AT_CHECKS_2_EVENTS = IN_PROGRESS_EVENTS[:-1]


# The graph of AT_CHECKS_2_EVENTS under frozen_clock, without a workflow copy.
GRAPH_AT_CHECKS_2_OUTPUT = """· plan#1    30s  $0.42
│ done
✗ checks#1  1m00s ─────┬ ✓ lint#1  2s  pass
│ fail                 └ ✗ test#1  1m00s  $0.50  failure
· plan#2    9s  $0.10
│ done
◆ checks#2  20s… ──────┬ ◆ lint#2  20s…
                       └ ◆ test#2  20s…

run: observed "issue #5" · spent 1m59s · $1.02 · running checks#2 20s…
"""


CHECKS_2_ENDED_EVENTS = [
    IN_PROGRESS_EVENTS[-1],
    build_end_event("test#2", 102, outcome="pass", tone="neutral", map="checks", cost=0.75),
    build_end_event(
        "checks#2",
        102,
        outcome="pass",
        tone="success",
        target="END",
        cost=0.75,
        spent_time=101,
        spent_cost=1.7713,
    ),
    build_event("stop", 102, reason="end", node="checks", spent_time=101, spent_cost=1.7713),
]


# The graph of AT_CHECKS_2_EVENTS and CHECKS_2_ENDED_EVENTS, without a workflow copy.
GRAPH_CHECKS_2_ENDED_OUTPUT = """· plan#1    30s  $0.42
│ done
✗ checks#1  1m00s ─────┬ ✓ lint#1  2s  pass
│ fail                 └ ✗ test#1  1m00s  $0.50  failure
· plan#2    9s  $0.10
│ done
✓ checks#2  2s ────────┬ ✓ lint#2  1s  pass
│ pass                 └ · test#2  2s  $0.75  pass
END

run: observed "issue #5" · spent 1m41s · $1.77 · END
"""


# The four sleeps of a follow that redraw the graph between two reads of the journal.
REDRAWS_WITHOUT_A_READ = [lambda: None] * 4


# checks#2 starts at 100 s and an interrupt cuts it at 105 s; a resume starts checks#3 at 110 s.
CHECKS_2_CUT_EVENTS = [
    *PLAN_2_ENDED_EVENTS,
    build_start_event("checks#2", 100, kind="map"),
    build_start_event("lint#2", 100, kind="command", map="checks"),
    build_start_event("test#2", 100, kind="agent", harness="claude", map="checks"),
    build_end_event("lint#2", 101, outcome="pass", tone="success", map="checks", cost=0),
    build_event(
        "stop",
        105,
        reason="interrupted",
        node="checks",
        spent_time=104,
        spent_cost=1.0213,
        message="node 'checks': interrupted",
    ),
    build_event("resume", 110),
    build_start_event("checks#3", 110, kind="map"),
    build_start_event("lint#3", 110, kind="command", map="checks"),
    build_start_event("test#3", 110, kind="agent", harness="claude", map="checks"),
]


# The same record without the stop: the resume cuts checks#2.
CHECKS_2_CUT_BY_RESUME_EVENTS = [event for event in CHECKS_2_CUT_EVENTS if event["event"] != "stop"]


# Follows ENDED_EVENTS[:-2]: the run was interrupted during pr#1, then resumed.
INTERRUPTED_PR_RESUMED_EVENTS = [
    build_event("resume", 4020),
    build_start_event("pr#2", 4020, kind="agent", harness="claude"),
    build_end_event(
        "pr#2",
        4030,
        outcome="done",
        tone="neutral",
        target="END",
        cost=0.2,
        spent_time=3739,
        spent_cost=2.4713,
    ),
    build_event("stop", 4030, reason="end", node="pr", spent_time=3739, spent_cost=2.4713),
]


# The journal of an older version: checks#1 fans out, and the stale of review routes to ESCALATE.
FAN_ESCALATION_EVENTS = [
    build_event("run", 0, workflow="review_fan", input="issue #9", start="checks"),
    build_start_event("checks#1", 1, kind="map"),
    build_start_event("review#1", 1, kind="agent", harness="claude", map="checks"),
    build_start_event("lint#1", 1, kind="command", map="checks"),
    build_end_event("lint#1", 3, outcome="pass", map="checks", cost=0.0),
    build_end_event(
        "review#1",
        31,
        outcome="stale",
        handoff="Spec changed.",
        target="ESCALATE",
        map="checks",
        cost=0.42,
    ),
    build_end_event(
        "checks#1",
        31,
        escalation="review",
        handoff="review: stale\nSpec changed.\n\nlint: pass",
        cost=0.42,
        spent_time=30.0,
        spent_cost=0.42,
    ),
    build_event(
        "stop",
        31,
        reason="escalation",
        node="review",
        spent_time=30.0,
        spent_cost=0.42,
        message="Spec changed.",
    ),
]


# plan#1 ends with an agent outcome named failure, which routes back to plan; plan#2 fails.
FAILURE_OUTCOME_EVENTS = [
    build_event("run", 0, workflow="observed", input="issue #5", start="plan"),
    build_start_event("plan#1", 1, kind="agent", harness="claude"),
    build_end_event(
        "plan#1",
        31,
        outcome="failure",
        tone="neutral",
        target="plan",
        cost=0.42,
        spent_time=30,
        spent_cost=0.42,
    ),
    build_start_event("plan#2", 31, kind="agent", harness="claude"),
    build_end_event(
        "plan#2",
        61,
        failure="node 'plan': agent exited with code 1",
        cost=0.1,
        spent_time=60,
        spent_cost=0.52,
    ),
    build_event(
        "stop",
        61,
        reason="failure",
        node="plan",
        spent_time=60,
        spent_cost=0.52,
        message="node 'plan': agent exited with code 1",
    ),
]


# The run of the tones workflow: four agent node runs end with each tone, checks#1 fans out a
# command and an agent node and ends with fail into fix, and fix#1 passes into END.
TONES_EVENTS = [
    build_event("run", 0, workflow="tones", input="issue #9", start="implement"),
    build_start_event("implement#1", 1, kind="agent", harness="claude"),
    build_end_event(
        "implement#1",
        11,
        outcome="stale",
        tone="attention",
        target="implement",
        cost=0.1,
        spent_time=10,
        spent_cost=0.1,
    ),
    build_start_event("implement#2", 11, kind="agent", harness="claude"),
    build_end_event(
        "implement#2",
        21,
        outcome="blocked",
        tone="failure",
        target="implement",
        cost=0.1,
        spent_time=20,
        spent_cost=0.2,
    ),
    build_start_event("implement#3", 21, kind="agent", harness="claude"),
    build_end_event(
        "implement#3",
        31,
        outcome="skip",
        tone="neutral",
        target="implement",
        cost=0.1,
        spent_time=30,
        spent_cost=0.3,
    ),
    build_start_event("implement#4", 31, kind="agent", harness="claude"),
    build_end_event(
        "implement#4",
        41,
        outcome="done",
        tone="success",
        target="checks",
        cost=0.1,
        spent_time=40,
        spent_cost=0.4,
    ),
    build_start_event("checks#1", 41, kind="map"),
    build_start_event("lint#1", 41, kind="command", map="checks"),
    build_start_event("review#1", 41, kind="agent", harness="claude", map="checks"),
    build_end_event("lint#1", 43, outcome="pass", tone="success", map="checks", cost=0),
    build_end_event("review#1", 51, outcome="stale", tone="attention", map="checks", cost=0.2),
    build_end_event(
        "checks#1",
        51,
        outcome="fail",
        tone="failure",
        target="fix",
        cost=0.2,
        spent_time=50,
        spent_cost=0.6,
    ),
    build_start_event("fix#1", 51, kind="command"),
    build_end_event(
        "fix#1",
        52,
        outcome="pass",
        tone="success",
        target="END",
        cost=0.0,
        spent_time=51,
        spent_cost=0.6,
    ),
    build_event("stop", 52, reason="end", node="fix", spent_time=51, spent_cost=0.6),
]


# The run of the gated workflow: check passes, the gate parks, a reject sends the run back to
# check, check passes, the gate parks again, and an accept ends the run.
GATED_EVENTS = [
    build_event("run", 0, workflow="gated", input="issue #9", start="check"),
    build_start_event("check#1", 1, kind="command"),
    build_end_event(
        "check#1",
        2,
        outcome="pass",
        tone="success",
        target="approve",
        cost=0.0,
        spent_time=1,
        spent_cost=0,
    ),
    build_event(
        "stop", 2, reason="gate", node="approve", question="Ship it?", spent_time=1, spent_cost=0
    ),
    build_event("resume", 62, decision="reject", tone="attention", feedback="Not yet."),
    build_start_event("check#2", 62, {"source": "approve", "text": "Not yet."}, kind="command"),
    build_end_event(
        "check#2",
        63,
        outcome="pass",
        tone="success",
        target="approve",
        cost=0.0,
        spent_time=2,
        spent_cost=0,
    ),
    build_event(
        "stop", 63, reason="gate", node="approve", question="Ship it?", spent_time=2, spent_cost=0
    ),
    build_event("resume", 123, decision="accept", tone="success", feedback=None),
    build_event("stop", 123, reason="end", node="approve", spent_time=2, spent_cost=0),
]


SPEC_REVIEW_BRANCH_FIELDS = {"map": "review", "branch": "spec-review"}


TEST_REVIEW_BRANCH_FIELDS = {"map": "review", "branch": "test-review"}


# review#1 in progress: spec-review#1 has ended into its check, and test-review#1 is running.
AT_REVIEW_1_EVENTS = [
    build_event("run", 0, workflow="branched_review", input="issue #9", start="review"),
    build_start_event("review#1", 0, kind="map"),
    build_start_event(
        "spec-review#1", 0, None, kind="agent", harness="claude", **SPEC_REVIEW_BRANCH_FIELDS
    ),
    build_start_event(
        "test-review#1", 0, None, kind="agent", harness="claude", **TEST_REVIEW_BRANCH_FIELDS
    ),
    build_end_event(
        "spec-review#1",
        100,
        outcome="pass",
        tone="success",
        target="validate-spec-review",
        cost=2.1,
        **SPEC_REVIEW_BRANCH_FIELDS,
    ),
]


# The check of spec-review starts, after AT_REVIEW_1_EVENTS.
VALIDATE_SPEC_REVIEW_1_START_EVENT = build_start_event(
    "validate-spec-review#1", 100, None, kind="command", **SPEC_REVIEW_BRANCH_FIELDS
)


# Both branches end, and review#1 ends the run.
REVIEW_1_ENDED_EVENTS = [
    build_end_event(
        "validate-spec-review#1",
        102,
        outcome="pass",
        tone="success",
        target="END",
        cost=0,
        **SPEC_REVIEW_BRANCH_FIELDS,
    ),
    build_end_event(
        "test-review#1",
        145,
        outcome="pass",
        tone="success",
        target="END",
        cost=2.5,
        **TEST_REVIEW_BRANCH_FIELDS,
    ),
    build_end_event(
        "review#1",
        150,
        outcome="pass",
        tone="success",
        target="END",
        cost=4.6,
        spent_time=150,
        spent_cost=4.6,
    ),
    build_event("stop", 150, reason="end", node="review", spent_time=150, spent_cost=4.6),
]


# The graph of AT_REVIEW_1_EVENTS, VALIDATE_SPEC_REVIEW_1_START_EVENT, and REVIEW_1_ENDED_EVENTS.
GRAPH_REVIEW_1_ENDED_OUTPUT = """✓ review#1  2m30s ┬ ✓ spec-review#1  1m40s  $2.10  pass
│ pass            │ ✓ validate-spec-review#1  2s  pass
│                 └ ✓ test-review#1  2m25s  $2.50  pass
END

run: branched_review "issue #9" · spent 2m30s · $4.60 · END
"""


_AGENT_FIELDS: dict[str, Any] = {"kind": "agent", "harness": "claude"}

# review#1 of agent_reviews: validate-spec-review#1 sends spec-review back,
# overengineering-review#1 fails, and an interrupt cuts spec-review#2.
FOUR_REVIEWS_CUT_EVENTS = [
    build_event("run", -390, workflow="agent_reviews", input="issue #9", start="implement"),
    build_start_event("implement#1", -390, kind="agent", harness="claude"),
    build_end_event(
        "implement#1",
        -90,
        outcome="done",
        tone="success",
        target="review",
        cost=10.0,
        spent_time=300,
        spent_cost=10.0,
    ),
    build_start_event("review#1", -90, kind="map"),
    build_branch_start_event("spec-review#1", -90, **_AGENT_FIELDS),
    build_branch_start_event("standards-review#1", -90, **_AGENT_FIELDS),
    build_branch_start_event("overengineering-review#1", -90, **_AGENT_FIELDS),
    build_branch_start_event("test-review#1", -90, **_AGENT_FIELDS),
    build_branch_end_event(
        "spec-review#1",
        10,
        outcome="pass",
        tone="success",
        target="validate-spec-review",
        cost=2.0,
    ),
    build_branch_start_event("validate-spec-review#1", 10, "spec-review"),
    build_branch_end_event(
        "validate-spec-review#1",
        12,
        "spec-review",
        outcome="fail",
        tone="failure",
        target="spec-review",
        cost=0,
    ),
    build_branch_start_event("spec-review#2", 12, **_AGENT_FIELDS),
    build_branch_end_event(
        "standards-review#1",
        30,
        outcome="pass",
        tone="success",
        target="END",
        cost=1.0,
    ),
    build_branch_end_event(
        "overengineering-review#1",
        40,
        failure="node 'overengineering-review': agent exited with 1: API Error: 529 Overloaded",
        cost=1.0,
    ),
    build_branch_end_event(
        "test-review#1",
        55,
        outcome="pass",
        tone="success",
        target="END",
        cost=2.0,
    ),
    build_event(
        "stop",
        60,
        reason="interrupted",
        node="review",
        spent_time=450,
        spent_cost=16.0,
        message="node 'review': interrupted",
    ),
]


# The resume of FOUR_REVIEWS_CUT_EVENTS 30 s before FROZEN_NOW runs the two branches without an
# outcome.
FOUR_REVIEWS_RESUMED_EVENTS = [
    *FOUR_REVIEWS_CUT_EVENTS,
    build_event("resume", 90),
    build_start_event(
        "review#2",
        90,
        kind="map",
        kept_branches={"standards-review": "pass", "test-review": "pass"},
    ),
    build_branch_start_event("spec-review#3", 90, **_AGENT_FIELDS),
    build_branch_start_event("overengineering-review#2", 90, **_AGENT_FIELDS),
]


# review#2 of FOUR_REVIEWS_RESUMED_EVENTS ends with pass.
FOUR_REVIEWS_ENDED_EVENTS = [
    *FOUR_REVIEWS_RESUMED_EVENTS,
    build_branch_end_event(
        "spec-review#3",
        140,
        outcome="pass",
        tone="success",
        target="validate-spec-review",
        cost=2.0,
    ),
    build_branch_start_event("validate-spec-review#2", 140, "spec-review"),
    build_branch_end_event(
        "validate-spec-review#2",
        142,
        "spec-review",
        outcome="pass",
        tone="success",
        target="END",
        cost=0,
    ),
    build_branch_end_event(
        "overengineering-review#2",
        200,
        outcome="pass",
        tone="success",
        target="END",
        cost=1.0,
    ),
    build_end_event(
        "review#2",
        200,
        outcome="pass",
        tone="success",
        target="pr",
        cost=3.0,
        spent_time=560,
        spent_cost=19.0,
    ),
]
