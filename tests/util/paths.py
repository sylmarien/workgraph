"""The paths of the test data and of the run state of a project."""

from pathlib import Path

# The run state directory, the state file, and the lock file, relative to the target directory.
RUN_STATE_DIR = Path(".workgraph/run-state")


STATE_FILE = Path(".workgraph/run-state/state.json")


LOCK_FILE = Path(".workgraph/run.lock")


FIXTURES_DIR = Path(__file__).parent.parent / "fixtures"


WORKFLOW_CONFIGS_DIR = Path(__file__).parent.parent / "configs" / "workflows"


USER_CONFIGURATION_CONFIGS_DIR = Path(__file__).parent.parent / "configs" / "user_configurations"
