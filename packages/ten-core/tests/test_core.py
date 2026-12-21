from __future__ import annotations

from tek_core.capabilities import ProviderCapabilities
from tek_core.core import TenCore
from tek_core.providers.base import ProviderAdapter, ProviderInfo
from tek_core.tuel import ExecutionRequest, ExecutionResult, ExecutionStatus


class FakeAdapter(ProviderAdapter):
    def __init__(self):
        super().__init__(ProviderInfo("fake", "Fake Provider", "fake"))
        self.requests = []

    def inspect(self):
        return ProviderCapabilities("fake", "Fake Provider", execution_method="fake")

    def execute(self, request):
        self.requests.append(request)
        return ExecutionResult(
            execution_id="exec_fake", status=ExecutionStatus.COMPLETED,
            exit_code=0, stdout="delegated", stderr="", duration_s=0,
            session_id=request.session_id,
        )


def test_core_delegates_inspection_and_execution_without_provider_conditionals():
    adapter = FakeAdapter()
    core = TenCore()
    core.register(adapter)
    assert core.inspect("fake").provider_id == "fake"
    result = core.execute("fake", ExecutionRequest(argv=("anything",), session_id="s1"))
    assert result.stdout == "delegated"
    assert adapter.requests[0].session_id == "s1"


def test_core_can_list_registered_provider_ids():
    core = TenCore()
    core.register(FakeAdapter())
    assert core.providers() == ("fake",)
