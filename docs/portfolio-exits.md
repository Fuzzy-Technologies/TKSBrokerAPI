# Estimate a sale from one portfolio read

[Пример на русском](#пример-на-русском)

[Run the offline example](examples/portfolio_exits.py) from a checkout with the package installed.

```bash
python docs/examples/portfolio_exits.py --en
```

The example replaces the transport before opening the sandbox facade. It needs no credentials or network. Without a language flag the compact output is `scenario 50 500 495`. Five lots of ten shares use 50 of the 80 observed units. The supplied broker P&L is 500 RUB. At an assumed 110 RUB per share, proceeds after a 3 RUB fee are 5,497 RUB. Subtract the allocated purchase cost of 5,000 RUB and its 2 RUB fee to obtain 495 RUB before tax.

For fixed-income holdings, see [Bond reports](bond-reports.md) for the offline catalogue and CLI example.

## Contracts

- `ExitPlan(account, selections)` binds the caller's evidence to one provider, environment and account. Use the primary native identifier including its namespace. Supply whole lots, units per lot and the [allocated basis, scenario and optional broker mark](exit-profit.md) for exactly those units. Those evidence records carry only the raw identifier value, so one plan rejects distinct native identifiers from different namespaces when they share that value. Evidence clocks require Python's built-in fixed-offset timezone. The plan retains the sale offset for tariff dates and normalizes observation clocks to UTC. The portfolio read supplies holdings only. It does not derive a basis or a fee schedule.
- `trader.EstimateExits(plan)` reads once for all selections. A foreign scope fails before dispatch. Identical selections collapse in input order. Conflicting selections for one identifier are invalid. Use another plan on the same snapshot to change assumptions.
- `plan.Estimate(snapshot)` uses no session. Missing prices, unknown lots, duplicate holdings or incompatible evidence yield row reasons. A hypothetical quote cannot establish liquidity or available units. Inspect the complete calculation in `row.result`, including fee evidence and any limitations.
- `exits.Project()` returns standalone analytics. To add an optional `exit_estimates` block, call `exits.Project(overview)` with a [valued Overview](overview.md) from the same observation. The account and timestamp must match. Each holding needs a unique primary ID value, the same asset class and quantity, the same source ID when supplied and compatible known denominations. Repeated source IDs or overlapping instrument identities make the position ambiguous. Reservations never establish the quantity available to trade. Existing positions, totals and default serialization stay unchanged.

A scenario timestamp is an explicit assumption, with no promise of price freshness. It may precede the portfolio read or lie in the future. Tariff windows include their start date and exclude their end date, using the sale timestamp's offset. Two timestamps for the same instant can therefore describe different scenarios if their calendar dates differ. An observed broker mark must use the basis currency and fall between acquisition and the earlier of the scenario and snapshot times. A rejected mark is never displayed.

## Use the same observation for Overview and exit estimates

```bash
python docs/examples/portfolio_exits.py --overview --en
```

The example reads the synthetic portfolio and custody once each. It prints a NAV of 8,800 RUB and the same pre-tax estimate of 495 RUB.

Pass `include_exit_holdings=True` to `ReadTInvestOverviewSnapshot` to retain observed lot counts and listing aliases. Serialize the snapshot with `SerializeProjection`. To reload it, use `DeserializeProjection` and construct `Projection(saved["name"], saved["data"])`. Pass the restored snapshot and the same flag to `ReadTInvestOverviewSnapshot` to validate the replay without opening a transport. The example performs this round trip in memory.

Recover the normalized holdings with `PortfolioFromTInvestOverview(snapshot)` and pass them to `plan.Estimate(holdings)`. Build the valued report from the same observation with `QueryOverview(snapshot.data, Projection)` and attach the estimates with `exits.Project(overview)`. The calculation uses fee evidence supplied in the plan. A missing lot count yields `missing_lots`.

## Optional limit preview

Use `trader.PreviewOrderCost(request)` for a single buy or sell limit, or
`trader.EstimateExits(plan, preview_fees=True)` to read a sell preview for
each eligible holding that still lacks a fee. The default makes no preview
calls. Supplied fees, including zero and applicable schedules, take precedence.
The connector asks for a price without placing or changing an order.

A current preview must fall between the snapshot and the assumed sale on
the same UTC date. The quote may precede the assumed sale within that interval.
Use explicit fee scenarios for later dates. Applying a preview binds its estimated
charge to this observation and scenario. Inspect `row.preview` for the
original evidence or a failure reason. Missing or contradictory responses
leave the fee unknown. As a conservative reconciliation rule, the adapter
withholds a net sale estimate if independently priced proceeds differ from the
reported total. The aggregate commission is applied once.

A fresh bond preview reads `BondBy` on the selected endpoint to verify identity, current
nominal, currency, and lot size. The scenario and returned request keep the
percent quote. The preview sends the clean cash price per bond to `GetOrderPrice`
or `GetSandboxOrderPrice`. For example, 98% of a 1,000 RUB nominal sends 980 RUB.
The response's clean amount must cover every bond in the requested lots. A preview
requires explicit `extraBond.aciValue`, including zero. It applies the amount
once, using the broker total to establish whether the response is per bond or order-wide.
Any scenario accrual must agree with the confirmed order-wide amount. A zero
conversion field is unused for a bond whose nominal currency matches settlement.
Automatic preview is unavailable when these currencies differ because the
preview response supplies the conversion rate after dispatch.

Project the retained result again offline
with `exits.Project()`. A fresh `plan.Estimate(snapshot)` uses only the
original plan and snapshot, without copying a prior preview into a new scenario.

## Reproduce the read counts

```bash
python -m pytest -q --disable-socket tests/test_exit_preview.py -k ExitReadTrace
```

The test prints `ExitReadTrace` with the ordered calls, elapsed nanoseconds and peak
additional Python allocations in bytes. It uses 200 synthetic holdings, selects two
instruments and repeats one selection. Compare default holdings, estimates without
fees, opt-in previews and two offline projections. Timing and allocation figures vary
with the runner. Only request counts, selection and financial results are assertions.

## Пример на русском

Для облигаций смотри [пример отбора и вывода отчёта](ru/bond-reports.md).

В установленной рабочей копии запусти тот же [пример с тестовым транспортом](examples/portfolio_exits.py).

```bash
python docs/examples/portfolio_exits.py --ru
python docs/examples/portfolio_exits.py --overview --ru
```

В портфеле 80 акций. Для расчёта выбраны 5 лотов по 10 акций с условной ценой 110 ₽ за штуку. Без языкового флага строка `scenario 50 500 495` показывает объём в штуках, переданный результат брокера 500 ₽ и отдельную оценку до налогов 495 ₽. В ней учтены обе комиссии, 2 ₽ за покупку и 3 ₽ за продажу.

Метод `trader.EstimateExits(plan)` читает портфель один раз. Чтобы проверить другую цену, передай новый план в `new_plan.Estimate(exits.snapshot)`. Сеть для повторного расчёта не нужна. Поле `row.reasons` объясняет, почему результат или отдельный показатель недоступен. Цена сценария не гарантирует исполнение.

### Тот же снимок для обзора и оценки продажи

С флагом `--overview` пример получает портфель и остатки по одному разу. В выводе появится СЧА портфеля 8 800 ₽. Оценка до налога составит те же 495 ₽.

Флаг `include_exit_holdings=True` сохраняет в снимке количество лотов и идентификаторы инструмента. Сериализуйте снимок через `SerializeProjection`. При загрузке вызовите `DeserializeProjection` и создайте `Projection(saved["name"], saved["data"])`. Передайте восстановленный снимок и тот же флаг в `ReadTInvestOverviewSnapshot` для проверки без открытия транспорта. В примере запись и чтение выполняются в памяти.

Получите позиции через `PortfolioFromTInvestOverview(snapshot)` и передайте их в `plan.Estimate(holdings)`. Из того же снимка получите обзор через `QueryOverview(snapshot.data, Projection)` и добавьте оценку вызовом `exits.Project(overview)`. При отсутствии количества лотов строка получит причину `missing_lots`.

### Предварительная оценка комиссии

Для предварительной оценки комиссии вызывай `trader.EstimateExits(plan, preview_fees=True)`. Если комиссия уже задана, включая явный ноль, дополнительный запрос не нужен. Для покупки или продажи по лимитной цене отдельно доступен `trader.PreviewOrderCost(request)`. Оба метода оставляют заявки без изменений.

Предварительная комиссия действует для указанных цены и количества в день оценки по UTC. После применения она привязана к снимку и сценарию. Для будущих дат задай тариф явно. Поле `row.preview` содержит ответ или причину отказа.

Для предварительной оценки по облигации клиент проверяет через `BondBy` идентификатор, текущий номинал, валюту и число бумаг в лоте. В сценарии и сохранённом запросе остаётся цена в процентах. В `GetOrderPrice` или `GetSandboxOrderPrice` передаётся чистая цена одной бумаги в деньгах. Например, при 98% и номинале 1 000 ₽ отправляется цена 980 ₽. Чистая стоимость в ответе должна соответствовать всему числу бумаг. Ответ должен содержать `extraBond.aciValue` даже при нулевом НКД. Итог брокера позволяет проверить, указан ли НКД на бумагу или на всю заявку. НКД и общая комиссия учитываются по одному разу. Если НКД задан в сценарии, он должен совпасть с подтверждённым НКД на весь объём. Нулевой курс конвертации допустим при совпадении валюты номинала и расчётов. При разных валютах автоматическая оценка недоступна, поскольку курс приходит только в ответе на запрос.

Для повторного вывода без сети используй `exits.Project()`.
