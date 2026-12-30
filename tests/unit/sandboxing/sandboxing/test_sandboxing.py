"""Tests for the start check of a podman run, called through `run_start_check` without a run."""

import importlib.util
import json
import os
import stat
import sys
from collections.abc import Callable
from dataclasses import astuple, replace
from pathlib import Path
from typing import cast

import pytest

from tests.util.git_repositories import add_linked_worktree, commit_index, init_repository
from tests.util.paths import RUN_STATE_DIR
from tests.util.podman import (
    build_podman_only_path,
    install_failing_podman,
    install_podman_with_info_output,
    set_default_seccomp_profile,
)
from tests.util.processes import install_logging_wrapper
from tests.util.workflow_files import (
    write_and_load_workflow,
    write_script,
    write_user_configuration,
)
from workgraph.sandboxing.sandboxing import (
    SandboxingError,
    SkippedVariable,
    build_podman_argv,
    build_prepared_mounts,
    check_podman_on_path,
    create_env_file,
    create_home_directory,
    create_read_only_path_mount_points,
    create_seccomp_profile_file,
    find_home_mount_source,
    is_proc_unmasked,
    list_container_mounts,
    list_entry_variables,
    list_home_variables,
    list_proxy_variables,
    merge_network_rules,
    resolve_run_mount_source,
    run_start_check,
    write_network_hook_file,
)
from workgraph.user_configuration import (
    Mount,
    NetworkRule,
    ResolvedVariableEntry,
    UserConfiguration,
    VariableEntry,
    load_user_configuration,
)

pytestmark = pytest.mark.usefixtures("podman_image_store")

WORKFLOW_NAME = "sandboxed"
CACHE_ACCESS: dict[str, object] = {"nodes.check.access": ["cache"]}


def build_mount(source: Path, destination: str | None = None) -> Mount:
    """Build a read-only mount; the destination defaults to the source."""
    return Mount(str(source), destination or str(source), read_only=True)


def build_user_configuration(
    mounts: dict[str, Mount], variables: dict[str, VariableEntry] | None = None
) -> UserConfiguration:
    """Build a user configuration with sandboxing "podman", the mounts, and the variable entries."""
    return UserConfiguration(
        harness_commands={"claude": ["claude"], "codex": ["codex"], "pi": ["pi"]},
        sandboxing="podman",
        podman_image="docker.io/library/debian:bookworm-slim",
        podman_selinux="confined",
        mounts=mounts,
        variables=variables or {},
    )


def resolve_user_configuration(
    project: Path, user_configuration: UserConfiguration, access: list[str]
) -> UserConfiguration:
    """Run the start check of a command node with the access and return the resolved configuration.

    The configuration holds the resolved mounts, the resolved variable entries, and the seccomp
    profile of the check.
    """
    workflow = write_and_load_workflow(
        project, "command_with_access", {"nodes.check.access": access}, workflow_name=WORKFLOW_NAME
    )
    start_check_result = run_start_check(
        WORKFLOW_NAME,
        workflow,
        user_configuration,
        os.path.realpath(project),
        str(project / RUN_STATE_DIR),
    )
    return replace(
        user_configuration,
        mounts=start_check_result.resolved_mounts,
        resolved_variables=start_check_result.resolved_variables,
        seccomp_profile=start_check_result.seccomp_profile,
    )


def test_a_missing_image_fails_the_start_check(project: Path) -> None:
    user_configuration = replace(
        build_user_configuration({}), podman_image="localhost/workgraph-no-such-image"
    )
    workflow = write_and_load_workflow(project, "command_with_access", workflow_name=WORKFLOW_NAME)
    with pytest.raises(SandboxingError) as error:
        run_start_check(
            WORKFLOW_NAME,
            workflow,
            user_configuration,
            os.path.realpath(project),
            str(project / RUN_STATE_DIR),
        )
    assert str(error.value) == (
        "image localhost/workgraph-no-such-image is not present; "
        "pull it with podman pull localhost/workgraph-no-such-image"
    )


@pytest.mark.parametrize(
    ("default_profile", "expected_profile"),
    [
        pytest.param(
            """{
              "defaultAction": "SCMP_ACT_ERRNO",
              "defaultErrnoRet": 38,
              "syscalls": [
                {
                  "names": ["ioctl", "keyctl", "kill"],
                  "action": "SCMP_ACT_ALLOW",
                  "args": [{"index": 0, "value": 1, "op": "SCMP_CMP_EQ"}],
                  "includes": {"arches": ["amd64"]},
                  "excludes": {"caps": ["CAP_SYS_ADMIN"]},
                  "errnoRet": 1
                },
                {"names": ["keyctl"], "action": "SCMP_ACT_ALLOW"},
                {"name": "keyctl", "action": "SCMP_ACT_ALLOW"},
                {"name": "read", "action": "SCMP_ACT_ALLOW"},
                {"names": ["sysfs", "umask"], "action": "SCMP_ACT_ERRNO", "errnoRet": 1}
              ],
              "archMap": [{"architecture": "SCMP_ARCH_X86_64"}]
            }""",
            """{
              "defaultAction": "SCMP_ACT_ERRNO",
              "defaultErrnoRet": 38,
              "syscalls": [
                {
                  "names": ["ioctl", "kill"],
                  "action": "SCMP_ACT_ALLOW",
                  "args": [{"index": 0, "value": 1, "op": "SCMP_CMP_EQ"}],
                  "includes": {"arches": ["amd64"]},
                  "excludes": {"caps": ["CAP_SYS_ADMIN"]},
                  "errnoRet": 1
                },
                {"name": "read", "action": "SCMP_ACT_ALLOW"},
                {"names": ["sysfs", "umask"], "action": "SCMP_ACT_ERRNO", "errnoRet": 1},
                {"names": ["keyctl"], "action": "SCMP_ACT_ERRNO", "errnoRet": 38}
              ],
              "archMap": [{"architecture": "SCMP_ARCH_X86_64"}]
            }""",
            id="rules-with-keyctl",
        ),
        pytest.param(
            '{"defaultAction": "SCMP_ACT_ALLOW"}',
            """{
              "defaultAction": "SCMP_ACT_ALLOW",
              "syscalls": [{"names": ["keyctl"], "action": "SCMP_ACT_ERRNO", "errnoRet": 38}]
            }""",
            id="no-syscalls",
        ),
    ],
)
def test_the_start_check_gives_keyctl_one_refusing_rule_and_keeps_the_rest_of_the_default_seccomp_profile(  # noqa: E501
    project: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    default_profile: str,
    expected_profile: str,
) -> None:
    profile_path = tmp_path / "default-seccomp.json"
    profile_path.write_text(default_profile)
    set_default_seccomp_profile(tmp_path, monkeypatch, profile_path)

    user_configuration = resolve_user_configuration(project, build_user_configuration({}), [])

    # The list of pairs of each object keeps the order of its keys in the comparison.
    assert json.loads(
        cast(str, user_configuration.seccomp_profile), object_pairs_hook=list
    ) == json.loads(expected_profile, object_pairs_hook=list)


def test_a_failing_podman_info_fails_the_start_check(
    project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    install_failing_podman(tmp_path, monkeypatch, "info")

    with pytest.raises(SandboxingError) as error:
        resolve_user_configuration(project, build_user_configuration({}), [])

    assert str(error.value) == (
        "cannot find the default seccomp profile: podman info exited with code 125"
    )


@pytest.mark.parametrize("info_output", ["", "unconfined"], ids=["empty-path", "unconfined"])
def test_the_start_check_fails_for_an_empty_profile_path_or_unconfined_from_podman_info(
    project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, info_output: str
) -> None:
    install_podman_with_info_output(tmp_path, monkeypatch, info_output)

    with pytest.raises(SandboxingError) as error:
        resolve_user_configuration(project, build_user_configuration({}), [])

    assert str(error.value) == (
        "podman has no default seccomp profile file; "
        "set seccomp_profile in containers.conf to a profile file"
    )


@pytest.mark.parametrize(
    ("profile_bytes", "reason"),
    [
        pytest.param(None, "No such file or directory", id="missing-file"),
        pytest.param(b"defaultAction", "not a JSON object", id="no-json"),
        pytest.param(b"\x80", "not a JSON object", id="no-unicode"),
        pytest.param(b"[]", "not a JSON object", id="json-list"),
    ],
)
def test_a_default_seccomp_profile_that_is_no_readable_json_object_fails_the_start_check(
    project: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    profile_bytes: bytes | None,
    reason: str,
) -> None:
    profile_path = tmp_path / "default-seccomp.json"
    if profile_bytes is not None:
        profile_path.write_bytes(profile_bytes)
    set_default_seccomp_profile(tmp_path, monkeypatch, profile_path)

    with pytest.raises(SandboxingError) as error:
        resolve_user_configuration(project, build_user_configuration({}), [])

    assert str(error.value) == f"cannot read the default seccomp profile {profile_path}: {reason}"


@pytest.mark.parametrize(
    ("image", "access", "message"),
    [
        pytest.param(
            "localhost/workgraph-no-such-image",
            [],
            "image localhost/workgraph-no-such-image is not present; "
            "pull it with podman pull localhost/workgraph-no-such-image",
            id="missing-image",
        ),
        pytest.param(
            "docker.io/library/debian:bookworm-slim",
            ["ghost"],
            "cannot read the default seccomp profile {profile_path}: No such file or directory",
            id="access-name-in-no-catalog-table",
        ),
    ],
)
def test_the_seccomp_profile_check_runs_after_the_image_check_and_before_the_access_check(
    project: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    image: str,
    access: list[str],
    message: str,
) -> None:
    profile_path = tmp_path / "missing-seccomp.json"
    set_default_seccomp_profile(tmp_path, monkeypatch, profile_path)

    with pytest.raises(SandboxingError) as error:
        resolve_user_configuration(
            project, replace(build_user_configuration({}), podman_image=image), access
        )

    assert str(error.value) == message.format(profile_path=profile_path)


def test_an_access_name_in_no_catalog_table_fails(project: Path) -> None:
    workflow = write_and_load_workflow(
        project,
        "command_with_access",
        {"nodes.check.access": ["ghost"]},
        workflow_name=WORKFLOW_NAME,
    )
    with pytest.raises(SandboxingError) as error:
        run_start_check(
            WORKFLOW_NAME,
            workflow,
            build_user_configuration({}),
            os.path.realpath(project),
            str(project / RUN_STATE_DIR),
        )
    assert str(error.value) == "sandboxed: node 'check': access name 'ghost' is not in the catalog"


def test_check_podman_on_path_passes_with_podman_on_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PATH", build_podman_only_path(tmp_path))

    check_podman_on_path()


def test_check_podman_on_path_fails_without_podman_on_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    empty_path_directory = tmp_path / "empty-path"
    empty_path_directory.mkdir()
    monkeypatch.setenv("PATH", str(empty_path_directory))

    with pytest.raises(SandboxingError) as error:
        check_podman_on_path()
    assert str(error.value) == 'sandboxing "podman" needs podman on PATH'


def test_a_symbolic_link_to_a_missing_target_is_a_missing_source(
    project: Path, tmp_path: Path
) -> None:
    dangling_link = tmp_path / "dangling-link"
    dangling_link.symlink_to(tmp_path / "missing-target")
    workflow = write_and_load_workflow(
        project, "command_with_access", CACHE_ACCESS, workflow_name=WORKFLOW_NAME
    )
    user_configuration = build_user_configuration({"cache": build_mount(dangling_link)})
    with pytest.raises(SandboxingError) as error:
        run_start_check(
            WORKFLOW_NAME,
            workflow,
            user_configuration,
            os.path.realpath(project),
            str(project / RUN_STATE_DIR),
        )
    assert str(error.value) == (
        f"{WORKFLOW_NAME}: node 'check': mount 'cache': source {dangling_link} is missing"
    )


def test_destinations_with_one_normalized_path_clash_and_the_message_names_the_first_mount_first(
    project: Path, tmp_path: Path, home: Path
) -> None:
    alpha_source = tmp_path / "alpha-source"
    alpha_source.mkdir()
    beta_source = tmp_path / "beta-source"
    beta_source.mkdir()
    shared_destination = tmp_path / "container" / "data"
    write_user_configuration(
        home,
        "podman",
        {
            "mounts": {
                "alpha": {
                    "source": str(alpha_source),
                    "mode": "ro",
                    "destination": str(shared_destination),
                },
                "beta": {
                    "source": str(beta_source),
                    "mode": "ro",
                    "destination": f"{tmp_path}/container/other/../data",
                },
            }
        },
    )
    user_configuration = load_user_configuration(project)
    workflow = write_and_load_workflow(
        project,
        "command_with_access",
        {"nodes.check.access": ["beta", "alpha"]},
        workflow_name=WORKFLOW_NAME,
    )
    with pytest.raises(SandboxingError) as error:
        run_start_check(
            WORKFLOW_NAME,
            workflow,
            user_configuration,
            os.path.realpath(project),
            str(project / RUN_STATE_DIR),
        )
    assert str(error.value) == (
        f"{WORKFLOW_NAME}: node 'check': mounts 'beta' and 'alpha' "
        f"have the same destination {shared_destination}"
    )


def test_a_run_working_tree_mount_and_a_mount_of_its_real_path_have_the_same_destination(
    project: Path,
) -> None:
    init_repository(project)
    project_real_path = os.path.realpath(project)
    user_configuration = build_user_configuration(
        {
            "tree": Mount("@tree", "@tree", read_only=True),
            "checkout": build_mount(Path(project_real_path)),
        }
    )
    workflow = write_and_load_workflow(
        project,
        "command_with_access",
        {"nodes.check.access": ["tree", "checkout"]},
        workflow_name=WORKFLOW_NAME,
    )
    with pytest.raises(SandboxingError) as error:
        run_start_check(
            WORKFLOW_NAME,
            workflow,
            user_configuration,
            project_real_path,
            str(project / RUN_STATE_DIR),
        )
    assert str(error.value) == (
        f"sandboxed: node 'check': mounts 'tree' and 'checkout' "
        f"have the same destination {project_real_path}"
    )


@pytest.mark.parametrize(
    "path_inside_run_state_directory",
    ["", "node-run.store"],
    ids=["the-run-state-directory", "a-path-inside-it"],
)
def test_a_destination_at_or_inside_the_run_state_directory_is_provided_by_workgraph(
    project: Path, tmp_path: Path, path_inside_run_state_directory: str
) -> None:
    cache_source = tmp_path / "cache-source"
    cache_source.mkdir()
    run_state_directory = project / ".workgraph" / "run-state"
    destination = run_state_directory / path_inside_run_state_directory
    user_configuration = build_user_configuration(
        {"cache": build_mount(cache_source, destination=str(destination))}
    )
    workflow = write_and_load_workflow(
        project, "command_with_access", CACHE_ACCESS, workflow_name=WORKFLOW_NAME
    )
    with pytest.raises(SandboxingError) as error:
        run_start_check(
            WORKFLOW_NAME,
            workflow,
            user_configuration,
            os.path.realpath(project),
            run_state_directory=str(run_state_directory),
        )
    assert str(error.value) == (
        f"{WORKFLOW_NAME}: node 'check': mount 'cache': "
        f"destination {destination} is provided by workgraph"
    )


@pytest.mark.parametrize(
    ("source_template", "destination_template"),
    [
        (
            "@tree/.workgraph/run-state",
            "{real_project}/.workgraph/run-state",
        ),
        ("{cache_source}", "{real_project}/.workgraph/run-state/node-run.store"),
        ("{cache_source}", "{link}/.workgraph/run-state"),
    ],
    ids=[
        "path-of-the-run-working-tree",
        "path-source-under-the-real-path",
        "path-source-under-the-symbolic-link",
    ],
)
def test_a_destination_in_the_run_state_directory_is_provided_by_workgraph_for_a_target_directory_behind_a_symbolic_link(  # noqa: E501
    project: Path, tmp_path: Path, source_template: str, destination_template: str
) -> None:
    init_repository(project)
    (project / RUN_STATE_DIR).mkdir(parents=True)
    cache_source = tmp_path / "cache-source"
    cache_source.mkdir()
    link = tmp_path / "link"
    link.symlink_to(project)
    paths = {
        "cache_source": cache_source,
        "link": link,
        "real_project": os.path.realpath(project),
    }
    destination = destination_template.format(**paths)
    cache_mount = Mount(source_template.format(**paths), destination, read_only=True)
    workflow = write_and_load_workflow(
        project, "command_with_access", CACHE_ACCESS, workflow_name=WORKFLOW_NAME
    )

    with pytest.raises(SandboxingError) as error:
        run_start_check(
            WORKFLOW_NAME,
            workflow,
            build_user_configuration({"cache": cache_mount}),
            os.path.realpath(project),
            str(link / RUN_STATE_DIR),
        )

    assert str(error.value) == (
        f"{WORKFLOW_NAME}: node 'check': mount 'cache': "
        f"destination {destination} is provided by workgraph"
    )


def test_the_script_path_is_provided_by_workgraph_for_a_script_node(
    project: Path, tmp_path: Path
) -> None:
    cache_source = tmp_path / "cache-source"
    cache_source.mkdir()
    write_script(project, "probe.py", "#!/usr/bin/env python3\nprint('probe')\n")
    destination = str(project / ".workgraph" / "scripts" / "probe.py")
    user_configuration = build_user_configuration(
        {"cache": build_mount(cache_source, destination=destination)}
    )
    workflow = write_and_load_workflow(project, "script_with_access", workflow_name=WORKFLOW_NAME)
    with pytest.raises(SandboxingError) as error:
        run_start_check(
            WORKFLOW_NAME,
            workflow,
            user_configuration,
            os.path.realpath(project),
            str(project / RUN_STATE_DIR),
        )
    assert str(error.value) == (
        f"{WORKFLOW_NAME}: node 'check': mount 'cache': "
        f"destination {destination} is provided by workgraph"
    )


@pytest.mark.parametrize(
    "build_destination",
    [lambda project, home: home, lambda project, home: project],
    ids=["the-host-home-path", "the-target-directory"],
)
def test_the_home_path_and_the_target_directory_pass(
    project: Path, home: Path, tmp_path: Path, build_destination: Callable[[Path, Path], Path]
) -> None:
    cache_source = tmp_path / "cache-source"
    cache_source.mkdir()
    destination = str(build_destination(project, home))
    user_configuration = build_user_configuration(
        {"cache": build_mount(cache_source, destination=destination)}
    )
    workflow = write_and_load_workflow(
        project, "command_with_access", CACHE_ACCESS, workflow_name=WORKFLOW_NAME
    )
    start_check_mounts = run_start_check(
        WORKFLOW_NAME,
        workflow,
        user_configuration,
        os.path.realpath(project),
        str(project / RUN_STATE_DIR),
    )
    assert start_check_mounts.resolved_mounts == {
        "cache": Mount(str(cache_source), destination, read_only=True)
    }
    assert start_check_mounts.skipped_mounts == {}


def test_a_name_listed_twice_counts_once(project: Path, tmp_path: Path) -> None:
    cache_source = tmp_path / "cache-source"
    cache_source.mkdir()
    user_configuration = build_user_configuration({"cache": build_mount(cache_source)})
    workflow = write_and_load_workflow(
        project,
        "command_with_access",
        {"nodes.check.access": ["cache", "cache"]},
        workflow_name=WORKFLOW_NAME,
    )
    start_check_mounts = run_start_check(
        WORKFLOW_NAME,
        workflow,
        user_configuration,
        os.path.realpath(project),
        str(project / RUN_STATE_DIR),
    )
    assert start_check_mounts.resolved_mounts == {
        "cache": Mount(str(cache_source), str(cache_source), read_only=True)
    }
    assert start_check_mounts.skipped_mounts == {}


def test_groups_expand_in_place_and_a_name_reached_twice_counts_once(
    project: Path, tmp_path: Path
) -> None:
    one_source = tmp_path / "one-source"
    one_source.mkdir()
    two_source = tmp_path / "two-source"
    two_source.mkdir()
    one_mount = build_mount(one_source)
    two_mount = build_mount(two_source)
    spare_mount = Mount(
        str(tmp_path / "spare-missing"),
        str(tmp_path / "spare-missing"),
        read_only=True,
        optional=True,
    )
    groups = {"inner": ["two"], "pair": ["inner", "one"], "spares": ["spare"]}
    user_configuration = replace(
        build_user_configuration({"one": one_mount, "two": two_mount, "spare": spare_mount}),
        groups=groups,
    )
    workflow = write_and_load_workflow(
        project,
        "command_with_access",
        {"nodes.check.access": ["pair", "one", "spares", "pair"]},
        workflow_name=WORKFLOW_NAME,
    )

    start_check_mounts = run_start_check(
        WORKFLOW_NAME,
        workflow,
        user_configuration,
        os.path.realpath(project),
        str(project / RUN_STATE_DIR),
    )

    assert list(start_check_mounts.resolved_mounts) == ["two", "one"]
    assert start_check_mounts.resolved_mounts == {"two": two_mount, "one": one_mount}
    assert list(start_check_mounts.skipped_mounts) == ["spare"]
    assert start_check_mounts.skipped_mounts == {"spare": spare_mount}


def test_a_network_rule_of_the_access_passes_the_start_check_and_is_neither_kept_nor_skipped(
    project: Path, tmp_path: Path
) -> None:
    cache_source = tmp_path / "cache-source"
    cache_source.mkdir()
    user_configuration = replace(
        build_user_configuration({"cache": build_mount(cache_source)}),
        networks={"web": NetworkRule(frozenset({("example.com", 443)}))},
    )
    workflow = write_and_load_workflow(
        project,
        "command_with_access",
        {"nodes.check.access": ["web", "cache"]},
        workflow_name=WORKFLOW_NAME,
    )

    start_check_mounts = run_start_check(
        WORKFLOW_NAME,
        workflow,
        user_configuration,
        os.path.realpath(project),
        str(project / RUN_STATE_DIR),
    )

    assert start_check_mounts.resolved_mounts == {
        "cache": Mount(str(cache_source), str(cache_source), read_only=True)
    }
    assert start_check_mounts.skipped_mounts == {}


def test_a_container_setting_of_the_access_passes_the_start_check_and_is_neither_kept_nor_skipped(
    project: Path, home: Path, tmp_path: Path
) -> None:
    cache_source = tmp_path / "cache-source"
    cache_source.mkdir()
    write_user_configuration(
        home,
        "podman",
        {
            "mounts": {"cache": {"source": str(cache_source), "mode": "ro"}},
            "containers": {"nested": {"unmask_proc": True}},
        },
    )
    user_configuration = load_user_configuration(project)
    workflow = write_and_load_workflow(
        project,
        "command_with_access",
        {"nodes.check.access": ["cache", "nested"]},
        workflow_name=WORKFLOW_NAME,
    )

    start_check_mounts = run_start_check(
        WORKFLOW_NAME,
        workflow,
        user_configuration,
        os.path.realpath(project),
        str(project / RUN_STATE_DIR),
    )

    assert start_check_mounts.resolved_mounts == {
        "cache": Mount(str(cache_source), str(cache_source), read_only=True)
    }
    assert start_check_mounts.skipped_mounts == {}


def test_a_variable_entry_of_the_access_passes_the_access_name_rule_and_resolves_its_literals_and_sources(
    project: Path, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("WG_HOST_SOURCE", "host value")
    write_user_configuration(
        home,
        "podman",
        {
            "variables": {
                "token": {
                    "set": {
                        "WG_LITERAL": "literal value",
                        "WG_EMPTY": "",
                        "WG_RENAMED": {"source": "WG_HOST_SOURCE"},
                    }
                }
            }
        },
    )
    user_configuration = load_user_configuration(project)
    workflow = write_and_load_workflow(
        project,
        "command_with_access",
        {"nodes.check.access": ["token"]},
        workflow_name=WORKFLOW_NAME,
    )

    start_check_result = run_start_check(
        WORKFLOW_NAME,
        workflow,
        user_configuration,
        os.path.realpath(project),
        str(project / RUN_STATE_DIR),
    )

    assert start_check_result.resolved_variables == {
        "token": ResolvedVariableEntry(
            {"WG_LITERAL": "literal value", "WG_EMPTY": "", "WG_RENAMED": "host value"}
        )
    }
    assert start_check_result.skipped_variables == []
    assert start_check_result.resolved_mounts == {}
    assert start_check_result.skipped_mounts == {}


@pytest.mark.parametrize(
    ("access", "groups"),
    [(["zeta", "alpha"], {}), (["pair"], {"pair": ["zeta", "alpha"]})],
    ids=["direct", "through-a-group"],
)
def test_a_variable_set_by_two_entries_fails_and_names_the_first_entry_first(
    project: Path,
    home: Path,
    monkeypatch: pytest.MonkeyPatch,
    access: list[str],
    groups: dict[str, list[str]],
) -> None:
    monkeypatch.setenv("WG_HOST_SOURCE", "host value")
    write_user_configuration(
        home,
        "podman",
        {
            "variables": {
                "zeta": {
                    "set": {
                        "WG_ONLY_ZETA": "zeta value",
                        "WG_SHARED": {"source": "WG_HOST_SOURCE"},
                    }
                },
                "alpha": {"set": {"WG_SHARED": "alpha value", "WG_ONLY_ALPHA": "alpha"}},
            },
            "groups": groups,
        },
    )
    user_configuration = load_user_configuration(project)
    workflow = write_and_load_workflow(
        project, "command_with_access", {"nodes.check.access": access}, workflow_name=WORKFLOW_NAME
    )

    with pytest.raises(SandboxingError) as error:
        run_start_check(
            WORKFLOW_NAME,
            workflow,
            user_configuration,
            os.path.realpath(project),
            str(project / RUN_STATE_DIR),
        )

    assert str(error.value) == (
        f"{WORKFLOW_NAME}: node 'check': variable WG_SHARED is set by 'zeta' and 'alpha'"
    )


def test_the_duplicate_rule_compares_a_variable_that_an_optional_entry_skips(
    project: Path, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("WG_MISSING", raising=False)
    write_user_configuration(
        home,
        "podman",
        {
            "variables": {
                "zeta": {"set": {"WG_SHARED": {"source": "WG_MISSING"}}, "optional": True},
                "alpha": {"set": {"WG_SHARED": "alpha value"}},
            }
        },
    )
    user_configuration = load_user_configuration(project)
    workflow = write_and_load_workflow(
        project,
        "command_with_access",
        {"nodes.check.access": ["zeta", "alpha"]},
        workflow_name=WORKFLOW_NAME,
    )

    with pytest.raises(SandboxingError) as error:
        run_start_check(
            WORKFLOW_NAME,
            workflow,
            user_configuration,
            os.path.realpath(project),
            str(project / RUN_STATE_DIR),
        )

    assert str(error.value) == (
        f"{WORKFLOW_NAME}: node 'check': variable WG_SHARED is set by 'zeta' and 'alpha'"
    )


def test_an_entry_reached_twice_through_groups_counts_once(
    project: Path, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("WG_HOST_SOURCE", "host value")
    write_user_configuration(
        home,
        "podman",
        {
            "variables": {
                "token": {
                    "set": {
                        "WG_LITERAL": "literal value",
                        "WG_RENAMED": {"source": "WG_HOST_SOURCE"},
                    }
                }
            },
            "groups": {"left": ["token"], "right": ["token"]},
        },
    )
    user_configuration = load_user_configuration(project)
    workflow = write_and_load_workflow(
        project,
        "command_with_access",
        {"nodes.check.access": ["left", "right"]},
        workflow_name=WORKFLOW_NAME,
    )

    start_check_result = run_start_check(
        WORKFLOW_NAME,
        workflow,
        user_configuration,
        os.path.realpath(project),
        str(project / RUN_STATE_DIR),
    )

    assert start_check_result.resolved_variables == {
        "token": ResolvedVariableEntry({"WG_LITERAL": "literal value", "WG_RENAMED": "host value"})
    }
    assert start_check_result.skipped_variables == []


def test_a_missing_host_variable_of_a_non_optional_entry_fails_the_access_check(
    project: Path, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("WG_MISSING", raising=False)
    monkeypatch.setenv("WG_HOST_SOURCE", "host value")
    write_user_configuration(
        home,
        "podman",
        {
            "variables": {
                "token": {
                    "set": {
                        "WG_LITERAL": "literal value",
                        "WG_ABSENT": {"source": "WG_MISSING"},
                        "WG_RENAMED": {"source": "WG_HOST_SOURCE"},
                    },
                }
            }
        },
    )
    user_configuration = load_user_configuration(project)
    workflow = write_and_load_workflow(
        project,
        "chain",
        {"nodes.first.access": ["token"], "nodes.second.access": ["token"]},
        workflow_name=WORKFLOW_NAME,
    )

    with pytest.raises(SandboxingError) as error:
        run_start_check(
            WORKFLOW_NAME,
            workflow,
            user_configuration,
            os.path.realpath(project),
            str(project / RUN_STATE_DIR),
        )

    assert str(error.value) == (
        f"{WORKFLOW_NAME}: node 'first': host variable WG_MISSING is not set"
    )


def test_an_optional_entry_skips_a_missing_host_variable_once_across_nodes_and_keeps_its_other_variables(
    project: Path, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("WG_MISSING", raising=False)
    monkeypatch.setenv("WG_HOST_SOURCE", "host value")
    write_user_configuration(
        home,
        "podman",
        {
            "variables": {
                "token": {
                    "set": {
                        "WG_LITERAL": "literal value",
                        "WG_ABSENT": {"source": "WG_MISSING"},
                        "WG_RENAMED": {"source": "WG_HOST_SOURCE"},
                    },
                    "optional": True,
                }
            }
        },
    )
    user_configuration = load_user_configuration(project)
    workflow = write_and_load_workflow(
        project,
        "chain",
        {"nodes.first.access": ["token"], "nodes.second.access": ["token"]},
        workflow_name=WORKFLOW_NAME,
    )

    start_check_result = run_start_check(
        WORKFLOW_NAME,
        workflow,
        user_configuration,
        os.path.realpath(project),
        str(project / RUN_STATE_DIR),
    )

    assert start_check_result.skipped_variables == [
        SkippedVariable("token", "WG_ABSENT", "WG_MISSING")
    ]
    assert {
        name: resolved_entry.variables
        for name, resolved_entry in start_check_result.resolved_variables.items()
    } == {"token": {"WG_LITERAL": "literal value", "WG_RENAMED": "host value"}}


def test_a_host_variable_set_to_the_empty_string_counts_as_set(
    project: Path, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("WG_EMPTY_HOST", "")
    write_user_configuration(
        home,
        "podman",
        {
            "variables": {
                "token": {
                    "set": {
                        "WG_EMPTY_RENAMED": {"source": "WG_EMPTY_HOST"},
                        "WG_LITERAL": "literal value",
                    },
                    "optional": True,
                }
            }
        },
    )
    user_configuration = load_user_configuration(project)
    workflow = write_and_load_workflow(
        project,
        "command_with_access",
        {"nodes.check.access": ["token"]},
        workflow_name=WORKFLOW_NAME,
    )

    start_check_result = run_start_check(
        WORKFLOW_NAME,
        workflow,
        user_configuration,
        os.path.realpath(project),
        str(project / RUN_STATE_DIR),
    )

    assert start_check_result.skipped_variables == []
    assert {
        name: resolved_entry.variables
        for name, resolved_entry in start_check_result.resolved_variables.items()
    } == {"token": {"WG_EMPTY_RENAMED": "", "WG_LITERAL": "literal value"}}


@pytest.mark.parametrize(
    ("workflow_file", "access_key", "access", "build_expected_message"),
    [
        (
            "command_with_access",
            "nodes.check.access",
            ["token", "outer", "inner"],
            lambda outer_source: (
                f"{WORKFLOW_NAME}: node 'check': mount 'inner': mount point "
                f"{outer_source}/missing does not exist inside read-only mount 'outer'"
            ),
        ),
        (
            "agents",
            "defaults.access",
            ["token"],
            lambda outer_source: f"{WORKFLOW_NAME}: node 'plan': harness claude has no home mount",
        ),
    ],
    ids=["mount-point-rule", "harness-rules"],
)
def test_the_variable_rules_run_after_the_mount_point_rule_and_the_harness_rules(
    project: Path,
    home: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    workflow_file: str,
    access_key: str,
    access: list[str],
    build_expected_message: Callable[[Path], str],
) -> None:
    monkeypatch.delenv("WG_MISSING", raising=False)
    outer_source = tmp_path / "outer-source"
    outer_source.mkdir()
    inner_source = tmp_path / "inner-source"
    inner_source.mkdir()
    outer_destination = tmp_path / "outer-destination"
    write_user_configuration(
        home,
        "podman",
        {
            "mounts": {
                "outer": {
                    "source": str(outer_source),
                    "mode": "ro",
                    "destination": str(outer_destination),
                },
                "inner": {
                    "source": str(inner_source),
                    "mode": "ro",
                    "destination": str(outer_destination / "missing"),
                },
            },
            "variables": {"token": {"set": {"WG_ABSENT": {"source": "WG_MISSING"}}}},
        },
    )
    user_configuration = load_user_configuration(project)
    workflow = write_and_load_workflow(
        project, workflow_file, {access_key: access}, workflow_name=WORKFLOW_NAME
    )

    with pytest.raises(SandboxingError) as error:
        run_start_check(
            WORKFLOW_NAME,
            workflow,
            user_configuration,
            os.path.realpath(project),
            str(project / RUN_STATE_DIR),
        )

    assert str(error.value) == build_expected_message(outer_source)


@pytest.mark.parametrize(
    "variable_value",
    ["line1\nWG_HOST_SECRET", "a\rb", {"source": "WG_HOST_SOURCE"}],
    ids=["newline-literal", "carriage-return-literal", "newline-host-variable"],
)
def test_a_variable_value_with_a_line_break_fails_the_access_check(
    project: Path, home: Path, monkeypatch: pytest.MonkeyPatch, variable_value: str | dict[str, str]
) -> None:
    monkeypatch.setenv("WG_HOST_SOURCE", "a\nb")
    write_user_configuration(
        home, "podman", {"variables": {"probe": {"set": {"WG_X": variable_value}}}}
    )
    user_configuration = load_user_configuration(project)
    workflow = write_and_load_workflow(
        project,
        "command_with_access",
        {"nodes.check.access": ["probe"]},
        workflow_name=WORKFLOW_NAME,
    )

    with pytest.raises(SandboxingError) as error:
        run_start_check(
            WORKFLOW_NAME,
            workflow,
            user_configuration,
            os.path.realpath(project),
            str(project / RUN_STATE_DIR),
        )

    assert str(error.value) == (
        f"{WORKFLOW_NAME}: node 'check': variable WG_X of 'probe' holds a line break"
    )


def test_a_variable_line_of_65535_bytes_passes_the_access_check(project: Path) -> None:
    user_configuration = build_user_configuration(
        {}, variables={"probe": VariableEntry({"WG_X": "a" * 65530})}
    )
    workflow = write_and_load_workflow(
        project,
        "command_with_access",
        {"nodes.check.access": ["probe"]},
        workflow_name=WORKFLOW_NAME,
    )

    start_check_result = run_start_check(
        WORKFLOW_NAME,
        workflow,
        user_configuration,
        os.path.realpath(project),
        str(project / RUN_STATE_DIR),
    )

    assert start_check_result.resolved_variables == {
        "probe": ResolvedVariableEntry({"WG_X": "a" * 65530})
    }
    assert start_check_result.skipped_variables == []
    assert start_check_result.resolved_mounts == {}
    assert start_check_result.skipped_mounts == {}


def test_a_variable_line_of_65536_bytes_fails_the_access_check(project: Path) -> None:
    user_configuration = build_user_configuration(
        {}, variables={"probe": VariableEntry({"WG_X": "a" * 65531})}
    )
    workflow = write_and_load_workflow(
        project,
        "command_with_access",
        {"nodes.check.access": ["probe"]},
        workflow_name=WORKFLOW_NAME,
    )

    with pytest.raises(SandboxingError) as error:
        run_start_check(
            WORKFLOW_NAME,
            workflow,
            user_configuration,
            os.path.realpath(project),
            str(project / RUN_STATE_DIR),
        )

    assert str(error.value) == (
        f"{WORKFLOW_NAME}: node 'check': variable WG_X of 'probe' is longer than 65535 bytes"
    )


def test_the_length_rule_counts_the_utf8_bytes_of_the_variable_line(project: Path) -> None:
    user_configuration = build_user_configuration(
        {}, variables={"probe": VariableEntry({"WG_X": "é" * 32766})}
    )
    workflow = write_and_load_workflow(
        project,
        "command_with_access",
        {"nodes.check.access": ["probe"]},
        workflow_name=WORKFLOW_NAME,
    )

    with pytest.raises(SandboxingError) as error:
        run_start_check(
            WORKFLOW_NAME,
            workflow,
            user_configuration,
            os.path.realpath(project),
            str(project / RUN_STATE_DIR),
        )

    assert str(error.value) == (
        f"{WORKFLOW_NAME}: node 'check': variable WG_X of 'probe' is longer than 65535 bytes"
    )


def test_a_value_with_a_line_break_and_a_long_line_fails_with_the_line_break_message(
    project: Path,
) -> None:
    user_configuration = build_user_configuration(
        {}, variables={"probe": VariableEntry({"WG_X": "line1\n" + "a" * 65535})}
    )
    workflow = write_and_load_workflow(
        project,
        "command_with_access",
        {"nodes.check.access": ["probe"]},
        workflow_name=WORKFLOW_NAME,
    )

    with pytest.raises(SandboxingError) as error:
        run_start_check(
            WORKFLOW_NAME,
            workflow,
            user_configuration,
            os.path.realpath(project),
            str(project / RUN_STATE_DIR),
        )

    assert str(error.value) == (
        f"{WORKFLOW_NAME}: node 'check': variable WG_X of 'probe' holds a line break"
    )


@pytest.mark.parametrize(
    ("access", "expected_rule"),
    [
        (["web"], NetworkRule(frozenset({("example.com", 443)}))),
        (
            ["online"],
            NetworkRule(
                frozenset({("example.com", 443), ("api.example.com", 443), ("example.com", 8443)})
            ),
        ),
        (
            ["ollama", "dev"],
            NetworkRule(frozenset({("example.com", 443)}), frozenset({8080, 11434})),
        ),
        (["cache"], NetworkRule(frozenset())),
        ([], NetworkRule(frozenset())),
        (
            ["internet", "web"],
            NetworkRule(frozenset({("example.com", 443)}), open=True),
        ),
        (
            ["internet-without-example", "restricted-internet"],
            NetworkRule(
                frozenset(),
                open=True,
                blocked_hosts=frozenset({"example.com", "www.example.com"}),
            ),
        ),
        (
            ["internet-without-example", "web"],
            NetworkRule(
                frozenset({("example.com", 443)}),
                open=True,
                blocked_hosts=frozenset({"example.com"}),
            ),
        ),
        (
            ["internet-without-example", "internet"],
            NetworkRule(frozenset(), open=True, blocked_hosts=frozenset({"example.com"})),
        ),
    ],
    ids=[
        "one-rule",
        "a-group-of-two-rules-and-a-mount",
        "loopback-ports-of-two-rules",
        "a-mount-only",
        "an-empty-access",
        "an-open-rule-and-a-rule-with-hosts",
        "blocked-hosts-of-two-open-rules-one-through-a-group",
        "a-blocked-host-that-another-rule-lists-in-hosts",
        "a-blocked-host-and-an-open-rule-without-blocked-hosts",
    ],
)
def test_merge_network_rules_unions_the_rules_of_the_expanded_access(
    access: list[str], expected_rule: NetworkRule
) -> None:
    user_configuration = replace(
        build_user_configuration({"cache": build_mount(Path("/srv/cache"))}),
        networks={
            "web": NetworkRule(frozenset({("example.com", 443)})),
            "api": NetworkRule(frozenset({("api.example.com", 443), ("example.com", 8443)})),
            "spare": NetworkRule(frozenset({("spare.example", 443)})),
            "ollama": NetworkRule(frozenset(), frozenset({11434})),
            "dev": NetworkRule(frozenset({("example.com", 443)}), frozenset({8080, 11434})),
            "internet": NetworkRule(frozenset(), open=True),
            "internet-without-example": NetworkRule(
                frozenset(), open=True, blocked_hosts=frozenset({"example.com"})
            ),
            "internet-without-www-example": NetworkRule(
                frozenset(), open=True, blocked_hosts=frozenset({"www.example.com"})
            ),
        },
        groups={
            "online": ["web", "api", "cache"],
            "restricted-internet": ["internet-without-www-example"],
        },
    )

    assert merge_network_rules(user_configuration, access) == expected_rule


@pytest.mark.parametrize(
    ("access", "expected_unmasked"),
    [
        (["nested"], True),
        (["podman"], True),
        (["masked", "nested"], True),
        (["masked"], False),
        (["cache"], False),
        ([], False),
    ],
    ids=[
        "setting",
        "group",
        "a-false-and-a-true-setting",
        "false-setting",
        "a-mount-only",
        "empty",
    ],
)
def test_is_proc_unmasked_holds_when_a_container_setting_of_the_expanded_access_unmasks_proc(
    project: Path, home: Path, access: list[str], expected_unmasked: bool
) -> None:
    write_user_configuration(
        home,
        "podman",
        {
            "mounts": {"cache": {"source": "/srv/cache", "mode": "ro"}},
            "containers": {"nested": {"unmask_proc": True}, "masked": {"unmask_proc": False}},
            "groups": {"podman": ["cache", "nested"]},
        },
    )
    user_configuration = load_user_configuration(project)

    assert is_proc_unmasked(user_configuration, access) is expected_unmasked


@pytest.mark.parametrize(
    ("selinux", "unmask_proc", "expected_options"),
    [
        ("confined", False, ["seccomp=/dev/fd/9"]),
        ("confined", True, ["seccomp=/dev/fd/9", "unmask=/proc/*"]),
        ("disabled", True, ["seccomp=/dev/fd/9", "label=disable", "unmask=/proc/*"]),
    ],
    ids=["masked", "unmasked", "unmasked-with-selinux-disabled"],
)
def test_build_podman_argv_passes_the_security_options_before_the_network(
    selinux: str, unmask_proc: bool, expected_options: list[str]
) -> None:
    argv = build_podman_argv(
        "container",
        "node#1",
        replace(build_user_configuration({}), podman_selinux=selinux),
        "/work",
        [],
        {},
        {},
        ["true"],
        interactive=False,
        network_rule=NetworkRule(frozenset()),
        proxy_port=None,
        proxy_variables={},
        harness_variables={},
        entry_variables={},
        env_file_descriptor=None,
        unmask_proc=unmask_proc,
        hooks_directory=None,
        pinned_addresses={},
        seccomp_profile_descriptor=9,
    )

    security_options = [
        argv[index + 1] for index, argument in enumerate(argv) if argument == "--security-opt"
    ]
    assert security_options == expected_options
    assert all(
        index < argv.index("--network")
        for index, argument in enumerate(argv)
        if argument == "--security-opt"
    )


@pytest.mark.parametrize(
    (
        "probe_mounts",
        "target_directory",
        "expected_probe_mount_options",
        "expected_tmpfs_mount_option",
    ),
    [
        (
            {"probe": Mount("/home/user/a,b", "/probe", read_only=True)},
            "/work",
            ['type=bind,"source=/home/user/a,b",destination=/probe,ro=true'],
            "type=tmpfs,destination=/work,U=true",
        ),
        (
            {"probe": Mount("/data", '/pro"be', read_only=False)},
            "/work",
            ['type=bind,source=/data,"destination=/pro""be"'],
            "type=tmpfs,destination=/work,U=true",
        ),
        (
            {"probe": Mount('/home/user/q"uo,te', '/pro,be"x', read_only=False)},
            "/work",
            ['type=bind,"source=/home/user/q""uo,te","destination=/pro,be""x"'],
            "type=tmpfs,destination=/work,U=true",
        ),
        ({}, "/work,dir", [], 'type=tmpfs,"destination=/work,dir",U=true'),
    ],
    ids=[
        "read-only-source-with-a-comma",
        "read-write-destination-with-a-double-quote",
        "source-and-destination-with-a-comma-and-a-double-quote",
        "tmpfs-destination-with-a-comma",
    ],
)
def test_build_podman_argv_quotes_a_mount_field_that_holds_a_comma_or_a_double_quote(
    tmp_path: Path,
    home: Path,
    probe_mounts: dict[str, Mount],
    target_directory: str,
    expected_probe_mount_options: list[str],
    expected_tmpfs_mount_option: str,
) -> None:
    user_configuration = build_user_configuration(probe_mounts)
    home_directory = tmp_path / "container-home"
    container_mounts = list_container_mounts(
        user_configuration, list(probe_mounts), {}, None, [], target_directory, home_directory
    )

    argv = build_podman_argv(
        "container",
        "node#1",
        user_configuration,
        target_directory,
        container_mounts,
        {},
        {},
        ["true"],
        interactive=False,
        network_rule=NetworkRule(frozenset()),
        proxy_port=None,
        proxy_variables={},
        harness_variables={},
        entry_variables={},
        env_file_descriptor=None,
        unmask_proc=False,
        hooks_directory=None,
        pinned_addresses={},
        seccomp_profile_descriptor=9,
    )

    assert [argv[index + 1] for index, argument in enumerate(argv) if argument == "--mount"] == [
        *expected_probe_mount_options,
        f"type=bind,source={home_directory},destination={home}",
        expected_tmpfs_mount_option,
    ]


PROXY_VARIABLES_FOR_PORT_4567 = [
    ("HTTPS_PROXY", "http://127.0.0.1:4567"),
    ("https_proxy", "http://127.0.0.1:4567"),
    ("NO_PROXY", "localhost,127.0.0.1,::1"),
    ("no_proxy", "localhost,127.0.0.1,::1"),
]


@pytest.mark.parametrize(
    ("harness_name", "expected_variables"),
    [
        (None, PROXY_VARIABLES_FOR_PORT_4567),
        ("claude", [*PROXY_VARIABLES_FOR_PORT_4567, ("CLAUDE_CODE_PROXY_RESOLVES_HOSTS", "1")]),
        ("codex", PROXY_VARIABLES_FOR_PORT_4567),
        ("pi", PROXY_VARIABLES_FOR_PORT_4567),
    ],
    ids=["no-harness", "claude", "codex", "pi"],
)
def test_list_proxy_variables_sets_the_four_proxy_variables_and_the_resolver_variable_for_claude(
    harness_name: str | None, expected_variables: list[tuple[str, str]]
) -> None:
    assert list(list_proxy_variables(4567, harness_name).items()) == expected_variables


@pytest.mark.parametrize(
    ("workflow_file_name", "overrides", "failing_node"),
    [
        ("start_declared_second_with_access", {}, "first"),
        (
            "fan_of_one_with_access",
            {"nodes.checks.access": None, "nodes.lint.access": ["lint-cache"]},
            "lint",
        ),
    ],
    ids=["the-first-node-in-file-order-is-not-the-start-node", "a-fanned-out-node"],
)
def test_the_first_node_in_file_order_fails_and_a_fanned_out_node_is_checked(
    project: Path,
    tmp_path: Path,
    workflow_file_name: str,
    overrides: dict[str, object],
    failing_node: str,
) -> None:
    missing_sources = {
        mount_name: tmp_path / f"{mount_name}-missing-source"
        for mount_name in ("first-cache", "second-cache", "lint-cache")
    }
    user_configuration = build_user_configuration(
        {mount_name: build_mount(source) for mount_name, source in missing_sources.items()}
    )
    workflow = write_and_load_workflow(
        project, workflow_file_name, overrides, workflow_name=WORKFLOW_NAME
    )
    with pytest.raises(SandboxingError) as error:
        run_start_check(
            WORKFLOW_NAME,
            workflow,
            user_configuration,
            os.path.realpath(project),
            str(project / RUN_STATE_DIR),
        )
    failing_mount = f"{failing_node}-cache"
    assert str(error.value) == (
        f"{WORKFLOW_NAME}: node '{failing_node}': mount '{failing_mount}': "
        f"source {missing_sources[failing_mount]} is missing"
    )


def test_a_node_without_access_takes_the_defaults_access(project: Path, tmp_path: Path) -> None:
    missing_source = tmp_path / "cache-missing-source"
    user_configuration = build_user_configuration({"cache": build_mount(missing_source)})
    workflow = write_and_load_workflow(
        project, "defaults_access", {"nodes.check.access": None}, workflow_name=WORKFLOW_NAME
    )
    with pytest.raises(SandboxingError) as error:
        run_start_check(
            WORKFLOW_NAME,
            workflow,
            user_configuration,
            os.path.realpath(project),
            str(project / RUN_STATE_DIR),
        )
    assert str(error.value) == (
        f"{WORKFLOW_NAME}: node 'check': mount 'cache': source {missing_source} is missing"
    )


def test_a_node_with_an_empty_access_does_not_take_the_defaults_access(
    project: Path, tmp_path: Path
) -> None:
    missing_source = tmp_path / "cache-missing-source"
    user_configuration = build_user_configuration({"cache": build_mount(missing_source)})
    workflow = write_and_load_workflow(project, "defaults_access", workflow_name=WORKFLOW_NAME)
    start_check_mounts = run_start_check(
        WORKFLOW_NAME,
        workflow,
        user_configuration,
        os.path.realpath(project),
        str(project / RUN_STATE_DIR),
    )
    assert start_check_mounts.resolved_mounts == {}
    assert start_check_mounts.skipped_mounts == {}


@pytest.mark.parametrize(
    ("target_directory_name", "working_tree_name"),
    [("project", "project"), ("project/sub", "project"), ("linked", "linked")],
    ids=["top-level", "subdirectory", "linked-worktree"],
)
def test_the_run_git_sources_resolve_to_the_run_working_tree_and_the_run_git_directory(
    project: Path, tmp_path: Path, target_directory_name: str, working_tree_name: str
) -> None:
    init_repository(project)
    commit_index(project, "init")
    (project / "sub").mkdir()
    add_linked_worktree(project, tmp_path / "linked")
    user_configuration = build_user_configuration(
        {
            "tree": Mount("@tree", "@tree", read_only=True),
            "git": Mount("@git", "@git", read_only=False),
        }
    )
    workflow = write_and_load_workflow(
        project,
        "command_with_access",
        {"nodes.check.access": ["tree", "git"]},
        workflow_name=WORKFLOW_NAME,
    )

    start_check_mounts = run_start_check(
        WORKFLOW_NAME,
        workflow,
        user_configuration,
        os.path.realpath(tmp_path / target_directory_name),
        str(project / RUN_STATE_DIR),
    )

    run_working_tree = os.path.realpath(tmp_path / working_tree_name)
    run_git_directory = os.path.realpath(project / ".git")
    assert start_check_mounts.resolved_mounts == {
        "tree": Mount(run_working_tree, run_working_tree, read_only=True),
        "git": Mount(run_git_directory, run_git_directory, read_only=False),
    }
    assert start_check_mounts.skipped_mounts == {}


def set_up_no_repository(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Return a directory that no git working tree contains, whatever lies above tmp_path."""
    target_directory = tmp_path / "outside"
    target_directory.mkdir()
    return target_directory


def set_up_path_without_git(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Return a repository and leave git out of PATH."""
    target_directory = tmp_path / "repository"
    target_directory.mkdir()
    init_repository(target_directory)
    monkeypatch.setenv("PATH", build_podman_only_path(tmp_path))
    return target_directory


@pytest.mark.parametrize("source", ["@tree", "@git", "@tree/.."])
@pytest.mark.parametrize(
    "set_up",
    [set_up_no_repository, set_up_path_without_git],
    ids=["no-repository", "path-without-git"],
)
def test_a_run_git_source_outside_a_git_working_tree_or_without_git_is_missing(
    project: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    source: str,
    set_up: Callable[[Path, pytest.MonkeyPatch], Path],
) -> None:
    user_configuration = build_user_configuration(
        {"run-source": Mount(source, source, read_only=True)}
    )
    workflow = write_and_load_workflow(
        project,
        "command_with_access",
        {"nodes.check.access": ["run-source"]},
        workflow_name=WORKFLOW_NAME,
    )
    target_directory = set_up(tmp_path, monkeypatch)

    with pytest.raises(SandboxingError) as error:
        run_start_check(
            WORKFLOW_NAME,
            workflow,
            user_configuration,
            os.path.realpath(target_directory),
            str(project / RUN_STATE_DIR),
        )

    assert str(error.value) == (
        f"{WORKFLOW_NAME}: node 'check': mount 'run-source': source {source}: "
        f"{os.path.realpath(target_directory)} is in no git working tree"
    )


@pytest.mark.parametrize("source", ["@tree", "@git", "@tree/.."])
def test_an_optional_run_git_source_outside_a_git_working_tree_is_skipped(
    project: Path, tmp_path: Path, source: str
) -> None:
    target_directory = tmp_path / "outside"
    target_directory.mkdir()
    run_source_mount = Mount(source, source, read_only=True, optional=True)
    user_configuration = build_user_configuration({"run-source": run_source_mount})
    workflow = write_and_load_workflow(
        project,
        "command_with_access",
        {"nodes.check.access": ["run-source"]},
        workflow_name=WORKFLOW_NAME,
    )

    start_check_mounts = run_start_check(
        WORKFLOW_NAME,
        workflow,
        user_configuration,
        os.path.realpath(target_directory),
        str(project / RUN_STATE_DIR),
    )

    assert start_check_mounts.skipped_mounts == {"run-source": run_source_mount}
    assert start_check_mounts.resolved_mounts == {}


def build_run_mount(source: str, *, optional: bool = False) -> Mount:
    """Build a read-only mount of a run source, as the configuration files give it."""
    return Mount(source, source, read_only=True, optional=optional)


def run_start_check_of_access(
    project: Path, mounts: dict[str, Mount], access: list[str]
) -> dict[str, Mount]:
    """Run the start check of a command node in the project and return the resolved mounts."""
    return resolve_user_configuration(project, build_user_configuration(mounts), access).mounts


@pytest.mark.parametrize(
    "target_directory_name", ["project", "project/sub"], ids=["top-level", "subdirectory"]
)
def test_a_path_of_the_run_working_tree_resolves_below_the_run_working_tree(
    project: Path, tmp_path: Path, target_directory_name: str
) -> None:
    init_repository(project)
    (project / "sub").mkdir()
    (project / ".claude-home").mkdir()
    (project / "file.txt").write_text("text")
    (tmp_path / "outside" / "nested").mkdir(parents=True)
    (project / "link").symlink_to(tmp_path / "outside" / "nested")
    mounts = {
        "parent": build_run_mount("@tree/.."),
        "tree": build_run_mount("@tree/"),
        "workgraph": Mount(
            "@tree/.workgraph",
            "@tree/.workgraph",
            read_only=False,
            read_only_paths=("workflows",),
        ),
        "claude-home": Mount(
            "@tree/.claude-home", "@tree/.claude-home", read_only=False, home="claude"
        ),
        "file": build_run_mount("@tree/file.txt"),
        "linked-sub": build_run_mount("@tree/link/../sub"),
    }
    workflow = write_and_load_workflow(
        project,
        "command_with_access",
        {"nodes.check.access": list(mounts)},
        workflow_name=WORKFLOW_NAME,
    )
    target_directory = tmp_path / target_directory_name

    start_check_mounts = run_start_check(
        WORKFLOW_NAME,
        workflow,
        build_user_configuration(mounts),
        os.path.realpath(target_directory),
        str(target_directory / RUN_STATE_DIR),
    )

    parent_directory = os.path.realpath(tmp_path)
    run_working_tree = os.path.realpath(project)
    assert start_check_mounts.resolved_mounts == {
        "parent": Mount(parent_directory, parent_directory, read_only=True),
        "tree": Mount(run_working_tree, run_working_tree, read_only=True),
        "workgraph": Mount(
            f"{run_working_tree}/.workgraph",
            f"{run_working_tree}/.workgraph",
            read_only=False,
            read_only_paths=("workflows",),
        ),
        "claude-home": Mount(
            f"{run_working_tree}/.claude-home",
            f"{run_working_tree}/.claude-home",
            read_only=False,
            home="claude",
        ),
        "file": Mount(
            f"{run_working_tree}/file.txt", f"{run_working_tree}/file.txt", read_only=True
        ),
        "linked-sub": Mount(f"{run_working_tree}/sub", f"{run_working_tree}/sub", read_only=True),
    }
    assert start_check_mounts.skipped_mounts == {}


def test_a_missing_path_of_the_run_working_tree_fails_with_its_resolved_source(
    project: Path,
) -> None:
    init_repository(project)

    with pytest.raises(SandboxingError) as error:
        run_start_check_of_access(project, {"absent": build_run_mount("@tree/absent")}, ["absent"])

    assert str(error.value) == (
        f"{WORKFLOW_NAME}: node 'check': mount 'absent': "
        f"source {os.path.realpath(project)}/absent is missing"
    )


def test_an_optional_missing_path_of_the_run_working_tree_is_skipped_with_its_source_as_written(
    project: Path,
) -> None:
    init_repository(project)
    absent_mount = build_run_mount("@tree/absent", optional=True)
    workflow = write_and_load_workflow(
        project,
        "command_with_access",
        {"nodes.check.access": ["absent"]},
        workflow_name=WORKFLOW_NAME,
    )

    start_check_mounts = run_start_check(
        WORKFLOW_NAME,
        workflow,
        build_user_configuration({"absent": absent_mount}),
        os.path.realpath(project),
        str(project / RUN_STATE_DIR),
    )

    assert start_check_mounts.skipped_mounts == {"absent": absent_mount}
    assert start_check_mounts.resolved_mounts == {}


@pytest.mark.parametrize(
    "source", ["@tree/.workgraph/run-state", "@tree/.workgraph/../.workgraph/run-state/"]
)
def test_a_path_of_the_run_working_tree_at_the_run_state_directory_is_provided_by_workgraph(
    project: Path, source: str
) -> None:
    init_repository(project)
    (project / RUN_STATE_DIR).mkdir(parents=True)

    with pytest.raises(SandboxingError) as error:
        run_start_check_of_access(project, {"state": build_run_mount(source)}, ["state"])

    assert str(error.value) == (
        f"{WORKFLOW_NAME}: node 'check': mount 'state': "
        f"destination {os.path.realpath(project)}/.workgraph/run-state is provided by workgraph"
    )


def test_two_sources_that_name_one_path_of_the_run_working_tree_have_the_same_destination(
    project: Path,
) -> None:
    init_repository(project)
    (project / "sub").mkdir()
    mounts = {
        "first": build_run_mount("@tree//sub/"),
        "second": build_run_mount("@tree/sub/../sub"),
    }

    with pytest.raises(SandboxingError) as error:
        run_start_check_of_access(project, mounts, ["first", "second"])

    assert str(error.value) == (
        f"{WORKFLOW_NAME}: node 'check': mounts 'first' and 'second' "
        f"have the same destination {os.path.realpath(project)}/sub"
    )


@pytest.mark.parametrize(
    ("include", "exclude"),
    [(None, ("secret.txt",)), (("kept.txt",), None)],
    ids=["exclude", "include"],
)
def test_a_prepared_mount_of_a_path_of_the_run_working_tree_takes_its_entries_from_the_resolved_source(  # noqa: E501
    project: Path, include: tuple[str, ...] | None, exclude: tuple[str, ...] | None
) -> None:
    init_repository(project)
    (project / "data").mkdir()
    (project / "data" / "kept.txt").write_text("kept")
    (project / "data" / "secret.txt").write_text("secret")
    data_mount = Mount(
        "@tree/data", "@tree/data", read_only=False, include=include, exclude=exclude, copy=True
    )
    workflow = write_and_load_workflow(
        project,
        "command_with_access",
        {"nodes.check.access": ["data"]},
        workflow_name=WORKFLOW_NAME,
    )

    start_check_mounts = run_start_check(
        WORKFLOW_NAME,
        workflow,
        build_user_configuration({"data": data_mount}),
        os.path.realpath(project),
        str(project / RUN_STATE_DIR),
    )

    assert list(start_check_mounts.resolved_mounts) == ["data"]
    assert start_check_mounts.skipped_mounts == {}
    resolved_mount = start_check_mounts.resolved_mounts["data"]
    data_directory = f"{os.path.realpath(project)}/data"
    assert resolved_mount.source == data_directory
    assert resolved_mount.destination == data_directory
    prepared_directory = resolved_mount.prepared_directory
    assert prepared_directory is not None
    assert prepared_directory.path == str(project / RUN_STATE_DIR / "mounts" / "data")
    assert prepared_directory.entries == (("kept.txt", True),)
    assert prepared_directory.created_directories == ()


def test_the_start_check_runs_two_git_commands_for_several_run_git_sources_in_two_nodes(
    project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    init_repository(project)
    (project / "sub").mkdir()
    mounts = {
        "tree": build_run_mount("@tree"),
        "sub": build_run_mount("@tree/sub"),
        "git": build_run_mount("@git"),
    }
    workflow = write_and_load_workflow(
        project,
        "chain",
        {"nodes.first.access": ["tree", "sub"], "nodes.second.access": ["sub", "git"]},
        workflow_name=WORKFLOW_NAME,
    )
    git_log = install_logging_wrapper(tmp_path, monkeypatch, "git")

    start_check_mounts = run_start_check(
        WORKFLOW_NAME,
        workflow,
        build_user_configuration(mounts),
        os.path.realpath(project),
        str(project / RUN_STATE_DIR),
    )

    assert git_log.read_text().splitlines() == [
        "rev-parse --show-toplevel",
        "rev-parse --path-format=absolute --git-common-dir",
    ]
    run_working_tree = os.path.realpath(project)
    assert start_check_mounts.resolved_mounts == {
        "tree": Mount(run_working_tree, run_working_tree, read_only=True),
        "sub": Mount(f"{run_working_tree}/sub", f"{run_working_tree}/sub", read_only=True),
        "git": Mount(f"{run_working_tree}/.git", f"{run_working_tree}/.git", read_only=True),
    }
    assert start_check_mounts.skipped_mounts == {}


@pytest.mark.parametrize(
    ("source", "expected_path"),
    [
        ("@tree", "{run_working_tree}"),
        ("@tree/", "{run_working_tree}"),
        ("@tree/..", "{parent_directory}"),
        ("@tree//sub/", "{run_working_tree}/sub"),
        ("@git", "{run_working_tree}/.git"),
    ],
)
def test_resolve_run_mount_source_returns_the_path_that_a_run_git_source_names(
    project: Path, tmp_path: Path, source: str, expected_path: str
) -> None:
    init_repository(project)
    (project / "sub").mkdir()

    resolved_source = resolve_run_mount_source(source, os.path.realpath(project / "sub"))

    assert resolved_source == expected_path.format(
        run_working_tree=os.path.realpath(project), parent_directory=os.path.realpath(tmp_path)
    )


def test_resolve_run_mount_source_returns_a_path_source_unchanged_and_runs_no_git_command(
    project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    init_repository(project)
    git_log = install_logging_wrapper(tmp_path, monkeypatch, "git")

    resolved_source = resolve_run_mount_source("/srv/x/../home/", os.path.realpath(project))

    assert resolved_source == "/srv/x/../home/"
    assert not git_log.exists()


@pytest.mark.parametrize("source", ["@tree", "@git", "@tree/sub"])
@pytest.mark.parametrize(
    "set_up",
    [set_up_no_repository, set_up_path_without_git],
    ids=["no-repository", "path-without-git"],
)
def test_resolve_run_mount_source_returns_none_outside_a_git_working_tree_or_without_git(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    source: str,
    set_up: Callable[[Path, pytest.MonkeyPatch], Path],
) -> None:
    target_directory = set_up(tmp_path, monkeypatch)

    assert resolve_run_mount_source(source, os.path.realpath(target_directory)) is None


def test_optional_mounts_with_a_missing_source_are_skipped_once_in_the_order_the_check_meets_them(
    project: Path, tmp_path: Path
) -> None:
    data_source = tmp_path / "data-source"
    data_source.mkdir()
    data_mount = build_mount(data_source)
    skipped_mounts = {
        mount_name: Mount(
            str(tmp_path / f"{mount_name}-missing"),
            str(tmp_path / f"{mount_name}-missing"),
            read_only=True,
            optional=True,
        )
        for mount_name in ("alpha", "beta")
    }
    user_configuration = build_user_configuration({"data": data_mount, **skipped_mounts})
    workflow = write_and_load_workflow(
        project,
        "chain",
        {
            "nodes.first.access": ["alpha", "data", "beta"],
            "nodes.second.access": ["beta", "data", "alpha"],
        },
        workflow_name=WORKFLOW_NAME,
    )

    start_check_mounts = run_start_check(
        WORKFLOW_NAME,
        workflow,
        user_configuration,
        os.path.realpath(project),
        str(project / RUN_STATE_DIR),
    )

    assert list(start_check_mounts.skipped_mounts.items()) == list(skipped_mounts.items())
    assert start_check_mounts.resolved_mounts == {"data": data_mount}


def test_a_skipped_mount_is_ignored_by_the_same_destination_rule(
    project: Path, tmp_path: Path
) -> None:
    data_source = tmp_path / "data-source"
    data_source.mkdir()
    data_mount = build_mount(data_source)
    skipped_mount = Mount(
        str(tmp_path / "optional-missing"), str(data_source), read_only=True, optional=True
    )
    user_configuration = build_user_configuration({"optional": skipped_mount, "data": data_mount})
    workflow = write_and_load_workflow(
        project,
        "command_with_access",
        {"nodes.check.access": ["optional", "data"]},
        workflow_name=WORKFLOW_NAME,
    )

    start_check_mounts = run_start_check(
        WORKFLOW_NAME,
        workflow,
        user_configuration,
        os.path.realpath(project),
        str(project / RUN_STATE_DIR),
    )

    assert start_check_mounts.resolved_mounts == {"data": data_mount}
    assert start_check_mounts.skipped_mounts == {"optional": skipped_mount}


@pytest.mark.parametrize(
    "access_names",
    [["inner", "middle", "outer"], ["inner", "outer", "middle"]],
    ids=["the-read-only-mount-is-first", "the-read-write-mount-is-first"],
)
def test_a_missing_mount_point_names_the_first_containing_mount_in_access_order(
    project: Path, tmp_path: Path, access_names: list[str]
) -> None:
    outer_source = tmp_path / "outer-source"
    (outer_source / "middle").mkdir(parents=True)
    middle_source = tmp_path / "middle-source"
    middle_source.mkdir()
    inner_source = tmp_path / "inner-source"
    inner_source.mkdir()
    outer_destination = tmp_path / "outer-destination"
    user_configuration = build_user_configuration(
        {
            "outer": Mount(str(outer_source), str(outer_destination), read_only=False),
            "middle": Mount(str(middle_source), str(outer_destination / "middle"), read_only=True),
            "inner": Mount(
                str(inner_source), str(outer_destination / "middle" / "missing"), read_only=True
            ),
        }
    )
    workflow = write_and_load_workflow(
        project,
        "command_with_access",
        {"nodes.check.access": access_names},
        workflow_name=WORKFLOW_NAME,
    )
    expected_missing_mount_points = {
        "middle": f"{middle_source}/missing does not exist inside read-only mount 'middle'",
        "outer": f"{outer_source}/middle/missing does not exist inside read-write mount 'outer'",
    }

    with pytest.raises(SandboxingError) as error:
        run_start_check(
            WORKFLOW_NAME,
            workflow,
            user_configuration,
            os.path.realpath(project),
            str(project / RUN_STATE_DIR),
        )

    assert str(error.value) == (
        f"{WORKFLOW_NAME}: node 'check': mount 'inner': mount point "
        f"{expected_missing_mount_points[access_names[1]]}"
    )


def test_the_mount_point_rule_ignores_a_skipped_mount(project: Path, tmp_path: Path) -> None:
    inner_source = tmp_path / "inner-source"
    inner_source.mkdir()
    outer_destination = tmp_path / "outer-destination"
    inner_mount = build_mount(inner_source, str(outer_destination / "missing"))
    outer_mount = Mount(
        str(tmp_path / "outer-missing"), str(outer_destination), read_only=False, optional=True
    )
    user_configuration = build_user_configuration({"inner": inner_mount, "outer": outer_mount})
    workflow = write_and_load_workflow(
        project,
        "command_with_access",
        {"nodes.check.access": ["inner", "outer"]},
        workflow_name=WORKFLOW_NAME,
    )

    start_check_mounts = run_start_check(
        WORKFLOW_NAME,
        workflow,
        user_configuration,
        os.path.realpath(project),
        str(project / RUN_STATE_DIR),
    )

    assert start_check_mounts.resolved_mounts == {"inner": inner_mount}
    assert start_check_mounts.skipped_mounts == {"outer": outer_mount}


def test_the_mount_point_rule_follows_no_symbolic_link(project: Path, tmp_path: Path) -> None:
    link_target = tmp_path / "real"
    link_target.mkdir()
    link = tmp_path / "link"
    link.symlink_to(link_target)
    outer_source = tmp_path / "outer-source"
    outer_source.mkdir()
    inner_source = tmp_path / "inner-source"
    inner_source.mkdir()
    outer_mount = build_mount(outer_source, str(link))
    inner_mount = build_mount(inner_source, str(link_target / "missing"))
    user_configuration = build_user_configuration({"outer": outer_mount, "inner": inner_mount})
    workflow = write_and_load_workflow(
        project,
        "command_with_access",
        {"nodes.check.access": ["outer", "inner"]},
        workflow_name=WORKFLOW_NAME,
    )

    start_check_mounts = run_start_check(
        WORKFLOW_NAME,
        workflow,
        user_configuration,
        os.path.realpath(project),
        str(project / RUN_STATE_DIR),
    )

    assert start_check_mounts.resolved_mounts == {"outer": outer_mount, "inner": inner_mount}
    assert start_check_mounts.skipped_mounts == {}


def test_a_mount_point_that_exists_inside_a_bound_mount_passes(
    project: Path, tmp_path: Path
) -> None:
    outer_source = tmp_path / "outer-source"
    (outer_source / "existing").mkdir(parents=True)
    inner_source = tmp_path / "inner-source"
    inner_source.mkdir()
    outer_mount = build_mount(outer_source)
    inner_mount = build_mount(inner_source, str(outer_source / "existing"))
    user_configuration = build_user_configuration({"outer": outer_mount, "inner": inner_mount})
    workflow = write_and_load_workflow(
        project,
        "command_with_access",
        {"nodes.check.access": ["outer", "inner"]},
        workflow_name=WORKFLOW_NAME,
    )

    start_check_mounts = run_start_check(
        WORKFLOW_NAME,
        workflow,
        user_configuration,
        os.path.realpath(project),
        str(project / RUN_STATE_DIR),
    )

    assert list(start_check_mounts.resolved_mounts) == ["outer", "inner"]
    assert start_check_mounts.resolved_mounts == {"outer": outer_mount, "inner": inner_mount}
    assert start_check_mounts.skipped_mounts == {}


def test_a_prepared_mount_without_include_includes_every_child_of_the_source_and_hidden_names(
    project: Path, tmp_path: Path
) -> None:
    data_source = tmp_path / "data-source"
    (data_source / "projects").mkdir(parents=True)
    (data_source / "projects" / "session.jsonl").write_text("session")
    (data_source / ".credentials.json").write_text("credentials")
    (data_source / "CLAUDE.md").write_text("instructions")
    data_mount = replace(build_mount(data_source), copy=True)
    user_configuration = build_user_configuration({"data": data_mount})
    workflow = write_and_load_workflow(
        project,
        "command_with_access",
        {"nodes.check.access": ["data"]},
        workflow_name=WORKFLOW_NAME,
    )

    start_check_mounts = run_start_check(
        WORKFLOW_NAME,
        workflow,
        user_configuration,
        os.path.realpath(project),
        str(project / RUN_STATE_DIR),
    )

    assert list(start_check_mounts.resolved_mounts) == ["data"]
    assert start_check_mounts.skipped_mounts == {}
    prepared_directory = start_check_mounts.resolved_mounts["data"].prepared_directory
    assert prepared_directory is not None
    assert prepared_directory.path == str(project / RUN_STATE_DIR / "mounts" / "data")
    assert prepared_directory.entries == (
        (".credentials.json", True),
        ("CLAUDE.md", True),
        ("projects", True),
    )
    assert prepared_directory.created_directories == ()


def test_an_excluded_path_expands_each_directory_that_holds_it(
    project: Path, tmp_path: Path
) -> None:
    data_source = tmp_path / "data-source"
    (data_source / "projects" / "other").mkdir(parents=True)
    (data_source / "projects" / "other" / "session.jsonl").write_text("session")
    (data_source / "projects" / "secret").mkdir()
    (data_source / "projects" / "secret" / "token.txt").write_text("token")
    (data_source / "notes.txt").write_text("notes")
    data_mount = replace(build_mount(data_source), exclude=("projects/secret",))
    user_configuration = build_user_configuration({"data": data_mount})
    workflow = write_and_load_workflow(
        project,
        "command_with_access",
        {"nodes.check.access": ["data"]},
        workflow_name=WORKFLOW_NAME,
    )

    start_check_mounts = run_start_check(
        WORKFLOW_NAME,
        workflow,
        user_configuration,
        os.path.realpath(project),
        str(project / RUN_STATE_DIR),
    )

    assert list(start_check_mounts.resolved_mounts) == ["data"]
    assert start_check_mounts.skipped_mounts == {}
    prepared_directory = start_check_mounts.resolved_mounts["data"].prepared_directory
    assert prepared_directory is not None
    assert prepared_directory.path == str(project / RUN_STATE_DIR / "mounts" / "data")
    assert prepared_directory.entries == (("notes.txt", False), ("projects/other", False))
    assert prepared_directory.created_directories == ("projects",)


def test_exclude_wins_over_include_for_a_path_that_both_list(project: Path, tmp_path: Path) -> None:
    data_source = tmp_path / "data-source"
    data_source.mkdir()
    (data_source / "kept.txt").write_text("kept")
    (data_source / "dropped.txt").write_text("dropped")
    data_mount = replace(
        build_mount(data_source), include=("kept.txt", "dropped.txt"), exclude=("dropped.txt",)
    )
    user_configuration = build_user_configuration({"data": data_mount})
    workflow = write_and_load_workflow(
        project,
        "command_with_access",
        {"nodes.check.access": ["data"]},
        workflow_name=WORKFLOW_NAME,
    )

    start_check_mounts = run_start_check(
        WORKFLOW_NAME,
        workflow,
        user_configuration,
        os.path.realpath(project),
        str(project / RUN_STATE_DIR),
    )

    assert list(start_check_mounts.resolved_mounts) == ["data"]
    assert start_check_mounts.skipped_mounts == {}
    prepared_directory = start_check_mounts.resolved_mounts["data"].prepared_directory
    assert prepared_directory is not None
    assert prepared_directory.path == str(project / RUN_STATE_DIR / "mounts" / "data")
    assert prepared_directory.entries == (("kept.txt", False),)
    assert prepared_directory.created_directories == ()


def test_the_last_matching_include_item_decides_the_copy_and_an_unmatched_child_takes_the_copy_of_its_directory(
    project: Path, tmp_path: Path
) -> None:
    data_source = tmp_path / "data-source"
    (data_source / "projects" / "other").mkdir(parents=True)
    (data_source / "projects" / "other" / "session.jsonl").write_text("session")
    (data_source / "projects" / "secret").mkdir()
    (data_source / "projects" / "secret" / "token.txt").write_text("token")
    (data_source / "notes.txt").write_text("notes")
    (data_source / "tool").write_text("tool")
    data_mount = replace(
        build_mount(data_source),
        include=("*", ("tool", True), ("projects", True)),
        exclude=("projects/secret",),
    )
    user_configuration = build_user_configuration({"data": data_mount})
    workflow = write_and_load_workflow(
        project,
        "command_with_access",
        {"nodes.check.access": ["data"]},
        workflow_name=WORKFLOW_NAME,
    )

    start_check_mounts = run_start_check(
        WORKFLOW_NAME,
        workflow,
        user_configuration,
        os.path.realpath(project),
        str(project / RUN_STATE_DIR),
    )

    assert list(start_check_mounts.resolved_mounts) == ["data"]
    assert start_check_mounts.skipped_mounts == {}
    prepared_directory = start_check_mounts.resolved_mounts["data"].prepared_directory
    assert prepared_directory is not None
    assert prepared_directory.path == str(project / RUN_STATE_DIR / "mounts" / "data")
    assert prepared_directory.entries == (
        ("notes.txt", False),
        ("projects/other", True),
        ("tool", True),
    )
    assert prepared_directory.created_directories == ("projects",)


def test_an_included_path_inside_another_included_path_belongs_to_the_outer_entry(
    project: Path, tmp_path: Path
) -> None:
    data_source = tmp_path / "data-source"
    (data_source / "projects").mkdir(parents=True)
    (data_source / "projects" / "tool").write_text("tool")
    (data_source / "projects" / "other").write_text("other")
    data_mount = replace(build_mount(data_source), include=("projects", ("projects/tool", True)))
    user_configuration = build_user_configuration({"data": data_mount})
    workflow = write_and_load_workflow(
        project,
        "command_with_access",
        {"nodes.check.access": ["data"]},
        workflow_name=WORKFLOW_NAME,
    )

    start_check_mounts = run_start_check(
        WORKFLOW_NAME,
        workflow,
        user_configuration,
        os.path.realpath(project),
        str(project / RUN_STATE_DIR),
    )

    assert list(start_check_mounts.resolved_mounts) == ["data"]
    assert start_check_mounts.skipped_mounts == {}
    prepared_directory = start_check_mounts.resolved_mounts["data"].prepared_directory
    assert prepared_directory is not None
    assert prepared_directory.path == str(project / RUN_STATE_DIR / "mounts" / "data")
    assert prepared_directory.entries == (("projects", False),)
    assert prepared_directory.created_directories == ()


def test_a_nested_include_entry_creates_its_parent_directories(
    project: Path, tmp_path: Path
) -> None:
    data_source = tmp_path / "data-source"
    (data_source / "a" / "b" / "c").mkdir(parents=True)
    (data_source / "a" / "b" / "c" / "leaf.txt").write_text("leaf")
    (data_source / "a" / "b" / "other").mkdir()
    (data_source / "a" / "sibling").write_text("sibling")
    data_mount = replace(build_mount(data_source), include=("a/b/c",))
    user_configuration = build_user_configuration({"data": data_mount})
    workflow = write_and_load_workflow(
        project,
        "command_with_access",
        {"nodes.check.access": ["data"]},
        workflow_name=WORKFLOW_NAME,
    )

    start_check_mounts = run_start_check(
        WORKFLOW_NAME,
        workflow,
        user_configuration,
        os.path.realpath(project),
        str(project / RUN_STATE_DIR),
    )

    assert list(start_check_mounts.resolved_mounts) == ["data"]
    assert start_check_mounts.skipped_mounts == {}
    prepared_directory = start_check_mounts.resolved_mounts["data"].prepared_directory
    assert prepared_directory is not None
    assert prepared_directory.path == str(project / RUN_STATE_DIR / "mounts" / "data")
    assert prepared_directory.entries == (("a/b/c", False),)
    assert prepared_directory.created_directories == ("a", "a/b")


def build_source_with_a_dangling_link_at_the_top_level(data_source: Path) -> None:
    """Create a source that holds a file and a symbolic link to a missing target."""
    data_source.mkdir()
    (data_source / "real.txt").write_text("real")
    (data_source / "broken").symlink_to(data_source / "missing-target")


def build_source_with_a_dangling_link_in_a_directory_that_expands(data_source: Path) -> None:
    """Create a source whose directory holds a file, a dangling link, and an excluded directory."""
    (data_source / "projects" / "secret").mkdir(parents=True)
    (data_source / "projects" / "real.txt").write_text("real")
    (data_source / "projects" / "broken").symlink_to(data_source / "missing-target")
    (data_source / "projects" / "secret" / "token.txt").write_text("token")


@pytest.mark.parametrize(
    ("build_source", "copy", "exclude", "expected_entries", "expected_created_directories"),
    [
        (
            build_source_with_a_dangling_link_at_the_top_level,
            False,
            None,
            (("real.txt", False),),
            (),
        ),
        (
            build_source_with_a_dangling_link_in_a_directory_that_expands,
            None,
            ("projects/secret",),
            (("projects/real.txt", False),),
            ("projects",),
        ),
    ],
    ids=["wildcard", "expanded-directory"],
)
def test_a_symbolic_link_to_a_missing_target_is_absent_from_the_prepared_directory(
    project: Path,
    tmp_path: Path,
    build_source: Callable[[Path], None],
    copy: bool | None,
    exclude: tuple[str, ...] | None,
    expected_entries: tuple[tuple[str, bool], ...],
    expected_created_directories: tuple[str, ...],
) -> None:
    data_source = tmp_path / "data-source"
    build_source(data_source)
    data_mount = replace(build_mount(data_source), copy=copy, exclude=exclude)
    user_configuration = build_user_configuration({"data": data_mount})
    workflow = write_and_load_workflow(
        project,
        "command_with_access",
        {"nodes.check.access": ["data"]},
        workflow_name=WORKFLOW_NAME,
    )

    start_check_mounts = run_start_check(
        WORKFLOW_NAME,
        workflow,
        user_configuration,
        os.path.realpath(project),
        str(project / RUN_STATE_DIR),
    )

    assert list(start_check_mounts.resolved_mounts) == ["data"]
    assert start_check_mounts.skipped_mounts == {}
    prepared_directory = start_check_mounts.resolved_mounts["data"].prepared_directory
    assert prepared_directory is not None
    assert prepared_directory.path == str(project / RUN_STATE_DIR / "mounts" / "data")
    assert prepared_directory.entries == expected_entries
    assert prepared_directory.created_directories == expected_created_directories


@pytest.mark.parametrize("copy", [True, False])
def test_a_file_source_with_copy_has_one_entry(project: Path, tmp_path: Path, copy: bool) -> None:
    data_source = tmp_path / "data-source"
    data_source.write_text("data")
    data_mount = replace(build_mount(data_source), copy=copy)
    user_configuration = build_user_configuration({"data": data_mount})
    workflow = write_and_load_workflow(
        project,
        "command_with_access",
        {"nodes.check.access": ["data"]},
        workflow_name=WORKFLOW_NAME,
    )

    start_check_mounts = run_start_check(
        WORKFLOW_NAME,
        workflow,
        user_configuration,
        os.path.realpath(project),
        str(project / RUN_STATE_DIR),
    )

    assert list(start_check_mounts.resolved_mounts) == ["data"]
    assert start_check_mounts.skipped_mounts == {}
    prepared_directory = start_check_mounts.resolved_mounts["data"].prepared_directory
    assert prepared_directory is not None
    assert prepared_directory.path == str(project / RUN_STATE_DIR / "mounts" / "data")
    assert prepared_directory.entries == ((".", copy),)
    assert prepared_directory.created_directories == ()


@pytest.mark.parametrize(
    ("include", "exclude"),
    [(("x",), None), (None, ("x",))],
    ids=["include", "exclude"],
)
def test_include_or_exclude_on_a_file_source_fails(
    project: Path,
    tmp_path: Path,
    include: tuple[str, ...] | None,
    exclude: tuple[str, ...] | None,
) -> None:
    data_source = tmp_path / "data-source"
    data_source.write_text("data")
    data_mount = replace(build_mount(data_source), include=include, exclude=exclude)
    user_configuration = build_user_configuration({"data": data_mount})
    workflow = write_and_load_workflow(
        project,
        "command_with_access",
        {"nodes.check.access": ["data"]},
        workflow_name=WORKFLOW_NAME,
    )

    with pytest.raises(SandboxingError) as error:
        run_start_check(
            WORKFLOW_NAME,
            workflow,
            user_configuration,
            os.path.realpath(project),
            str(project / RUN_STATE_DIR),
        )

    assert str(error.value) == (
        f"{WORKFLOW_NAME}: node 'check': mount 'data': "
        f"include and exclude need a directory source; {data_source} is a file"
    )


def build_source_that_lacks_the_first_missing_path(data_source: Path) -> None:
    """Create a source that holds `present` and no other path."""
    data_source.mkdir()
    (data_source / "present").write_text("present")


def build_source_with_a_link_to_a_missing_target_as_the_first_missing_path(
    data_source: Path,
) -> None:
    """Create a source that holds `present` and `first-missing`, a link to a missing target."""
    build_source_that_lacks_the_first_missing_path(data_source)
    (data_source / "first-missing").symlink_to(data_source / "missing-target")


@pytest.mark.parametrize(
    "build_source",
    [
        build_source_that_lacks_the_first_missing_path,
        build_source_with_a_link_to_a_missing_target_as_the_first_missing_path,
    ],
    ids=["missing-path", "symbolic-link-to-a-missing-target"],
)
def test_a_literal_include_entry_that_is_missing_fails_even_for_an_optional_mount(
    project: Path, tmp_path: Path, build_source: Callable[[Path], None]
) -> None:
    data_source = tmp_path / "data-source"
    build_source(data_source)
    data_mount = replace(
        build_mount(data_source),
        include=("present", "first-missing", "second-missing"),
        optional=True,
    )
    user_configuration = build_user_configuration({"data": data_mount})
    workflow = write_and_load_workflow(
        project,
        "command_with_access",
        {"nodes.check.access": ["data"]},
        workflow_name=WORKFLOW_NAME,
    )

    with pytest.raises(SandboxingError) as error:
        run_start_check(
            WORKFLOW_NAME,
            workflow,
            user_configuration,
            os.path.realpath(project),
            str(project / RUN_STATE_DIR),
        )

    assert str(error.value) == (
        f"{WORKFLOW_NAME}: node 'check': mount 'data': "
        f"include entry first-missing is missing in {data_source}"
    )


@pytest.mark.parametrize(
    ("second_source_text", "expected_reason"),
    [
        (None, "source {second_source} is missing"),
        ("data", "include and exclude need a directory source; {second_source} is a file"),
    ],
    ids=["missing-source", "file-source-at-an-earlier-destination"],
)
def test_the_prepared_mount_rules_run_after_the_source_rule_and_before_the_same_destination_rule(
    project: Path, tmp_path: Path, second_source_text: str | None, expected_reason: str
) -> None:
    first_source = tmp_path / "first-source"
    first_source.mkdir()
    second_source = tmp_path / "second-source"
    if second_source_text is not None:
        second_source.write_text(second_source_text)
    shared_destination = str(tmp_path / "container" / "data")
    user_configuration = build_user_configuration(
        {
            "first": build_mount(first_source, shared_destination),
            "second": replace(build_mount(second_source, shared_destination), include=("x",)),
        }
    )
    workflow = write_and_load_workflow(
        project,
        "command_with_access",
        {"nodes.check.access": ["first", "second"]},
        workflow_name=WORKFLOW_NAME,
    )

    with pytest.raises(SandboxingError) as error:
        run_start_check(
            WORKFLOW_NAME,
            workflow,
            user_configuration,
            os.path.realpath(project),
            str(project / RUN_STATE_DIR),
        )

    assert str(error.value) == (
        f"{WORKFLOW_NAME}: node 'check': mount 'second': "
        f"{expected_reason.format(second_source=second_source)}"
    )


@pytest.mark.parametrize(
    ("guarded_source", "expected_reason"),
    [
        (
            "@tree/file.txt",
            "readonly needs a directory source; {tree}/file.txt is a file; "
            'for a file, use mode = "ro"',
        ),
        ("@tree/absent", "source {tree}/absent is missing"),
    ],
    ids=["file-source-at-an-earlier-destination", "missing-source"],
)
def test_the_directory_rule_of_readonly_runs_after_the_source_rule_and_before_the_same_destination_rule(  # noqa: E501
    project: Path, guarded_source: str, expected_reason: str
) -> None:
    init_repository(project)
    (project / "file.txt").write_text("text")
    mounts = {
        "first": build_run_mount("@tree/file.txt"),
        "guarded": Mount(guarded_source, guarded_source, read_only=False, read_only_paths=("a",)),
    }

    with pytest.raises(SandboxingError) as error:
        run_start_check_of_access(project, mounts, ["first", "guarded"])

    expected_reason = expected_reason.format(tree=os.path.realpath(project))
    assert str(error.value) == f"{WORKFLOW_NAME}: node 'check': mount 'guarded': {expected_reason}"


def test_a_wildcard_include_and_an_exclude_that_match_nothing_pass(
    project: Path, tmp_path: Path
) -> None:
    data_source = tmp_path / "data-source"
    data_source.mkdir()
    (data_source / "child.txt").write_text("child")
    data_mount = replace(build_mount(data_source), include=("none-*",), exclude=("absent",))
    user_configuration = build_user_configuration({"data": data_mount})
    workflow = write_and_load_workflow(
        project,
        "command_with_access",
        {"nodes.check.access": ["data"]},
        workflow_name=WORKFLOW_NAME,
    )

    start_check_mounts = run_start_check(
        WORKFLOW_NAME,
        workflow,
        user_configuration,
        os.path.realpath(project),
        str(project / RUN_STATE_DIR),
    )

    assert list(start_check_mounts.resolved_mounts) == ["data"]
    assert start_check_mounts.skipped_mounts == {}
    prepared_directory = start_check_mounts.resolved_mounts["data"].prepared_directory
    assert prepared_directory is not None
    assert prepared_directory.path == str(project / RUN_STATE_DIR / "mounts" / "data")
    assert prepared_directory.entries == ()
    assert prepared_directory.created_directories == ()


@pytest.mark.parametrize("include_pattern", ["no-such-?", "no-such-[ab]"])
def test_an_include_pattern_with_a_question_mark_or_a_bracket_that_matches_nothing_passes(
    project: Path, tmp_path: Path, include_pattern: str
) -> None:
    data_source = tmp_path / "data-source"
    data_source.mkdir()
    (data_source / "child.txt").write_text("child")
    data_mount = replace(build_mount(data_source), include=(include_pattern,))
    user_configuration = build_user_configuration({"data": data_mount})
    workflow = write_and_load_workflow(
        project,
        "command_with_access",
        {"nodes.check.access": ["data"]},
        workflow_name=WORKFLOW_NAME,
    )

    start_check_mounts = run_start_check(
        WORKFLOW_NAME,
        workflow,
        user_configuration,
        os.path.realpath(project),
        str(project / RUN_STATE_DIR),
    )

    assert list(start_check_mounts.resolved_mounts) == ["data"]
    assert start_check_mounts.skipped_mounts == {}
    prepared_directory = start_check_mounts.resolved_mounts["data"].prepared_directory
    assert prepared_directory is not None
    assert prepared_directory.path == str(project / RUN_STATE_DIR / "mounts" / "data")
    assert prepared_directory.entries == ()
    assert prepared_directory.created_directories == ()


def test_a_mount_point_at_an_excluded_path_of_a_prepared_mount_fails(
    project: Path, tmp_path: Path
) -> None:
    outer_source = tmp_path / "outer-source"
    for source_directory in ("excluded", "kept"):
        (outer_source / source_directory).mkdir(parents=True)
    inner_source = tmp_path / "inner-source"
    inner_source.mkdir()
    outer_destination = tmp_path / "outer-destination"
    user_configuration = build_user_configuration(
        {
            "outer": replace(
                Mount(str(outer_source), str(outer_destination), read_only=False),
                exclude=("excluded",),
            ),
            "inner": build_mount(inner_source, str(outer_destination / "excluded")),
        }
    )
    workflow = write_and_load_workflow(
        project,
        "command_with_access",
        {"nodes.check.access": ["outer", "inner"]},
        workflow_name=WORKFLOW_NAME,
    )

    with pytest.raises(SandboxingError) as error:
        run_start_check(
            WORKFLOW_NAME,
            workflow,
            user_configuration,
            os.path.realpath(project),
            str(project / RUN_STATE_DIR),
        )

    assert str(error.value) == (
        f"{WORKFLOW_NAME}: node 'check': mount 'inner': mount point "
        f"{outer_source}/excluded does not exist inside read-write mount 'outer'"
    )


@pytest.mark.parametrize(
    (
        "copy",
        "exclude",
        "source_directories",
        "mount_point_path",
        "expected_entries",
        "expected_created_directories",
    ),
    [
        (False, None, ("entry",), "entry", (("entry", False),), ()),
        (True, None, ("entry/inner-dir",), "entry/inner-dir", (("entry", True),), ()),
        (
            None,
            ("projects/secret",),
            ("projects/other", "projects/secret"),
            "projects",
            (("projects/other", False),),
            ("projects",),
        ),
    ],
    ids=["bound-entry", "inside-a-copied-entry", "created-directory"],
)
def test_a_mount_point_that_the_prepared_directory_holds_passes(
    project: Path,
    tmp_path: Path,
    copy: bool | None,
    exclude: tuple[str, ...] | None,
    source_directories: tuple[str, ...],
    mount_point_path: str,
    expected_entries: tuple[tuple[str, bool], ...],
    expected_created_directories: tuple[str, ...],
) -> None:
    outer_source = tmp_path / "outer-source"
    for source_directory in source_directories:
        (outer_source / source_directory).mkdir(parents=True)
    inner_source = tmp_path / "inner-source"
    inner_source.mkdir()
    outer_destination = tmp_path / "outer-destination"
    inner_mount = build_mount(inner_source, str(outer_destination / mount_point_path))
    user_configuration = build_user_configuration(
        {
            "outer": replace(
                Mount(str(outer_source), str(outer_destination), read_only=False),
                copy=copy,
                exclude=exclude,
            ),
            "inner": inner_mount,
        }
    )
    workflow = write_and_load_workflow(
        project,
        "command_with_access",
        {"nodes.check.access": ["outer", "inner"]},
        workflow_name=WORKFLOW_NAME,
    )

    start_check_mounts = run_start_check(
        WORKFLOW_NAME,
        workflow,
        user_configuration,
        os.path.realpath(project),
        str(project / RUN_STATE_DIR),
    )

    assert list(start_check_mounts.resolved_mounts) == ["outer", "inner"]
    assert start_check_mounts.skipped_mounts == {}
    assert start_check_mounts.resolved_mounts["inner"] == inner_mount
    prepared_directory = start_check_mounts.resolved_mounts["outer"].prepared_directory
    assert prepared_directory is not None
    assert prepared_directory.path == str(project / RUN_STATE_DIR / "mounts" / "outer")
    assert prepared_directory.entries == expected_entries
    assert prepared_directory.created_directories == expected_created_directories


@pytest.mark.parametrize(
    ("first_destination", "expected_message"),
    [
        (
            "/srv/a",
            f"{WORKFLOW_NAME}: node 'check': mounts 'a' and 'b' are both the claude home",
        ),
        (
            "/srv/b",
            f"{WORKFLOW_NAME}: node 'check': mounts 'a' and 'b' have the same destination /srv/b",
        ),
    ],
    ids=["two-claude-homes", "same-destination-first"],
)
def test_a_second_home_mount_of_one_harness_fails_after_the_four_rules_of_its_access_name(
    project: Path, tmp_path: Path, first_destination: str, expected_message: str
) -> None:
    first_source = tmp_path / "a-source"
    first_source.mkdir()
    second_source = tmp_path / "b-source"
    second_source.mkdir()
    first_mount = Mount(str(first_source), first_destination, read_only=False, home="claude")
    second_mount = Mount(str(second_source), "/srv/b", read_only=False, home="claude")
    user_configuration = build_user_configuration({"a": first_mount, "b": second_mount})
    workflow = write_and_load_workflow(
        project,
        "command_with_access",
        {"nodes.check.access": ["a", "b"]},
        workflow_name=WORKFLOW_NAME,
    )

    with pytest.raises(SandboxingError) as error:
        run_start_check(
            WORKFLOW_NAME,
            workflow,
            user_configuration,
            os.path.realpath(project),
            str(project / RUN_STATE_DIR),
        )
    assert str(error.value) == expected_message


def test_a_skipped_optional_home_mount_does_not_clash_with_a_second_home_mount_of_its_harness(
    project: Path, tmp_path: Path
) -> None:
    first_mount = Mount(
        str(tmp_path / "a-source"), "/srv/a", read_only=False, optional=True, home="claude"
    )
    second_source = tmp_path / "b-source"
    second_source.mkdir()
    second_mount = Mount(str(second_source), "/srv/b", read_only=False, home="claude")
    user_configuration = build_user_configuration({"a": first_mount, "b": second_mount})
    workflow = write_and_load_workflow(
        project,
        "command_with_access",
        {"nodes.check.access": ["a", "b"]},
        workflow_name=WORKFLOW_NAME,
    )

    start_check_mounts = run_start_check(
        WORKFLOW_NAME,
        workflow,
        user_configuration,
        os.path.realpath(project),
        str(project / RUN_STATE_DIR),
    )

    assert start_check_mounts.resolved_mounts == {"b": second_mount}
    assert start_check_mounts.skipped_mounts == {"a": first_mount}


@pytest.mark.parametrize(
    ("listed_mount_home", "listed_mount_is_missing_and_optional", "claude_command"),
    [
        ("codex", False, ["claude"]),
        (None, False, ["claude"]),
        ("claude", True, ["claude"]),
        (None, False, ["no-such-claude"]),
    ],
    ids=[
        "codex-home-only",
        "no-home-mount",
        "optional-claude-home-with-a-missing-source",
        "missing-executable-too",
    ],
)
def test_an_agent_node_without_a_home_mount_of_its_harness_fails(
    project: Path,
    tmp_path: Path,
    listed_mount_home: str | None,
    listed_mount_is_missing_and_optional: bool,
    claude_command: list[str],
) -> None:
    listed_source = tmp_path / "listed-source"
    if not listed_mount_is_missing_and_optional:
        listed_source.mkdir()
    listed_mount = Mount(
        str(listed_source),
        str(listed_source),
        read_only=False,
        optional=listed_mount_is_missing_and_optional,
        home=listed_mount_home,
    )
    user_configuration = build_user_configuration({"listed": listed_mount})
    user_configuration = replace(
        user_configuration,
        harness_commands={**user_configuration.harness_commands, "claude": claude_command},
    )
    workflow = write_and_load_workflow(
        project, "agents", {"defaults.access": ["listed"]}, workflow_name=WORKFLOW_NAME
    )

    with pytest.raises(SandboxingError) as error:
        run_start_check(
            WORKFLOW_NAME,
            workflow,
            user_configuration,
            os.path.realpath(project),
            str(project / RUN_STATE_DIR),
        )

    assert str(error.value) == f"{WORKFLOW_NAME}: node 'plan': harness claude has no home mount"


def build_name_that_no_path_directory_holds(tmp_path: Path) -> str:
    return "no-such-claude"


def build_path_to_a_missing_file(tmp_path: Path) -> str:
    return str(tmp_path / "missing-claude")


def build_path_to_a_file_without_the_execute_bit(tmp_path: Path) -> str:
    plain_file = tmp_path / "plain-claude"
    plain_file.write_text("#!/bin/sh\n")
    plain_file.chmod(0o644)
    return str(plain_file)


def build_path_to_a_directory(tmp_path: Path) -> str:
    directory = tmp_path / "claude-directory"
    directory.mkdir()
    return str(directory)


@pytest.mark.parametrize(
    "build_executable",
    [
        build_name_that_no_path_directory_holds,
        build_path_to_a_missing_file,
        build_path_to_a_file_without_the_execute_bit,
        build_path_to_a_directory,
    ],
    ids=["name-no-path-directory-holds", "missing-file", "no-execute-bit", "directory"],
)
def test_a_harness_executable_that_resolves_to_no_executable_file_fails(
    project: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    build_executable: Callable[[Path], str],
) -> None:
    monkeypatch.setenv("PATH", build_podman_only_path(tmp_path))
    claude_home_source = tmp_path / "claude-home"
    claude_home_source.mkdir()
    claude_home_mount = Mount(
        str(claude_home_source), str(claude_home_source), read_only=False, home="claude"
    )
    executable = build_executable(tmp_path)
    user_configuration = build_user_configuration({"claude-home": claude_home_mount})
    user_configuration = replace(
        user_configuration,
        harness_commands={**user_configuration.harness_commands, "claude": [executable]},
    )
    workflow = write_and_load_workflow(
        project, "agents", {"defaults.access": ["claude-home"]}, workflow_name=WORKFLOW_NAME
    )

    with pytest.raises(SandboxingError) as error:
        run_start_check(
            WORKFLOW_NAME,
            workflow,
            user_configuration,
            os.path.realpath(project),
            str(project / RUN_STATE_DIR),
        )

    assert str(error.value) == (
        f"{WORKFLOW_NAME}: node 'plan': harness claude executable {executable} is missing"
    )


def test_a_relative_harness_executable_resolves_against_the_target_directory(
    project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target_directory = Path(os.path.realpath(project))
    (target_directory / "bin").mkdir()
    executable = target_directory / "bin" / "claude"
    executable.write_text("#!/bin/sh\n")
    executable.chmod(0o755)
    claude_home_source = tmp_path / "claude-home"
    claude_home_source.mkdir()
    claude_home_mount = Mount(
        str(claude_home_source), str(claude_home_source), read_only=False, home="claude"
    )
    target_directory_mount = build_mount(target_directory)
    user_configuration = build_user_configuration(
        {"claude-home": claude_home_mount, "target": target_directory_mount}
    )
    user_configuration = replace(
        user_configuration,
        harness_commands={**user_configuration.harness_commands, "claude": ["bin/claude"]},
    )
    workflow = write_and_load_workflow(
        project,
        "agents",
        {"defaults.access": ["claude-home", "target"]},
        workflow_name=WORKFLOW_NAME,
    )
    other_directory = tmp_path / "other-directory"
    other_directory.mkdir()
    monkeypatch.chdir(other_directory)

    start_check_mounts = run_start_check(
        WORKFLOW_NAME,
        workflow,
        user_configuration,
        str(target_directory),
        str(project / RUN_STATE_DIR),
    )

    assert start_check_mounts.resolved_mounts == {
        "claude-home": claude_home_mount,
        "target": target_directory_mount,
    }
    assert start_check_mounts.skipped_mounts == {}
    assert start_check_mounts.resolved_harness_commands == {"claude": [str(executable)]}


def set_up_symbolic_link_on_path(
    directory: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[list[str], Mount]:
    """Put a link to the executable on PATH; return the command "claude" and a mount of the link directory."""
    (directory / "bin").mkdir()
    (directory / "bin" / "claude").symlink_to(directory / "install" / "claude")
    monkeypatch.setenv("PATH", f"{directory / 'bin'}:{build_podman_only_path(directory)}")
    return ["claude"], build_mount(directory / "bin")


def set_up_destination_behind_a_symbolic_link(
    directory: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[list[str], Mount]:
    """Return the absolute command and a mount of its directory at a destination that links to it."""
    (directory / "link").symlink_to(directory / "install")
    return [str(directory / "install" / "claude")], build_mount(
        directory / "install", str(directory / "link")
    )


@pytest.mark.parametrize(
    "set_up",
    [set_up_symbolic_link_on_path, set_up_destination_behind_a_symbolic_link],
    ids=["symbolic-link-on-path", "destination-behind-a-symbolic-link"],
)
def test_a_harness_executable_whose_real_path_is_in_no_mount_fails(
    project: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    set_up: Callable[[Path, pytest.MonkeyPatch], tuple[list[str], Mount]],
) -> None:
    directory = Path(os.path.realpath(tmp_path)) / "harness"
    (directory / "install").mkdir(parents=True)
    executable = directory / "install" / "claude"
    executable.write_text("#!/bin/sh\n")
    executable.chmod(0o755)
    claude_command, executable_mount = set_up(directory, monkeypatch)
    claude_home_source = tmp_path / "claude-home"
    claude_home_source.mkdir()
    claude_home_mount = Mount(
        str(claude_home_source), str(claude_home_source), read_only=False, home="claude"
    )
    user_configuration = build_user_configuration(
        {"claude-home": claude_home_mount, "executable": executable_mount}
    )
    user_configuration = replace(
        user_configuration,
        harness_commands={**user_configuration.harness_commands, "claude": claude_command},
    )
    workflow = write_and_load_workflow(
        project,
        "agents",
        {"defaults.access": ["claude-home", "executable"]},
        workflow_name=WORKFLOW_NAME,
    )

    with pytest.raises(SandboxingError) as error:
        run_start_check(
            WORKFLOW_NAME,
            workflow,
            user_configuration,
            os.path.realpath(project),
            str(project / RUN_STATE_DIR),
        )

    assert str(error.value) == (
        f"{WORKFLOW_NAME}: node 'plan': harness claude executable {executable} is in no mount"
    )


def test_an_agent_node_access_resolves_and_its_harness_command_starts_with_the_real_path(
    project: Path, tmp_path: Path
) -> None:
    directory = Path(os.path.realpath(tmp_path)) / "harness"
    (directory / "install").mkdir(parents=True)
    (directory / "bin").mkdir()
    real_executable = directory / "install" / "claude"
    real_executable.write_text("#!/bin/sh\n")
    real_executable.chmod(0o755)
    executable_link = directory / "bin" / "claude"
    executable_link.symlink_to(real_executable)
    claude_home_source = tmp_path / "claude-home"
    claude_home_source.mkdir()
    cache_source = tmp_path / "cache-source"
    cache_source.mkdir()
    claude_home_mount = Mount(
        str(claude_home_source), str(claude_home_source), read_only=False, home="claude"
    )
    harness_bin_mount = build_mount(directory / "install")
    cache_mount = build_mount(cache_source)
    user_configuration = build_user_configuration(
        {"claude-home": claude_home_mount, "harness-bin": harness_bin_mount, "cache": cache_mount}
    )
    user_configuration = replace(
        user_configuration,
        harness_commands={
            **user_configuration.harness_commands,
            "claude": [str(executable_link), "leading-argument"],
        },
    )
    workflow = write_and_load_workflow(
        project,
        "agent_then_command_with_access",
        {"nodes.plan.access": ["claude-home", "harness-bin"]},
        workflow_name=WORKFLOW_NAME,
    )

    start_check_result = run_start_check(
        WORKFLOW_NAME,
        workflow,
        user_configuration,
        os.path.realpath(project),
        str(project / RUN_STATE_DIR),
    )

    assert list(start_check_result.resolved_mounts.items()) == [
        ("claude-home", claude_home_mount),
        ("harness-bin", harness_bin_mount),
        ("cache", cache_mount),
    ]
    assert start_check_result.skipped_mounts == {}
    assert start_check_result.resolved_harness_commands == {
        "claude": [str(real_executable), "leading-argument"]
    }


def test_a_fanned_out_agent_node_is_checked_and_the_map_node_is_skipped(project: Path) -> None:
    user_configuration = build_user_configuration({})
    workflow = write_and_load_workflow(project, "fan_agents", workflow_name=WORKFLOW_NAME)

    with pytest.raises(SandboxingError) as error:
        run_start_check(
            WORKFLOW_NAME,
            workflow,
            user_configuration,
            os.path.realpath(project),
            str(project / RUN_STATE_DIR),
        )

    assert str(error.value) == f"{WORKFLOW_NAME}: node 'lint': harness claude has no home mount"


def test_a_second_agent_node_of_one_harness_is_checked_against_its_own_mounts(
    project: Path, tmp_path: Path
) -> None:
    install_directory = Path(os.path.realpath(tmp_path)) / "harness" / "install"
    install_directory.mkdir(parents=True)
    executable = install_directory / "claude"
    executable.write_text("#!/bin/sh\n")
    executable.chmod(0o755)
    claude_home_source = tmp_path / "claude-home"
    claude_home_source.mkdir()
    claude_home_mount = Mount(
        str(claude_home_source), str(claude_home_source), read_only=False, home="claude"
    )
    user_configuration = build_user_configuration(
        {"claude-home": claude_home_mount, "install": build_mount(install_directory)}
    )
    user_configuration = replace(
        user_configuration,
        harness_commands={**user_configuration.harness_commands, "claude": [str(executable)]},
    )
    workflow = write_and_load_workflow(
        project,
        "fan_agents",
        {
            "nodes.lint": {
                "agent": "linter",
                "outcomes": ["pass", "fail"],
                "access": ["claude-home", "install"],
            },
            "nodes.review": {
                "agent": "reviewer",
                "outcomes": ["pass", "fail"],
                "access": ["claude-home"],
            },
        },
        workflow_name=WORKFLOW_NAME,
    )

    with pytest.raises(SandboxingError) as error:
        run_start_check(
            WORKFLOW_NAME,
            workflow,
            user_configuration,
            os.path.realpath(project),
            str(project / RUN_STATE_DIR),
        )

    assert str(error.value) == (
        f"{WORKFLOW_NAME}: node 'review': harness claude executable {executable} is in no mount"
    )


@pytest.mark.parametrize(
    ("destinations_and_homes", "groups", "access", "expected_variables"),
    [
        (
            {"claude-home": ("/srv/claude-home", "claude")},
            {},
            ["claude-home"],
            {"CLAUDE_CONFIG_DIR": "/srv/claude-home"},
        ),
        ({"claude-home": ("<home>/.claude", "claude")}, {}, ["claude-home"], {}),
        (
            {"codex-home": ("<home>/codex-home", "codex")},
            {},
            ["codex-home"],
            {"CODEX_HOME": "<home>/codex-home"},
        ),
        ({"pi-home": ("<home>/.pi/agent", "pi")}, {}, ["pi-home"], {}),
        (
            {"pi-home": ("/srv/pi-home", "pi")},
            {},
            ["pi-home"],
            {"PI_CODING_AGENT_DIR": "/srv/pi-home"},
        ),
        (
            {"copilot-home": ("/srv/copilot-home", "copilot")},
            {},
            ["copilot-home"],
            {"COPILOT_HOME": "/srv/copilot-home"},
        ),
        ({"amp-home": ("<home>/.local/share/amp", "amp")}, {}, ["amp-home"], {}),
        ({"amp-home": ("/srv/amp-home", "amp")}, {}, ["amp-home"], {}),
        (
            {"claude-home": ("<home>/.codex", "claude")},
            {},
            ["claude-home"],
            {"CLAUDE_CONFIG_DIR": "<home>/.codex"},
        ),
        (
            {
                "claude-home": ("/srv/claude-home", "claude"),
                "codex-home": ("/srv/codex-home", "codex"),
            },
            {"homes": ["claude-home", "codex-home"]},
            ["homes"],
            {"CLAUDE_CONFIG_DIR": "/srv/claude-home", "CODEX_HOME": "/srv/codex-home"},
        ),
        ({"data": ("/srv/data", None)}, {}, ["data"], {}),
        ({}, {}, ["claude-home"], {}),
        ({"claude-home": ("/srv/claude-home", "claude")}, {}, [], {}),
    ],
    ids=[
        "claude-home-outside-the-default-home",
        "claude-home-at-the-default-home",
        "codex-home-below-the-home-directory",
        "pi-home-at-the-default-home",
        "pi-home-outside-the-default-home",
        "copilot-home-outside-the-default-home",
        "amp-home-at-the-default-home",
        "amp-home-outside-the-default-home",
        "claude-home-at-the-default-home-of-codex",
        "home-mounts-of-two-harnesses-through-a-group",
        "mount-without-home",
        "skipped-mount-absent-from-the-resolved-mounts",
        "home-mount-outside-the-access",
    ],
)
def test_list_home_variables_sets_the_home_variable_of_each_home_mount_unless_it_is_at_the_default_home_or_has_no_variable(  # noqa: E501
    tmp_path: Path,
    home: Path,
    destinations_and_homes: dict[str, tuple[str, str | None]],
    groups: dict[str, list[str]],
    access: list[str],
    expected_variables: dict[str, str],
) -> None:
    user_configuration = replace(
        build_user_configuration(
            {
                name: Mount(
                    str(tmp_path / name),
                    destination.replace("<home>", str(home)),
                    read_only=False,
                    home=harness,
                )
                for name, (destination, harness) in destinations_and_homes.items()
            }
        ),
        groups=groups,
    )

    home_variables = list_home_variables(user_configuration, access)

    assert home_variables == {
        name: value.replace("<home>", str(home)) for name, value in expected_variables.items()
    }


def test_list_entry_variables_maps_the_variables_of_the_expanded_access_in_access_order_and_set_order() -> (
    None
):
    user_configuration = replace(
        build_user_configuration({"cache": build_mount(Path("/srv/cache"))}),
        resolved_variables={
            "zulu": ResolvedVariableEntry(
                {"WG_TOKEN": "secret", "WG_EMPTY": "", "WG_MODE": "read"}
            ),
            "alpha": ResolvedVariableEntry({"WG_REGION": "eu", "WG_ACCOUNT": "main"}),
            "unlisted": ResolvedVariableEntry({"WG_UNLISTED": "never"}),
        },
        networks={"web": NetworkRule(frozenset({("example.com", 443)}))},
        groups={"grouped": ["cache", "alpha", "zulu"]},
    )

    entry_variables = list_entry_variables(user_configuration, ["zulu", "web", "grouped"])

    assert entry_variables == {
        "WG_TOKEN": "secret",
        "WG_EMPTY": "",
        "WG_MODE": "read",
        "WG_REGION": "eu",
        "WG_ACCOUNT": "main",
    }
    assert list(entry_variables.items()) == [
        ("WG_TOKEN", "secret"),
        ("WG_EMPTY", ""),
        ("WG_MODE", "read"),
        ("WG_REGION", "eu"),
        ("WG_ACCOUNT", "main"),
    ]


def test_create_seccomp_profile_file_writes_the_profile_to_a_memfd() -> None:
    descriptor = create_seccomp_profile_file('{"defaultAction": "SCMP_ACT_ALLOW"}')

    try:
        assert os.readlink(f"/proc/self/fd/{descriptor}").startswith("/memfd:")
        assert os.pread(descriptor, 4096, 0) == b'{"defaultAction": "SCMP_ACT_ALLOW"}'
    finally:
        os.close(descriptor)


def test_create_env_file_writes_one_line_per_entry_variable_to_a_memfd() -> None:
    descriptor = create_env_file(
        {"WG_FIRST": ' lead=#"quoted" trail ', "WG_EMPTY": "", "PATH": "/marker/bin"}
    )

    assert descriptor is not None
    try:
        assert os.readlink(f"/proc/self/fd/{descriptor}").startswith("/memfd:")
        assert os.pread(descriptor, 4096, 0) == (
            b'WG_FIRST= lead=#"quoted" trail \nWG_EMPTY=\nPATH=/marker/bin\n'
        )
    finally:
        os.close(descriptor)


def test_create_env_file_creates_no_memfd_without_entry_variables() -> None:
    descriptors_before = os.listdir("/proc/self/fd")

    descriptor = create_env_file({})

    assert descriptor is None
    assert os.listdir("/proc/self/fd") == descriptors_before


@pytest.mark.parametrize("read_only", [True, False])
def test_list_container_mounts_puts_the_prepared_directory_then_its_bound_entries_in_sorted_order(
    project: Path, tmp_path: Path, home: Path, read_only: bool
) -> None:
    source = tmp_path / "source"
    (source / "a").mkdir(parents=True)
    (source / "b").write_text("b content")
    (source / "c" / "d").mkdir(parents=True)
    (source / "e").mkdir()
    prepared_directory = project / RUN_STATE_DIR / "mounts" / "data"
    destination = tmp_path / "destination"
    replacing_source = tmp_path / "replacing-source"
    replacing_source.mkdir()
    target_directory = tmp_path / "target"
    home_directory = tmp_path / "container-home"
    user_configuration = resolve_user_configuration(
        project,
        build_user_configuration(
            {
                "data": Mount(
                    str(source),
                    str(destination),
                    read_only=read_only,
                    include=("a", ("b", True), "c/d", "e"),
                ),
                "other": Mount(
                    str(replacing_source), str(destination / "e"), read_only=not read_only
                ),
            }
        ),
        ["data", "other"],
    )

    container_mounts = list_container_mounts(
        user_configuration,
        ["data", "other"],
        {},
        None,
        [],
        str(target_directory),
        home_directory,
    )
    argv = build_podman_argv(
        "container",
        "node#1",
        user_configuration,
        str(target_directory),
        container_mounts,
        {},
        {},
        ["true"],
        interactive=False,
        network_rule=NetworkRule(frozenset()),
        proxy_port=None,
        proxy_variables={},
        harness_variables={},
        entry_variables={},
        env_file_descriptor=None,
        unmask_proc=False,
        hooks_directory=None,
        pinned_addresses={},
        seccomp_profile_descriptor=9,
    )

    prepared_mode = ",ro=true" if read_only else ""
    replacing_mode = "" if read_only else ",ro=true"
    assert [argv[index + 1] for index, argument in enumerate(argv) if argument == "--mount"] == [
        f"type=bind,source={prepared_directory},destination={destination}{prepared_mode}",
        f"type=bind,source={source}/a,destination={destination}/a{prepared_mode}",
        f"type=bind,source={source}/c/d,destination={destination}/c/d{prepared_mode}",
        f"type=bind,source={replacing_source},destination={destination}/e{replacing_mode}",
        f"type=bind,source={home_directory},destination={home}",
        f"type=tmpfs,destination={target_directory},U=true",
    ]


@pytest.mark.parametrize(
    ("network_rule", "proxy_port", "proxy_variables", "expected_network"),
    [
        (NetworkRule(frozenset()), None, {}, "none"),
        (
            NetworkRule(frozenset({("example.com", 443)})),
            4567,
            dict(PROXY_VARIABLES_FOR_PORT_4567),
            "pasta:--splice-only,-T,4567",
        ),
        (
            NetworkRule(frozenset({("example.com", 443)}), frozenset({11434, 8080})),
            4567,
            dict(PROXY_VARIABLES_FOR_PORT_4567),
            "pasta:--splice-only,-T,4567,-T,8080,-T,11434",
        ),
        (
            NetworkRule(frozenset({("example.com", 443)}), frozenset({4567, 8080})),
            4567,
            dict(PROXY_VARIABLES_FOR_PORT_4567),
            "pasta:--splice-only,-T,4567,-T,8080",
        ),
        (
            NetworkRule(frozenset(), frozenset({11434, 8080})),
            None,
            {},
            "pasta:--splice-only,-T,8080,-T,11434",
        ),
        (NetworkRule(frozenset(), open=True), None, {}, "pasta"),
        (
            NetworkRule(frozenset(), frozenset({11434, 8080}), open=True),
            None,
            {},
            "pasta:-T,8080,-T,11434",
        ),
    ],
    ids=[
        "no-network-rule",
        "hosts",
        "hosts-and-loopback-ports",
        "a-loopback-port-equal-to-the-proxy-port",
        "loopback-ports-only",
        "open",
        "open-and-loopback-ports",
    ],
)
def test_build_podman_argv_passes_the_network_and_the_proxy_variables_after_the_home_variables(
    network_rule: NetworkRule,
    proxy_port: int | None,
    proxy_variables: dict[str, str],
    expected_network: str,
) -> None:
    argv = build_podman_argv(
        "container",
        "node#1",
        build_user_configuration({}),
        "/work",
        [],
        {"WORKGRAPH_STORE": "/run/store"},
        {"CLAUDE_CONFIG_DIR": "/srv/claude-home"},
        ["true"],
        interactive=False,
        network_rule=network_rule,
        proxy_port=proxy_port,
        proxy_variables=proxy_variables,
        harness_variables={},
        entry_variables={},
        env_file_descriptor=None,
        unmask_proc=False,
        hooks_directory=None,
        pinned_addresses={},
        seccomp_profile_descriptor=9,
    )

    assert [argv[index + 1] for index, argument in enumerate(argv) if argument == "--network"] == [
        expected_network
    ]
    assert argv[argv.index("--network") + 2] == "--http-proxy=false"
    assert [argv[index + 1] for index, argument in enumerate(argv) if argument == "--env"] == [
        "HOME",
        "PATH",
        "CLAUDE_CONFIG_DIR",
        *proxy_variables,
        "WORKGRAPH_STORE",
    ]
    assert "--env-file" not in argv


def test_build_podman_argv_passes_the_harness_variables_after_the_proxy_variables() -> None:
    argv = build_podman_argv(
        "container",
        "node#1",
        build_user_configuration({}),
        "/work",
        [],
        {"WORKGRAPH_STORE": "/run/store"},
        {},
        ["true"],
        interactive=False,
        network_rule=NetworkRule(frozenset({("example.com", 443)})),
        proxy_port=4567,
        proxy_variables=dict(PROXY_VARIABLES_FOR_PORT_4567),
        harness_variables={"COPILOT_TASK_WAIT_TIMEOUT_SECONDS": "1800"},
        entry_variables={},
        env_file_descriptor=None,
        unmask_proc=False,
        hooks_directory=None,
        pinned_addresses={},
        seccomp_profile_descriptor=9,
    )

    assert [argv[index + 1] for index, argument in enumerate(argv) if argument == "--env"] == [
        "HOME",
        "PATH",
        "HTTPS_PROXY",
        "https_proxy",
        "NO_PROXY",
        "no_proxy",
        "COPILOT_TASK_WAIT_TIMEOUT_SECONDS",
        "WORKGRAPH_STORE",
    ]


@pytest.mark.parametrize(
    ("entry_variables", "expected_environment_names"),
    [
        (
            {
                "WG_FIRST": "marker-value-one",
                "PATH": "/marker/bin",
                "WG_SECOND": "marker-value-two",
            },
            [
                "HOME",
                "CLAUDE_CONFIG_DIR",
                "HTTPS_PROXY",
                "https_proxy",
                "NO_PROXY",
                "no_proxy",
                "WORKGRAPH_STORE",
            ],
        ),
        (
            {"WG_FIRST": "marker-value-one"},
            [
                "HOME",
                "PATH",
                "CLAUDE_CONFIG_DIR",
                "HTTPS_PROXY",
                "https_proxy",
                "NO_PROXY",
                "no_proxy",
                "WORKGRAPH_STORE",
            ],
        ),
    ],
    ids=["entry-path", "no-entry-path"],
)
def test_build_podman_argv_passes_the_entry_variables_through_the_env_file_after_the_env_options(
    entry_variables: dict[str, str], expected_environment_names: list[str]
) -> None:
    argv = build_podman_argv(
        "container",
        "node#1",
        build_user_configuration({}),
        "/work",
        [],
        {"WORKGRAPH_STORE": "/run/store"},
        {"CLAUDE_CONFIG_DIR": "/srv/claude-home"},
        ["true"],
        interactive=False,
        network_rule=NetworkRule(frozenset({("example.com", 443)})),
        proxy_port=4567,
        proxy_variables=dict(PROXY_VARIABLES_FOR_PORT_4567),
        harness_variables={},
        entry_variables=entry_variables,
        env_file_descriptor=7,
        unmask_proc=False,
        hooks_directory=None,
        pinned_addresses={},
        seccomp_profile_descriptor=9,
    )

    assert [
        argv[index + 1] for index, argument in enumerate(argv) if argument == "--env"
    ] == expected_environment_names
    assert argv[-6:] == [
        "--env",
        "WORKGRAPH_STORE",
        "--env-file",
        "/dev/fd/7",
        "docker.io/library/debian:bookworm-slim",
        "true",
    ]
    for value in entry_variables.values():
        assert not [item for item in argv if value in item]


@pytest.mark.parametrize(
    ("hooks_directory", "pinned_addresses", "expected_global_options", "expected_host_options"),
    [
        (None, {}, [], []),
        (
            "/tmp/workgraph-hooks-probe",
            {"smtp.example": "192.0.2.10", "api.example": "192.0.2.20"},
            ["--hooks-dir", "/tmp/workgraph-hooks-probe"],
            ["--add-host", "api.example:192.0.2.20", "--add-host", "smtp.example:192.0.2.10"],
        ),
    ],
    ids=["no-hooks-directory-and-no-pinned-host", "a-hooks-directory-and-two-pinned-hosts"],
)
def test_build_podman_argv_passes_the_hooks_directory_before_run_and_one_add_host_per_pinned_host_after_the_http_proxy_option(  # noqa: E501
    hooks_directory: str | None,
    pinned_addresses: dict[str, str],
    expected_global_options: list[str],
    expected_host_options: list[str],
) -> None:
    argv = build_podman_argv(
        "container",
        "node#1",
        build_user_configuration({}),
        "/work",
        [],
        {},
        {},
        ["true"],
        interactive=False,
        network_rule=NetworkRule(frozenset({("smtp.example", 587), ("api.example", 443)})),
        proxy_port=4567,
        proxy_variables={},
        harness_variables={},
        entry_variables={},
        env_file_descriptor=None,
        unmask_proc=False,
        hooks_directory=hooks_directory,
        pinned_addresses=pinned_addresses,
        seccomp_profile_descriptor=9,
    )

    assert argv == [
        "podman",
        *expected_global_options,
        "run",
        "--rm",
        "--init",
        "--userns=keep-id",
        "--pull",
        "never",
        "--name",
        "container",
        "--label",
        "workgraph.directory=/work",
        "--label",
        "workgraph.node-run=node#1",
        "--security-opt",
        "seccomp=/dev/fd/9",
        "--network",
        "pasta:--splice-only,-T,4567",
        "--http-proxy=false",
        *expected_host_options,
        "--workdir",
        "/work",
        "--env",
        "HOME",
        "--env",
        "PATH",
        "docker.io/library/debian:bookworm-slim",
        "true",
    ]


@pytest.mark.parametrize(
    ("pinned_addresses", "expected_pinned_options"),
    [
        ({}, []),
        ({"smtp.example": "192.0.2.10"}, ["--add-host", "smtp.example:192.0.2.10"]),
    ],
    ids=["no-pinned-host", "a-pinned-host-that-sorts-between-the-blocked-hosts"],
)
def test_build_podman_argv_passes_an_ipv4_and_an_ipv6_add_host_per_blocked_host_between_the_http_proxy_option_and_the_workdir(  # noqa: E501
    pinned_addresses: dict[str, str], expected_pinned_options: list[str]
) -> None:
    argv = build_podman_argv(
        "container",
        "node#1",
        build_user_configuration({}),
        "/work",
        [],
        {},
        {},
        ["true"],
        interactive=False,
        network_rule=NetworkRule(
            frozenset(),
            open=True,
            blocked_hosts=frozenset({"www.example.com", "example.com"}),
        ),
        proxy_port=None,
        proxy_variables={},
        harness_variables={},
        entry_variables={},
        env_file_descriptor=None,
        unmask_proc=False,
        hooks_directory=None,
        pinned_addresses=pinned_addresses,
        seccomp_profile_descriptor=9,
    )

    assert argv[argv.index("--network") : argv.index("--workdir") + 2] == [
        "--network",
        "pasta",
        "--http-proxy=false",
        *expected_pinned_options,
        "--add-host",
        "example.com:0.0.0.0",
        "--add-host",
        "example.com:::",
        "--add-host",
        "www.example.com:0.0.0.0",
        "--add-host",
        "www.example.com:::",
        "--workdir",
        "/work",
    ]


def test_build_podman_argv_passes_interactive_after_init() -> None:
    argv = build_podman_argv(
        "container",
        "node#1",
        build_user_configuration({}),
        "/work",
        [],
        {},
        {},
        ["true"],
        interactive=True,
        network_rule=NetworkRule(frozenset()),
        proxy_port=None,
        proxy_variables={},
        harness_variables={},
        entry_variables={},
        env_file_descriptor=None,
        unmask_proc=False,
        hooks_directory=None,
        pinned_addresses={},
        seccomp_profile_descriptor=9,
    )

    assert argv == [
        "podman",
        "run",
        "--rm",
        "--init",
        "--interactive",
        "--userns=keep-id",
        "--pull",
        "never",
        "--name",
        "container",
        "--label",
        "workgraph.directory=/work",
        "--label",
        "workgraph.node-run=node#1",
        "--security-opt",
        "seccomp=/dev/fd/9",
        "--network",
        "none",
        "--http-proxy=false",
        "--workdir",
        "/work",
        "--env",
        "HOME",
        "--env",
        "PATH",
        "docker.io/library/debian:bookworm-slim",
        "true",
    ]


@pytest.mark.parametrize("copy", [True, False], ids=["copied-file-source", "bound-file-source"])
def test_list_container_mounts_mounts_a_file_source_as_its_copy_or_as_its_source(
    project: Path, tmp_path: Path, home: Path, copy: bool
) -> None:
    source = tmp_path / "source"
    source.write_text("source content")
    prepared_directory = project / RUN_STATE_DIR / "mounts" / "data"
    destination = tmp_path / "destination"
    target_directory = tmp_path / "target"
    home_directory = tmp_path / "container-home"
    user_configuration = resolve_user_configuration(
        project,
        build_user_configuration(
            {"data": Mount(str(source), str(destination), read_only=True, copy=copy)}
        ),
        ["data"],
    )

    container_mounts = list_container_mounts(
        user_configuration,
        ["data"],
        {},
        None,
        [],
        str(target_directory),
        home_directory,
    )

    assert [astuple(container_mount) for container_mount in container_mounts] == [
        (str(prepared_directory if copy else source), str(destination), True),
        (str(home_directory), str(home), False),
        (None, str(target_directory), False),
    ]


def test_list_container_mounts_mounts_the_script_file_read_only_and_no_interpreter_path(
    tmp_path: Path, home: Path
) -> None:
    handoff_path = tmp_path / "run" / "handoff.md"
    script_path = tmp_path / "scripts" / "probe.sh"
    harness_path = tmp_path / "harness" / "config"
    target_directory = tmp_path / "target"
    home_directory = tmp_path / "container-home"

    container_mounts = list_container_mounts(
        build_user_configuration({}),
        [],
        {"WORKGRAPH_HANDOFF": str(handoff_path)},
        str(script_path),
        [str(harness_path)],
        str(target_directory),
        home_directory,
    )

    assert [astuple(container_mount) for container_mount in container_mounts] == [
        (str(home_directory), str(home), False),
        (str(handoff_path), str(handoff_path), True),
        (str(script_path), str(script_path), True),
        (str(harness_path), str(harness_path), True),
        (None, str(target_directory), False),
    ]


def test_list_container_mounts_mounts_the_harness_written_paths_read_write_and_the_other_provided_files_read_only(  # noqa: E501
    tmp_path: Path, home: Path
) -> None:
    handoff_path = tmp_path / "run" / "handoff.md"
    script_path = tmp_path / "scripts" / "probe.sh"
    harness_path = tmp_path / "harness" / "agent-directory"
    target_directory = tmp_path / "target"
    home_directory = tmp_path / "container-home"

    container_mounts = list_container_mounts(
        build_user_configuration({}),
        [],
        {"WORKGRAPH_HANDOFF": str(handoff_path)},
        str(script_path),
        [str(harness_path)],
        str(target_directory),
        home_directory,
        harness_written_paths_read_only=False,
    )

    assert [astuple(container_mount) for container_mount in container_mounts] == [
        (str(home_directory), str(home), False),
        (str(handoff_path), str(handoff_path), True),
        (str(script_path), str(script_path), True),
        (str(harness_path), str(harness_path), False),
        (None, str(target_directory), False),
    ]


def test_find_home_mount_source_returns_the_source_of_the_first_home_mount_of_the_harness() -> None:
    user_configuration = build_user_configuration(
        {
            "data": build_mount(Path("/srv/data")),
            "codex-home": Mount(
                "/srv/codex-home", "/home/agent/.codex", read_only=False, home="codex"
            ),
            "claude-home": Mount(
                "/srv/claude-home", "/home/agent/.claude", read_only=False, home="claude"
            ),
        }
    )

    home_mount_source = find_home_mount_source(
        user_configuration, ["data", "codex-home", "claude-home"], "claude"
    )

    assert home_mount_source == Path("/srv/claude-home")


def test_find_home_mount_source_reaches_a_home_mount_through_a_group() -> None:
    user_configuration = replace(
        build_user_configuration(
            {
                "claude-home": Mount(
                    "/srv/claude-home", "/home/agent/.claude", read_only=False, home="claude"
                )
            }
        ),
        networks={"web": NetworkRule(frozenset({("example.com", 443)}))},
        groups={"agent": ["claude-home"]},
    )

    home_mount_source = find_home_mount_source(user_configuration, ["web", "agent"], "claude")

    assert home_mount_source == Path("/srv/claude-home")


def test_find_home_mount_source_returns_none_for_an_access_without_a_home_mount_of_the_harness() -> (
    None
):
    user_configuration = build_user_configuration(
        {
            "data": build_mount(Path("/srv/data")),
            "codex-home": Mount(
                "/srv/codex-home", "/home/agent/.codex", read_only=False, home="codex"
            ),
        }
    )

    home_mount_source = find_home_mount_source(user_configuration, ["data", "codex-home"], "claude")

    assert home_mount_source is None


def test_create_home_directory_creates_nothing_when_a_mount_is_at_the_home_path(
    tmp_path: Path, home: Path
) -> None:
    home_directory = tmp_path / "container-home"
    container_mounts = list_container_mounts(
        build_user_configuration({"home-mount": build_mount(tmp_path / "home-source", str(home))}),
        ["home-mount"],
        {},
        None,
        [],
        str(tmp_path / "target"),
        home_directory,
    )

    create_home_directory(home_directory, container_mounts)

    assert not home_directory.exists()


def test_create_home_directory_creates_the_mount_points_under_the_home_path(
    tmp_path: Path, home: Path
) -> None:
    file_source = tmp_path / "file-source"
    file_source.write_text("file content")
    directory_source = tmp_path / "directory-source"
    directory_source.mkdir()
    data_source = tmp_path / "data-source"
    data_source.mkdir()
    home_directory = tmp_path / "container-home"
    container_mounts = list_container_mounts(
        build_user_configuration(
            {
                "file": build_mount(file_source, str(home / "a" / "file")),
                "directory": build_mount(directory_source, str(home / "b" / "dir")),
                "data": build_mount(data_source, "/srv/data"),
            }
        ),
        ["file", "directory", "data"],
        {},
        None,
        [],
        str(home / "work"),
        home_directory,
    )

    create_home_directory(home_directory, container_mounts)

    assert sorted(
        (str(path.relative_to(home_directory)), path.is_dir()) for path in home_directory.rglob("*")
    ) == [("a", True), ("a/file", False), ("b", True), ("b/dir", True), ("work", True)]
    assert (home_directory / "a" / "file").read_text() == ""


def test_list_container_mounts_leaves_out_the_home_directory_when_a_mount_is_at_the_home_path(
    tmp_path: Path, home: Path
) -> None:
    home_source = tmp_path / "home-source"
    target_directory = tmp_path / "target"

    container_mounts = list_container_mounts(
        build_user_configuration({"home-mount": build_mount(home_source, str(home))}),
        ["home-mount"],
        {},
        None,
        [],
        str(target_directory),
        tmp_path / "container-home",
    )

    assert [astuple(container_mount) for container_mount in container_mounts] == [
        (str(home_source), str(home), True),
        (None, str(target_directory), False),
    ]


def test_list_container_mounts_adds_no_tmpfs_for_a_target_directory_at_the_home_path(
    tmp_path: Path, home: Path
) -> None:
    home_directory = tmp_path / "container-home"

    container_mounts = list_container_mounts(
        build_user_configuration({}), [], {}, None, [], str(home), home_directory
    )

    assert [astuple(container_mount) for container_mount in container_mounts] == [
        (str(home_directory), str(home), False)
    ]


def test_list_container_mounts_adds_no_tmpfs_for_a_target_directory_inside_a_mount(
    tmp_path: Path, home: Path
) -> None:
    data_source = tmp_path / "data-source"
    home_directory = tmp_path / "container-home"

    container_mounts = list_container_mounts(
        build_user_configuration({"data": build_mount(data_source, "/srv/data")}),
        ["data"],
        {},
        None,
        [],
        "/srv/data/work",
        home_directory,
    )

    assert [astuple(container_mount) for container_mount in container_mounts] == [
        (str(data_source), "/srv/data", True),
        (str(home_directory), str(home), False),
    ]


def test_list_container_mounts_puts_the_ancestors_and_the_read_only_paths_of_a_mount_directly_after_it(
    tmp_path: Path, home: Path
) -> None:
    source = tmp_path / "source"
    destination = tmp_path / "destination"
    other_source = tmp_path / "other-source"
    target_directory = "/workgraph-target"
    home_directory = tmp_path / "container-home"
    user_configuration = build_user_configuration(
        {
            "data": Mount(
                str(source),
                str(destination),
                read_only=False,
                read_only_paths=("a/b/c", "a/d", "e"),
            ),
            "other": build_mount(other_source, "/srv/other"),
        }
    )

    container_mounts = list_container_mounts(
        user_configuration, ["data", "other"], {}, None, [], target_directory, home_directory
    )
    argv = build_podman_argv(
        "container",
        "node#1",
        user_configuration,
        target_directory,
        container_mounts,
        {},
        {},
        ["true"],
        interactive=False,
        network_rule=NetworkRule(frozenset()),
        proxy_port=None,
        proxy_variables={},
        harness_variables={},
        entry_variables={},
        env_file_descriptor=None,
        unmask_proc=False,
        hooks_directory=None,
        pinned_addresses={},
        seccomp_profile_descriptor=9,
    )

    assert [argv[index + 1] for index, argument in enumerate(argv) if argument == "--mount"] == [
        f"type=bind,source={source},destination={destination}",
        f"type=bind,source={source}/a,destination={destination}/a",
        f"type=bind,source={source}/a/b,destination={destination}/a/b",
        f"type=bind,source={source}/a/b/c,destination={destination}/a/b/c,ro=true",
        f"type=bind,source={source}/a/d,destination={destination}/a/d,ro=true",
        f"type=bind,source={source}/e,destination={destination}/e,ro=true",
        f"type=bind,source={other_source},destination=/srv/other,ro=true",
        f"type=bind,source={home_directory},destination={home}",
        f"type=tmpfs,destination={target_directory},U=true",
    ]


def test_list_container_mounts_leaves_out_a_read_only_path_and_an_ancestor_at_or_inside_another_mount_inside_their_mount(  # noqa: E501
    tmp_path: Path, home: Path
) -> None:
    home_directory = tmp_path / "container-home"
    user_configuration = build_user_configuration(
        {
            "parent": Mount(str(tmp_path / "parent"), "/srv", read_only=True),
            "outer": Mount(
                str(tmp_path / "outer"),
                "/srv/outer",
                read_only=False,
                read_only_paths=("inner/locked", "kept/locked", "replaced"),
            ),
            "inner": Mount(str(tmp_path / "inner"), "/srv/outer/inner", read_only=False),
            "replacing": Mount(str(tmp_path / "replacing"), "/srv/outer/replaced", read_only=True),
        }
    )

    container_mounts = list_container_mounts(
        user_configuration,
        ["parent", "outer", "inner", "replacing"],
        {},
        None,
        [],
        "/workgraph-target",
        home_directory,
    )

    assert [astuple(container_mount) for container_mount in container_mounts] == [
        (f"{tmp_path}/parent", "/srv", True),
        (f"{tmp_path}/outer", "/srv/outer", False),
        (f"{tmp_path}/outer/kept", "/srv/outer/kept", False),
        (f"{tmp_path}/outer/kept/locked", "/srv/outer/kept/locked", True),
        (f"{tmp_path}/inner", "/srv/outer/inner", False),
        (f"{tmp_path}/replacing", "/srv/outer/replaced", True),
        (str(home_directory), str(home), False),
        (None, "/workgraph-target", False),
    ]


@pytest.mark.parametrize(
    "provided_mount", ["node-run-file", "script-file", "harness-written-path", "home-directory"]
)
def test_list_container_mounts_leaves_out_a_read_only_path_or_an_ancestor_at_the_destination_of_a_mount_that_workgraph_provides(  # noqa: E501
    tmp_path: Path, home: Path, provided_mount: str
) -> None:
    source = tmp_path / "source"
    home_directory = tmp_path / "container-home"
    destination = tmp_path / "destination"
    provided_path = f"{destination}/provided/file"
    env: dict[str, str] = {}
    script_path: str | None = None
    harness_written_paths: list[str] = []
    if provided_mount == "home-directory":
        destination = home.parent
        read_only_path = f"{home.name}/inner"
        expected_container_mounts = [
            (str(source), str(destination), False),
            (f"{source}/{home.name}/inner", f"{home}/inner", True),
            (str(home_directory), str(home), False),
            (None, "/workgraph-target", False),
        ]
    else:
        read_only_path = "provided/file"
        if provided_mount == "node-run-file":
            env = {"WORKGRAPH_HANDOFF": provided_path}
        elif provided_mount == "script-file":
            script_path = provided_path
        else:
            harness_written_paths = [provided_path]
        expected_container_mounts = [
            (str(source), str(destination), False),
            (f"{source}/provided", f"{destination}/provided", False),
            (str(home_directory), str(home), False),
            (provided_path, provided_path, True),
            (None, "/workgraph-target", False),
        ]
    user_configuration = build_user_configuration(
        {
            "data": Mount(
                str(source),
                str(destination),
                read_only=False,
                read_only_paths=(read_only_path,),
            )
        }
    )

    container_mounts = list_container_mounts(
        user_configuration,
        ["data"],
        env,
        script_path,
        harness_written_paths,
        "/workgraph-target",
        home_directory,
    )

    assert [
        astuple(container_mount) for container_mount in container_mounts
    ] == expected_container_mounts


def build_read_write_mount(
    source: Path, destination: str | None = None, read_only_paths: tuple[str, ...] = ()
) -> Mount:
    """Build a read-write mount with the read-only paths; the destination defaults to the source."""
    return Mount(
        str(source), destination or str(source), read_only=False, read_only_paths=read_only_paths
    )


def test_create_read_only_path_mount_points_creates_each_missing_component_as_an_empty_directory_and_keeps_each_existing_one(  # noqa: E501
    tmp_path: Path,
) -> None:
    source = tmp_path / "source"
    (source / "conf" / "locked").mkdir(parents=True)
    (source / "kept.txt").write_text("kept")
    user_configuration = build_user_configuration(
        {
            "data": build_read_write_mount(
                source, read_only_paths=("kept.txt", "conf/locked", "absent", "deep/absent/inner")
            )
        }
    )

    create_read_only_path_mount_points(user_configuration, ["data"])

    assert (source / "kept.txt").read_text() == "kept"
    assert (source / "conf" / "locked").is_dir()
    assert list((source / "conf" / "locked").iterdir()) == []
    assert (source / "absent").is_dir()
    assert list((source / "absent").iterdir()) == []
    assert list((source / "deep").iterdir()) == [source / "deep" / "absent"]
    assert list((source / "deep" / "absent").iterdir()) == [source / "deep" / "absent" / "inner"]
    assert list((source / "deep" / "absent" / "inner").iterdir()) == []
    assert sorted(path.name for path in source.iterdir()) == ["absent", "conf", "deep", "kept.txt"]


@pytest.mark.parametrize(
    ("read_only_path", "link_name"),
    [("linked", "linked"), ("linked/inner", "linked"), ("dangling", "dangling")],
    ids=["read-only-path", "ancestor", "link-to-a-missing-target"],
)
def test_create_read_only_path_mount_points_refuses_a_component_that_is_a_symbolic_link(
    tmp_path: Path, read_only_path: str, link_name: str
) -> None:
    source = tmp_path / "source"
    (source / "directory").mkdir(parents=True)
    (source / "linked").symlink_to(source / "directory")
    (source / "dangling").symlink_to(source / "missing-target")
    user_configuration = build_user_configuration(
        {"data": build_read_write_mount(source, read_only_paths=(read_only_path,))}
    )

    with pytest.raises(SandboxingError) as raised:
        create_read_only_path_mount_points(user_configuration, ["data"])

    assert str(raised.value) == (
        f"mount 'data': read-only path {read_only_path}: {source}/{link_name} is a symbolic link"
    )
    assert (source / link_name).is_symlink()
    assert sorted(path.name for path in source.iterdir()) == ["dangling", "directory", "linked"]
    assert list((source / "directory").iterdir()) == []


@pytest.mark.parametrize(
    ("read_only_path", "expected_reason"),
    [("absent", "Permission denied"), ("file.txt/inner", "Not a directory")],
    ids=["source-without-the-owner-write-bit", "ancestor-that-is-a-file"],
)
def test_create_read_only_path_mount_points_raises_the_creation_message_when_a_directory_cannot_be_created(  # noqa: E501
    tmp_path: Path, read_only_path: str, expected_reason: str
) -> None:
    source = tmp_path / "source"
    source.mkdir()
    (source / "file.txt").write_text("text")
    user_configuration = build_user_configuration(
        {"data": build_read_write_mount(source, read_only_paths=(read_only_path,))}
    )
    if read_only_path == "absent":
        source.chmod(stat.S_IRUSR | stat.S_IXUSR)

    try:
        with pytest.raises(SandboxingError) as raised:
            create_read_only_path_mount_points(user_configuration, ["data"])
    finally:
        source.chmod(stat.S_IRWXU)

    assert str(raised.value) == (
        f"mount 'data': read-only path {read_only_path}:"
        f" cannot create {source}/{read_only_path}: {expected_reason}"
    )
    assert sorted(path.name for path in source.iterdir()) == ["file.txt"]


def test_create_read_only_path_mount_points_skips_a_component_at_or_inside_another_mount_inside_its_mount(  # noqa: E501
    tmp_path: Path,
) -> None:
    outer_source = tmp_path / "outer"
    (outer_source / "inner").mkdir(parents=True)
    user_configuration = build_user_configuration(
        {
            "parent": build_mount(tmp_path / "parent", "/srv"),
            "outer": build_read_write_mount(
                outer_source, "/srv/outer", read_only_paths=("inner/locked", "kept", "replaced")
            ),
            "inner": build_mount(tmp_path / "inner", "/srv/outer/inner"),
            "replacing": build_mount(tmp_path / "replacing", "/srv/outer/replaced"),
        }
    )

    create_read_only_path_mount_points(
        user_configuration, ["parent", "outer", "inner", "replacing"]
    )

    assert (outer_source / "kept").is_dir()
    assert not (outer_source / "inner" / "locked").exists()
    assert sorted(path.name for path in outer_source.iterdir()) == ["inner", "kept"]


def test_create_read_only_path_mount_points_visits_the_mounts_in_the_order_of_the_expanded_access(
    tmp_path: Path,
) -> None:
    mounts = {}
    for name in ("first", "second"):
        source = tmp_path / name
        source.mkdir()
        (source / "linked").symlink_to(tmp_path)
        mounts[name] = build_read_write_mount(source, f"/srv/{name}", ("linked",))
    user_configuration = replace(
        build_user_configuration(mounts), groups={"base": ["second", "first"]}
    )

    with pytest.raises(SandboxingError) as raised:
        create_read_only_path_mount_points(user_configuration, ["base"])

    assert str(raised.value) == (
        f"mount 'second': read-only path linked: {tmp_path}/second/linked is a symbolic link"
    )


def test_create_read_only_path_mount_points_visits_the_read_only_paths_of_a_mount_in_list_order(
    tmp_path: Path,
) -> None:
    source = tmp_path / "source"
    source.mkdir()
    for link_name in ("a-linked", "b-linked"):
        (source / link_name).symlink_to(tmp_path)
    user_configuration = build_user_configuration(
        {"data": build_read_write_mount(source, read_only_paths=("b-linked", "a-linked"))}
    )

    with pytest.raises(SandboxingError) as raised:
        create_read_only_path_mount_points(user_configuration, ["data"])

    assert str(raised.value) == (
        f"mount 'data': read-only path b-linked: {source}/b-linked is a symbolic link"
    )


def test_create_read_only_path_mount_points_creates_nothing_for_an_access_without_a_kept_mount_with_read_only_paths(  # noqa: E501
    project: Path, tmp_path: Path
) -> None:
    plain_source = tmp_path / "plain"
    plain_source.mkdir()
    missing_source = tmp_path / "missing"
    user_configuration = resolve_user_configuration(
        project,
        replace(
            build_user_configuration(
                {
                    "plain": build_read_write_mount(plain_source),
                    "skipped": replace(
                        build_read_write_mount(missing_source, read_only_paths=("absent",)),
                        optional=True,
                    ),
                }
            ),
            networks={"web": NetworkRule(frozenset({("example.com", 443)}))},
        ),
        ["web", "plain", "skipped"],
    )

    create_read_only_path_mount_points(user_configuration, ["web", "plain", "skipped"])

    assert list(plain_source.iterdir()) == []
    assert not missing_source.exists()


def test_build_prepared_mounts_creates_the_mount_points_the_created_directories_and_the_copies(
    project: Path, tmp_path: Path
) -> None:
    work_directory = tmp_path / "build"
    source = work_directory / "source"
    (source / "bound-dir").mkdir(parents=True)
    (source / "bound-dir" / "inside.txt").write_text("inside")
    (source / "bound-file").write_text("bound content")
    (source / "tool").write_text("tool content")
    (source / "tool").chmod(0o755)
    (source / "copied-dir" / "nested").mkdir(parents=True)
    (source / "copied-dir" / "top.txt").write_text("top content")
    (source / "copied-dir" / "nested" / "deep.txt").write_text("deep content")
    (source / "created").mkdir()
    (source / "created" / "leaf").write_text("leaf content")
    (work_directory / "plain-source").mkdir()
    mounts_directory = project / RUN_STATE_DIR / "mounts"
    prepared = mounts_directory / "data"
    data_mount = Mount(
        str(source),
        "/data",
        read_only=False,
        include=("bound-dir", "bound-file", ("copied-dir", True), "created/leaf", ("tool", True)),
    )
    plain_mount = Mount(
        str(work_directory / "plain-source"), str(work_directory / "plain-destination"), True
    )
    user_configuration = resolve_user_configuration(
        project,
        build_user_configuration({"data": data_mount, "plain": plain_mount}),
        ["data", "plain"],
    )

    build_prepared_mounts(user_configuration.mounts)

    assert [path.name for path in mounts_directory.iterdir()] == ["data"]
    assert sorted(path.name for path in prepared.iterdir()) == [
        "bound-dir",
        "bound-file",
        "copied-dir",
        "created",
        "tool",
    ]
    assert (prepared / "bound-dir").is_dir()
    assert list((prepared / "bound-dir").iterdir()) == []
    assert (prepared / "bound-file").is_file()
    assert (prepared / "bound-file").read_bytes() == b""
    assert (prepared / "tool").read_text() == "tool content"
    assert stat.S_IMODE((prepared / "tool").stat().st_mode) == 0o755
    copied_directory = prepared / "copied-dir"
    assert {
        str(path.relative_to(copied_directory)): path.read_text()
        for path in copied_directory.rglob("*")
        if path.is_file()
    } == {"top.txt": "top content", "nested/deep.txt": "deep content"}
    assert (prepared / "created").is_dir()
    assert [path.name for path in (prepared / "created").iterdir()] == ["leaf"]
    assert (prepared / "created" / "leaf").is_file()
    assert (prepared / "created" / "leaf").read_bytes() == b""


def test_build_prepared_mounts_follows_symbolic_links_and_leaves_out_dangling_ones_in_a_copied_directory(
    project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    work_directory = tmp_path / "links"
    source = work_directory / "source"
    (source / "tools").mkdir(parents=True)
    (source / "tools" / "real.txt").write_text("real content")
    os.symlink("real.txt", source / "tools" / "valid-link")
    os.symlink("missing-target.txt", source / "tools" / "dangling-link")
    prepared = project / RUN_STATE_DIR / "mounts" / "data"
    mount = Mount(str(source), "/data", read_only=False, include=(("tools", True),))
    user_configuration = resolve_user_configuration(
        project, build_user_configuration({"data": mount}), ["data"]
    )
    (work_directory / "empty-current-directory").mkdir()
    monkeypatch.chdir(work_directory / "empty-current-directory")

    build_prepared_mounts(user_configuration.mounts)

    assert sorted(path.name for path in (prepared / "tools").iterdir()) == [
        "real.txt",
        "valid-link",
    ]
    assert (prepared / "tools" / "real.txt").read_text() == "real content"
    assert not (prepared / "tools" / "valid-link").is_symlink()
    assert (prepared / "tools" / "valid-link").is_file()
    assert (prepared / "tools" / "valid-link").read_text() == "real content"
    assert not os.path.lexists(prepared / "tools" / "dangling-link")


def test_build_prepared_mounts_keeps_each_existing_path_and_creates_each_missing_one(
    project: Path, tmp_path: Path
) -> None:
    work_directory = tmp_path / "rebuild"
    source = work_directory / "source"
    (source / "bound-dir").mkdir(parents=True)
    (source / "bound-file").write_text("bound content")
    (source / "copied.txt").write_text("original")
    (source / "copied-dir" / "nested").mkdir(parents=True)
    (source / "copied-dir" / "top.txt").write_text("top content")
    (source / "copied-dir" / "nested" / "deep.txt").write_text("deep content")
    prepared = project / RUN_STATE_DIR / "mounts" / "data"
    data_mount = Mount(
        str(source),
        "/data",
        read_only=False,
        include=("bound-dir", "bound-file", ("copied-dir", True), ("copied.txt", True)),
    )
    mounts = resolve_user_configuration(
        project, build_user_configuration({"data": data_mount}), ["data"]
    ).mounts
    build_prepared_mounts(mounts)
    (prepared / "added.txt").write_text("added content")
    (prepared / "copied.txt").write_text("changed")
    (prepared / "bound-dir" / "kept.txt").write_text("kept content")
    (prepared / "bound-file").unlink()

    build_prepared_mounts(mounts)

    assert sorted(path.name for path in prepared.iterdir()) == [
        "added.txt",
        "bound-dir",
        "bound-file",
        "copied-dir",
        "copied.txt",
    ]
    assert (prepared / "added.txt").read_text() == "added content"
    assert (prepared / "copied.txt").read_text() == "changed"
    assert [path.name for path in (prepared / "bound-dir").iterdir()] == ["kept.txt"]
    assert (prepared / "bound-dir" / "kept.txt").read_text() == "kept content"
    assert (prepared / "bound-file").is_file()
    assert (prepared / "bound-file").read_bytes() == b""
    copied_directory = prepared / "copied-dir"
    assert {
        str(path.relative_to(copied_directory)): path.read_text()
        for path in copied_directory.rglob("*")
        if path.is_file()
    } == {"top.txt": "top content", "nested/deep.txt": "deep content"}


@pytest.mark.parametrize("copy", [True, False], ids=["copied-file-source", "bound-file-source"])
def test_build_prepared_mounts_copies_a_file_source_and_builds_nothing_for_a_bound_file_source(
    project: Path, tmp_path: Path, copy: bool
) -> None:
    work_directory = tmp_path / "file-source"
    work_directory.mkdir()
    source = work_directory / "source"
    source.write_text("source content")
    source.chmod(0o755)
    prepared = project / RUN_STATE_DIR / "mounts" / "data"
    mount = Mount(str(source), "/data", read_only=False, copy=copy)
    user_configuration = resolve_user_configuration(
        project, build_user_configuration({"data": mount}), ["data"]
    )

    build_prepared_mounts(user_configuration.mounts)

    assert [path.name for path in work_directory.iterdir()] == ["source"]
    assert os.path.lexists(prepared) == copy
    if copy:
        assert prepared.is_file()
        assert not prepared.is_symlink()
        assert prepared.read_text() == "source content"
        assert stat.S_IMODE(prepared.stat().st_mode) == 0o755


def test_build_prepared_mounts_keeps_the_copy_of_a_file_source_at_a_second_build(
    project: Path, tmp_path: Path
) -> None:
    work_directory = tmp_path / "file-source-rebuild"
    work_directory.mkdir()
    source = work_directory / "source"
    source.write_text("source content")
    prepared = project / RUN_STATE_DIR / "mounts" / "data"
    data_mount = Mount(str(source), "/data", read_only=False, copy=True)
    mounts = resolve_user_configuration(
        project, build_user_configuration({"data": data_mount}), ["data"]
    ).mounts
    build_prepared_mounts(mounts)
    prepared.write_text("changed by a node run")

    build_prepared_mounts(mounts)

    assert prepared.is_file()
    assert not prepared.is_symlink()
    assert prepared.read_text() == "changed by a node run"


@pytest.mark.parametrize(
    ("entry", "unreadable_path"),
    [("secret", "secret"), ("tools", "tools"), ("tools", "tools/secret")],
    ids=[
        "copied-file-entry-without-read-permission",
        "copied-directory-entry-without-read-permission",
        "copied-directory-with-an-unreadable-file",
    ],
)
def test_build_prepared_mounts_raises_the_build_message_on_the_first_failure(
    project: Path, tmp_path: Path, entry: str, unreadable_path: str
) -> None:
    work_directory = tmp_path / "failure"
    source = work_directory / "source"
    (source / "tools").mkdir(parents=True)
    (source / "secret").write_text("secret content")
    (source / "tools" / "secret").write_text("tools secret content")
    prepared = project / RUN_STATE_DIR / "mounts" / "data"
    mount = Mount(str(source), "/data", read_only=False, include=((entry, True),))
    user_configuration = resolve_user_configuration(
        project, build_user_configuration({"data": mount}), ["data"]
    )
    (source / unreadable_path).chmod(0o000)

    try:
        with pytest.raises(SandboxingError) as error:
            build_prepared_mounts(user_configuration.mounts)
    finally:
        (source / unreadable_path).chmod(0o700)

    assert str(error.value) == f"mount 'data': cannot build {prepared / entry}: Permission denied"


def test_write_network_hook_file_writes_a_create_runtime_hook_that_runs_the_network_hook(
    tmp_path: Path,
) -> None:
    descriptor_socket_path = tmp_path / "listeners.sock"
    network_hook_spec = importlib.util.find_spec("workgraph.sandboxing.network_hook")
    assert network_hook_spec is not None

    pinned_pairs = frozenset({("192.0.2.10", 8443), ("192.0.2.11", 587), ("192.0.2.12", 8443)})

    write_network_hook_file(tmp_path, descriptor_socket_path, "/usr/sbin/ip", pinned_pairs)

    assert json.loads((tmp_path / "network.json").read_text()) == {
        "version": "1.0.0",
        "hook": {
            "path": sys.executable,
            "args": [
                sys.executable,
                "-I",
                network_hook_spec.origin,
                str(descriptor_socket_path),
                "/usr/sbin/ip",
                "587",
                "8443",
            ],
        },
        "when": {"always": True},
        "stages": ["createRuntime"],
    }
