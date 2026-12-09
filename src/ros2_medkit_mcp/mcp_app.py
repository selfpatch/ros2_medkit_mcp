"""MCP application with tools and resources for ros2_medkit SOVD API.

This module defines the MCP server with all tools and resources,
intended to be reused by both stdio and HTTP transport entrypoints.
"""

import base64
import json
import logging
from pathlib import Path
from typing import Any

from mcp.server import Server
from mcp.types import Resource, TextContent, Tool
from pydantic import ValidationError

from ros2_medkit_mcp.client import SovdClient, SovdClientError
from ros2_medkit_mcp.config import Settings
from ros2_medkit_mcp.models import (
    AcquireLockArgs,
    AllFaultsListArgs,
    AppIdArgs,
    AreaComponentsArgs,
    AreaContainsArgs,
    AreaIdArgs,
    AutomateUpdateArgs,
    BulkDataCategoriesArgs,
    BulkDataDeleteArgs,
    BulkDataDownloadArgs,
    BulkDataDownloadForFaultArgs,
    BulkDataInfoArgs,
    BulkDataItem,
    BulkDataListArgs,
    BulkDataUploadArgs,
    ClearAllFaultsArgs,
    ComponentHostsArgs,
    ComponentIdArgs,
    ControlScriptExecutionArgs,
    CreateCyclicSubArgs,
    CreateExecutionArgs,
    CreateTriggerArgs,
    DataCategoriesArgs,
    DataGroupsArgs,
    DependenciesArgs,
    EntitiesListArgs,
    EntityDataArgs,
    EntityGetArgs,
    EntityTopicDataArgs,
    EnvironmentData,
    ExecuteScriptArgs,
    ExecuteUpdateArgs,
    ExecutionArgs,
    ExtendLockArgs,
    FaultGetArgs,
    FaultItem,
    FaultsListArgs,
    FaultStatusDetail,
    FreezeFrameSnapshot,
    FunctionIdArgs,
    GatewaySnapshot,
    GetConfigurationArgs,
    GetCyclicSubArgs,
    GetLockArgs,
    GetLogConfigurationArgs,
    GetOperationArgs,
    GetScriptArgs,
    GetScriptExecutionArgs,
    GetTriggerArgs,
    GetUpdateArgs,
    GetUpdateStatusArgs,
    ListConfigurationsArgs,
    ListCyclicSubsArgs,
    ListExecutionsArgs,
    ListLocksArgs,
    ListLogsArgs,
    ListOperationsArgs,
    ListScriptsArgs,
    ListTriggersArgs,
    ListUpdatesArgs,
    PrepareUpdateArgs,
    PublishTopicArgs,
    RegisterUpdateArgs,
    RosbagSnapshot,
    SetConfigurationArgs,
    SetLogConfigurationArgs,
    StatusGetArgs,
    StatusSetArgs,
    SubareasArgs,
    SubcomponentsArgs,
    ToolResult,
    UpdateCyclicSubArgs,
    UpdateExecutionArgs,
    UpdateTriggerArgs,
    UploadScriptArgs,
    filter_entities,
)
from ros2_medkit_mcp.plugin import McpPlugin

logger = logging.getLogger(__name__)


def create_mcp_server(name: str = "ros2_medkit_mcp") -> Server:
    """Create and configure the MCP server.

    Args:
        name: Server name for identification.

    Returns:
        Configured MCP Server instance.
    """
    return Server(name)


def format_result(result: ToolResult) -> list[TextContent]:
    """Format a ToolResult as MCP TextContent.

    Args:
        result: The tool result to format.

    Returns:
        List containing a single TextContent with JSON data.
    """
    return [
        TextContent(
            type="text",
            text=json.dumps(result.model_dump(), indent=2, default=str),
        )
    ]


def format_json_response(data: Any) -> list[TextContent]:
    """Format raw data as MCP TextContent.

    Args:
        data: The data to format as JSON.

    Returns:
        List containing a single TextContent with JSON data.
    """
    return [
        TextContent(
            type="text",
            text=json.dumps(data, indent=2, default=str),
        )
    ]


def format_error(error: str) -> list[TextContent]:
    """Format an error message as MCP TextContent.

    Args:
        error: The error message.

    Returns:
        List containing a single TextContent with error JSON.
    """
    return format_result(ToolResult.fail(error))


# ==================== Fault Formatting Helpers ====================


def format_fault_item(item: FaultItem) -> str:
    """Format a single fault item for LLM readability.

    Args:
        item: The fault item to format.

    Returns:
        Formatted string with fault details.
    """
    lines = [f"Fault: {item.code}"]
    if item.fault_name:
        lines[0] += f" - {item.fault_name}"
    if item.severity is not None:
        # The gateway sends a number; name it so the model does not have to
        # guess the scale. Unknown values print as-is.
        labels = {0: "INFO", 1: "WARNING", 2: "ERROR", 3: "CRITICAL"}
        label = labels.get(item.severity) if isinstance(item.severity, int) else None
        lines.append(f"  Severity: {item.severity}" + (f" ({label})" if label else ""))
    if item.status:
        if isinstance(item.status, FaultStatusDetail):
            status_text = item.status.aggregated_status or "unknown"
        else:
            status_text = item.status.value if hasattr(item.status, "value") else str(item.status)
        lines.append(f"  Status: {status_text}")
    if item.is_confirmed is not None:
        lines.append(f"  Confirmed: {item.is_confirmed}")
    if item.is_current is not None:
        lines.append(f"  Current: {item.is_current}")
    if item.counter is not None:
        lines.append(f"  Occurrences: {item.counter}")
    if item.first_occurrence:
        lines.append(f"  First Seen: {item.first_occurrence}")
    if item.last_occurrence:
        lines.append(f"  Last Seen: {item.last_occurrence}")
    return "\n".join(lines)


def format_fault_list(faults: list[dict[str, Any]]) -> list[TextContent]:
    """Format a list of faults for LLM readability.

    Args:
        faults: List of fault dictionaries from the API.

    Returns:
        Formatted TextContent list.
    """
    if not faults:
        return [TextContent(type="text", text="No faults found.")]

    lines = [f"Found {len(faults)} fault(s):\n"]
    for fault_dict in faults:
        try:
            item = FaultItem.model_validate(fault_dict)
            lines.append(format_fault_item(item))
            lines.append("")
        except Exception:
            # Fallback to basic formatting if model validation fails
            # Check both camelCase (raw gateway) and snake_case (generated client)
            code = fault_dict.get("code") or fault_dict.get("fault_code", "unknown")
            name = fault_dict.get("faultName") or fault_dict.get("fault_name", "")
            severity = fault_dict.get("severity", "")
            status = fault_dict.get("status", "")
            lines.append(f"Fault: {code}" + (f" - {name}" if name else ""))
            if severity:
                lines.append(f"  Severity: {severity}")
            if status:
                lines.append(f"  Status: {status}")
            lines.append("")

    return [TextContent(type="text", text="\n".join(lines))]


def format_snapshot(snapshot: FreezeFrameSnapshot | RosbagSnapshot) -> str:
    """Format a snapshot for display.

    Args:
        snapshot: A freeze frame or rosbag snapshot.

    Returns:
        Formatted string describing the snapshot.
    """
    lines = [f"  Snapshot: {snapshot.snapshot_id}"]
    lines.append(f"    Timestamp: {snapshot.timestamp}")
    if snapshot.data_source:
        lines.append(f"    Source: {snapshot.data_source}")

    if isinstance(snapshot, RosbagSnapshot):
        lines.append(f"    Download URI: {snapshot.bulk_data_uri}")
        if snapshot.file_size:
            size_mb = snapshot.file_size / (1024 * 1024)
            lines.append(f"    File Size: {size_mb:.2f} MB")
        lines.append(f"    Available: {snapshot.is_available}")
    elif isinstance(snapshot, FreezeFrameSnapshot) and snapshot.data:
        lines.append(f"    Data: {json.dumps(snapshot.data, indent=6, default=str)}")

    return "\n".join(lines)


def format_gateway_snapshot(snapshot: GatewaySnapshot) -> str:
    """Format one environment_data.snapshots entry for display.

    Args:
        snapshot: A freeze frame or rosbag entry as the gateway sends it.

    Returns:
        Formatted string describing the snapshot.
    """
    lines = [f"  Snapshot: {snapshot.name or snapshot.type}"]
    if snapshot.captured_at:
        lines.append(f"    Captured At: {snapshot.captured_at}")

    if snapshot.type == "rosbag":
        # The URI carries the recording id, which is what distinguishes one
        # occurrence's black box from another's. A rosbag entry without one is not
        # something a client can fetch, so say that rather than print "None".
        if snapshot.bulk_data_uri:
            lines.append(f"    Download URI: {snapshot.bulk_data_uri}")
        else:
            lines.append("    Download URI: unavailable")
        # `is not None`, not truthiness: a zero-byte recording is a real answer and
        # hiding its size reads as "the gateway did not report one".
        if snapshot.size_bytes is not None:
            lines.append(f"    File Size: {snapshot.size_bytes / (1024 * 1024):.2f} MB")
        if snapshot.duration_sec is not None:
            lines.append(f"    Duration: {snapshot.duration_sec:.2f}s")
        if snapshot.format:
            lines.append(f"    Format: {snapshot.format}")
    elif snapshot.data is not None:
        # JSON, not Python repr: the payload is often a whole message body
        # (Twist, Odometry), and True/None/'single quotes' would teach the
        # model a format nothing else speaks.
        lines.append(f"    Data: {json.dumps(snapshot.data, default=str)}")

    return "\n".join(lines)


def format_environment_data(env_data: EnvironmentData) -> str:
    """Format environment data for LLM readability.

    Args:
        env_data: Environment data with snapshots.

    Returns:
        Formatted string describing the environment data.
    """
    lines = ["\nEnvironment Data:"]

    records = env_data.extended_data_records
    if records and (records.first_occurrence or records.last_occurrence):
        if records.first_occurrence:
            lines.append(f"  First Occurrence: {records.first_occurrence}")
        if records.last_occurrence:
            lines.append(f"  Last Occurrence: {records.last_occurrence}")

    # Read from environment_data.snapshots, which is where the gateway actually
    # puts them, discriminated by `type`. The freezeFrameSnapshots /
    # rosbagSnapshots containers under extended_data_records are never populated,
    # so everything below used to render nothing at all.
    freeze_frames = [s for s in env_data.snapshots if s.type == "freeze_frame"]
    recordings = [s for s in env_data.snapshots if s.type == "rosbag"]

    if freeze_frames:
        lines.append(f"  Freeze Frame Snapshots ({len(freeze_frames)}):")
        for snap in freeze_frames:
            lines.append(format_gateway_snapshot(snap))

    if recordings:
        # Plural on purpose: since ros2_medkit#620 a fault keeps one black box
        # per occurrence, and each is downloaded by its own URI.
        lines.append(f"  Rosbag Recordings ({len(recordings)}):")
        for snap in recordings:
            lines.append(format_gateway_snapshot(snap))

    return "\n".join(lines)


def format_fault_response(fault_data: dict[str, Any]) -> list[TextContent]:
    """Format a fault response with environment data for LLM readability.

    Args:
        fault_data: Fault response dictionary from the API.

    Returns:
        Formatted TextContent list.
    """
    lines = []

    # Parse the fault item
    item_data = fault_data.get("item", fault_data)
    try:
        item = FaultItem.model_validate(item_data)
        lines.append(format_fault_item(item))
    except Exception:
        # Fallback - check both camelCase (raw gateway) and snake_case (generated client)
        code = item_data.get("code") or item_data.get("fault_code", "unknown")
        lines.append(f"Fault: {code}")

    # Parse environment data if present
    env_data_dict = fault_data.get("environmentData") or fault_data.get("environment_data")
    if env_data_dict:
        try:
            env_data = EnvironmentData.model_validate(env_data_dict)
            lines.append(format_environment_data(env_data))
        except Exception:
            # Fallback: just show raw JSON for environment data
            lines.append(f"\nEnvironment Data: {json.dumps(env_data_dict, indent=2, default=str)}")

    # Include x-medkit extensions if present
    x_medkit = fault_data.get("x-medkit") or item_data.get("x-medkit")
    if x_medkit:
        lines.append(f"\nROS 2 MedKit Extensions: {json.dumps(x_medkit, indent=2, default=str)}")

    return [TextContent(type="text", text="\n".join(lines))]


# ==================== Bulk Data Formatting ====================


def format_bulkdata_categories(categories: list[str], entity_id: str) -> list[TextContent]:
    """Format bulk-data categories for LLM readability.

    Args:
        categories: List of category names.
        entity_id: Entity identifier for context.

    Returns:
        Formatted TextContent list.
    """
    if not categories:
        return [TextContent(type="text", text=f"No bulk-data categories available for {entity_id}")]

    lines = [f"Bulk-data categories for {entity_id}:"]
    for cat in categories:
        lines.append(f"  - {cat}")

    return [TextContent(type="text", text="\n".join(lines))]


def format_bulkdata_list(
    items: list[dict[str, Any]], entity_id: str, category: str
) -> list[TextContent]:
    """Format bulk-data items list for LLM readability.

    Args:
        items: List of bulk-data item dictionaries.
        entity_id: Entity identifier for context.
        category: Category name.

    Returns:
        Formatted TextContent list.
    """
    if not items:
        return [TextContent(type="text", text=f"No {category} available for {entity_id}")]

    lines = [f"Bulk-data items in {entity_id}/{category} ({len(items)} total):"]

    for item_dict in items:
        try:
            item = BulkDataItem.model_validate(item_dict)
            name = item.name or item.id

            size_str = ""
            if item.size:
                size_mb = item.size / (1024 * 1024)
                size_str = f", {size_mb:.2f} MB"

            date_str = ""
            if item.creation_date:
                # Just show the date portion
                date_str = f", created {item.creation_date[:10]}"

            lines.append(f"  [{item.id}] {name} ({item.mimetype}{size_str}{date_str})")
        except Exception:
            # Fallback formatting
            item_id = item_dict.get("id", "unknown")
            name = item_dict.get("name", item_id)
            lines.append(f"  [{item_id}] {name}")

    return [TextContent(type="text", text="\n".join(lines))]


def format_bulkdata_info(info: dict[str, Any]) -> list[TextContent]:
    """Format bulk-data info for LLM readability.

    Args:
        info: Dictionary with content_type, content_length, filename, uri.

    Returns:
        Formatted TextContent list.
    """
    lines = [f"Bulk-data info for: {info.get('uri', 'unknown')}"]

    if info.get("filename"):
        lines.append(f"  Filename: {info['filename']}")

    lines.append(f"  Content-Type: {info.get('content_type', 'unknown')}")

    if info.get("content_length"):
        size_bytes = int(info["content_length"])
        size_mb = size_bytes / (1024 * 1024)
        lines.append(f"  Size: {size_mb:.2f} MB ({size_bytes} bytes)")

    return [TextContent(type="text", text="\n".join(lines))]


def save_bulk_data_file(
    content: bytes, filename: str | None, bulk_data_uri: str, output_dir: str
) -> list[TextContent]:
    """Save bulk-data content to a file.

    Args:
        content: File content bytes.
        filename: Filename from Content-Disposition header.
        bulk_data_uri: Original URI for fallback filename.
        output_dir: Output directory path.

    Returns:
        Formatted TextContent list with download result.
    """
    output_path = Path(output_dir).resolve()
    output_path.mkdir(parents=True, exist_ok=True)

    # Generate filename if not provided
    if not filename:
        # Extract from URI (last path component)
        uri_parts = bulk_data_uri.strip("/").split("/")
        filename = uri_parts[-1] if uri_parts else "download"
        # Add extension if missing
        if "." not in filename:
            filename += ".mcap"

    # Sanitize filename to prevent path traversal
    safe_filename = Path(filename).name
    if not safe_filename:
        safe_filename = "download.mcap"

    file_path = (output_path / safe_filename).resolve()
    # Ensure the resolved path is still within output_dir
    if not str(file_path).startswith(str(output_path)):
        raise ValueError(f"Path traversal detected in filename: {filename}")

    file_path.write_bytes(content)

    size_mb = len(content) / (1024 * 1024)
    lines = [
        "Downloaded successfully!",
        f"  File: {file_path}",
        f"  Size: {size_mb:.2f} MB ({len(content)} bytes)",
    ]

    return [TextContent(type="text", text="\n".join(lines))]


async def download_rosbags_for_fault(
    client: SovdClient,
    entity_id: str,
    fault_code: str,
    entity_type: str,
    output_dir: str,
) -> list[TextContent]:
    """Download all rosbag snapshots for a fault.

    Args:
        client: SOVD client instance.
        entity_id: Entity identifier.
        fault_code: Fault code.
        entity_type: Entity type.
        output_dir: Output directory path.

    Returns:
        Formatted TextContent list with download results.
    """
    # Get fault with environment data
    fault_data = await client.get_fault(entity_id, fault_code, entity_type)

    # Extract environment data
    env_data = fault_data.get("environmentData") or fault_data.get("environment_data")
    if not env_data:
        return [
            TextContent(
                type="text",
                text=f"No environment data found for fault {fault_code}",
            )
        ]

    # Snapshots live in environment_data.snapshots, discriminated by `type`.
    # The rosbagSnapshots / freezeFrameSnapshots containers under
    # extended_data_records are never populated by the gateway, so reading them
    # made this tool answer "no rosbag snapshots" for every fault that had them.
    snapshots = env_data.get("snapshots") or []
    rosbag_snapshots = [s for s in snapshots if s.get("type") == "rosbag"]
    if not rosbag_snapshots:
        freeze_frames = [s for s in snapshots if s.get("type") == "freeze_frame"]
        if freeze_frames:
            return [
                TextContent(
                    type="text",
                    text=f"Fault {fault_code} has only freeze frame snapshots "
                    f"({len(freeze_frames)} total), no rosbag recordings to download.",
                )
            ]
        return [
            TextContent(
                type="text",
                text=f"No rosbag snapshots found for fault {fault_code}",
            )
        ]

    output_path = Path(output_dir).resolve()
    output_path.mkdir(parents=True, exist_ok=True)

    downloaded: list[str] = []
    errors: list[str] = []

    for snap in rosbag_snapshots:
        # The recording's own name. There is no snapshotId on the wire, and a
        # fault can hold several recordings, so falling back to the fault code
        # would give every one of them the same identity in the report below.
        snap_id = snap.get("name") or "unknown"
        bulk_uri = snap.get("bulkDataUri") or snap.get("bulk_data_uri")

        if not bulk_uri:
            errors.append(f"  - {snap_id}: No bulk_data_uri")
            continue

        try:
            content, filename = await client.download_bulk_data(bulk_uri)

            if not filename:
                filename = f"{snap_id}.mcap"

            # Sanitize filename to prevent path traversal
            safe_filename = Path(filename).name or f"{snap_id}.mcap"
            file_path = (output_path / safe_filename).resolve()
            if not str(file_path).startswith(str(output_path)):
                errors.append(f"  - {snap_id}: Path traversal detected in filename")
                continue

            file_path.write_bytes(content)

            size_mb = len(content) / (1024 * 1024)
            downloaded.append(f"  - {filename} ({size_mb:.2f} MB)")

        except Exception as e:
            errors.append(f"  - {snap_id}: {e!s}")

    lines = [f"Downloaded rosbags for fault {fault_code}:"]

    if downloaded:
        lines.append(f"\nSuccessfully downloaded ({len(downloaded)}):")
        lines.extend(downloaded)

    if errors:
        lines.append(f"\nErrors ({len(errors)}):")
        lines.extend(errors)

    lines.append(f"\nOutput directory: {output_path}")

    return [TextContent(type="text", text="\n".join(lines))]


# Map legacy sovd_* names and dotted names to canonical ros2_medkit_* names.
# Old sovd_* keys are kept for backwards compatibility.
TOOL_ALIASES: dict[str, str] = {
    # Canonical identity entries
    "ros2_medkit_version": "ros2_medkit_version",
    "ros2_medkit_health": "ros2_medkit_health",
    "ros2_medkit_entities_list": "ros2_medkit_entities_list",
    "ros2_medkit_areas_list": "ros2_medkit_areas_list",
    "ros2_medkit_area_get": "ros2_medkit_area_get",
    "ros2_medkit_components_list": "ros2_medkit_components_list",
    "ros2_medkit_component_get": "ros2_medkit_component_get",
    "ros2_medkit_entities_get": "ros2_medkit_entities_get",
    "ros2_medkit_faults_list": "ros2_medkit_faults_list",
    "ros2_medkit_faults_get": "ros2_medkit_faults_get",
    "ros2_medkit_faults_clear": "ros2_medkit_faults_clear",
    "ros2_medkit_apps_list": "ros2_medkit_apps_list",
    "ros2_medkit_apps_get": "ros2_medkit_apps_get",
    "ros2_medkit_apps_dependencies": "ros2_medkit_apps_dependencies",
    "ros2_medkit_functions_list": "ros2_medkit_functions_list",
    "ros2_medkit_functions_get": "ros2_medkit_functions_get",
    "ros2_medkit_functions_hosts": "ros2_medkit_functions_hosts",
    "ros2_medkit_area_components": "ros2_medkit_area_components",
    "ros2_medkit_area_subareas": "ros2_medkit_area_subareas",
    "ros2_medkit_area_contains": "ros2_medkit_area_contains",
    "ros2_medkit_component_subcomponents": "ros2_medkit_component_subcomponents",
    "ros2_medkit_component_hosts": "ros2_medkit_component_hosts",
    "ros2_medkit_component_dependencies": "ros2_medkit_component_dependencies",
    "ros2_medkit_entity_data": "ros2_medkit_entity_data",
    "ros2_medkit_entity_topic_data": "ros2_medkit_entity_topic_data",
    "ros2_medkit_publish_topic": "ros2_medkit_publish_topic",
    "ros2_medkit_list_operations": "ros2_medkit_list_operations",
    "ros2_medkit_get_operation": "ros2_medkit_get_operation",
    "ros2_medkit_create_execution": "ros2_medkit_create_execution",
    "ros2_medkit_list_executions": "ros2_medkit_list_executions",
    "ros2_medkit_get_execution": "ros2_medkit_get_execution",
    "ros2_medkit_update_execution": "ros2_medkit_update_execution",
    "ros2_medkit_cancel_execution": "ros2_medkit_cancel_execution",
    "ros2_medkit_list_configurations": "ros2_medkit_list_configurations",
    "ros2_medkit_get_configuration": "ros2_medkit_get_configuration",
    "ros2_medkit_set_configuration": "ros2_medkit_set_configuration",
    "ros2_medkit_delete_configuration": "ros2_medkit_delete_configuration",
    "ros2_medkit_delete_all_configurations": "ros2_medkit_delete_all_configurations",
    "ros2_medkit_all_faults_list": "ros2_medkit_all_faults_list",
    "ros2_medkit_clear_all_faults": "ros2_medkit_clear_all_faults",
    "ros2_medkit_data_categories": "ros2_medkit_data_categories",
    "ros2_medkit_data_groups": "ros2_medkit_data_groups",
    "ros2_medkit_bulkdata_categories": "ros2_medkit_bulkdata_categories",
    "ros2_medkit_bulkdata_list": "ros2_medkit_bulkdata_list",
    "ros2_medkit_bulkdata_info": "ros2_medkit_bulkdata_info",
    "ros2_medkit_bulkdata_download": "ros2_medkit_bulkdata_download",
    "ros2_medkit_bulkdata_download_for_fault": "ros2_medkit_bulkdata_download_for_fault",
    "ros2_medkit_bulkdata_upload": "ros2_medkit_bulkdata_upload",
    "ros2_medkit_bulkdata_delete": "ros2_medkit_bulkdata_delete",
    "ros2_medkit_list_logs": "ros2_medkit_list_logs",
    "ros2_medkit_get_log_configuration": "ros2_medkit_get_log_configuration",
    "ros2_medkit_set_log_configuration": "ros2_medkit_set_log_configuration",
    "ros2_medkit_list_triggers": "ros2_medkit_list_triggers",
    "ros2_medkit_get_trigger": "ros2_medkit_get_trigger",
    "ros2_medkit_create_trigger": "ros2_medkit_create_trigger",
    "ros2_medkit_update_trigger": "ros2_medkit_update_trigger",
    "ros2_medkit_delete_trigger": "ros2_medkit_delete_trigger",
    "ros2_medkit_list_scripts": "ros2_medkit_list_scripts",
    "ros2_medkit_get_script": "ros2_medkit_get_script",
    "ros2_medkit_upload_script": "ros2_medkit_upload_script",
    "ros2_medkit_execute_script": "ros2_medkit_execute_script",
    "ros2_medkit_get_script_execution": "ros2_medkit_get_script_execution",
    "ros2_medkit_control_script_execution": "ros2_medkit_control_script_execution",
    "ros2_medkit_delete_script": "ros2_medkit_delete_script",
    "ros2_medkit_acquire_lock": "ros2_medkit_acquire_lock",
    "ros2_medkit_list_locks": "ros2_medkit_list_locks",
    "ros2_medkit_get_lock": "ros2_medkit_get_lock",
    "ros2_medkit_extend_lock": "ros2_medkit_extend_lock",
    "ros2_medkit_release_lock": "ros2_medkit_release_lock",
    "ros2_medkit_create_cyclic_sub": "ros2_medkit_create_cyclic_sub",
    "ros2_medkit_list_cyclic_subs": "ros2_medkit_list_cyclic_subs",
    "ros2_medkit_get_cyclic_sub": "ros2_medkit_get_cyclic_sub",
    "ros2_medkit_update_cyclic_sub": "ros2_medkit_update_cyclic_sub",
    "ros2_medkit_delete_cyclic_sub": "ros2_medkit_delete_cyclic_sub",
    "ros2_medkit_list_updates": "ros2_medkit_list_updates",
    "ros2_medkit_register_update": "ros2_medkit_register_update",
    "ros2_medkit_get_update": "ros2_medkit_get_update",
    "ros2_medkit_get_update_status": "ros2_medkit_get_update_status",
    "ros2_medkit_prepare_update": "ros2_medkit_prepare_update",
    "ros2_medkit_execute_update": "ros2_medkit_execute_update",
    "ros2_medkit_automate_update": "ros2_medkit_automate_update",
    "ros2_medkit_delete_update": "ros2_medkit_delete_update",
    "ros2_medkit_status_get": "ros2_medkit_status_get",
    "ros2_medkit_status_set": "ros2_medkit_status_set",
    # Legacy sovd_* aliases (backwards compatibility)
    "sovd_version": "ros2_medkit_version",
    "sovd_health": "ros2_medkit_health",
    "sovd_entities_list": "ros2_medkit_entities_list",
    "sovd_areas_list": "ros2_medkit_areas_list",
    "sovd_area_get": "ros2_medkit_area_get",
    "sovd_components_list": "ros2_medkit_components_list",
    "sovd_component_get": "ros2_medkit_component_get",
    "sovd_entities_get": "ros2_medkit_entities_get",
    "sovd_faults_list": "ros2_medkit_faults_list",
    "sovd_faults_get": "ros2_medkit_faults_get",
    "sovd_faults_clear": "ros2_medkit_faults_clear",
    "sovd_apps_list": "ros2_medkit_apps_list",
    "sovd_apps_get": "ros2_medkit_apps_get",
    "sovd_apps_dependencies": "ros2_medkit_apps_dependencies",
    "sovd_functions_list": "ros2_medkit_functions_list",
    "sovd_functions_get": "ros2_medkit_functions_get",
    "sovd_functions_hosts": "ros2_medkit_functions_hosts",
    "sovd_area_components": "ros2_medkit_area_components",
    "sovd_area_subareas": "ros2_medkit_area_subareas",
    "sovd_area_contains": "ros2_medkit_area_contains",
    "sovd_component_subcomponents": "ros2_medkit_component_subcomponents",
    "sovd_component_hosts": "ros2_medkit_component_hosts",
    "sovd_component_dependencies": "ros2_medkit_component_dependencies",
    "sovd_entity_data": "ros2_medkit_entity_data",
    "sovd_entity_topic_data": "ros2_medkit_entity_topic_data",
    "sovd_publish_topic": "ros2_medkit_publish_topic",
    "sovd_list_operations": "ros2_medkit_list_operations",
    "sovd_get_operation": "ros2_medkit_get_operation",
    "sovd_create_execution": "ros2_medkit_create_execution",
    "sovd_list_executions": "ros2_medkit_list_executions",
    "sovd_get_execution": "ros2_medkit_get_execution",
    "sovd_update_execution": "ros2_medkit_update_execution",
    "sovd_cancel_execution": "ros2_medkit_cancel_execution",
    "sovd_list_configurations": "ros2_medkit_list_configurations",
    "sovd_get_configuration": "ros2_medkit_get_configuration",
    "sovd_set_configuration": "ros2_medkit_set_configuration",
    "sovd_delete_configuration": "ros2_medkit_delete_configuration",
    "sovd_delete_all_configurations": "ros2_medkit_delete_all_configurations",
    "sovd_all_faults_list": "ros2_medkit_all_faults_list",
    "sovd_clear_all_faults": "ros2_medkit_clear_all_faults",
    "sovd_data_categories": "ros2_medkit_data_categories",
    "sovd_data_groups": "ros2_medkit_data_groups",
    "sovd_bulkdata_categories": "ros2_medkit_bulkdata_categories",
    "sovd_bulkdata_list": "ros2_medkit_bulkdata_list",
    "sovd_bulkdata_info": "ros2_medkit_bulkdata_info",
    "sovd_bulkdata_download": "ros2_medkit_bulkdata_download",
    "sovd_bulkdata_download_for_fault": "ros2_medkit_bulkdata_download_for_fault",
    "sovd_bulkdata_upload": "ros2_medkit_bulkdata_upload",
    "sovd_bulkdata_delete": "ros2_medkit_bulkdata_delete",
    "sovd_list_logs": "ros2_medkit_list_logs",
    "sovd_get_log_configuration": "ros2_medkit_get_log_configuration",
    "sovd_set_log_configuration": "ros2_medkit_set_log_configuration",
    "sovd_list_triggers": "ros2_medkit_list_triggers",
    "sovd_get_trigger": "ros2_medkit_get_trigger",
    "sovd_create_trigger": "ros2_medkit_create_trigger",
    "sovd_update_trigger": "ros2_medkit_update_trigger",
    "sovd_delete_trigger": "ros2_medkit_delete_trigger",
    "sovd_list_scripts": "ros2_medkit_list_scripts",
    "sovd_get_script": "ros2_medkit_get_script",
    "sovd_upload_script": "ros2_medkit_upload_script",
    "sovd_execute_script": "ros2_medkit_execute_script",
    "sovd_get_script_execution": "ros2_medkit_get_script_execution",
    "sovd_control_script_execution": "ros2_medkit_control_script_execution",
    "sovd_delete_script": "ros2_medkit_delete_script",
    "sovd_acquire_lock": "ros2_medkit_acquire_lock",
    "sovd_list_locks": "ros2_medkit_list_locks",
    "sovd_get_lock": "ros2_medkit_get_lock",
    "sovd_extend_lock": "ros2_medkit_extend_lock",
    "sovd_release_lock": "ros2_medkit_release_lock",
    "sovd_create_cyclic_sub": "ros2_medkit_create_cyclic_sub",
    "sovd_list_cyclic_subs": "ros2_medkit_list_cyclic_subs",
    "sovd_get_cyclic_sub": "ros2_medkit_get_cyclic_sub",
    "sovd_update_cyclic_sub": "ros2_medkit_update_cyclic_sub",
    "sovd_delete_cyclic_sub": "ros2_medkit_delete_cyclic_sub",
    "sovd_list_updates": "ros2_medkit_list_updates",
    "sovd_register_update": "ros2_medkit_register_update",
    "sovd_get_update": "ros2_medkit_get_update",
    "sovd_get_update_status": "ros2_medkit_get_update_status",
    "sovd_prepare_update": "ros2_medkit_prepare_update",
    "sovd_execute_update": "ros2_medkit_execute_update",
    "sovd_automate_update": "ros2_medkit_automate_update",
    "sovd_delete_update": "ros2_medkit_delete_update",
    "sovd_status_get": "ros2_medkit_status_get",
    "sovd_status_set": "ros2_medkit_status_set",
    # Dot-notation aliases (legacy)
    "sovd.version": "ros2_medkit_version",
    "sovd.entities.list": "ros2_medkit_entities_list",
    "sovd.entities.get": "ros2_medkit_entities_get",
    "sovd.faults.list": "ros2_medkit_faults_list",
}


def register_tools(
    server: Server, client: SovdClient, plugins: list[McpPlugin] | None = None
) -> None:
    """Register all MCP tools on the server.

    Args:
        server: The MCP server to register tools on.
        client: The SOVD client for making API calls.
        plugins: Optional list of plugins providing additional tools.
    """
    # Tool name → plugin mapping, built during list_tools and used for dispatch
    plugin_tool_map: dict[str, McpPlugin] = {}

    @server.list_tools()
    async def list_tools() -> list[Tool]:
        """List available tools."""
        tools = [
            # ==================== Discovery ====================
            Tool(
                name="ros2_medkit_version",
                description="Get the SOVD API version information from ros2_medkit gateway. Use this to verify the gateway is running.",
                inputSchema={
                    "type": "object",
                    "properties": {},
                    "required": [],
                },
            ),
            Tool(
                name="ros2_medkit_health",
                description="Get health status of the SOVD gateway. Returns service status.",
                inputSchema={
                    "type": "object",
                    "properties": {},
                    "required": [],
                },
            ),
            Tool(
                name="ros2_medkit_entities_list",
                description="List all SOVD entities (areas and components combined) with optional substring filtering. This is the primary discovery tool - use it first to explore what's available in the system before querying specific components.",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "filter": {
                            "type": "string",
                            "description": "Optional substring filter for entity id or name",
                        },
                    },
                    "required": [],
                },
            ),
            Tool(
                name="ros2_medkit_areas_list",
                description="List all SOVD areas (ROS 2 namespaces). Areas are top-level groupings like 'perception', 'control', 'diagnostics'. Use this to discover available areas before listing their components with ros2_medkit_area_components.",
                inputSchema={
                    "type": "object",
                    "properties": {},
                    "required": [],
                },
            ),
            Tool(
                name="ros2_medkit_area_get",
                description="Get detailed information about a specific area including its capabilities.",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "area_id": {
                            "type": "string",
                            "description": "The area identifier",
                        },
                    },
                    "required": ["area_id"],
                },
            ),
            Tool(
                name="ros2_medkit_components_list",
                description="List all SOVD components (ROS 2 nodes) across all areas. Returns component IDs that can be used with other tools like ros2_medkit_faults_list, ros2_medkit_entity_data, etc.",
                inputSchema={
                    "type": "object",
                    "properties": {},
                    "required": [],
                },
            ),
            Tool(
                name="ros2_medkit_component_get",
                description="Get detailed information about a specific component including its capabilities.",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "component_id": {
                            "type": "string",
                            "description": "The component identifier",
                        },
                    },
                    "required": ["component_id"],
                },
            ),
            Tool(
                name="ros2_medkit_entities_get",
                description="Get detailed information about a specific SOVD entity by its identifier, including live data if available. Use ros2_medkit_entities_list or ros2_medkit_components_list first to discover valid entity IDs.",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "entity_id": {
                            "type": "string",
                            "description": "The entity identifier to retrieve",
                        },
                    },
                    "required": ["entity_id"],
                },
            ),
            # ==================== Faults ====================
            Tool(
                name="ros2_medkit_faults_list",
                description="List all faults for a specific entity. IMPORTANT: First use ros2_medkit_components_list or ros2_medkit_area_components to discover valid entity IDs.",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "entity_id": {
                            "type": "string",
                            "description": "The entity identifier (use ros2_medkit_entities_list to discover valid IDs)",
                        },
                        "entity_type": {
                            "type": "string",
                            "enum": ["components", "apps", "areas", "functions"],
                            "description": "Entity type",
                            "default": "components",
                        },
                        "status": {
                            "type": "string",
                            "enum": ["pending", "confirmed", "cleared", "healed", "all"],
                            "description": "Filter by fault status",
                        },
                    },
                    "required": ["entity_id"],
                },
            ),
            Tool(
                name="ros2_medkit_faults_get",
                description="Get a specific fault by its code from an entity. First use ros2_medkit_faults_list to discover available faults.",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "entity_id": {
                            "type": "string",
                            "description": "The entity identifier",
                        },
                        "fault_id": {
                            "type": "string",
                            "description": "The fault identifier (fault code)",
                        },
                        "entity_type": {
                            "type": "string",
                            "enum": ["components", "apps", "areas", "functions"],
                            "description": "Entity type",
                            "default": "components",
                        },
                    },
                    "required": ["entity_id", "fault_id"],
                },
            ),
            Tool(
                name="ros2_medkit_faults_clear",
                description="Clear (acknowledge/dismiss) a fault from an entity. Use ros2_medkit_faults_list first to see active faults.",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "entity_id": {
                            "type": "string",
                            "description": "The entity identifier",
                        },
                        "fault_id": {
                            "type": "string",
                            "description": "The fault identifier to clear",
                        },
                        "entity_type": {
                            "type": "string",
                            "enum": ["components", "apps", "areas", "functions"],
                            "description": "Entity type",
                            "default": "components",
                        },
                    },
                    "required": ["entity_id", "fault_id"],
                },
            ),
            Tool(
                name="ros2_medkit_all_faults_list",
                description="List all faults across the entire system. Returns faults from all components.",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "status": {
                            "type": "string",
                            "enum": ["pending", "confirmed", "cleared", "healed", "all"],
                            "description": "Filter by fault status",
                        },
                        "include_muted": {
                            "type": "boolean",
                            "description": "Include muted faults in the response",
                            "default": False,
                        },
                        "include_clusters": {
                            "type": "boolean",
                            "description": "Include fault clusters in the response",
                            "default": False,
                        },
                    },
                    "required": [],
                },
            ),
            Tool(
                name="ros2_medkit_clear_all_faults",
                description="Clear all faults for a specific entity. WARNING: This clears ALL active faults for the entity.",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "entity_id": {
                            "type": "string",
                            "description": "The entity identifier",
                        },
                        "entity_type": {
                            "type": "string",
                            "enum": ["components", "apps", "areas", "functions"],
                            "description": "Entity type",
                            "default": "components",
                        },
                    },
                    "required": ["entity_id"],
                },
            ),
            Tool(
                name="ros2_medkit_area_components",
                description="List all components within a specific area. Use ros2_medkit_areas_list first to discover valid area IDs (e.g., 'perception', 'control', 'diagnostics').",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "area_id": {
                            "type": "string",
                            "description": "The area identifier (use ros2_medkit_areas_list to discover valid IDs)",
                        },
                    },
                    "required": ["area_id"],
                },
            ),
            Tool(
                name="ros2_medkit_area_subareas",
                description="List sub-areas within an area. Use this to explore area hierarchy.",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "area_id": {
                            "type": "string",
                            "description": "The area identifier",
                        },
                    },
                    "required": ["area_id"],
                },
            ),
            Tool(
                name="ros2_medkit_area_contains",
                description="List all entities contained in an area (components, apps, etc.).",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "area_id": {
                            "type": "string",
                            "description": "The area identifier",
                        },
                    },
                    "required": ["area_id"],
                },
            ),
            # ==================== Apps ====================
            Tool(
                name="ros2_medkit_apps_list",
                description="List all SOVD apps (ROS 2 nodes). Apps are individual ROS 2 nodes that can have operations, data, configurations, and faults.",
                inputSchema={
                    "type": "object",
                    "properties": {},
                    "required": [],
                },
            ),
            Tool(
                name="ros2_medkit_apps_get",
                description="Get detailed information about a specific app by its identifier.",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "app_id": {
                            "type": "string",
                            "description": "The app identifier",
                        },
                    },
                    "required": ["app_id"],
                },
            ),
            Tool(
                name="ros2_medkit_apps_dependencies",
                description="List dependencies for an app (other apps/components it depends on).",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "app_id": {
                            "type": "string",
                            "description": "The app identifier",
                        },
                    },
                    "required": ["app_id"],
                },
            ),
            # ==================== Functions ====================
            Tool(
                name="ros2_medkit_functions_list",
                description="List all SOVD functions. Functions are capability groupings that may be hosted by multiple apps.",
                inputSchema={
                    "type": "object",
                    "properties": {},
                    "required": [],
                },
            ),
            Tool(
                name="ros2_medkit_functions_get",
                description="Get detailed information about a specific function.",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "function_id": {
                            "type": "string",
                            "description": "The function identifier",
                        },
                    },
                    "required": ["function_id"],
                },
            ),
            Tool(
                name="ros2_medkit_functions_hosts",
                description="List apps that host a specific function.",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "function_id": {
                            "type": "string",
                            "description": "The function identifier",
                        },
                    },
                    "required": ["function_id"],
                },
            ),
            # ==================== Component Relationships ====================
            Tool(
                name="ros2_medkit_component_subcomponents",
                description="List subcomponents of a component.",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "component_id": {
                            "type": "string",
                            "description": "The component identifier",
                        },
                    },
                    "required": ["component_id"],
                },
            ),
            Tool(
                name="ros2_medkit_component_hosts",
                description="List apps hosted by a component.",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "component_id": {
                            "type": "string",
                            "description": "The component identifier",
                        },
                    },
                    "required": ["component_id"],
                },
            ),
            Tool(
                name="ros2_medkit_component_dependencies",
                description="List dependencies of a component.",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "component_id": {
                            "type": "string",
                            "description": "The component identifier",
                        },
                    },
                    "required": ["component_id"],
                },
            ),
            # ==================== Entity Data ====================
            Tool(
                name="ros2_medkit_entity_data",
                description="Read all topic data from an entity (returns all topics with their current values). Works with components, apps, areas, and functions.",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "entity_id": {
                            "type": "string",
                            "description": "The entity identifier",
                        },
                        "entity_type": {
                            "type": "string",
                            "enum": ["components", "apps", "areas", "functions"],
                            "description": "Entity type",
                            "default": "components",
                        },
                    },
                    "required": ["entity_id"],
                },
            ),
            Tool(
                name="ros2_medkit_entity_topic_data",
                description="Read data from a specific topic within an entity. Use ros2_medkit_entity_data first to discover available topics.",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "entity_id": {
                            "type": "string",
                            "description": "The entity identifier",
                        },
                        "topic_name": {
                            "type": "string",
                            "description": "The topic name (use ros2_medkit_entity_data to discover available topics)",
                        },
                        "entity_type": {
                            "type": "string",
                            "enum": ["components", "apps", "areas", "functions"],
                            "description": "Entity type",
                            "default": "components",
                        },
                    },
                    "required": ["entity_id", "topic_name"],
                },
            ),
            Tool(
                name="ros2_medkit_publish_topic",
                description="Publish data to an entity's topic. Use ros2_medkit_entity_data first to verify the topic exists and check its message format.",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "entity_id": {
                            "type": "string",
                            "description": "The entity identifier",
                        },
                        "topic_name": {
                            "type": "string",
                            "description": "The topic name to publish to",
                        },
                        "data": {
                            "type": "object",
                            "description": "The message data to publish as JSON object",
                        },
                        "entity_type": {
                            "type": "string",
                            "enum": ["components", "apps", "areas", "functions"],
                            "description": "Entity type",
                            "default": "components",
                        },
                    },
                    "required": ["entity_id", "topic_name", "data"],
                },
            ),
            # ==================== Operations (Services & Actions) ====================
            Tool(
                name="ros2_medkit_list_operations",
                description="List all operations (ROS 2 services and actions) available for an entity. Works with components, apps, areas, and functions.",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "entity_id": {
                            "type": "string",
                            "description": "The entity identifier",
                        },
                        "entity_type": {
                            "type": "string",
                            "enum": ["components", "apps", "areas", "functions"],
                            "description": "Entity type",
                            "default": "components",
                        },
                    },
                    "required": ["entity_id"],
                },
            ),
            Tool(
                name="ros2_medkit_get_operation",
                description="Get details of a specific operation including its schema and capabilities.",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "entity_id": {
                            "type": "string",
                            "description": "The entity identifier",
                        },
                        "operation_name": {
                            "type": "string",
                            "description": "The operation name",
                        },
                        "entity_type": {
                            "type": "string",
                            "enum": ["components", "apps", "areas", "functions"],
                            "description": "Entity type",
                            "default": "components",
                        },
                    },
                    "required": ["entity_id", "operation_name"],
                },
            ),
            Tool(
                name="ros2_medkit_create_execution",
                description="Start an execution for an operation (service call or action goal). For services, returns result directly. For actions, returns execution_id to track progress.",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "entity_id": {
                            "type": "string",
                            "description": "The entity identifier",
                        },
                        "operation_name": {
                            "type": "string",
                            "description": "The operation name (service or action)",
                        },
                        "request_data": {
                            "type": "object",
                            "description": "Optional request data (goal for actions, request for services)",
                        },
                        "entity_type": {
                            "type": "string",
                            "enum": ["components", "apps", "areas", "functions"],
                            "description": "Entity type",
                            "default": "components",
                        },
                    },
                    "required": ["entity_id", "operation_name"],
                },
            ),
            Tool(
                name="ros2_medkit_list_executions",
                description="List all executions for an operation. Use to see execution history and find execution IDs.",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "entity_id": {
                            "type": "string",
                            "description": "The entity identifier",
                        },
                        "operation_name": {
                            "type": "string",
                            "description": "The operation name",
                        },
                        "entity_type": {
                            "type": "string",
                            "enum": ["components", "apps", "areas", "functions"],
                            "description": "Entity type",
                            "default": "components",
                        },
                    },
                    "required": ["entity_id", "operation_name"],
                },
            ),
            Tool(
                name="ros2_medkit_get_execution",
                description="Get execution status and feedback for a specific execution. Use after ros2_medkit_create_execution to track action progress.",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "entity_id": {
                            "type": "string",
                            "description": "The entity identifier",
                        },
                        "operation_name": {
                            "type": "string",
                            "description": "The operation name",
                        },
                        "execution_id": {
                            "type": "string",
                            "description": "The execution identifier",
                        },
                        "entity_type": {
                            "type": "string",
                            "enum": ["components", "apps", "areas", "functions"],
                            "description": "Entity type",
                            "default": "components",
                        },
                    },
                    "required": ["entity_id", "operation_name", "execution_id"],
                },
            ),
            Tool(
                name="ros2_medkit_update_execution",
                description="Update an execution (e.g., stop capability). Use to control running actions.",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "entity_id": {
                            "type": "string",
                            "description": "The entity identifier",
                        },
                        "operation_name": {
                            "type": "string",
                            "description": "The operation name",
                        },
                        "execution_id": {
                            "type": "string",
                            "description": "The execution identifier",
                        },
                        "update_data": {
                            "type": "object",
                            "description": "Update data (e.g., {'stop': true} to stop execution)",
                        },
                        "entity_type": {
                            "type": "string",
                            "enum": ["components", "apps", "areas", "functions"],
                            "description": "Entity type",
                            "default": "components",
                        },
                    },
                    "required": ["entity_id", "operation_name", "execution_id", "update_data"],
                },
            ),
            Tool(
                name="ros2_medkit_cancel_execution",
                description="Cancel a specific execution by its ID. Use ros2_medkit_list_executions to find the execution_id.",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "entity_id": {
                            "type": "string",
                            "description": "The entity identifier",
                        },
                        "operation_name": {
                            "type": "string",
                            "description": "The operation name",
                        },
                        "execution_id": {
                            "type": "string",
                            "description": "The execution identifier to cancel",
                        },
                        "entity_type": {
                            "type": "string",
                            "enum": ["components", "apps", "areas", "functions"],
                            "description": "Entity type",
                            "default": "components",
                        },
                    },
                    "required": ["entity_id", "operation_name", "execution_id"],
                },
            ),
            # ==================== Configurations (ROS 2 Parameters) ====================
            Tool(
                name="ros2_medkit_list_configurations",
                description="List all configurations (ROS 2 parameters) for an entity. Works with components, apps, areas, and functions.",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "entity_id": {
                            "type": "string",
                            "description": "The entity identifier",
                        },
                        "entity_type": {
                            "type": "string",
                            "enum": ["components", "apps", "areas", "functions"],
                            "description": "Entity type",
                            "default": "components",
                        },
                    },
                    "required": ["entity_id"],
                },
            ),
            Tool(
                name="ros2_medkit_get_configuration",
                description="Get a specific configuration (parameter) value. Use ros2_medkit_list_configurations first to discover available parameters.",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "entity_id": {
                            "type": "string",
                            "description": "The entity identifier",
                        },
                        "param_name": {
                            "type": "string",
                            "description": "The parameter name (use ros2_medkit_list_configurations to discover available parameters)",
                        },
                        "entity_type": {
                            "type": "string",
                            "enum": ["components", "apps", "areas", "functions"],
                            "description": "Entity type",
                            "default": "components",
                        },
                    },
                    "required": ["entity_id", "param_name"],
                },
            ),
            Tool(
                name="ros2_medkit_set_configuration",
                description="Set a configuration (parameter) value. Use ros2_medkit_list_configurations first to discover available parameters and their current values.",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "entity_id": {
                            "type": "string",
                            "description": "The entity identifier",
                        },
                        "param_name": {
                            "type": "string",
                            "description": "The parameter name",
                        },
                        "value": {
                            "description": "The new parameter value (can be string, number, boolean, or array)",
                        },
                        "entity_type": {
                            "type": "string",
                            "enum": ["components", "apps", "areas", "functions"],
                            "description": "Entity type",
                            "default": "components",
                        },
                    },
                    "required": ["entity_id", "param_name", "value"],
                },
            ),
            Tool(
                name="ros2_medkit_delete_configuration",
                description="Reset a configuration (parameter) to its default value. Use ros2_medkit_list_configurations first to see current parameter values.",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "entity_id": {
                            "type": "string",
                            "description": "The entity identifier",
                        },
                        "param_name": {
                            "type": "string",
                            "description": "The parameter name to reset",
                        },
                        "entity_type": {
                            "type": "string",
                            "enum": ["components", "apps", "areas", "functions"],
                            "description": "Entity type",
                            "default": "components",
                        },
                    },
                    "required": ["entity_id", "param_name"],
                },
            ),
            Tool(
                name="ros2_medkit_delete_all_configurations",
                description="Reset all configurations (parameters) for an entity to their default values. WARNING: This affects all parameters - use with caution.",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "entity_id": {
                            "type": "string",
                            "description": "The entity identifier",
                        },
                        "entity_type": {
                            "type": "string",
                            "enum": ["components", "apps", "areas", "functions"],
                            "description": "Entity type",
                            "default": "components",
                        },
                    },
                    "required": ["entity_id"],
                },
            ),
            # ==================== Data Discovery ====================
            Tool(
                name="ros2_medkit_data_categories",
                description="List data categories for an entity (e.g., topics, parameters).",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "entity_id": {
                            "type": "string",
                            "description": "The entity identifier",
                        },
                        "entity_type": {
                            "type": "string",
                            "enum": ["components", "apps", "areas", "functions"],
                            "description": "Entity type",
                            "default": "components",
                        },
                    },
                    "required": ["entity_id"],
                },
            ),
            Tool(
                name="ros2_medkit_data_groups",
                description="List data groups for an entity.",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "entity_id": {
                            "type": "string",
                            "description": "The entity identifier",
                        },
                        "entity_type": {
                            "type": "string",
                            "enum": ["components", "apps", "areas", "functions"],
                            "description": "Entity type",
                            "default": "components",
                        },
                    },
                    "required": ["entity_id"],
                },
            ),
            # ==================== Bulk Data ====================
            Tool(
                name="ros2_medkit_bulkdata_categories",
                description="List available bulk-data categories for an entity. Bulk-data categories contain downloadable files like rosbag recordings.",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "entity_id": {
                            "type": "string",
                            "description": "The entity identifier",
                        },
                        "entity_type": {
                            "type": "string",
                            "enum": ["components", "apps", "areas", "functions"],
                            "description": "Entity type",
                            "default": "apps",
                        },
                    },
                    "required": ["entity_id"],
                },
            ),
            Tool(
                name="ros2_medkit_bulkdata_list",
                description="List bulk-data items in a category. Use this to discover available rosbag recordings for download.",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "entity_id": {
                            "type": "string",
                            "description": "The entity identifier",
                        },
                        "category": {
                            "type": "string",
                            "description": "Category name (e.g., 'rosbags')",
                        },
                        "entity_type": {
                            "type": "string",
                            "enum": ["components", "apps", "areas", "functions"],
                            "description": "Entity type",
                            "default": "apps",
                        },
                    },
                    "required": ["entity_id", "category"],
                },
            ),
            Tool(
                name="ros2_medkit_bulkdata_info",
                description="Get information about a specific bulk-data item. Use the bulk_data_uri from fault environment_data snapshots.",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "bulk_data_uri": {
                            "type": "string",
                            "description": "Full bulk-data URI path from fault response (e.g., '/apps/motor/bulk-data/rosbags/uuid')",
                        },
                    },
                    "required": ["bulk_data_uri"],
                },
            ),
            Tool(
                name="ros2_medkit_bulkdata_download",
                description="Download a bulk-data file (e.g., rosbag recording) to the specified directory. Use the bulk_data_uri from fault environment_data snapshots.",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "bulk_data_uri": {
                            "type": "string",
                            "description": "Full bulk-data URI path from fault response",
                        },
                        "output_dir": {
                            "type": "string",
                            "description": "Directory to save the file (default: /tmp)",
                            "default": "/tmp",
                        },
                    },
                    "required": ["bulk_data_uri"],
                },
            ),
            Tool(
                name="ros2_medkit_bulkdata_download_for_fault",
                description="Download all rosbag recordings associated with a specific fault. Retrieves the fault's environment_data and downloads all rosbag snapshots.",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "entity_id": {
                            "type": "string",
                            "description": "The entity identifier",
                        },
                        "fault_code": {
                            "type": "string",
                            "description": "The fault code",
                        },
                        "entity_type": {
                            "type": "string",
                            "enum": ["components", "apps", "areas", "functions"],
                            "description": "Entity type",
                            "default": "apps",
                        },
                        "output_dir": {
                            "type": "string",
                            "description": "Directory to save the files (default: /tmp)",
                            "default": "/tmp",
                        },
                    },
                    "required": ["entity_id", "fault_code"],
                },
            ),
            Tool(
                name="ros2_medkit_bulkdata_upload",
                description="Upload a file to an entity's bulk data storage.",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "entity_id": {
                            "type": "string",
                            "description": "The entity identifier",
                        },
                        "category": {
                            "type": "string",
                            "description": "Category name (e.g., 'rosbags')",
                        },
                        "file_content": {
                            "type": "string",
                            "description": "Base64-encoded file content to upload",
                        },
                        "filename": {
                            "type": "string",
                            "description": "Filename for the uploaded file",
                        },
                        "entity_type": {
                            "type": "string",
                            "enum": ["components", "apps"],
                            "description": "Entity type",
                            "default": "apps",
                        },
                    },
                    "required": ["entity_id", "category", "file_content", "filename"],
                },
            ),
            Tool(
                name="ros2_medkit_bulkdata_delete",
                description="Delete a bulk data item.",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "entity_id": {
                            "type": "string",
                            "description": "The entity identifier",
                        },
                        "category": {
                            "type": "string",
                            "description": "Category name (e.g., 'rosbags')",
                        },
                        "item_id": {
                            "type": "string",
                            "description": "The bulk-data item identifier",
                        },
                        "entity_type": {
                            "type": "string",
                            "enum": ["components", "apps"],
                            "description": "Entity type",
                            "default": "apps",
                        },
                    },
                    "required": ["entity_id", "category", "item_id"],
                },
            ),
            # ==================== Logs ====================
            Tool(
                name="ros2_medkit_list_logs",
                description="List log entries for an entity. Returns recent log messages.",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "entity_id": {
                            "type": "string",
                            "description": "The entity identifier",
                        },
                        "entity_type": {
                            "type": "string",
                            "enum": ["components", "apps", "areas", "functions"],
                            "description": "Entity type",
                            "default": "components",
                        },
                        "severity": {
                            "type": "string",
                            "enum": ["debug", "info", "warning", "error", "fatal"],
                            "description": "Filter by minimum severity",
                        },
                        "context": {
                            "type": "string",
                            "description": "Filter by logger context substring (max 256 chars)",
                        },
                    },
                    "required": ["entity_id"],
                },
            ),
            Tool(
                name="ros2_medkit_get_log_configuration",
                description="Get log configuration for an entity.",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "entity_id": {
                            "type": "string",
                            "description": "The entity identifier",
                        },
                        "entity_type": {
                            "type": "string",
                            "enum": ["components", "apps", "areas", "functions"],
                            "description": "Entity type",
                            "default": "components",
                        },
                    },
                    "required": ["entity_id"],
                },
            ),
            Tool(
                name="ros2_medkit_set_log_configuration",
                description="Update log configuration for an entity.",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "entity_id": {
                            "type": "string",
                            "description": "The entity identifier",
                        },
                        "config": {
                            "type": "object",
                            "description": "Log configuration settings (e.g., {'level': 'debug', 'max_entries': 1000})",
                        },
                        "entity_type": {
                            "type": "string",
                            "enum": ["components", "apps", "areas", "functions"],
                            "description": "Entity type",
                            "default": "components",
                        },
                    },
                    "required": ["entity_id", "config"],
                },
            ),
            # ==================== Triggers ====================
            Tool(
                name="ros2_medkit_list_triggers",
                description="List all triggers for an entity. Triggers monitor resource changes and generate events.",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "entity_id": {
                            "type": "string",
                            "description": "The entity identifier",
                        },
                        "entity_type": {
                            "type": "string",
                            "enum": ["components", "apps", "areas", "functions"],
                            "description": "Entity type",
                            "default": "components",
                        },
                    },
                    "required": ["entity_id"],
                },
            ),
            Tool(
                name="ros2_medkit_get_trigger",
                description="Get details of a specific trigger by ID.",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "entity_id": {
                            "type": "string",
                            "description": "The entity identifier",
                        },
                        "trigger_id": {
                            "type": "string",
                            "description": "The trigger identifier",
                        },
                        "entity_type": {
                            "type": "string",
                            "enum": ["components", "apps", "areas", "functions"],
                            "description": "Entity type",
                            "default": "components",
                        },
                    },
                    "required": ["entity_id", "trigger_id"],
                },
            ),
            Tool(
                name="ros2_medkit_create_trigger",
                description="Create a new trigger on an entity. Triggers monitor resources and fire events on change. Required fields in trigger_config: 'resource' (data URI to monitor), 'trigger_condition' (object with 'condition_type' string).",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "entity_id": {
                            "type": "string",
                            "description": "The entity identifier",
                        },
                        "trigger_config": {
                            "type": "object",
                            "description": "Trigger config. Example: {'resource': '/data/temperature', 'trigger_condition': {'condition_type': 'on_change'}}",
                            "properties": {
                                "resource": {
                                    "type": "string",
                                    "description": "Data URI to monitor (e.g., '/data/temperature')",
                                },
                                "trigger_condition": {
                                    "type": "object",
                                    "description": "Condition that triggers the event",
                                    "properties": {
                                        "condition_type": {
                                            "type": "string",
                                            "description": "Condition type (e.g., 'on_change', 'threshold')",
                                        },
                                    },
                                    "required": ["condition_type"],
                                },
                            },
                            "required": ["resource", "trigger_condition"],
                        },
                        "entity_type": {
                            "type": "string",
                            "enum": ["components", "apps", "areas", "functions"],
                            "description": "Entity type",
                            "default": "components",
                        },
                    },
                    "required": ["entity_id", "trigger_config"],
                },
            ),
            Tool(
                name="ros2_medkit_update_trigger",
                description="Update an existing trigger's configuration.",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "entity_id": {
                            "type": "string",
                            "description": "The entity identifier",
                        },
                        "trigger_id": {
                            "type": "string",
                            "description": "The trigger identifier",
                        },
                        "trigger_config": {
                            "type": "object",
                            "description": "Updated trigger configuration",
                        },
                        "entity_type": {
                            "type": "string",
                            "enum": ["components", "apps", "areas", "functions"],
                            "description": "Entity type",
                            "default": "components",
                        },
                    },
                    "required": ["entity_id", "trigger_id", "trigger_config"],
                },
            ),
            Tool(
                name="ros2_medkit_delete_trigger",
                description="Delete a trigger from an entity.",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "entity_id": {
                            "type": "string",
                            "description": "The entity identifier",
                        },
                        "trigger_id": {
                            "type": "string",
                            "description": "The trigger identifier",
                        },
                        "entity_type": {
                            "type": "string",
                            "enum": ["components", "apps", "areas", "functions"],
                            "description": "Entity type",
                            "default": "components",
                        },
                    },
                    "required": ["entity_id", "trigger_id"],
                },
            ),
            # ==================== Scripts ====================
            Tool(
                name="ros2_medkit_list_scripts",
                description="List all scripts for an entity.",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "entity_id": {
                            "type": "string",
                            "description": "The entity identifier",
                        },
                        "entity_type": {
                            "type": "string",
                            "enum": ["components", "apps"],
                            "description": "Entity type",
                            "default": "components",
                        },
                    },
                    "required": ["entity_id"],
                },
            ),
            Tool(
                name="ros2_medkit_get_script",
                description="Get details of a specific script.",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "entity_id": {
                            "type": "string",
                            "description": "The entity identifier",
                        },
                        "script_id": {
                            "type": "string",
                            "description": "The script identifier",
                        },
                        "entity_type": {
                            "type": "string",
                            "enum": ["components", "apps"],
                            "description": "Entity type",
                            "default": "components",
                        },
                    },
                    "required": ["entity_id", "script_id"],
                },
            ),
            Tool(
                name="ros2_medkit_upload_script",
                description="Upload a script to an entity.",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "entity_id": {
                            "type": "string",
                            "description": "The entity identifier",
                        },
                        "script_content": {
                            "type": "string",
                            "description": "The script content as a string (will be uploaded as binary)",
                        },
                        "entity_type": {
                            "type": "string",
                            "enum": ["components", "apps"],
                            "description": "Entity type",
                            "default": "components",
                        },
                    },
                    "required": ["entity_id", "script_content"],
                },
            ),
            Tool(
                name="ros2_medkit_execute_script",
                description="Execute a script on an entity. Returns execution ID.",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "entity_id": {
                            "type": "string",
                            "description": "The entity identifier",
                        },
                        "script_id": {
                            "type": "string",
                            "description": "The script identifier",
                        },
                        "params": {
                            "type": "object",
                            "description": (
                                "Optional parameters for the script, forwarded to the provider"
                                " untouched. The accepted shape is the script's own, from"
                                " parameters_schema on the script."
                            ),
                        },
                        "entity_type": {
                            "type": "string",
                            "enum": ["components", "apps"],
                            "description": "Entity type",
                            "default": "components",
                        },
                        "execution_type": {
                            "type": "string",
                            "description": (
                                "When to run. The built-in script backend accepts only 'now'; a"
                                " provider plugin defines its own vocabulary and answers 400 for a"
                                " value it does not support."
                            ),
                            "default": "now",
                        },
                    },
                    "required": ["entity_id", "script_id"],
                },
            ),
            Tool(
                name="ros2_medkit_get_script_execution",
                description="Get the status and result of a script execution.",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "entity_id": {
                            "type": "string",
                            "description": "The entity identifier",
                        },
                        "script_id": {
                            "type": "string",
                            "description": "The script identifier",
                        },
                        "execution_id": {
                            "type": "string",
                            "description": "The execution identifier",
                        },
                        "entity_type": {
                            "type": "string",
                            "enum": ["components", "apps"],
                            "description": "Entity type",
                            "default": "components",
                        },
                    },
                    "required": ["entity_id", "script_id", "execution_id"],
                },
            ),
            Tool(
                name="ros2_medkit_control_script_execution",
                description="Control a running script execution (stop, pause, etc.).",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "entity_id": {
                            "type": "string",
                            "description": "The entity identifier",
                        },
                        "script_id": {
                            "type": "string",
                            "description": "The script identifier",
                        },
                        "execution_id": {
                            "type": "string",
                            "description": "The execution identifier",
                        },
                        "action": {
                            "type": "object",
                            "description": "Control action (e.g., {'action': 'stop'} or {'action': 'pause'})",
                        },
                        "entity_type": {
                            "type": "string",
                            "enum": ["components", "apps"],
                            "description": "Entity type",
                            "default": "components",
                        },
                    },
                    "required": ["entity_id", "script_id", "execution_id", "action"],
                },
            ),
            Tool(
                name="ros2_medkit_delete_script",
                description="Delete a script from an entity.",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "entity_id": {
                            "type": "string",
                            "description": "The entity identifier",
                        },
                        "script_id": {
                            "type": "string",
                            "description": "The script identifier",
                        },
                        "entity_type": {
                            "type": "string",
                            "enum": ["components", "apps"],
                            "description": "Entity type",
                            "default": "components",
                        },
                    },
                    "required": ["entity_id", "script_id"],
                },
            ),
            # ==================== Locking ====================
            Tool(
                name="ros2_medkit_acquire_lock",
                description="Acquire an exclusive lock on an entity for safe modifications. Required field in lock_config: 'lock_expiration' (integer, seconds until lock expires).",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "entity_id": {
                            "type": "string",
                            "description": "The entity identifier",
                        },
                        "lock_config": {
                            "type": "object",
                            "description": "Lock config. Example: {'lock_expiration': 60}",
                            "properties": {
                                "lock_expiration": {
                                    "type": "integer",
                                    "description": "Lock duration in seconds",
                                    "minimum": 1,
                                },
                                "scopes": {
                                    "type": "array",
                                    "items": {"type": "string"},
                                    "description": "Optional lock scopes",
                                },
                            },
                            "required": ["lock_expiration"],
                        },
                        "entity_type": {
                            "type": "string",
                            "enum": ["components", "apps"],
                            "description": "Entity type",
                            "default": "components",
                        },
                        "client_id": {
                            "type": "string",
                            "description": "Client identifier for lock ownership tracking",
                            "default": "ros2_medkit_mcp",
                        },
                    },
                    "required": ["entity_id", "lock_config"],
                },
            ),
            Tool(
                name="ros2_medkit_list_locks",
                description="List all active locks on an entity.",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "entity_id": {
                            "type": "string",
                            "description": "The entity identifier",
                        },
                        "entity_type": {
                            "type": "string",
                            "enum": ["components", "apps"],
                            "description": "Entity type",
                            "default": "components",
                        },
                    },
                    "required": ["entity_id"],
                },
            ),
            Tool(
                name="ros2_medkit_get_lock",
                description="Get details of a specific lock.",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "entity_id": {
                            "type": "string",
                            "description": "The entity identifier",
                        },
                        "lock_id": {
                            "type": "string",
                            "description": "The lock identifier",
                        },
                        "entity_type": {
                            "type": "string",
                            "enum": ["components", "apps"],
                            "description": "Entity type",
                            "default": "components",
                        },
                    },
                    "required": ["entity_id", "lock_id"],
                },
            ),
            Tool(
                name="ros2_medkit_extend_lock",
                description="Extend the duration of an existing lock.",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "entity_id": {
                            "type": "string",
                            "description": "The entity identifier",
                        },
                        "lock_id": {
                            "type": "string",
                            "description": "The lock identifier",
                        },
                        "lock_config": {
                            "type": "object",
                            "description": "Lock extension config. Required: lock_expiration (integer, seconds). Example: {'lock_expiration': 120}",
                            "properties": {
                                "lock_expiration": {
                                    "type": "integer",
                                    "description": "New lock duration in seconds",
                                    "minimum": 1,
                                },
                            },
                            "required": ["lock_expiration"],
                        },
                        "entity_type": {
                            "type": "string",
                            "enum": ["components", "apps"],
                            "description": "Entity type",
                            "default": "components",
                        },
                        "client_id": {
                            "type": "string",
                            "description": "Client identifier for lock ownership tracking",
                            "default": "ros2_medkit_mcp",
                        },
                    },
                    "required": ["entity_id", "lock_id", "lock_config"],
                },
            ),
            Tool(
                name="ros2_medkit_release_lock",
                description="Release a lock on an entity.",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "entity_id": {
                            "type": "string",
                            "description": "The entity identifier",
                        },
                        "lock_id": {
                            "type": "string",
                            "description": "The lock identifier",
                        },
                        "entity_type": {
                            "type": "string",
                            "enum": ["components", "apps"],
                            "description": "Entity type",
                            "default": "components",
                        },
                        "client_id": {
                            "type": "string",
                            "description": "Client identifier for lock ownership tracking",
                            "default": "ros2_medkit_mcp",
                        },
                    },
                    "required": ["entity_id", "lock_id"],
                },
            ),
            # ==================== Cyclic Subscriptions ====================
            Tool(
                name="ros2_medkit_create_cyclic_sub",
                description="Create a cyclic data subscription for an entity. Subscribes to periodic data updates. Required fields in sub_config: 'resource' (data URI to observe), 'interval' ('fast', 'normal', or 'slow'), 'duration' (seconds). Optional: 'protocol' (default 'sse').",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "entity_id": {
                            "type": "string",
                            "description": "The entity identifier",
                        },
                        "sub_config": {
                            "type": "object",
                            "description": "Subscription config. Required: resource (string), interval ('fast'|'normal'|'slow'), duration (integer seconds). Example: {'resource': '/data/temperature', 'interval': 'fast', 'duration': 60}",
                            "properties": {
                                "resource": {
                                    "type": "string",
                                    "description": "Data URI to subscribe to",
                                },
                                "interval": {"type": "string", "enum": ["fast", "normal", "slow"]},
                                "duration": {
                                    "type": "integer",
                                    "description": "Subscription duration in seconds",
                                    "minimum": 1,
                                },
                            },
                            "required": ["resource", "interval", "duration"],
                        },
                        "entity_type": {
                            "type": "string",
                            "enum": ["components", "apps", "functions"],
                            "description": "Entity type",
                            "default": "components",
                        },
                    },
                    "required": ["entity_id", "sub_config"],
                },
            ),
            Tool(
                name="ros2_medkit_list_cyclic_subs",
                description="List all cyclic subscriptions for an entity.",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "entity_id": {
                            "type": "string",
                            "description": "The entity identifier",
                        },
                        "entity_type": {
                            "type": "string",
                            "enum": ["components", "apps", "functions"],
                            "description": "Entity type",
                            "default": "components",
                        },
                    },
                    "required": ["entity_id"],
                },
            ),
            Tool(
                name="ros2_medkit_get_cyclic_sub",
                description="Get details of a specific cyclic subscription.",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "entity_id": {
                            "type": "string",
                            "description": "The entity identifier",
                        },
                        "subscription_id": {
                            "type": "string",
                            "description": "The subscription identifier",
                        },
                        "entity_type": {
                            "type": "string",
                            "enum": ["components", "apps", "functions"],
                            "description": "Entity type",
                            "default": "components",
                        },
                    },
                    "required": ["entity_id", "subscription_id"],
                },
            ),
            Tool(
                name="ros2_medkit_update_cyclic_sub",
                description="Update a cyclic subscription's configuration.",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "entity_id": {
                            "type": "string",
                            "description": "The entity identifier",
                        },
                        "subscription_id": {
                            "type": "string",
                            "description": "The subscription identifier",
                        },
                        "sub_config": {
                            "type": "object",
                            "description": "Updated subscription configuration",
                        },
                        "entity_type": {
                            "type": "string",
                            "enum": ["components", "apps", "functions"],
                            "description": "Entity type",
                            "default": "components",
                        },
                    },
                    "required": ["entity_id", "subscription_id", "sub_config"],
                },
            ),
            Tool(
                name="ros2_medkit_delete_cyclic_sub",
                description="Delete a cyclic subscription.",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "entity_id": {
                            "type": "string",
                            "description": "The entity identifier",
                        },
                        "subscription_id": {
                            "type": "string",
                            "description": "The subscription identifier",
                        },
                        "entity_type": {
                            "type": "string",
                            "enum": ["components", "apps", "functions"],
                            "description": "Entity type",
                            "default": "components",
                        },
                    },
                    "required": ["entity_id", "subscription_id"],
                },
            ),
            # ==================== Software Updates ====================
            Tool(
                name="ros2_medkit_list_updates",
                description="List all registered software updates.",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "origin": {
                            "type": "string",
                            "description": "Filter by update origin identifier",
                        },
                        "target_version": {
                            "type": "string",
                            "description": "Filter by target version",
                        },
                    },
                },
            ),
            Tool(
                name="ros2_medkit_register_update",
                description="Register a new software update package.",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "update_config": {
                            "type": "object",
                            "description": (
                                "Update package configuration. 'id' is required and becomes"
                                " the update's path segment; every other key is forwarded to"
                                " the update backend unchanged"
                                " (e.g., {'id': 'firmware-v2', 'version': '2.0.0',"
                                " 'uri': 'https://...'})"
                            ),
                        },
                    },
                    "required": ["update_config"],
                },
            ),
            Tool(
                name="ros2_medkit_get_update",
                description="Get details of a registered update.",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "update_id": {
                            "type": "string",
                            "description": "The update identifier",
                        },
                    },
                    "required": ["update_id"],
                },
            ),
            Tool(
                name="ros2_medkit_get_update_status",
                description=(
                    "Get the current status of an update"
                    " (pending, preparing, ready, executing, complete, failed)."
                ),
                inputSchema={
                    "type": "object",
                    "properties": {
                        "update_id": {
                            "type": "string",
                            "description": "The update identifier",
                        },
                    },
                    "required": ["update_id"],
                },
            ),
            Tool(
                name="ros2_medkit_prepare_update",
                description="Prepare an update for execution (download, verify, stage).",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "update_id": {
                            "type": "string",
                            "description": "The update identifier",
                        },
                    },
                    "required": ["update_id"],
                },
            ),
            Tool(
                name="ros2_medkit_execute_update",
                description="Execute a prepared software update. WARNING: This triggers actual software installation on the target system. Ensure the update has been prepared successfully first.",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "update_id": {
                            "type": "string",
                            "description": "The update identifier",
                        },
                    },
                    "required": ["update_id"],
                },
            ),
            Tool(
                name="ros2_medkit_automate_update",
                description="Run automated update workflow (prepare + execute). WARNING: This triggers actual software installation on the target system. Use with caution.",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "update_id": {
                            "type": "string",
                            "description": "The update identifier",
                        },
                    },
                    "required": ["update_id"],
                },
            ),
            Tool(
                name="ros2_medkit_delete_update",
                description="Delete a registered update.",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "update_id": {
                            "type": "string",
                            "description": "The update identifier",
                        },
                    },
                    "required": ["update_id"],
                },
            ),
            Tool(
                name="ros2_medkit_status_get",
                description=(
                    "Get the lifecycle status of an app or component"
                    " (e.g. ready / notReady). Lifecycle is only available for"
                    " apps and components."
                ),
                inputSchema={
                    "type": "object",
                    "properties": {
                        "entity_type": {
                            "type": "string",
                            "enum": ["apps", "components"],
                            "description": "Entity type: 'apps' or 'components'",
                        },
                        "entity_id": {
                            "type": "string",
                            "description": "The entity identifier",
                        },
                    },
                    "required": ["entity_type", "entity_id"],
                },
            ),
            Tool(
                name="ros2_medkit_status_set",
                description=(
                    "Trigger a lifecycle transition on an app or component."
                    " WARNING: shutdown/force-shutdown/restart/force-restart"
                    " affect the running node or host process. Lifecycle is only"
                    " available for apps and components. Requires a gateway-side"
                    " LifecycleProvider plugin for the entity; there is no"
                    " built-in provider, so a gateway without one answers the"
                    " transition with 'not-implemented' while status_get still"
                    " works. On success the gateway returns a body-less 202 and"
                    " this tool returns an empty JSON object."
                ),
                inputSchema={
                    "type": "object",
                    "properties": {
                        "entity_type": {
                            "type": "string",
                            "enum": ["apps", "components"],
                            "description": "Entity type: 'apps' or 'components'",
                        },
                        "entity_id": {
                            "type": "string",
                            "description": "The entity identifier",
                        },
                        "action": {
                            "type": "string",
                            "enum": [
                                "start",
                                "restart",
                                "force-restart",
                                "shutdown",
                                "force-shutdown",
                            ],
                            "description": (
                                "Lifecycle transition: 'start', 'restart',"
                                " 'force-restart', 'shutdown', or 'force-shutdown'"
                            ),
                        },
                    },
                    "required": ["entity_type", "entity_id", "action"],
                },
            ),
        ]
        # Append plugin tools
        if plugins:
            for plugin in plugins:
                try:
                    plugin_tools = plugin.list_tools()
                    for t in plugin_tools:
                        if t.name in TOOL_ALIASES:
                            logger.warning(
                                "Plugin %s: tool '%s' collides with built-in tool, skipping",
                                plugin.name,
                                t.name,
                            )
                            continue
                        if t.name in plugin_tool_map:
                            logger.warning(
                                "Plugin %s: tool '%s' collides with another plugin tool, skipping",
                                plugin.name,
                                t.name,
                            )
                            continue
                        tools.append(t)
                        plugin_tool_map[t.name] = plugin
                except Exception:
                    logger.exception("Failed to list tools from plugin: %s", plugin.name)
        return tools

    @server.call_tool()
    async def call_tool(name: str, arguments: dict[str, Any]) -> list[TextContent]:
        """Handle tool calls.

        Args:
            name: The tool name to call.
            arguments: Tool arguments.

        Returns:
            List of TextContent with the result.
        """
        logger.info("Tool called: %s", name)

        normalized_name = TOOL_ALIASES.get(name, name)

        try:
            if normalized_name == "ros2_medkit_version":
                result = await client.get_version()
                return format_json_response(result)

            elif normalized_name == "ros2_medkit_entities_list":
                args = EntitiesListArgs(**arguments)
                entities = await client.list_entities()
                filtered = filter_entities(entities, args.filter)
                return format_json_response(filtered)

            elif normalized_name == "ros2_medkit_health":
                result = await client.get_health()
                return format_json_response(result)

            elif normalized_name == "ros2_medkit_areas_list":
                areas = await client.list_areas()
                return format_json_response(areas)

            elif normalized_name == "ros2_medkit_area_get":
                args = AreaIdArgs(**arguments)
                area = await client.get_area(args.area_id)
                return format_json_response(area)

            elif normalized_name == "ros2_medkit_components_list":
                components = await client.list_components()
                return format_json_response(components)

            elif normalized_name == "ros2_medkit_component_get":
                args = ComponentIdArgs(**arguments)
                component = await client.get_component(args.component_id)
                return format_json_response(component)

            elif normalized_name == "ros2_medkit_entities_get":
                args = EntityGetArgs(**arguments)
                entity = await client.get_entity(args.entity_id)
                return format_json_response(entity)

            elif normalized_name == "ros2_medkit_faults_list":
                args = FaultsListArgs(**arguments)
                faults = await client.list_faults(
                    args.entity_id, args.entity_type, status=args.status
                )
                return format_fault_list(faults)

            elif normalized_name == "ros2_medkit_faults_get":
                args = FaultGetArgs(**arguments)
                fault = await client.get_fault(args.entity_id, args.fault_id, args.entity_type)
                return format_fault_response(fault)

            elif normalized_name == "ros2_medkit_faults_clear":
                args = FaultGetArgs(**arguments)
                result = await client.clear_fault(args.entity_id, args.fault_id, args.entity_type)
                return format_json_response(result)

            elif normalized_name == "ros2_medkit_area_components":
                args = AreaComponentsArgs(**arguments)
                components = await client.list_area_components(args.area_id)
                return format_json_response(components)

            elif normalized_name == "ros2_medkit_area_subareas":
                args = SubareasArgs(**arguments)
                subareas = await client.list_area_subareas(args.area_id)
                return format_json_response(subareas)

            elif normalized_name == "ros2_medkit_area_contains":
                args = AreaContainsArgs(**arguments)
                entities = await client.list_area_contains(args.area_id)
                return format_json_response(entities)

            # ==================== Apps ====================

            elif normalized_name == "ros2_medkit_apps_list":
                apps = await client.list_apps()
                return format_json_response(apps)

            elif normalized_name == "ros2_medkit_apps_get":
                args = AppIdArgs(**arguments)
                app = await client.get_app(args.app_id)
                return format_json_response(app)

            elif normalized_name == "ros2_medkit_apps_dependencies":
                args = AppIdArgs(**arguments)
                deps = await client.list_app_dependencies(args.app_id)
                return format_json_response(deps)

            # ==================== Functions ====================

            elif normalized_name == "ros2_medkit_functions_list":
                functions = await client.list_functions()
                return format_json_response(functions)

            elif normalized_name == "ros2_medkit_functions_get":
                args = FunctionIdArgs(**arguments)
                func = await client.get_function(args.function_id)
                return format_json_response(func)

            elif normalized_name == "ros2_medkit_functions_hosts":
                args = FunctionIdArgs(**arguments)
                hosts = await client.list_function_hosts(args.function_id)
                return format_json_response(hosts)

            # ==================== Component Relationships ====================

            elif normalized_name == "ros2_medkit_component_subcomponents":
                args = SubcomponentsArgs(**arguments)
                subs = await client.list_component_subcomponents(args.component_id)
                return format_json_response(subs)

            elif normalized_name == "ros2_medkit_component_hosts":
                args = ComponentHostsArgs(**arguments)
                hosts = await client.list_component_hosts(args.component_id)
                return format_json_response(hosts)

            elif normalized_name == "ros2_medkit_component_dependencies":
                args = DependenciesArgs(**arguments)
                deps = await client.list_component_dependencies(args.entity_id)
                return format_json_response(deps)

            # ==================== Extended Faults ====================

            elif normalized_name == "ros2_medkit_all_faults_list":
                args = AllFaultsListArgs(**arguments)
                faults = await client.list_all_faults(
                    status=args.status,
                    include_muted=args.include_muted,
                    include_clusters=args.include_clusters,
                )
                return format_fault_list(faults)

            elif normalized_name == "ros2_medkit_clear_all_faults":
                args = ClearAllFaultsArgs(**arguments)
                result = await client.clear_all_faults(args.entity_id, args.entity_type)
                return format_json_response(result)

            # ==================== Entity Data ====================

            elif normalized_name == "ros2_medkit_entity_data":
                args = EntityDataArgs(**arguments)
                data = await client.get_component_data(args.entity_id, args.entity_type)
                return format_json_response(data)

            elif normalized_name == "ros2_medkit_entity_topic_data":
                args = EntityTopicDataArgs(**arguments)
                data = await client.get_component_topic_data(
                    args.entity_id, args.topic_name, args.entity_type
                )
                return format_json_response(data)

            elif normalized_name == "ros2_medkit_publish_topic":
                args = PublishTopicArgs(**arguments)
                result = await client.publish_to_topic(
                    args.entity_id, args.topic_name, args.data, args.entity_type
                )
                return format_json_response(result)

            # ==================== Operations ====================

            elif normalized_name == "ros2_medkit_list_operations":
                args = ListOperationsArgs(**arguments)
                operations = await client.list_operations(args.entity_id, args.entity_type)
                return format_json_response(operations)

            elif normalized_name == "ros2_medkit_get_operation":
                args = GetOperationArgs(**arguments)
                operation = await client.get_operation(
                    args.entity_id, args.operation_name, args.entity_type
                )
                return format_json_response(operation)

            elif normalized_name == "ros2_medkit_create_execution":
                args = CreateExecutionArgs(**arguments)
                result = await client.create_execution(
                    args.entity_id,
                    args.operation_name,
                    args.request_data,
                    args.entity_type,
                )
                return format_json_response(result)

            elif normalized_name == "ros2_medkit_list_executions":
                args = ListExecutionsArgs(**arguments)
                executions = await client.list_executions(
                    args.entity_id, args.operation_name, args.entity_type
                )
                return format_json_response(executions)

            elif normalized_name == "ros2_medkit_get_execution":
                args = ExecutionArgs(**arguments)
                execution = await client.get_execution(
                    args.entity_id,
                    args.operation_name,
                    args.execution_id,
                    args.entity_type,
                )
                return format_json_response(execution)

            elif normalized_name == "ros2_medkit_update_execution":
                args = UpdateExecutionArgs(**arguments)
                result = await client.update_execution(
                    args.entity_id,
                    args.operation_name,
                    args.execution_id,
                    args.update_data,
                    args.entity_type,
                )
                return format_json_response(result)

            elif normalized_name == "ros2_medkit_cancel_execution":
                args = ExecutionArgs(**arguments)
                result = await client.cancel_execution(
                    args.entity_id,
                    args.operation_name,
                    args.execution_id,
                    args.entity_type,
                )
                return format_json_response(result)

            # ==================== Configurations ====================

            elif normalized_name == "ros2_medkit_list_configurations":
                args = ListConfigurationsArgs(**arguments)
                configs = await client.list_configurations(args.entity_id, args.entity_type)
                return format_json_response(configs)

            elif normalized_name == "ros2_medkit_get_configuration":
                args = GetConfigurationArgs(**arguments)
                config = await client.get_configuration(
                    args.entity_id, args.param_name, args.entity_type
                )
                return format_json_response(config)

            elif normalized_name == "ros2_medkit_set_configuration":
                args = SetConfigurationArgs(**arguments)
                result = await client.set_configuration(
                    args.entity_id, args.param_name, args.value, args.entity_type
                )
                return format_json_response(result)

            elif normalized_name == "ros2_medkit_delete_configuration":
                args = GetConfigurationArgs(**arguments)
                result = await client.delete_configuration(
                    args.entity_id, args.param_name, args.entity_type
                )
                return format_json_response(result)

            elif normalized_name == "ros2_medkit_delete_all_configurations":
                args = ListConfigurationsArgs(**arguments)
                result = await client.delete_all_configurations(args.entity_id, args.entity_type)
                return format_json_response(result)

            # ==================== Data Discovery ====================

            elif normalized_name == "ros2_medkit_data_categories":
                args = DataCategoriesArgs(**arguments)
                result = await client.list_data_categories(args.entity_id, args.entity_type)
                return format_json_response(result)

            elif normalized_name == "ros2_medkit_data_groups":
                args = DataGroupsArgs(**arguments)
                result = await client.list_data_groups(args.entity_id, args.entity_type)
                return format_json_response(result)

            # ==================== Bulk Data ====================

            elif normalized_name == "ros2_medkit_bulkdata_categories":
                args = BulkDataCategoriesArgs(**arguments)
                categories = await client.list_bulk_data_categories(
                    args.entity_id, args.entity_type
                )
                return format_bulkdata_categories(categories, args.entity_id)

            elif normalized_name == "ros2_medkit_bulkdata_list":
                args = BulkDataListArgs(**arguments)
                items = await client.list_bulk_data(args.entity_id, args.category, args.entity_type)
                return format_bulkdata_list(items, args.entity_id, args.category)

            elif normalized_name == "ros2_medkit_bulkdata_info":
                args = BulkDataInfoArgs(**arguments)
                info = await client.get_bulk_data_info(args.bulk_data_uri)
                return format_bulkdata_info(info)

            elif normalized_name == "ros2_medkit_bulkdata_download":
                args = BulkDataDownloadArgs(**arguments)
                content, filename = await client.download_bulk_data(args.bulk_data_uri)
                return save_bulk_data_file(content, filename, args.bulk_data_uri, args.output_dir)

            elif normalized_name == "ros2_medkit_bulkdata_download_for_fault":
                args = BulkDataDownloadForFaultArgs(**arguments)
                return await download_rosbags_for_fault(
                    client, args.entity_id, args.fault_code, args.entity_type, args.output_dir
                )

            elif normalized_name == "ros2_medkit_bulkdata_upload":
                args = BulkDataUploadArgs(**arguments)
                try:
                    file_bytes = base64.b64decode(args.file_content)
                except Exception:
                    return format_error("Invalid base64 encoding in file_content")
                result = await client.upload_bulk_data(
                    args.entity_id, args.category, file_bytes, args.filename, args.entity_type
                )
                return format_json_response(result)

            elif normalized_name == "ros2_medkit_bulkdata_delete":
                args = BulkDataDeleteArgs(**arguments)
                result = await client.delete_bulk_data_item(
                    args.entity_id, args.category, args.item_id, args.entity_type
                )
                return format_json_response(result)

            # ==================== Logs ====================

            elif normalized_name == "ros2_medkit_list_logs":
                args = ListLogsArgs(**arguments)
                result = await client.list_logs(
                    args.entity_id, args.entity_type, severity=args.severity, context=args.context
                )
                return format_json_response(result)

            elif normalized_name == "ros2_medkit_get_log_configuration":
                args = GetLogConfigurationArgs(**arguments)
                result = await client.get_log_configuration(args.entity_id, args.entity_type)
                return format_json_response(result)

            elif normalized_name == "ros2_medkit_set_log_configuration":
                args = SetLogConfigurationArgs(**arguments)
                result = await client.set_log_configuration(
                    args.entity_id, args.config, args.entity_type
                )
                return format_json_response(result)

            # ==================== Triggers ====================

            elif normalized_name == "ros2_medkit_list_triggers":
                args = ListTriggersArgs(**arguments)
                result = await client.list_triggers(args.entity_id, args.entity_type)
                return format_json_response(result)

            elif normalized_name == "ros2_medkit_get_trigger":
                args = GetTriggerArgs(**arguments)
                result = await client.get_trigger(args.entity_id, args.trigger_id, args.entity_type)
                return format_json_response(result)

            elif normalized_name == "ros2_medkit_create_trigger":
                args = CreateTriggerArgs(**arguments)
                result = await client.create_trigger(
                    args.entity_id, args.trigger_config, args.entity_type
                )
                return format_json_response(result)

            elif normalized_name == "ros2_medkit_update_trigger":
                args = UpdateTriggerArgs(**arguments)
                result = await client.update_trigger(
                    args.entity_id, args.trigger_id, args.trigger_config, args.entity_type
                )
                return format_json_response(result)

            elif normalized_name == "ros2_medkit_delete_trigger":
                args = GetTriggerArgs(**arguments)
                result = await client.delete_trigger(
                    args.entity_id, args.trigger_id, args.entity_type
                )
                return format_json_response(result)

            # ==================== Scripts ====================

            elif normalized_name == "ros2_medkit_list_scripts":
                args = ListScriptsArgs(**arguments)
                result = await client.list_scripts(args.entity_id, args.entity_type)
                return format_json_response(result)

            elif normalized_name == "ros2_medkit_get_script":
                args = GetScriptArgs(**arguments)
                result = await client.get_script(args.entity_id, args.script_id, args.entity_type)
                return format_json_response(result)

            elif normalized_name == "ros2_medkit_upload_script":
                args = UploadScriptArgs(**arguments)
                result = await client.upload_script(
                    args.entity_id, args.script_content, args.entity_type
                )
                return format_json_response(result)

            elif normalized_name == "ros2_medkit_execute_script":
                args = ExecuteScriptArgs(**arguments)
                result = await client.execute_script(
                    args.entity_id,
                    args.script_id,
                    args.params,
                    args.entity_type,
                    args.execution_type,
                )
                return format_json_response(result)

            elif normalized_name == "ros2_medkit_get_script_execution":
                args = GetScriptExecutionArgs(**arguments)
                result = await client.get_script_execution(
                    args.entity_id, args.script_id, args.execution_id, args.entity_type
                )
                return format_json_response(result)

            elif normalized_name == "ros2_medkit_control_script_execution":
                args = ControlScriptExecutionArgs(**arguments)
                result = await client.control_script_execution(
                    args.entity_id,
                    args.script_id,
                    args.execution_id,
                    args.action,
                    args.entity_type,
                )
                return format_json_response(result)

            elif normalized_name == "ros2_medkit_delete_script":
                args = GetScriptArgs(**arguments)
                result = await client.delete_script(
                    args.entity_id, args.script_id, args.entity_type
                )
                return format_json_response(result)

            # ==================== Locking ====================

            elif normalized_name == "ros2_medkit_acquire_lock":
                args = AcquireLockArgs(**arguments)
                result = await client.acquire_lock(
                    args.entity_id, args.lock_config, args.entity_type, args.client_id
                )
                return format_json_response(result)

            elif normalized_name == "ros2_medkit_list_locks":
                args = ListLocksArgs(**arguments)
                result = await client.list_locks(args.entity_id, args.entity_type)
                return format_json_response(result)

            elif normalized_name == "ros2_medkit_get_lock":
                args = GetLockArgs(**arguments)
                result = await client.get_lock(args.entity_id, args.lock_id, args.entity_type)
                return format_json_response(result)

            elif normalized_name == "ros2_medkit_extend_lock":
                args = ExtendLockArgs(**arguments)
                result = await client.extend_lock(
                    args.entity_id,
                    args.lock_id,
                    args.lock_config,
                    args.entity_type,
                    args.client_id,
                )
                return format_json_response(result)

            elif normalized_name == "ros2_medkit_release_lock":
                args = GetLockArgs(**arguments)
                result = await client.release_lock(
                    args.entity_id, args.lock_id, args.entity_type, args.client_id
                )
                return format_json_response(result)

            # ==================== Cyclic Subscriptions ====================

            elif normalized_name == "ros2_medkit_create_cyclic_sub":
                args = CreateCyclicSubArgs(**arguments)
                result = await client.create_cyclic_subscription(
                    args.entity_id, args.sub_config, args.entity_type
                )
                return format_json_response(result)

            elif normalized_name == "ros2_medkit_list_cyclic_subs":
                args = ListCyclicSubsArgs(**arguments)
                result = await client.list_cyclic_subscriptions(args.entity_id, args.entity_type)
                return format_json_response(result)

            elif normalized_name == "ros2_medkit_get_cyclic_sub":
                args = GetCyclicSubArgs(**arguments)
                result = await client.get_cyclic_subscription(
                    args.entity_id, args.subscription_id, args.entity_type
                )
                return format_json_response(result)

            elif normalized_name == "ros2_medkit_update_cyclic_sub":
                args = UpdateCyclicSubArgs(**arguments)
                result = await client.update_cyclic_subscription(
                    args.entity_id, args.subscription_id, args.sub_config, args.entity_type
                )
                return format_json_response(result)

            elif normalized_name == "ros2_medkit_delete_cyclic_sub":
                args = GetCyclicSubArgs(**arguments)
                result = await client.delete_cyclic_subscription(
                    args.entity_id, args.subscription_id, args.entity_type
                )
                return format_json_response(result)

            # ==================== Software Updates ====================

            elif normalized_name == "ros2_medkit_list_updates":
                args = ListUpdatesArgs(**arguments)
                result = await client.list_updates(
                    origin=args.origin, target_version=args.target_version
                )
                return format_json_response(result)

            elif normalized_name == "ros2_medkit_register_update":
                args = RegisterUpdateArgs(**arguments)
                result = await client.register_update(args.update_config)
                return format_json_response(result)

            elif normalized_name == "ros2_medkit_get_update":
                args = GetUpdateArgs(**arguments)
                result = await client.get_update(args.update_id)
                return format_json_response(result)

            elif normalized_name == "ros2_medkit_get_update_status":
                args = GetUpdateStatusArgs(**arguments)
                result = await client.get_update_status(args.update_id)
                return format_json_response(result)

            elif normalized_name == "ros2_medkit_prepare_update":
                args = PrepareUpdateArgs(**arguments)
                result = await client.prepare_update(args.update_id)
                return format_json_response(result)

            elif normalized_name == "ros2_medkit_execute_update":
                args = ExecuteUpdateArgs(**arguments)
                result = await client.execute_update(args.update_id)
                return format_json_response(result)

            elif normalized_name == "ros2_medkit_automate_update":
                args = AutomateUpdateArgs(**arguments)
                result = await client.automate_update(args.update_id)
                return format_json_response(result)

            elif normalized_name == "ros2_medkit_delete_update":
                args = GetUpdateArgs(**arguments)
                result = await client.delete_update(args.update_id)
                return format_json_response(result)

            # ==================== Lifecycle ====================

            elif normalized_name == "ros2_medkit_status_get":
                status_get_args = StatusGetArgs(**arguments)
                result = await client.get_status(
                    status_get_args.entity_type.value, status_get_args.entity_id
                )
                return format_json_response(result)

            elif normalized_name == "ros2_medkit_status_set":
                status_set_args = StatusSetArgs(**arguments)
                result = await client.set_status(
                    status_set_args.entity_type.value,
                    status_set_args.entity_id,
                    status_set_args.action.value,
                )
                return format_json_response(result)

            else:
                # Check plugin tool map before reporting unknown tool
                plugin = plugin_tool_map.get(normalized_name)
                if plugin is not None:
                    return await plugin.call_tool(normalized_name, arguments)
                return format_error(f"Unknown tool: {name}")

        except ValidationError as e:
            logger.warning("Input validation failed for tool %s: %s", name, e)
            raise ValueError(f"Input validation error: {e}") from e
        except SovdClientError as e:
            error_msg = str(e)
            if e.request_id:
                error_msg += f" (request_id: {e.request_id})"
            logger.error("Tool %s failed: %s", name, error_msg)
            return format_error(error_msg)
        except Exception as e:
            logger.exception("Unexpected error in tool %s", name)
            return format_error(f"Internal error: {e}")


def register_resources(server: Server) -> None:
    """Register all MCP resources on the server.

    Args:
        server: The MCP server to register resources on.
    """

    @server.list_resources()
    async def list_resources() -> list[Resource]:
        """List available resources."""
        return [
            Resource(
                uri="sovd://openapi",
                name="SOVD OpenAPI Specification",
                description="Information about the SOVD OpenAPI specification",
                mimeType="text/plain",
            ),
        ]

    @server.read_resource()
    async def read_resource(uri: str) -> list[TextContent]:
        """Read a resource by URI.

        Args:
            uri: The resource URI to read.

        Returns:
            Resource content as MCP text.
        """
        if uri == "sovd://openapi":
            content = (
                "The OpenAPI specification for the SOVD API should be fetched "
                "directly from the ros2_medkit gateway.\n\n"
                "Typically available at: GET /openapi.json or GET /docs\n\n"
                "This is a placeholder resource. Configure your ros2_medkit "
                "gateway URL via the ROS2_MEDKIT_BASE_URL environment variable "
                "and access the API documentation directly from the gateway."
            )
            return [TextContent(type="text", text=content)]
        raise ValueError(f"Unknown resource URI: {uri}")


def setup_mcp_app(
    server: Server, settings: Settings, client: SovdClient, plugins: list[McpPlugin] | None = None
) -> None:
    """Set up the complete MCP application.

    Args:
        server: The MCP server to configure.
        settings: Application settings.
        client: The SOVD client for API calls.
        plugins: Optional list of plugins providing additional tools.
    """
    register_tools(server, client, plugins=plugins)
    register_resources(server)
    logger.info(
        "MCP server configured for %s",
        settings.base_url,
    )
