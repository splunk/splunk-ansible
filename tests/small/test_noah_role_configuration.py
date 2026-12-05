#!/usr/bin/env python
"""Contract tests for Noah provisioning and shared SHC startup behavior."""

from __future__ import absolute_import

import os
import sys

import yaml


FILE_DIR = os.path.dirname(os.path.realpath(__file__))
REPO_DIR = os.path.join(FILE_DIR, "..", "..")
sys.path.insert(0, os.path.join(REPO_DIR, "roles", "splunk_common", "filter_plugins"))

splunk_conf = __import__("splunk_conf")


def load_yaml(relative_path):
    with open(os.path.join(REPO_DIR, relative_path)) as stream:
        return yaml.safe_load(stream)


def read_file(relative_path):
    with open(os.path.join(REPO_DIR, relative_path)) as stream:
        return stream.read()


def named_task(tasks, name):
    return next(task for task in tasks if task.get("name") == name)


def test_noah_role_matrix_is_explicit_and_complete():
    defaults = load_yaml("roles/splunk_noah/defaults/main.yml")
    assert defaults["splunk_noah_role_profiles"] == {
        "splunk_indexer": {
            "client_role": "peer",
            "task_file": "indexer.yml",
            "heartbeat_period": "30",
        },
        "splunk_search_head": {
            "client_role": "search_client",
            "task_file": "search_head.yml",
            "heartbeat_period": "0",
        },
        "splunk_deployer": {
            "client_role": "none",
            "task_file": "deployer.yml",
            "heartbeat_period": "0",
        },
    }

    validation = read_file("roles/splunk_noah/tasks/validate.yml")
    assert "splunk.role in splunk_noah_role_profiles" in validation
    assert "does not support SPLUNK_ROLE" in validation


def test_common_role_calls_noah_at_the_two_lifecycle_boundaries():
    tasks = load_yaml("roles/splunk_common/tasks/main.yml")
    pre_auth = named_task(tasks, "Configure Noah safely before temporary authentication startup")
    post_config = named_task(tasks, "Configure the Noah client role before full splunkd startup")

    assert pre_auth["include_role"]["tasks_from"] == "pre_auth"
    assert post_config["include_role"]["tasks_from"] == "post_config"
    expected_gate = "splunk_noah_enabled | default(false, true) | bool"
    assert pre_auth["when"] == expected_gate
    assert post_config["when"] == expected_gate
    pre_index = tasks.index(pre_auth)
    auth_index = next(i for i, task in enumerate(tasks) if task.get("include_tasks") == "enable_admin_auth.yml")
    config_index = next(i for i, task in enumerate(tasks) if task.get("include_tasks") == "set_config_files.yml")
    post_index = tasks.index(post_config)
    start_index = next(i for i, task in enumerate(tasks) if task.get("include_tasks") == "start_splunk.yml")
    assert pre_index < auth_index
    assert config_index < post_index < start_index


def test_common_role_configures_every_stopped_shc_before_splunkd_start():
    tasks = load_yaml("roles/splunk_common/tasks/main.yml")
    prestart = named_task(tasks, "Configure SHC before splunkd starts")

    assert prestart["include_tasks"] == "configure_shc_prestart.yml"
    assert "splunk_search_head_cluster | bool" in prestart["when"]
    assert "splunk_noah_enabled" not in str(prestart["when"])
    assert tasks.index(prestart) < next(
        i for i, task in enumerate(tasks) if task.get("include_tasks") == "start_splunk.yml"
    )


def test_common_role_configures_a_fresh_deployer_before_splunkd_start():
    tasks = load_yaml("roles/splunk_common/tasks/main.yml")
    status = named_task(tasks, "Check SHC participant process state before declarative configuration")
    prestart = named_task(tasks, "Configure SHC deployer before splunkd starts")
    deployer_tasks = load_yaml("roles/splunk_deployer/tasks/main.yml")
    late_reconcile = named_task(deployer_tasks, "Set deployer SHC key and label")

    assert "splunk_deployer" in status["when"][1]
    assert prestart["include_tasks"] == "configure_deployer_prestart.yml"
    assert "first_run | bool" in prestart["when"]
    assert "splunk_status.rc != 0" in prestart["when"]
    assert tasks.index(prestart) < next(
        i for i, task in enumerate(tasks) if task.get("include_tasks") == "start_splunk.yml"
    )
    assert "deployer_prestart_configured" in late_reconcile["when"]


def test_deployer_prestart_writes_and_validates_the_shc_contract():
    text = read_file("roles/splunk_common/tasks/configure_deployer_prestart.yml")

    assert 'section: "shclustering"' in text
    assert 'option: "pass4SymmKey"' in text
    assert 'option: "shcluster_label"' in text
    assert 'deployer_prestart_configured: true' in text
    assert "Restart the splunkd service" not in text


def test_pre_auth_keeps_noah_disabled_and_writes_a_safe_heartbeat():
    text = read_file("roles/splunk_noah/tasks/pre_auth.yml")
    assert "'true' if item.key == 'disabled'" in text
    assert "Keep Noah disabled during temporary authentication startup" in text
    assert "splunk_noah_client_profile.heartbeat_period" in text
    assert "noah_service_stanza" in text
    assert "splunk.conf is mapping" in text
    assert "splunk.conf is not mapping" in text
    assert "combine(item.value.content.noahService, recursive=true)" in text
    assert "| first" not in text
    assert "item.get('value', {}).get('directory')" in text
    assert "normalize_splunk_conf_path" in text
    assert "noah_service_stanza.get('pass4SymmKey', '')" in text
    assert 'loop: "{{ splunk_conf_effective }}"' in text
    # The Noah pass4SymmKey must come exclusively from
    # splunk.conf.server.content.noahService.pass4SymmKey (delivered via a
    # Kubernetes Secret). It must never fall back to splunk.pass4SymmKey,
    # which is the Splunk-to-Splunk [general] key — a different credential.
    assert "splunk.pass4SymmKey" not in text


def test_noah_role_normalizes_effective_server_files_for_shared_writer():
    pre_auth = load_yaml("roles/splunk_noah/tasks/pre_auth.yml")
    normalization = load_yaml("roles/splunk_noah/tasks/normalize_conf.yml")
    common = read_file("roles/splunk_common/tasks/main.yml")

    include = named_task(pre_auth, "Normalize list-form server.conf at the Noah role boundary")
    assert include["include_tasks"] == "normalize_conf.yml"
    assert include["when"] == "splunk.conf is not mapping"

    normalize = named_task(normalization, "Normalize list-form server.conf entries by effective file")
    assert "normalize_splunk_conf_entries" in normalize["set_fact"]["splunk_conf_effective"]
    assert normalize["no_log"] is True

    # This is the value consumed by the generic config writer. Using a separate
    # fact also works when splunk.conf itself came from immutable extra-vars.
    assert "splunk_conf_effective | default(splunk.conf, true)" in common

    for task_file in (
        "roles/splunk_indexer/tasks/indexer_clustering.yml",
        "roles/splunk_indexer/tasks/setup_multisite.yml",
    ):
        assert "splunk_conf_effective | default(splunk.conf, true)" in read_file(task_file)


def test_noah_filters_expose_shared_normalization_and_path_identity():
    filters = splunk_conf.FilterModule().filters()
    assert "normalize_splunk_conf_entries" in filters
    assert filters["normalize_splunk_conf_path"](
        "/opt//splunk/etc/./system/local/"
    ) == "/opt/splunk/etc/system/local"


def test_each_supported_role_has_only_its_intended_noah_behavior():
    indexer = read_file("roles/splunk_noah/tasks/indexer.yml")
    search_head = read_file("roles/splunk_noah/tasks/search_head.yml")
    deployer = read_file("roles/splunk_noah/tasks/deployer.yml")

    assert "advertisedAddr" in indexer
    assert 'key: usePeers, value: "false"' in indexer
    assert "decouple_search_indexing" not in indexer

    assert 'key: usePeers, value: "true"' in search_head
    assert "decouple_search_indexing" not in search_head
    assert "advertisedAddr" not in search_head
    assert "shclustering" not in search_head
    assert "replication_port://" not in search_head

    assert 'key: disabled, value: "true"' in deployer
    assert 'key: usePeers, value: "false"' in deployer
    assert "decouple_search_indexing" not in deployer


def test_search_head_prestart_configuration_is_shared_by_classic_and_noah():
    text = read_file("roles/splunk_common/tasks/configure_shc_prestart.yml")

    assert 'section: "shclustering"' in text
    assert 'section: "replication_port://{{ splunk.shc.replication_port }}"' in text
    assert 'option: "register_replication_address"' in text
    assert 'option: "search_head_uri"' in text
    assert "shc_prestart_configured: true" in text
    assert "shc_prestart_defer_initial_restart: true" in text
    assert "not (splunk_noah_enabled | default(false, true) | bool)" in text
    assert "shcclustering" not in text


def test_prestart_secret_is_reconciled_on_every_run():
    """The SHC pass4SymmKey must be written on every pre-start run, not just
    first_run, so stopped members and rotated keys converge."""
    tasks = load_yaml("roles/splunk_common/tasks/configure_shc_prestart.yml")
    secret = named_task(tasks, "Reconcile the SHC symmetric key before splunkd starts")

    # No first_run guard — must run unconditionally
    assert "when" not in secret
    assert secret["no_log"] is True
    assert secret["ini_file"]["section"] == "shclustering"
    assert secret["ini_file"]["option"] == "pass4SymmKey"


def test_prestart_btool_validation_is_scoped_to_shclustering_stanza():
    """A pass4SymmKey from [general], [clustering], or [noahService] must not
    falsely satisfy [shclustering] validation."""
    tasks = load_yaml("roles/splunk_common/tasks/configure_shc_prestart.yml")
    shc_btool = named_task(tasks, "Read effective pre-start SHC shclustering configuration")
    repl_btool = named_task(tasks, "Read effective pre-start SHC replication port configuration")

    # btool must be scoped to the specific stanza
    assert "shclustering" in shc_btool["command"]["argv"]
    assert any("replication_port://" in str(a) for a in repl_btool["command"]["argv"])

    # Both must suppress logging
    assert shc_btool["no_log"] is True
    assert repl_btool["no_log"] is True


def test_prestart_uri_scheme_is_derived_from_effective_ssl_config():
    """The SHC mgmt_uri and deployer URI must use a scheme derived from
    splunk.ssl.enable, not from the potentially stale cert_prefix variable."""
    tasks = load_yaml("roles/splunk_common/tasks/configure_shc_prestart.yml")
    scheme_task = named_task(tasks, "Resolve effective management scheme for pre-start SHC configuration")

    # Scheme is derived from splunk.ssl.enable
    assert "splunk.ssl.enable" in scheme_task["set_fact"]["shc_prestart_scheme"]
    # No task in the parsed YAML should reference cert_prefix in any value
    for task in tasks:
        for key, value in task.items():
            if key in ("name", "block", "rescue"):
                continue
            assert "cert_prefix" not in str(value), \
                f"Task {task.get('name', '?')} references cert_prefix in {key}"


def test_prestart_validation_failure_clears_configured_flag():
    """If btool validation fails, shc_prestart_configured must not be left
    set to true.  The block/rescue pattern ensures the supported initialization
    path is not suppressed."""
    tasks = load_yaml("roles/splunk_common/tasks/configure_shc_prestart.yml")
    block_task = named_task(tasks, "Validate and record pre-start SHC configuration")

    # Must have both block and rescue
    assert "block" in block_task
    assert "rescue" in block_task

    # The record task is inside the block
    record = named_task(block_task["block"], "Record declarative SHC pre-start configuration")
    assert record["set_fact"]["shc_prestart_configured"] is True

    # The rescue clears the flags
    clear = named_task(block_task["rescue"], "Clear SHC pre-start state on validation failure")
    assert clear["set_fact"]["shc_prestart_configured"] is False
    assert clear["set_fact"]["shc_prestart_defer_initial_restart"] is False
    assert clear["set_fact"]["shc_prestart_indexer_peer_configured"] is False

    # The rescue re-raises the failure
    fail_task = named_task(block_task["rescue"], "Report pre-start SHC validation failure")
    assert "fail" in fail_task


def test_classic_indexer_peering_is_declarative_before_initial_start():
    prestart = read_file("roles/splunk_common/tasks/configure_shc_prestart.yml")
    peer_tasks = load_yaml("roles/splunk_common/tasks/peer_cluster_master.yml")
    peer_tcp = named_task(peer_tasks, "Peer cluster master TCP")

    assert 'section: "clustering"' in prestart
    assert 'value: "searchhead"' in prestart
    assert any("shc_prestart_indexer_peer_configured" in condition for condition in peer_tcp["when"])


def test_shc_retries_are_mode_specific_but_restart_elimination_is_shared():
    tasks = load_yaml("roles/splunk_search_head/tasks/search_head_clustering.yml")
    initialize = named_task(tasks, "Initialize SHC cluster config")
    wait_members = named_task(tasks, "Wait for all Noah SHC members before captain bootstrap")
    bootstrap = named_task(tasks, "Boostrap SHC captain")

    expected_retries = "{{ shc_sync_retry_num if (splunk_noah_enabled | default(false, true) | bool) else retry_num }}"
    assert initialize["retries"] == expected_retries
    assert bootstrap["retries"] == expected_retries
    assert "splunk_noah_enabled | default(false, true) | bool" in wait_members["when"]
    assert "not (shc_prestart_configured | default(false, true) | bool)" in initialize["when"]
    assert "not (shc_prestart_configured | default(false, true) | bool)" in bootstrap["changed_when"]


def test_defer_state_is_consumed_after_splunkd_start_in_common_role():
    """The defer flag must be cleared immediately after start_splunk.yml so that
    post-start restart-required detection works at both the role level and the
    site level.  This gives the flag a bounded lifecycle: it suppresses only the
    redundant restart associated with the initial pre-start configuration."""
    common_tasks = load_yaml("roles/splunk_common/tasks/main.yml")

    start_index = next(
        i for i, task in enumerate(common_tasks)
        if task.get("include_tasks") == "start_splunk.yml"
    )
    consume_task = named_task(
        common_tasks,
        "Consume SHC pre-start restart deferral after splunkd start",
    )
    consume_index = common_tasks.index(consume_task)

    # The consume task must appear immediately after start_splunk.yml
    assert consume_index > start_index
    # No other task should sit between start and consume
    assert consume_index == start_index + 1

    # It must set the flag to false
    assert consume_task["set_fact"]["shc_prestart_defer_initial_restart"] is False
    # It must be conditional on the flag being true (no-op when not set)
    assert consume_task["when"] == "shc_prestart_defer_initial_restart | default(false, true) | bool"


def test_role_level_restart_check_is_guarded_and_site_level_has_safety_net():
    """The search-head role still guards its restart check with the defer flag
    (in case the common role didn't run start_splunk for some reason), and
    site.yml still clears the flag as a defense-in-depth safety net."""
    role_tasks = load_yaml("roles/splunk_search_head/tasks/main.yml")
    restart_check = next(
        task for task in role_tasks
        if task.get("include_tasks") == "../../../roles/splunk_common/tasks/check_for_required_restarts.yml"
    )
    site_tasks = load_yaml("site.yml")
    site_block = site_tasks[0]["tasks"][0]["block"]

    # The search-head role still skips its own restart check during bootstrap
    assert "not (shc_prestart_defer_initial_restart | default(false, true) | bool)" in restart_check["when"]

    # site.yml clears the deferral flag before the final restart probe so that
    # post-task config changes are never silently left unapplied
    clear_task = next(
        t for t in site_block
        if t.get("name", "").startswith("Clear SHC pre-start")
    )
    assert clear_task["set_fact"]["shc_prestart_defer_initial_restart"] is False
    final_check = next(
        t for t in site_block
        if t.get("include_tasks", "").endswith("check_for_required_restarts.yml")
    )
    # The final check must NOT have the deferral guard — it was cleared above
    when = final_check.get("when", [])
    if isinstance(when, str):
        when = [when]
    assert not any("shc_prestart_defer_initial_restart" in str(c) for c in when)


def test_defer_lifecycle_boundary_is_before_any_post_start_role_work():
    """Verify that by the time the search-head (or any other) role runs its
    post-start tasks, the defer flag has already been consumed. The common role
    clears the flag after start_splunk.yml, which runs before include_role in
    site.yml dispatches to the specific role."""
    common_tasks = load_yaml("roles/splunk_common/tasks/main.yml")

    consume_task = named_task(
        common_tasks,
        "Consume SHC pre-start restart deferral after splunkd start",
    )
    consume_index = common_tasks.index(consume_task)

    # The common role is included before the specific role (splunk_search_head,
    # etc.) via site.yml. Verify the consume happens inside the common role,
    # which means it precedes any role-specific post-start work.
    # Also verify it comes before any post-start task that might be affected.
    start_index = next(
        i for i, task in enumerate(common_tasks)
        if task.get("include_tasks") == "start_splunk.yml"
    )
    assert start_index < consume_index

    # No role-level task file should run between start and consume
    # (set_certificate_prefix.yml is the next include after the consume task)
    cert_index = next(
        i for i, task in enumerate(common_tasks)
        if task.get("include_tasks") == "set_certificate_prefix.yml"
    )
    assert consume_index < cert_index


def test_late_server_name_reconciliation_uses_the_real_shc_stanza():
    text = read_file("roles/splunk_common/tasks/set_server_name.yml")

    assert "section: shclustering" in text
    assert "section: shcclustering" not in text


def test_restart_handler_keeps_the_existing_notification_contract():
    handlers = load_yaml("roles/splunk_common/handlers/main.yml")
    assert handlers[0]["name"] == "Restart the splunkd service"
    assert handlers[0]["include_tasks"] == "../handlers/restart_splunk.yml"

    restart_tasks = load_yaml("roles/splunk_common/handlers/restart_splunk.yml")
    noah = named_task(restart_tasks, "Restart Noah-managed splunkd - Via bounded CLI stop and start")
    classic = named_task(restart_tasks, "Restart classic splunkd service - Via CLI")
    assert "splunk_noah_enabled | default(false, true) | bool" in noah["when"]
    assert noah["shell"].startswith("set -e\n")
    assert " restart " not in noah["shell"]
    assert "not (splunk_noah_enabled | default(false, true) | bool)" in classic["when"]
    assert " restart --answer-yes --accept-license" in classic["command"]
