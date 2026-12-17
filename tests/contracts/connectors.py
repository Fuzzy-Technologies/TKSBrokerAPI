"""Provider-neutral read contract for connector fixtures."""

import pytest


def ExerciseRead(session, *, supported, unsupported, rejected, count_sends):
    """Prove local discovery and unsupported-operation rejection before one successful read."""

    before = count_sends()
    assert session.Supports(supported), "The connector did not advertise its implemented read."
    assert not session.Supports(unsupported), "The fixture advertised an unavailable operation."

    with pytest.raises(rejected):
        session.Invoke(unsupported, None)

    assert count_sends() == before, "Discovery or an unsupported operation reached the transport."
    value = session.Invoke(supported, None)
    assert count_sends() == before + 1, "The fixture read must issue exactly one request."

    return value
