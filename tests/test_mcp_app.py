"""Tests for MCP app call_tool dispatcher."""

import json

import httpx
import pytest
import respx
from mcp.server import Server
from mcp.types import (
    CallToolRequest,
    CallToolRequestParams,
    CallToolResult,
    ListToolsRequest,
    TextContent,
)
from pydantic import ValidationError

from ros2_medkit_mcp.client import SovdClient, SovdClientError
from ros2_medkit_mcp.config import Settings
from ros2_medkit_mcp.mcp_app import (
    TOOL_ALIASES,
    format_error,
    format_json_response,
    register_tools,
)
from ros2_medkit_mcp.models import (
    EntitiesListArgs,
    FaultsListArgs,
    LifecycleAction,
    LifecycleEntityType,
    ListOperationsArgs,
    StatusGetArgs,
    StatusSetArgs,
    filter_entities,
)


@pytest.fixture
def settings() -> Settings:
    """Create test settings."""
    return Settings(
        base_url="http://test-sovd:8080/api/v1",
        bearer_token=None,
        timeout_seconds=5.0,
    )


@pytest.fixture
def client(settings: Settings) -> SovdClient:
    """Create test client."""
    return SovdClient(settings)


class TestToolAliases:
    """Tests for tool alias resolution."""

    def test_alias_dot_notation(self) -> None:
        """Test dot-notation aliases resolve to canonical names."""
        assert TOOL_ALIASES.get("sovd.version") == "ros2_medkit_version"
        assert TOOL_ALIASES.get("sovd.entities.list") == "ros2_medkit_entities_list"
        assert TOOL_ALIASES.get("sovd.faults.list") == "ros2_medkit_faults_list"

    def test_canonical_name_unchanged(self) -> None:
        """Test canonical names resolve to themselves."""
        assert TOOL_ALIASES.get("ros2_medkit_version") == "ros2_medkit_version"
        assert TOOL_ALIASES.get("ros2_medkit_entities_list") == "ros2_medkit_entities_list"

    def test_legacy_sovd_aliases(self) -> None:
        """Test legacy sovd_* aliases resolve to ros2_medkit_* canonical names."""
        assert TOOL_ALIASES.get("sovd_version") == "ros2_medkit_version"
        assert TOOL_ALIASES.get("sovd_entities_list") == "ros2_medkit_entities_list"

    def test_lifecycle_aliases(self) -> None:
        """Test lifecycle status tool aliases resolve to canonical names."""
        assert TOOL_ALIASES.get("ros2_medkit_status_get") == "ros2_medkit_status_get"
        assert TOOL_ALIASES.get("ros2_medkit_status_set") == "ros2_medkit_status_set"
        assert TOOL_ALIASES.get("sovd_status_get") == "ros2_medkit_status_get"
        assert TOOL_ALIASES.get("sovd_status_set") == "ros2_medkit_status_set"


class TestFormatFunctions:
    """Tests for response formatting functions."""

    def test_format_json_response(self) -> None:
        """Test JSON response formatting."""
        data = {"key": "value", "number": 42}
        result = format_json_response(data)

        assert len(result) == 1
        assert isinstance(result[0], TextContent)
        assert '"key": "value"' in result[0].text
        assert '"number": 42' in result[0].text

    def test_format_json_response_list(self) -> None:
        """Test JSON response formatting with list."""
        data = [{"id": "1"}, {"id": "2"}]
        result = format_json_response(data)

        assert len(result) == 1
        assert '"id": "1"' in result[0].text
        assert '"id": "2"' in result[0].text

    def test_format_error(self) -> None:
        """Test error response formatting."""
        result = format_error("Something went wrong")

        assert len(result) == 1
        assert isinstance(result[0], TextContent)
        assert "Something went wrong" in result[0].text
        assert "error" in result[0].text  # lowercase 'error' key in JSON


class TestCallToolIntegration:
    """Integration tests for call_tool via client methods."""

    @respx.mock
    async def test_version_call(self, client: SovdClient) -> None:
        """Test version tool integration."""
        respx.get("http://test-sovd:8080/api/v1/version-info").mock(
            return_value=httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "base_uri": "/api/v1",
                            "version": "1.0.0",
                            "api_name": "ros2_medkit",
                            "api_version": "1.0.0",
                        }
                    ]
                },
            )
        )

        result = await client.get_version()
        formatted = format_json_response(result)

        assert "1.0.0" in formatted[0].text
        await client.close()

    @respx.mock
    async def test_entities_list_call(self, client: SovdClient) -> None:
        """Test entities_list tool integration."""
        respx.get("http://test-sovd:8080/api/v1/areas").mock(
            return_value=httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "id": "powertrain",
                            "name": "powertrain",
                            "type": "area",
                            "href": "/areas/powertrain",
                        }
                    ]
                },
            )
        )
        respx.get("http://test-sovd:8080/api/v1/components").mock(
            return_value=httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "id": "temp_sensor",
                            "name": "temp_sensor",
                            "type": "component",
                            "href": "/components/temp_sensor",
                        }
                    ]
                },
            )
        )
        respx.get("http://test-sovd:8080/api/v1/apps").mock(
            return_value=httpx.Response(200, json={"items": []})
        )
        respx.get("http://test-sovd:8080/api/v1/functions").mock(
            return_value=httpx.Response(200, json={"items": []})
        )

        entities = await client.list_entities()
        args = EntitiesListArgs(filter=None)
        filtered = filter_entities(entities, args.filter)
        formatted = format_json_response(filtered)

        assert "powertrain" in formatted[0].text
        assert "temp_sensor" in formatted[0].text
        await client.close()

    @respx.mock
    async def test_entities_list_with_filter(self, client: SovdClient) -> None:
        """Test entities_list tool with filter."""
        respx.get("http://test-sovd:8080/api/v1/areas").mock(
            return_value=httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "id": "powertrain",
                            "name": "powertrain",
                            "type": "area",
                            "href": "/areas/powertrain",
                        }
                    ]
                },
            )
        )
        respx.get("http://test-sovd:8080/api/v1/components").mock(
            return_value=httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "id": "temp_sensor",
                            "name": "temp_sensor",
                            "type": "component",
                            "href": "/components/temp_sensor",
                        },
                        {
                            "id": "rpm_sensor",
                            "name": "rpm_sensor",
                            "type": "component",
                            "href": "/components/rpm_sensor",
                        },
                    ]
                },
            )
        )
        respx.get("http://test-sovd:8080/api/v1/apps").mock(
            return_value=httpx.Response(200, json={"items": []})
        )
        respx.get("http://test-sovd:8080/api/v1/functions").mock(
            return_value=httpx.Response(200, json={"items": []})
        )

        entities = await client.list_entities()
        args = EntitiesListArgs(filter="temp")
        filtered = filter_entities(entities, args.filter)
        formatted = format_json_response(filtered)

        assert "temp_sensor" in formatted[0].text
        assert "rpm_sensor" not in formatted[0].text
        await client.close()

    @respx.mock
    async def test_faults_list_call(self, client: SovdClient) -> None:
        """Test faults_list tool integration."""
        respx.get("http://test-sovd:8080/api/v1/components/test-comp/faults").mock(
            return_value=httpx.Response(
                200,
                json={"items": [{"fault_code": "fault-1", "severity": "high", "status": "active"}]},
            )
        )

        args = FaultsListArgs(entity_id="test-comp", entity_type="components")
        result = await client.list_faults(args.entity_id, args.entity_type)
        formatted = format_json_response(result)

        assert "fault-1" in formatted[0].text
        await client.close()

    @respx.mock
    async def test_list_operations_call(self, client: SovdClient) -> None:
        """Test list_operations tool integration."""
        respx.get("http://test-sovd:8080/api/v1/components/test-comp/operations").mock(
            return_value=httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "id": "test_service",
                            "name": "test_service",
                            "asynchronous_execution": False,
                            "proximity_proof_required": False,
                        }
                    ]
                },
            )
        )

        args = ListOperationsArgs(entity_id="test-comp", entity_type="components")
        result = await client.list_operations(args.entity_id, args.entity_type)
        formatted = format_json_response(result)

        assert "test_service" in formatted[0].text
        await client.close()

    @respx.mock
    async def test_client_error_formatting(self, client: SovdClient) -> None:
        """Test client error is properly formatted."""
        respx.get("http://test-sovd:8080/api/v1/version-info").mock(
            return_value=httpx.Response(
                500,
                json={
                    "error_code": "internal-error",
                    "message": "Internal Server Error",
                },
            )
        )

        with pytest.raises(SovdClientError):
            await client.get_version()

        await client.close()


class TestArgumentModels:
    """Tests for argument model validation."""

    def test_faults_list_args_defaults(self) -> None:
        """Test FaultsListArgs default entity_type."""
        args = FaultsListArgs(entity_id="test-comp")
        assert args.entity_type == "components"

    def test_faults_list_args_custom_type(self) -> None:
        """Test FaultsListArgs with custom entity_type."""
        args = FaultsListArgs(entity_id="test-app", entity_type="apps")
        assert args.entity_type == "apps"

    def test_list_operations_args_defaults(self) -> None:
        """Test ListOperationsArgs default entity_type."""
        args = ListOperationsArgs(entity_id="test-comp")
        assert args.entity_type == "components"

    def test_entities_list_args_optional_filter(self) -> None:
        """Test EntitiesListArgs filter is optional."""
        args = EntitiesListArgs()
        assert args.filter is None

        args_with_filter = EntitiesListArgs(filter="test")
        assert args_with_filter.filter == "test"

    def test_status_get_args_valid(self) -> None:
        """Test StatusGetArgs accepts apps and components entity types."""
        args = StatusGetArgs(entity_type="apps", entity_id="motor")
        assert args.entity_type is LifecycleEntityType.APPS
        assert args.entity_id == "motor"

        args = StatusGetArgs(entity_type="components", entity_id="ecu")
        assert args.entity_type is LifecycleEntityType.COMPONENTS

    def test_status_get_args_rejects_invalid_entity_type(self) -> None:
        """Test StatusGetArgs rejects entity types without lifecycle support."""
        with pytest.raises(ValidationError):
            StatusGetArgs(entity_type="areas", entity_id="powertrain")

    def test_status_set_args_valid_actions(self) -> None:
        """Test StatusSetArgs accepts all five lifecycle transitions."""
        for action, expected in (
            ("start", LifecycleAction.START),
            ("restart", LifecycleAction.RESTART),
            ("force-restart", LifecycleAction.FORCE_RESTART),
            ("shutdown", LifecycleAction.SHUTDOWN),
            ("force-shutdown", LifecycleAction.FORCE_SHUTDOWN),
        ):
            args = StatusSetArgs(entity_type="apps", entity_id="motor", action=action)
            assert args.action is expected

    def test_status_set_args_rejects_invalid_action(self) -> None:
        """Test StatusSetArgs rejects unknown actions."""
        with pytest.raises(ValidationError):
            StatusSetArgs(entity_type="apps", entity_id="motor", action="bogus")


async def _call_registered_tool(
    client: SovdClient, name: str, arguments: dict[str, object]
) -> CallToolResult:
    """Dispatch a tool through the registered MCP handler and return the full result.

    The whole result is returned, not just its text, so callers can assert on
    isError: an error the handler renders as a JSON envelope still reaches the
    model as a non-error tool result, and a test that reads only the text cannot
    tell the two apart.
    """
    server: Server = Server("test")
    register_tools(server, client)
    request = CallToolRequest(
        method="tools/call",
        params=CallToolRequestParams(name=name, arguments=arguments),
    )
    result = await server.request_handlers[CallToolRequest](request)
    return result.root


def _tool_text(result: CallToolResult) -> str:
    content = result.content[0]
    assert isinstance(content, TextContent)
    return content.text


class TestLifecycleToolDispatch:
    """Tests that drive the registered MCP handlers, not the client directly.

    The client-level tests cannot see the tool registry or the dispatch chain in
    call_tool, so a tool that is never registered - or whose dispatch branch names
    the wrong client method - passes all of them.
    """

    async def test_lifecycle_tools_are_registered(self, client: SovdClient) -> None:
        server: Server = Server("test")
        register_tools(server, client)
        listed = await server.request_handlers[ListToolsRequest](
            ListToolsRequest(method="tools/list")
        )
        tools = {tool.name: tool for tool in listed.root.tools}

        assert "ros2_medkit_status_get" in tools
        assert "ros2_medkit_status_set" in tools
        assert tools["ros2_medkit_status_get"].inputSchema["required"] == [
            "entity_type",
            "entity_id",
        ]
        for tool_name in ("ros2_medkit_status_get", "ros2_medkit_status_set"):
            schema = tools[tool_name].inputSchema
            assert schema["properties"]["entity_type"]["enum"] == ["apps", "components"]
            assert schema["properties"]["entity_id"]["type"] == "string"
        assert tools["ros2_medkit_status_set"].inputSchema["properties"]["action"]["enum"] == [
            "start",
            "restart",
            "force-restart",
            "shutdown",
            "force-shutdown",
        ]
        assert tools["ros2_medkit_status_set"].inputSchema["required"] == [
            "entity_type",
            "entity_id",
            "action",
        ]
        await client.close()

    async def test_status_set_description_mentions_provider_requirement(
        self, client: SovdClient
    ) -> None:
        # A stock gateway rejects every transition, so the model needs to read that
        # off the tool description rather than infer it from a failed call.
        server: Server = Server("test")
        register_tools(server, client)
        listed = await server.request_handlers[ListToolsRequest](
            ListToolsRequest(method="tools/list")
        )
        description = next(
            tool.description or ""
            for tool in listed.root.tools
            if tool.name == "ros2_medkit_status_set"
        )
        assert "Requires a gateway-side LifecycleProvider plugin for the entity" in description
        assert "there is no built-in provider" in description
        assert "not-implemented" in description
        assert "status_get still" in description
        await client.close()

    @respx.mock
    async def test_status_get_dispatch(self, client: SovdClient) -> None:
        respx.get("http://test-sovd:8080/api/v1/apps/motor/status").mock(
            return_value=httpx.Response(200, json={"status": "ready"})
        )
        result = await _call_registered_tool(
            client, "ros2_medkit_status_get", {"entity_type": "apps", "entity_id": "motor"}
        )
        assert result.isError is False
        assert json.loads(_tool_text(result)) == {"status": "ready"}
        await client.close()

    @respx.mock
    async def test_status_set_dispatch(self, client: SovdClient) -> None:
        route = respx.put("http://test-sovd:8080/api/v1/apps/motor/status/restart").mock(
            return_value=httpx.Response(202)
        )
        result = await _call_registered_tool(
            client,
            "ros2_medkit_status_set",
            {"entity_type": "apps", "entity_id": "motor", "action": "restart"},
        )
        assert route.call_count == 1
        assert route.calls.last.request.read() == b""
        assert result.isError is False
        assert json.loads(_tool_text(result)) == {}
        await client.close()

    @respx.mock
    async def test_status_set_dispatch_reports_missing_provider(self, client: SovdClient) -> None:
        respx.put("http://test-sovd:8080/api/v1/apps/motor/status/shutdown").mock(
            return_value=httpx.Response(
                501,
                json={
                    "error_code": "not-implemented",
                    "message": "Lifecycle control not available for this entity",
                },
            )
        )
        result = await _call_registered_tool(
            client,
            "ros2_medkit_status_set",
            {"entity_type": "apps", "entity_id": "motor", "action": "shutdown"},
        )
        assert json.loads(_tool_text(result)) == {
            "success": False,
            "data": None,
            "error": "[not-implemented] Lifecycle control not available for this entity",
        }
        await client.close()

    @respx.mock
    async def test_sovd_alias_dispatches_to_canonical_tool(self, client: SovdClient) -> None:
        route = respx.put("http://test-sovd:8080/api/v1/components/ecu/status/start").mock(
            return_value=httpx.Response(202)
        )
        result = await _call_registered_tool(
            client,
            "sovd_status_set",
            {"entity_type": "components", "entity_id": "ecu", "action": "start"},
        )
        assert route.call_count == 1
        assert json.loads(_tool_text(result)) == {}
        await client.close()

    async def test_sovd_alias_invalid_args_returns_input_validation_error(
        self, client: SovdClient
    ) -> None:
        result = await _call_registered_tool(
            client,
            "sovd_status_set",
            {"entity_type": "apps", "entity_id": "motor"},
        )
        assert result.isError is True
        assert _tool_text(result).startswith("Input validation error:")
        await client.close()
