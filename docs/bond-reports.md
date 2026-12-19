# Selecting and replaying bond reports

[Русский](ru/bond-reports.md) · [Portfolio exits](portfolio-exits.md)

The legacy `ExtendBondsData(instruments, xlsx=False)` signature and the existing bond and calendar flags still work. For a catalogue-only read or a reusable projection, select rows before collecting optional details. A public projection can also be supplied to `ExtendBondsData(report)` or, for one listing, `ShowInstrumentInfo(report, show=False)`.

Legacy broker enrichment is sequential by default. Opt in to bounded parallel reads with
`ExtendBondsData(instruments, workers=N)` or `--bonds-xlsx ... --bond-workers N`. The limit must be a positive integer. Unique listings keep input order, each worker isolates its request fields, and a failed read leaves an existing workbook unchanged. Parallel collection changes neither exact intermediate values nor final currency display rules.

## Offline example

Run the [offline example](examples/bond_report.py) with the installed package. The synthetic time is the observation time. No historical effective date is inferred.

Choose a directory without an existing `bonds.json` file. The example creates the file and verifies that the observed values survive reload.

```shell
python docs/examples/bond_report.py
tksbrokerapi bonds bonds.json --instrument-id sample-1 --format markdown
tksbrokerapi bonds bonds.json --format xlsx --output bonds.xlsx
```

## Choosing the reads

With a caller-supplied read transport factory, `ReadBondReport(config, factory, selection=BondCatalogue(include_all=True))` requests all bonds once. The default catalogue includes base instruments. Pass `catalogue=` to reuse a scoped capture. Select with `instruments=` (UID, FIGI, ISIN or ticker) and an optional `predicate=` on normalized terms. Tickers may select several listings. A repeated native identity is read once. An empty selection makes no detail requests.

| Group | Additional reads per selected listing |
| --- | --- |
| Empty tuple | None |
| `detail` | One BondBy lookup |
| `asset` | One GetAssetBy per distinct known asset |
| `market` | One level of GetOrderBook |
| `coupons` | One GetBondCoupons where a FIGI is known |
| `pricing` | Market and coupons once, including when requested together |

For example, use `groups=("detail", "pricing")`. Settlement defaults to the UTC catalogue capture day. Set `settlement=` explicitly for a different date. Set `assume_entitled=True` only if a missing record date can be treated as entitlement. No yield is inferred from incomplete or unsupported cash flows. A failed detail lookup retains the catalogue row with an error. Rejected catalogue entries are identified by their source index in `issues`.

## Reading the result

- Use the namespace and instrument ID for joins. The table keeps exact decimals, individual flags, repeated ratings and source times. Logo names and release links remain data. Renderers never resolve them.
- Bid, ask, last, close and both limits retain the percentage of current par in the corresponding `Percent` field. The cash column is per security, excluding accrued interest. A missing quote or incompatible currency leaves the cash value and its currency empty with a reason.
- JSON, YAML and XML are versioned interchange formats. Console, Markdown, HTML, CSV and workbook output use field paths, including array indexes for ratings and coupons. The projection workbook writes literal text for exact amounts and long IDs. The legacy ticker-indexed workbook retains its numeric display cells.
- Original adapter evidence stays in the account-scoped capture. Supply the matching `client_scope=config.account` only to inspect the separate private projection, including required tests, client rates and coefficients. Public bond exports reject that projection.

## Command status

Success returns `0`. Errors go to stderr with `2 PLATFORM_USAGE` for invalid arguments or an unknown selection, `8 PLATFORM_INVALID_DATA` for a malformed or private snapshot and `9 PLATFORM_IO_ERROR` for file or stream failures. No broker connection is required. Choose a separate output path. Never substitute a private snapshot for the public JSON.
