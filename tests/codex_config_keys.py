"""What rlx passes Codex as ``-c key=value``, place by place, and the keys Codex's ``-c`` still
takes: the pin (``tests/test_codex_config_keys.py``) and the native canary
(``tests/test_codex_native.py``) of CX2.

From 0.175.0 (openai/codex#65357) Codex's ``-c``/``--config`` is deprecated and takes only a
frozen list of legacy keys. Any other, even one inside an inline table, stops Codex before it
starts: ``unknown configuration field `<key>` for -c/--config``. Every setting rlx gives a
Codex launch is a ``-c`` pair, so a key off that list is a launch that never starts.
:func:`emitted` asks each place in the Codex adapter that passes one for what it passes;
:data:`LEGACY_FIELDS` is Codex's list as :data:`LEGACY_FIELDS_VERSION` froze it, and
:func:`legacy_keys` walks a pair through it as Codex does.
"""

from __future__ import annotations

import itertools
import re
import sys
import tomllib
from collections.abc import Mapping, Sequence
from pathlib import Path
from types import MappingProxyType
from typing import Any

from aisquare.core.agent_adapters import codex, get_adapter
from aisquare.core.agent_adapters.types import merged_settings

#: The Codex release :data:`LEGACY_FIELDS` is copied from, and the file.
LEGACY_FIELDS_VERSION = "0.177.4"
LEGACY_FIELDS_SOURCE = (
    "https://github.com/openai/codex/blob/rust-v0.177.4/codex-rs/utils/cli/src/legacy_fields.rs"
)

#: Codex's frozen vocabulary of ``-c`` (``legacy_fields::fields``): for a table's path, the
#: field names it may hold, ``*`` for any one map key and ``**`` for an opaque payload. Copied
#: verbatim from :data:`LEGACY_FIELDS_SOURCE` for every path a key rlx passes walks through; a
#: path missing here reads as Codex's own last arm does, no field at all.
LEGACY_FIELDS: Mapping[str, str] = MappingProxyType(
    {
        "": (
            "agents allow_login_shell allow_symlinked_codex_home analytics approval_policy "
            "approvals_reviewer apps apps_mcp_product_sku audio auto_review "
            "background_terminal_max_timeout browser_use chatgpt_base_url "
            "check_for_update_on_startup cli_auth_credentials_store cloud code_mode "
            "compact_prompt computer_use daybreak default_permissions desktop "
            "developer_instructions disable_paste_burst experimental_compact_prompt_file "
            "experimental_realtime_start_instructions "
            "experimental_realtime_webrtc_call_base_url experimental_realtime_ws_backend_prompt "
            "experimental_realtime_ws_base_url experimental_realtime_ws_model "
            "experimental_realtime_ws_startup_context experimental_thread_store "
            "experimental_thread_store_endpoint experimental_use_unified_exec_tool features "
            "feedback file_opener forced_chatgpt_workspace_id forced_login_method "
            "ghost_snapshot goals hide_agent_reasoning history hooks include_apps_instructions "
            "include_collaboration_mode_instructions include_environment_context "
            "include_environment_context_time include_permissions_instructions instructions "
            "js_repl_node_module_dirs js_repl_node_path log_dir marketplaces "
            "mcp_enterprise_managed_auth mcp_oauth_callback_port mcp_oauth_callback_url "
            "mcp_oauth_credentials_store mcp_optional_startup_grace_ms mcp_servers memories "
            "model model_auto_compact_token_limit model_auto_compact_token_limit_scope "
            "model_catalog_json model_context_window model_instructions_file "
            "model_post_turn_compact_threshold_percent model_provider model_providers "
            "model_reasoning_effort model_reasoning_summary model_verbosity notice notify "
            "openai_base_url orchestrator oss_provider otel permissions personality "
            "plan_mode_reasoning_effort plugins profile profiles project_doc_fallback_filenames "
            "project_doc_max_bytes project_root_markers projects realtime responses "
            "responses_api_metadata review_model rollout_trace sandbox_mode "
            "sandbox_workspace_write service_tier shell_environment_policy "
            "show_raw_agent_reasoning skills sqlite_home suppress_unstable_features_warning "
            "thread_unload_delay_secs tool_output_token_limit tool_suggest tools tui web_search "
            "windows"
        ),
        "agents": (
            "* default_subagent_model default_subagent_reasoning_effort enabled "
            "interrupt_message job_max_runtime_seconds max_concurrent_threads_per_session "
            "max_depth max_threads"
        ),
        "features": (
            "agent_message_board agent_message_board_mcp analytics_plan_history "
            "api_key_cyber_access_programs api_key_model_discovery "
            "app_server_websocket_compression apply_patch_freeform "
            "apply_patch_preserve_line_endings apply_patch_streaming_events apps "
            "apps_early_resource_discovery apps_mcp_path_override artifact async_compaction "
            "async_compaction_root_only auth_elicitation background_paginated_rollout_migration "
            "bedrock_setup_wizard browser_annotation_api browser_use browser_use_external "
            "browser_use_full_cdp_access catalog_apps_instructions chronicle cli_daybreak "
            "cli_resume_account_check code_mode code_mode_buffered_exec code_mode_host "
            "code_mode_host_grpc code_mode_host_output_truncation code_mode_interrupt "
            "code_mode_mcp_result_dedup code_mode_only code_mode_only_strict_3p_tools "
            "code_mode_prewarm code_mode_tool_description_first code_mode_tool_search "
            "codex_apps_mcp_2026_07_28 codex_git_commit codex_hooks collab collaboration_modes "
            "command_sessions_world_state compact_filesystem_context compaction_image_budget "
            "computer_use concurrent_reasoning_summaries connector_tool_result_passthrough "
            "connectors content_item_kinds context_management credential_masking "
            "critical_path_timing current_time_reminder cwd_relative_turn_diffs "
            "daemon_auto_start daemon_updates daybreak_program_propagation "
            "default_mode_request_user_input defer_image_generation defer_mailbox_preemption "
            "deferred_executor deferred_tool_world_state elevated_windows_sandbox "
            "enable_experimental_windows_sandbox enable_fanout enable_mcp_apps "
            "enable_request_compression exec_permission_approvals executed_tool_call_metadata "
            "executor_capability_discovery executor_capability_discovery_v2 "
            "experimental_use_unified_exec_tool experimental_windows_sandbox "
            "external_agent_memory_import external_migration fast_mode file_backed_tool_audio "
            "gateway_setup_wizard gcp_setup_wizard goals guardian_approval "
            "guardian_conversation_history_tools guardian_denial_reconsideration "
            "guardian_enhanced_node_repl_transcripts guardian_ext "
            "guardian_include_additional_context guardian_native_action_framing "
            "guardian_native_multi_agent_history guardian_nested_approval_context "
            "guardian_node_repl_transcript_images guardian_recorded_items "
            "guardian_reuse_parent_compaction guardian_root_handoff_context "
            "guardian_trust_orchestrator_connectors guardianv2 guardianv2.thread_context "
            "guardianv2_decisions_comparison guardianv3 guardianv3.shadow_enabled hooks "
            "image_detail_original image_generation image_generation_animation "
            "image_resize_notice imagegenext in_app_browser in_app_chat in_app_dictation "
            "in_app_local_automation in_app_updates in_app_voice incremental_exec_tools "
            "incremental_tools incremental_tools_legacy incremental_tools_legacy_gcp "
            "instant_interrupt interrupt_on_cancel item_ids js_repl js_repl_tools_only "
            "local_thread_store_compression local_thread_store_shared_compression "
            "login_shell_package_path mcp_2026_07_28 mcp_connection_sharing "
            "mcp_lazy_stdio_startup mcp_oauth_refresh_coordination mcp_shared_repl_cwd "
            "mcp_tool_list_changed memories memory_tool mentions_v2 model_catalog_in_context "
            "multi_agent multi_agent_mode multi_agent_v2 multi_agent_v2_dynamic_tools "
            "multi_env_copy_file multi_environment_mcp network_proxy "
            "non_prefixed_mcp_tool_names nonfatal_clock_read_errors "
            "omit_app_server_notification_media omit_skill_descriptions output_token_replay "
            "per_environment_context personality plugin_discovery_prefetch plugin_hooks "
            "plugin_sharing plugins powershell_shell_version prediction_preserve_parent_tools "
            "prefer_mxc prevent_idle_sleep psp realtime_conversation realtime_frames_local "
            "reasoning_effort_override recommended_plugins remote_compaction_v2 remote_control "
            "remote_models remote_plugin request_permissions request_permissions_tool "
            "request_rule resize_all_images respect_system_proxy responses_websockets "
            "responses_websockets_v2 restored_history_prewarm retain_client_developer_messages "
            "retain_client_tool_outputs rollout_budget runtime_agent_instances runtime_metrics "
            "safe_image_decoder search_tool secret_auth_storage send_async_message "
            "send_message_to_user_async shell_snapshot shell_snapshot_v2 shell_tool "
            "shell_zsh_fork simplified_selection_hints skill_catalog_deltas "
            "skill_env_var_dependency_prompt skill_mcp_dependency_install skill_search "
            "skip_host_skill_discovery sleep_tool sqlite stable_environment_tools "
            "standalone_web_search statsig_gates steer step_model_switching "
            "subagent_default_context_limits subagent_thread_environments "
            "suppress_model_change_announcements system_proxy_fallback telepathy "
            "terminal_resize_reflow terminal_visualization_instructions token_budget "
            "tool_call_mcp_elicitation tool_registry tool_search "
            "tool_search_always_defer_mcp_tools tool_suggest transcript_v2 tui_app_server "
            "tui_dots tui_extensions_statusline tui_multi_backend tui_workspace ultrafast_mode "
            "unavailable_dummy_tools unbounded_connection_retries undo unified_exec "
            "unified_exec_tty unified_exec_zsh_fork unified_image_budget "
            "untrusted_as_tool_output use_agent_identity use_legacy_landlock "
            "use_linux_sandbox_bwrap use_xaa utc_environment_date view_image "
            "wake_on_agent_messages web_search web_search_cached web_search_indexed_default "
            "web_search_request windows_sandbox_service workspace_dependencies "
            "workspace_owner_usage_nudge worktrees write_stdin_approval"
        ),
        "mcp_servers": "*",
        "mcp_servers.*": (
            "args auth bearer_token bearer_token_env_var command cwd "
            "default_tools_approval_mode disabled_tools enabled enabled_tools env "
            "env_http_headers env_vars environment_id http_headers http_headers_helper "
            "http_headers_helper_env_vars name oauth oauth_resource omit_tools_from required "
            "scopes startup_readiness startup_timeout_ms startup_timeout_sec "
            "supports_parallel_tool_calls tool_input_schema_max_bytes tool_timeout_sec tools "
            "url"
        ),
        "mcp_servers.*.env": "*",
        "notice": (
            "external_config_migration_prompts fast_default_opt_out hide_full_access_warning "
            "hide_gov_cloud_guidance hide_gpt-5.1-codex-max_migration_prompt "
            "hide_gpt5_1_migration_prompt hide_rate_limit_model_nudge "
            "hide_world_writable_warning model_migrations"
        ),
        "otel": (
            "environment exporter headers_helper headers_helper_refresh_interval_ms "
            "log_agent_responses log_guardian_assessments log_sse_deltas log_user_prompt "
            "metrics_exporter span_attributes tool_result trace_exporter tracestate"
        ),
        "otel.exporter": "otlp-grpc otlp-http",
        "otel.exporter.otlp-http": "endpoint headers protocol tls",
        "permissions": "*",
        "permissions.*": "credentials description extends filesystem network workspace_roots",
        "permissions.*.filesystem": "* glob_scan_max_depth",
        "permissions.*.filesystem.*": "*",
        "shell_environment_policy": (
            "exclude experimental_use_profile filters ignore_default_excludes include_only "
            "inherit set"
        ),
    }
)

#: An MCP server the scratch Codex home's ``config.toml`` names (:func:`codex_home`): a launch
#: that switches every other server off names one Codex knows, as it does on a machine (an
#: ``enabled=false`` on a name no layer defines Codex refuses, "invalid transport").
OTHER_SERVER = "operators-server"


def codex_home(root: Path) -> Path:
    """A Codex home under ``root`` whose ``config.toml`` names :data:`OTHER_SERVER`."""
    home = root / "codex-home"
    home.mkdir(parents=True, exist_ok=True)
    (home / "config.toml").write_text(
        f'[mcp_servers.{OTHER_SERVER}]\ncommand = "true"\n', encoding="utf-8"
    )
    return home


#: A key no Codex has: what the native canary also passes, for the refusal that shows Codex
#: checks ``-c`` keys where the canary asks it to (CX3).
MADE_UP = "rlx_made_up_key"
#: The first Codex that refuses a key off its list (openai/codex#65357).
REFUSES_FROM = (0, 175, 0)


def config_values(args: Sequence[str]) -> list[str]:
    """Each ``-c``/``--config`` value of ``args``, in order, however it is spelt: the flag and its
    value, ``--config=<pair>``, ``-c<pair>``."""
    values = []
    words = iter(args)
    for word in words:
        if word in ("-c", "--config"):
            values += [value for value in (next(words, None),) if value is not None]
        elif word.startswith("--config="):
            values.append(word.removeprefix("--config="))
        elif word.startswith("-c") and not word.startswith("--"):
            values.append(word.removeprefix("-c").removeprefix("="))
    return values


def refuses_unknown(version: str) -> bool:
    """Whether the Codex whose ``--version`` says ``version`` refuses a ``-c`` key off its list
    (:data:`REFUSES_FROM`); a version that does not read is taken as a newer one."""
    found = re.search(r"(\d+)\.(\d+)\.(\d+)", version)
    return found is None or tuple(map(int, found.groups())) >= REFUSES_FROM


def features_off(args: Sequence[str]) -> list[str]:
    """Each feature ``args`` switch off with ``--disable``, in order."""
    return [name for flag, name in itertools.pairwise(args) if flag == "--disable"]


#: The features Codex keeps on whatever a config or ``--disable`` says, each with the feature
#: whose tools they are. ``unified_exec``: only managed requirements switch it off
#: (``normalize_candidate`` in Codex's ``core/src/config/managed_features.rs``, read at
#: 0.174.0), so ``features list`` shows it on after ``--disable unified_exec`` or
#: ``-c features.unified_exec=false`` (CI's 0.164.0, 0.166.0, 0.174.0 and 0.179.0, and
#: 0.174.0 here). Its ``exec_command`` and ``write_stdin`` are offered only beside
#: ``shell_tool`` (``add_shell_tools`` in ``core/src/tools/spec_plan.rs``), which rlx switches
#: off with it.
KEPT_ON: Mapping[str, str] = MappingProxyType({"unified_exec": "shell_tool"})


def left_on(listed: str, features: Sequence[str]) -> list[str]:
    """Those of ``features`` that ``features list``, run with each disabled, does not show off:
    its rows are ``<name>  <stage>  <true or false>``. One at the stage ``removed`` is let
    through: its code is gone, and Codex may show its default still (``worktrees``). So is one
    of :data:`KEPT_ON` whose tools' feature is among ``features`` and shown off."""
    rows = {row.split()[0]: row.split()[1:] for row in listed.splitlines() if row.strip()}

    def off(name: str) -> bool:
        return name in rows and (rows[name][-1] == "false" or "removed" in rows[name])

    def kept(name: str) -> bool:
        tools = KEPT_ON.get(name)
        return name in rows and tools is not None and tools in features and off(tools)

    return [name for name in features if not off(name) and not kept(name)]


def unproven(returncode: int, stderr: str, passed: str = f"-c {MADE_UP}=1") -> str | None:
    """Why a run given :data:`MADE_UP` (as ``passed``) does not show that Codex checks the names
    it is passed there, or ``None``: it must be refused, and the refusal must name it."""
    if returncode == 0:
        return f"Codex took {passed} (exit 0, stderr {stderr.strip()!r})"
    if MADE_UP not in stderr:
        return f"Codex failed without naming {MADE_UP}: exit {returncode}, {stderr.strip()!r}"
    return None


def emitted(home: Path, cwd: Path, scratch: Path) -> dict[str, list[str]]:
    """Each place in ``aisquare.core.agent_adapters.codex`` that passes Codex a ``-c`` pair,
    named as ``tests/test_codex_config_keys.py`` finds it in the source (``<module>.<owner>``),
    and the ``-c`` values it passes for a launch in ``cwd`` with Codex's home ``home``: every
    one, each write scope and reviewer included. ``settings_layer`` gives the settings Codex's
    own launch slots answer, which it passes as ``-c`` pairs (none today). ``scratch`` holds the
    files a call needs (the store, a persona block)."""
    adapter = get_adapter("codex")
    assert isinstance(adapter, codex.CodexAdapter)
    store = scratch / "store"
    block = scratch / "skeptic-0123456789ab.md"
    text = 'Question every claim, "quoted" or not.'
    block.write_text(text + "\n", encoding="utf-8")
    python = sys.executable
    mcp = adapter.mcp_args(python, ["-m", "aisquare", "mcp"], ["AISQUARE_HOME"])
    teams = adapter.disable_native_teams()
    fleet = adapter.fleet_settings(home, [])
    telemetry = adapter.telemetry_args("http://127.0.0.1:9/v1/logs", keep_out=("SECRET",))
    slots = (mcp, adapter.label_args("coder-1"), teams, fleet, telemetry)
    settings: dict[str, Any] = merged_settings(*(slot.settings for slot in slots))
    layer = adapter.settings_layer(settings, scratch / "layer", home=home, env={}, cwd=cwd)
    passed: dict[str, Sequence[str] | None] = {
        "codex._TOOLS_OFF": codex._TOOLS_OFF,
        "codex._servers_off": codex._servers_off([OTHER_SERVER]),
        "codex.CodexAdapter.native_args": adapter.native_args([codex.EFFORT_FLAG, "high"]),
        "codex.CodexAdapter.model_args": adapter.model_args("gpt-6.3-astra", "high"),
        "codex.CodexAdapter.mcp_args": mcp.args,
        "codex.CodexAdapter.disable_native_teams": teams.args,
        "codex.CodexAdapter.fleet_settings": fleet.args,
        "codex.CodexAdapter.telemetry_args": telemetry.args,
        "codex.CodexAdapter.settings_layer": layer.args if layer is not None else (),
        "codex.CodexAdapter.tools_only_args": adapter.tools_only_args(
            "captain",
            python,
            ["-m", "x"],
            {"K": "v"},
            inherit=("PATH",),
            home=home,
            cwd=cwd,
            launch_args=[],
        ),
        "codex.CodexAdapter.store_access": [
            *adapter.store_access("read_only", store),
            *adapter.store_access("workspace", store),
        ],
        "codex.CodexAdapter._reviewer": [
            *adapter._reviewer("ask", []),
            *adapter._reviewer("auto", []),
        ],
        "codex.CodexAdapter.system_prompt_args": adapter.system_prompt_args(
            block, text, [], home, cwd=cwd
        ),
        # With no version known, as before 0.130.0: the one that still passes its -c.
        "codex.CodexAdapter.headless_call": adapter.headless_call(
            scratch / "answer.schema.json", scratch / "answer.json", None, home=home, cwd=cwd
        ),
    }
    return {site: config_values(args or ()) for site, args in passed.items()}


def legacy_keys(pair: str) -> set[str]:
    """The legacy keys ``pair`` (``key=value``) sets, as Codex 0.177.4 walks it
    (``CliConfigOverrides::legacy_keys``): its key's path through :data:`LEGACY_FIELDS`, then
    each key of an inline-table value, each item of an array, ``*`` standing for a map's key.
    ``ValueError`` naming the field as Codex names the one it refuses."""
    path, equals, raw = pair.partition("=")
    if not equals or not path.strip():
        raise ValueError(f"not a -c key=value: {pair!r}")
    field = ""
    for segment in path.strip().split("."):
        field = _legacy_field(field, segment)
    keys: set[str] = set()
    _collect(field, _toml_value(raw.strip()), keys)
    return keys


def _legacy_field(parent: str, segment: str) -> str:
    fields = LEGACY_FIELDS.get(parent, "")
    if fields == "**":
        return parent
    names = fields.split()
    name = segment if segment in names else "*" if "*" in names else None
    joined = f"{parent}.{segment}" if parent else segment
    if name is None:
        raise ValueError(f"unknown configuration field `{joined}` for -c/--config")
    return f"{parent}.{name}" if parent else name


def _collect(path: str, value: object, keys: set[str]) -> None:
    if isinstance(value, dict) and value and LEGACY_FIELDS.get(path, "") != "**":
        for name, child in value.items():
            _collect(_legacy_field(path, name), child, keys)
    elif isinstance(value, list) and value:
        for item in value:
            _collect(path, item, keys)
    else:
        keys.add(path)


def _toml_value(raw: str) -> object:
    """``raw`` as Codex reads a ``-c`` value: TOML, or a bare string where it is none."""
    try:
        return tomllib.loads(f"_x_ = {raw}")["_x_"]
    except tomllib.TOMLDecodeError:
        return raw.strip().strip("\"'")


def named(stderr: str, values: Sequence[str]) -> list[str]:
    """The keys of ``values`` that ``stderr`` names, whole or by their last field in
    backquotes, as Codex quotes a field it refuses."""
    found = []
    for value in values:
        key = value.partition("=")[0].strip()
        last = key.rpartition(".")[2]
        if key in stderr or f"`{last}`" in stderr or f".{last}`" in stderr:
            found.append(key)
    return found


def complaints(stderr: str, values: Sequence[str]) -> list[str]:
    """The lines of Codex's ``stderr`` about ``-c`` itself or about a key of ``values``."""
    return [
        line
        for line in stderr.splitlines()
        if "-c/--config" in line or "--config" in line or named(line, values)
    ]
