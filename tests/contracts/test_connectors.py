"""Verify the same read contract for independent providers using local fixture sessions."""

from unittest.mock import Mock

import pytest

from .connectors import ExerciseRead


@pytest.mark.parametrize(("operation", "identity"), [("holdings", "symbol"), ("portfolio", "native-id")])
def test_ProviderNeutralRead(operation, identity):
    """Keep the test helper independent of broker names, SDKs and identifier conventions."""

    send = Mock(return_value={identity: "synthetic"})

    def Invoke(key, request):
        """Reject unknown operations before consulting the fake transport."""

        if key != operation:
            raise LookupError("unsupported operation")

        return send(request)

    session = Mock()
    session.Supports.side_effect = lambda key: key == operation
    session.Invoke.side_effect = Invoke
    snapshot = ExerciseRead(
        session, supported=operation, unsupported="missing", rejected=LookupError, count_sends=lambda: send.call_count,
    )

    assert snapshot == {identity: "synthetic"}, "The read helper assumed a particular provider identifier."


def test_ContractCatchesHiddenDiscoveryTraffic():
    """Prove that a provider using I/O during discovery fails the reusable check."""

    session = Mock()
    session.Supports.side_effect = [True, False]
    session.Invoke.side_effect = LookupError("unsupported operation")

    with pytest.raises(AssertionError, match="reached the transport"):
        ExerciseRead(
            session, supported="read", unsupported="missing", rejected=LookupError, count_sends=lambda: session.Supports.call_count,
        )
