import pytest
from fastapi import HTTPException

from app.agent_runtime.registry import AgentRegistry, default_agent_registry


def test_default_registry_defines_four_assistants_and_only_two_are_enabled():
    registry = default_agent_registry()
    assert tuple(item["id"] for item in registry.public_capabilities()) == ("general", "document", "medical", "financial")
    assert registry.resolve("general", "general.direct").execution_modes == ("direct",)
    assert registry.resolve("document", "document.auto").execution_modes == ("standard", "agentic", "auto")
    with pytest.raises(HTTPException):
        registry.resolve("medical", "medical.preview")
    with pytest.raises(HTTPException):
        registry.resolve("financial")


def test_registry_rejects_duplicate_and_incomplete_definitions():
    registry = default_agent_registry()
    definition = registry.resolve("general")
    with pytest.raises(ValueError, match="Duplicate assistant"):
        AgentRegistry((definition, definition, registry.resolve("document"),
                       registry._definitions["medical"], registry._definitions["financial"]))
    with pytest.raises(ValueError, match="all four"):
        AgentRegistry((definition,))


def test_registry_rejects_unsupported_workflow_combinations():
    registry = default_agent_registry()
    with pytest.raises(HTTPException, match="not supported"):
        registry.resolve("general", "document.agentic")
    with pytest.raises(ValueError, match="without an enabled"):
        registry.validate_workflows(("general.direct", "arbitrary.workflow"))
    with pytest.raises(ValueError, match="without an enabled"):
        registry.validate_workflows(("general.direct", "medical.preview"))
    registry.validate_workflows(("general.direct", "document.standard", "document.agentic", "document.auto"))


def test_definition_is_frozen_after_construction():
    definition = default_agent_registry().resolve("general")
    with pytest.raises((AttributeError, TypeError)):
        definition.display_name = "Changed"  # type: ignore[misc]
