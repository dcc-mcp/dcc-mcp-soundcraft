import json

from probe_skill_contract import probe


def test_real_core_tools_schema_and_annotations_follow_explicit_pointer(tmp_path):
    evidence = tmp_path / "contract"
    result = probe(evidence)
    assert result["vendor_executed"] is False
    before = result["before_without_pointer"]["tools_list_selected"]["native_call"]
    after = result["after_with_pointer"]["tools_list_selected"]["native_call"]
    assert before["inputSchema"].get("properties", {}) == {}
    assert not before["inputSchema"].get("required")
    assert after["inputSchema"]["properties"]["name"]["type"] == "string"
    assert after["annotations"]["destructiveHint"] is True
    stored = json.loads((evidence / "actual-core-schema-before-after.json").read_text())
    assert stored["after_with_pointer"]["tools_list_selected"] == result["after_with_pointer"]["tools_list_selected"]
