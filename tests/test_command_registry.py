"""Verify shared command metadata and dispatch without a connector or terminal."""

from collections.abc import Iterator, Mapping
from decimal import Decimal
from typing import cast

import pytest

from tksbrokerapi.command_registry import (
    CommandAccess,
    CommandInvocation,
    CommandOutcome,
    CommandRegistry,
    CommandSpec,
    InvalidCommand,
    OutcomeStatus,
    ParameterSpec,
    ParameterType,
    QueryCommandRegistry,
)
from tksbrokerapi.connectors.contract import Capability
from tksbrokerapi.projections import Deal, DealKind, Projection, QueryDeals


class Payment:
    """One exact payment fixture accepted by the existing deal projection."""

    amount = Decimal(-10)
    currency = "RUB"


class ChangingArguments(Mapping[str, object]):
    """Return a different value when a caller reads this mapping twice."""

    def __init__(self) -> None:
        self.reads = 0

    def __iter__(self) -> Iterator[str]:
        yield "days"

    def __len__(self) -> int:
        return 1

    def __getitem__(self, key: str) -> object:
        if key != "days":
            raise KeyError(key)

        self.reads += 1

        return 30 if self.reads == 1 else True


def _Registry(calls: list[tuple[str, object]]) -> CommandRegistry:
    """Build two application handlers whose invocation counts are observable."""

    def Overview() -> Projection:
        calls.append(("overview", ()))

        return Projection("overview", {"account": "fixture", "positions": ()})

    def Deals(days: int) -> Projection:
        calls.append(("deals", days))

        return QueryDeals((Deal("buy-1", DealKind.BUY, Payment(), posted=True),))

    return QueryCommandRegistry(Overview, Deals)


def test_EquivalentPythonBatchAndTextRequests() -> None:
    """Normalize overview and deals once per host and return equal typed results."""

    calls: list[tuple[str, object]] = []
    registry = _Registry(calls)
    all_capabilities = (Capability.PORTFOLIO, Capability.ACCOUNTS)

    overview_invocation = registry.Parse(("overview",))
    python_overview = registry.Invoke(overview_invocation, all_capabilities)
    batch_overview = registry.DispatchBatch((("--overview",),), all_capabilities)[0]
    text_overview = registry.DispatchText("-o", all_capabilities)

    assert tuple(overview_invocation.arguments) == ()
    assert batch_overview.status is text_overview.status is OutcomeStatus.OK
    assert python_overview == batch_overview.result == text_overview.result
    assert calls == [("overview", ())] * 3, "one host invoked the overview more than once"

    deals_invocation = registry.Parse(("deals", "30"))
    python_deals = registry.Invoke(deals_invocation, all_capabilities)
    batch_deals = registry.DispatchBatch((("--deals", "30"),), all_capabilities)[0]
    text_deals = registry.DispatchText("-d 30", all_capabilities)

    assert deals_invocation.arguments == {"days": 30}
    assert batch_deals.invocation and batch_deals.invocation.arguments == {"days": 30}
    assert text_deals.invocation and text_deals.invocation.arguments == {"days": 30}
    assert python_deals == batch_deals.result == text_deals.result
    assert calls[3:] == [("deals", 30)] * 3, "one host invoked the deal query more than once"


def test_MetadataIsStableAndPresentationNeutral() -> None:
    """Expose exact aliases, validation, capability, access, help and result type."""

    registry = _Registry([])
    overview, deals = registry.Commands()

    assert overview.Names == ("overview", "--overview", "-o")
    assert overview.capability is Capability.PORTFOLIO and overview.access is CommandAccess.READ
    assert overview.result_name == "overview" and overview.parameters == ()
    assert deals.Names == ("deals", "--deals", "-d")
    assert deals.capability is Capability.ACCOUNTS and deals.access is CommandAccess.READ
    assert deals.result_name == "deals"
    assert deals.parameters == (
        ParameterSpec("days", ParameterType.POSITIVE_INTEGER, True, "Look back this many calendar days."),
    )
    assert "structured" in overview.help and "structured" in deals.help


@pytest.mark.parametrize("tokens", [
    (),
    ("missing",),
    ("deals",),
    ("deals", "0"),
    ("deals", "01"),
    ("deals", "thirty"),
    ("deals", "1" * 5000),
    ("deals", "3651"),
    ("deals", "30", "extra"),
])
def test_InvalidInputMakesNoApplicationCall(tokens: tuple[str, ...]) -> None:
    """Reject names and arguments before reading any broker-backed application state."""

    calls: list[tuple[str, object]] = []
    outcome = _Registry(calls).Dispatch(tokens, (Capability.PORTFOLIO, Capability.ACCOUNTS))

    assert outcome.status is OutcomeStatus.INVALID and outcome.result is None and outcome.error
    assert calls == []


def test_UnknownCommandDoesNotEchoInput() -> None:
    """Keep a pasted credential or private identifier out of host diagnostics."""

    outcome = _Registry([]).Dispatch(("private-token",), (Capability.PORTFOLIO,))

    assert outcome.status is OutcomeStatus.INVALID and outcome.error == "unknown command"
    assert "private-token" not in outcome.error


def test_UnavailableCapabilityDoesNotCallHandlerAndHostSurvives() -> None:
    """Withhold an unsupported query and run the next valid command on the same host."""

    calls: list[tuple[str, object]] = []
    registry = _Registry(calls)
    unavailable, valid = registry.DispatchBatch(
        (("deals", "30"), ("overview",)),
        (Capability.PORTFOLIO,),
    )

    assert unavailable.status is OutcomeStatus.UNAVAILABLE
    assert unavailable.invocation and unavailable.invocation.arguments == {"days": 30}
    assert valid.status is OutcomeStatus.OK and valid.result and valid.result.name == "overview"
    assert calls == [("overview", ())]


def test_HandlerFailureIsSanitizedAndHostSurvives() -> None:
    """Do not leak an application exception or poison the next interactive request."""

    calls = 0

    def Overview() -> Projection:
        nonlocal calls
        calls += 1

        if calls == 1:
            raise RuntimeError("credential-private-value")

        return Projection("overview", {"attempt": calls})

    registry = QueryCommandRegistry(Overview, lambda _: QueryDeals(()))
    failed = registry.Dispatch(("overview",), (Capability.PORTFOLIO,))
    valid = registry.DispatchText("overview", (Capability.PORTFOLIO,))

    assert failed.status is OutcomeStatus.FAILED
    assert failed.error == "command failed: RuntimeError" and "private" not in failed.error
    assert valid.status is OutcomeStatus.OK and valid.result and valid.result.data["attempt"] == 2
    assert calls == 2


def test_ResultContractFailsClosed() -> None:
    """A handler cannot return a differently named or unstructured result."""

    def WrongType() -> Projection:
        """Claim the query type while returning an invalid runtime value."""

        return cast("Projection", {"name": "overview"})

    wrong_name = QueryCommandRegistry(
        lambda: Projection("deals", {}),
        lambda _: QueryDeals(()),
    ).Dispatch(("overview",), (Capability.PORTFOLIO,))
    wrong_type = QueryCommandRegistry(
        WrongType,
        lambda _: QueryDeals(()),
    ).Dispatch(("overview",), (Capability.PORTFOLIO,))

    assert wrong_name.status is wrong_type.status is OutcomeStatus.FAILED
    assert wrong_name.result is wrong_type.result is None


def test_ResultForgeryAndPostRegistrationMutationFailClosed() -> None:
    """Own metadata and reconstruct results before publishing them to a host."""

    calls = 0
    spec = CommandSpec(
        "probe", (), (), Capability.PORTFOLIO, CommandAccess.READ, "Read probe.", "probe",
    )

    def Probe(_: Mapping[str, object]) -> Projection:
        nonlocal calls
        calls += 1

        return Projection("probe", {})

    registry = CommandRegistry(((spec, Probe),))
    object.__setattr__(spec, "capability", Capability.ACCOUNTS)

    unavailable = registry.Dispatch(("probe",), (Capability.ACCOUNTS,))
    valid = registry.Dispatch(("probe",), (Capability.PORTFOLIO,))

    assert unavailable.status is OutcomeStatus.UNAVAILABLE
    assert valid.status is OutcomeStatus.OK
    assert calls == 1

    parsed = registry.Parse(("probe",))
    object.__setattr__(parsed.spec, "capability", Capability.ACCOUNTS)
    changed = registry.Dispatch(("probe",), (Capability.PORTFOLIO,))

    assert changed.status is OutcomeStatus.OK
    assert calls == 2

    with pytest.raises(InvalidCommand, match="owned"):
        registry.Invoke(parsed, (Capability.ACCOUNTS,))

    forged = object.__new__(Projection)
    object.__setattr__(forged, "name", "probe")
    object.__setattr__(forged, "data", {"private": object()})
    forged_registry = CommandRegistry(((CommandSpec(
        "probe", (), (), Capability.PORTFOLIO, CommandAccess.READ, "Read probe.", "probe",
    ), lambda _: forged),))
    forged_result = forged_registry.Dispatch(("probe",), (Capability.PORTFOLIO,))

    assert forged_result.status is OutcomeStatus.FAILED
    assert forged_result.result is None

    class ForgedProjection(Projection):
        """Skip the exact public result contract."""

    subclass_result = CommandRegistry(((CommandSpec(
        "probe", (), (), Capability.PORTFOLIO, CommandAccess.READ, "Read probe.", "probe",
    ), lambda _: ForgedProjection("probe", {})),)).Dispatch(("probe",), (Capability.PORTFOLIO,))

    assert subclass_result.status is OutcomeStatus.FAILED
    assert subclass_result.result is None


def test_NameAndAliasCollisionsRejectRegistration() -> None:
    """Refuse an alias that another adapter could resolve to a different operation."""

    first = CommandSpec(
        "first", ("shared",), (), Capability.PORTFOLIO, CommandAccess.READ, "Read first.", "first",
    )
    second = CommandSpec(
        "second", ("shared",), (), Capability.ACCOUNTS, CommandAccess.READ, "Read second.", "second",
    )

    with pytest.raises(ValueError, match="collision"):
        CommandRegistry(((first, lambda _: Projection("first", {})), (second, lambda _: Projection("second", {}))))


def test_ForeignOrMutableInvocationCannotBypassRegistry() -> None:
    """Bind parsed metadata to its owner and detach normalized arguments."""

    registry = _Registry([])
    invocation = registry.Parse(("deals", "30"))
    source = {"days": 30}
    copied = CommandInvocation(invocation.spec, source)
    source["days"] = 1

    with pytest.raises(TypeError):
        cast("dict[str, object]", copied.arguments)["days"] = 2

    assert copied.arguments == {"days": 30}

    foreign = _Registry([]).Parse(("deals", "30"))

    with pytest.raises(Exception, match="owned"):
        registry.Invoke(foreign, (Capability.ACCOUNTS,))

    with pytest.raises(ValueError, match="normalized"):
        CommandInvocation(invocation.spec, {"days": True})

    with pytest.raises(ValueError, match="parameter order"):
        CommandInvocation(invocation.spec, {})

    class ForgedInvocation(CommandInvocation):
        """Skip inherited validation to exercise the public trust boundary."""

        def __post_init__(self) -> None:
            pass

    subclass = ForgedInvocation(invocation.spec, {"days": True})

    with pytest.raises(TypeError, match="normalized"):
        registry.Invoke(subclass, (Capability.ACCOUNTS,))

    exact_forgery = object.__new__(CommandInvocation)
    object.__setattr__(exact_forgery, "spec", invocation.spec)
    object.__setattr__(exact_forgery, "arguments", {"days": True})

    with pytest.raises(ValueError, match="normalized"):
        registry.Invoke(exact_forgery, (Capability.ACCOUNTS,))


def test_InvocationValidatesAndRetainsOneArgumentSnapshot() -> None:
    """Do not validate one custom mapping read and retain a later one."""

    invocation = _Registry([]).Parse(("deals", "30"))
    source = ChangingArguments()
    copied = CommandInvocation(invocation.spec, source)

    assert source.reads == 1
    assert copied.arguments == {"days": 30}


def test_MalformedTextAndBatchNeverUseTerminalOrStdout(capsys: pytest.CaptureFixture[str]) -> None:
    """Return structured failures without a prompt, process exit or output side effect."""

    registry = _Registry([])
    malformed = registry.DispatchText("deals '30", (Capability.ACCOUNTS,))

    with pytest.raises(TypeError, match="batch"):
        registry.DispatchBatch("overview", (Capability.PORTFOLIO,))

    assert malformed == CommandOutcome(OutcomeStatus.INVALID, error="malformed command text")
    assert capsys.readouterr() == ("", "")


def test_InvalidMetadataFailsBeforeRegistration() -> None:
    """Reject ambiguous parameter ordering, aliases and untyped capability fields."""

    optional = ParameterSpec("optional", ParameterType.POSITIVE_INTEGER, False, "Optional value.")
    required = ParameterSpec("required", ParameterType.POSITIVE_INTEGER, True, "Required value.")

    with pytest.raises(ValueError, match="required"):
        CommandSpec(
            "bad", (), (optional, required), Capability.PORTFOLIO, CommandAccess.READ, "Bad order.", "bad",
        )

    with pytest.raises(ValueError, match="aliases"):
        CommandSpec(
            "bad", ("bad",), (), Capability.PORTFOLIO, CommandAccess.READ, "Bad aliases.", "bad",
        )

    for alias in ("bad alias", "--bad_name", "-long"):
        with pytest.raises(ValueError, match="alias"):
            CommandSpec(
                "bad", (alias,), (), Capability.PORTFOLIO, CommandAccess.READ, "Bad alias.", "bad",
            )

    with pytest.raises(TypeError, match="capability"):
        CommandSpec(
            "bad", (), (), cast("Capability", "portfolio"), CommandAccess.READ, "Bad capability.", "bad",
        )


def test_MetadataSubclassesCannotSkipOwnedValidation() -> None:
    """Reject metadata subclasses whose hooks bypass the frozen contracts."""

    class ForgedParameter(ParameterSpec):
        def __post_init__(self) -> None:
            pass

    forged_parameter = ForgedParameter(
        "bad name", ParameterType.POSITIVE_INTEGER, True, "Forged parameter.",
    )

    with pytest.raises(TypeError, match="parameters"):
        CommandSpec(
            "forged", (), (forged_parameter,), Capability.PORTFOLIO,
            CommandAccess.READ, "Forged command.", "forged",
        )

    class ForgedSpec(CommandSpec):
        def __post_init__(self) -> None:
            pass

    forged_spec = ForgedSpec(
        "bad name", (), (), Capability.PORTFOLIO,
        CommandAccess.READ, "Forged command.", "forged",
    )

    with pytest.raises(TypeError, match="metadata"):
        CommandRegistry(((forged_spec, lambda _: Projection("forged", {})),))
