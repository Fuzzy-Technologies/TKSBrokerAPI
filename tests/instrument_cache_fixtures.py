"""Seed a dated, complete cache for tests that do not exercise catalogue retrieval."""

from pathlib import Path
from tempfile import NamedTemporaryFile

from tksbrokerapi.instrument_cache import InstrumentCache
from tksbrokerapi.TKSEnums import TKS_INSTRUMENTS, TKS_PRODUCTION_REST_URL, TKS_SANDBOX_REST_URL


def WriteCatalogueCache(path, catalogue=None, *, sandbox=True):
    """Publish the current format in the fixture's broker environment."""

    records = {section: {} for section in TKS_INSTRUMENTS}
    if catalogue is None:
        catalogue = {"Shares": {"DEMO": {"figi": "DEMO", "lot": 1}}}
    for section, rows in catalogue.items():
        records[section] = {key: {"ticker": key, **row} for key, row in rows.items()}

    target = Path(path)
    scope = TKS_SANDBOX_REST_URL if sandbox else TKS_PRODUCTION_REST_URL
    payload = InstrumentCache(target, scope=scope).Serialize(records)
    temporary = None
    try:
        # A same-size edit can share the previous file's timestamp on Windows.
        with NamedTemporaryFile(dir=target.parent, mode="w", encoding="utf-8", delete=False) as staging:
            temporary = Path(staging.name)
            staging.write(payload)
        temporary.replace(target)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def PublishCatalogueFixture(client):
    """Reload an edited fixture before exercising a selected operation."""

    WriteCatalogueCache(client.iListDumpFile, client.iList, sandbox=client.server == TKS_SANDBOX_REST_URL)
    client._RefreshInstrumentCatalogue()
