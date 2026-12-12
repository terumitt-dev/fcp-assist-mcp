import asyncio

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from scissaihands import server as srv


def test_tools_are_registered_with_safe_annotations():
    tools = {t.name: t for t in asyncio.run(srv.server.list_tools())}
    assert set(tools) == {
        "fcp_read_timeline",
        "fcp_add_markers",
        "analyze_audio_peaks",
        "fcp_apply_slowmo",
        "analyze_motion",
        "cut_by_candidates",
        "build_profile",
        "apply_profile",
        "extract_frames",
        "fcp_list_title_templates",
        "fcp_add_titles",
        "understand_video",
        "save_plan",
        "build_from_plan",
    }
    assert tools["fcp_read_timeline"].annotations.read_only_hint is True
    assert tools["fcp_add_markers"].annotations.destructive_hint is False
    assert tools["fcp_add_markers"].annotations.open_world_hint is False


def test_tool_error_message_has_cause_and_hint(projects_dir):
    with pytest.raises(ToolError) as exc:
        srv.fcp_read_timeline("../secret.fcpxml")
    assert "許可フォルダ" in str(exc.value)
    assert "対処" in str(exc.value)


def test_tool_does_not_leak_absolute_paths(projects_dir):
    result = srv.fcp_read_timeline("sample_basic.fcpxml")
    assert str(projects_dir) not in str(result)


def test_add_markers_tool_end_to_end(projects_dir):
    result = srv.fcp_add_markers(
        "sample_basic.fcpxml",
        [srv.MarkerInput(time="3", label="打球音", duration=None)],
        None,
    )
    assert result["added"] == 1
    assert (projects_dir / result["output"]).exists()
