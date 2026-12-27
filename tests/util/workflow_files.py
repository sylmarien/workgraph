"""Writers of workflow files, agent definitions, and user configuration files."""

from pathlib import Path
from typing import Any

import tomlkit

from tests.util.paths import USER_CONFIGURATION_CONFIGS_DIR, WORKFLOW_CONFIGS_DIR
from workgraph.workflow import WorkflowDefinition, load_workflow


def write_workflow_text(base_directory: Path, workflow_name: str, workflow_toml: str) -> None:
    """Write a workflow file into .workgraph/workflows under the base directory.

    Only a test of a file that does not parse as TOML writes the text itself.
    """
    directory = base_directory / ".workgraph" / "workflows"
    directory.mkdir(parents=True, exist_ok=True)
    (directory / f"{workflow_name}.toml").write_text(workflow_toml)


PASS_AND_FAIL_OUTCOME_ENTRIES: list[dict[str, object]] = [
    {"name": "pass", "exit": 0, "tone": "success", "handoff": "forward"},
    {"name": "fail", "exit": "catchall", "tone": "failure"},
]

MAP_PASS_AND_FAIL_OUTCOME_ENTRIES: list[dict[str, object]] = [
    {"name": "pass", "all": "pass", "tone": "success"},
    {"name": "fail", "tone": "failure"},
]

PLANNER_DEFINITION = (
    Path(__file__).parent.parent / "configs" / "agents" / "planner.md"
).read_text()


def write_agent(base_directory: Path, agent_name: str, definition_text: str) -> None:
    """Write an agent definition into .workgraph/agents under the base directory."""
    directory = base_directory / ".workgraph" / "agents"
    directory.mkdir(parents=True, exist_ok=True)
    (directory / f"{agent_name}.md").write_text(definition_text)


def write_script(base_directory: Path, script_name: str, script_text: str) -> None:
    """Write an executable script file into .workgraph/scripts under the base directory."""
    directory = base_directory / ".workgraph" / "scripts"
    directory.mkdir(parents=True, exist_ok=True)
    script_file = directory / script_name
    script_file.write_text(script_text)
    script_file.chmod(0o755)


def write_user_configuration_text(base_directory: Path, configuration: str | bytes) -> Path:
    """Write the configuration file into .workgraph under the base directory and return its path.

    Only a test of a file that does not parse as TOML writes the text itself.
    """
    path = base_directory / ".workgraph" / "config.toml"
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(configuration, str):
        path.write_text(configuration)
    else:
        path.write_bytes(configuration)
    return path


def write_user_configuration(
    base_directory: Path, name: str, overrides: dict[str, object] | None = None
) -> Path:
    """Write the configuration file of tests/configs under the base directory and return its path.

    The overrides follow the rules of write_workflow.
    """
    configuration_document = tomlkit.parse(
        (USER_CONFIGURATION_CONFIGS_DIR / f"{name}.toml").read_text()
    )
    _apply_overrides(configuration_document, overrides or {})
    return write_user_configuration_text(base_directory, configuration_document.as_string())


VALID_MOUNT: dict[str, str] = {"source": "/srv/x", "mode": "ro"}


def remove_agent(base_directory: Path, agent_name: str) -> None:
    """Delete an agent definition from .workgraph/agents under the base directory."""
    (base_directory / ".workgraph" / "agents" / f"{agent_name}.md").unlink()


def map_levels_to_base_directories(
    target_directory: Path, invocation_directory: Path, home: Path
) -> dict[str, Path]:
    """Map the level names target, invocation, and home to their base directories."""
    return {"target": target_directory, "invocation": invocation_directory, "home": home}


def build_missing_agent_definition_message(node_name: str, agent_name: str) -> str:
    """Build the message for an agent node whose definition no directory holds."""
    return (
        f"node '{node_name}': agent definition '{agent_name}' not found in .workgraph/agents "
        "of the target directory, the invocation directory, or the home directory"
    )


def _apply_overrides(document: tomlkit.TOMLDocument, overrides: dict[str, object]) -> None:
    """Set each dotted key path to its value; the key must exist, and a None value deletes it."""
    for key_path, value in overrides.items():
        *table_keys, last_key = key_path.split(".")
        table: Any = document
        for key in table_keys:
            if key not in table:
                raise KeyError(key_path)
            table = table[key]
        if last_key not in table:
            raise KeyError(key_path)
        if value is None:
            del table[last_key]
        else:
            table[last_key] = value


def _build_workflow_document(
    name: str, overrides: dict[str, object] | None
) -> tomlkit.TOMLDocument:
    """Parse the scenario file of tests/configs and apply the overrides."""
    workflow_document = tomlkit.parse((WORKFLOW_CONFIGS_DIR / f"{name}.toml").read_text())
    _apply_overrides(workflow_document, overrides or {})
    return workflow_document


def write_workflow(
    base_directory: Path,
    name: str,
    overrides: dict[str, object] | None = None,
    workflow_name: str | None = None,
) -> None:
    """Write the scenario file with the overrides and a one-line definition per missing agent.

    Each override key is a dotted key path that must exist; a None value deletes the key.
    """
    workflow_document = _build_workflow_document(name, overrides)
    write_workflow_text(base_directory, workflow_name or name, workflow_document.as_string())
    nodes = workflow_document["nodes"]
    # A scenario of an invalid workflow may override the nodes or a node with a scalar.
    for node_definition in nodes.values() if isinstance(nodes, dict) else ():
        agent_name = node_definition.get("agent") if isinstance(node_definition, dict) else None
        agents_directory = base_directory / ".workgraph" / "agents"
        if agent_name and not (agents_directory / f"{agent_name}.md").exists():
            write_agent(base_directory, agent_name, f"You are the {agent_name}.")


def write_and_load_workflow(
    base_directory: Path,
    name: str,
    overrides: dict[str, object] | None = None,
    workflow_name: str | None = None,
) -> WorkflowDefinition:
    """Write the scenario file with the overrides, as write_workflow does, and load it."""
    write_workflow(base_directory, name, overrides, workflow_name)
    return load_workflow(workflow_name or name, base_directory)


def write_rework_project(project: Path) -> None:
    """Write the workflow whose single agent node loops back into itself."""
    write_workflow(project, "rework")
    write_agent(project, "planner", PLANNER_DEFINITION)


def write_sleeping_fan_out_project(project: Path) -> list[Path]:
    """Write the fan-out whose two commands write their PID file and sleep, and return the PID files."""
    write_workflow(
        project,
        "sleeps",
        {
            "nodes.slow.command": "sh -c 'echo $$ > slow.part; mv slow.part slow.pid; sleep 60'",
            "nodes.slower.command": "sh -c 'echo $$ > slower.part; mv slower.part slower.pid; sleep 60'",
        },
    )
    return [project / "slow.pid", project / "slower.pid"]
