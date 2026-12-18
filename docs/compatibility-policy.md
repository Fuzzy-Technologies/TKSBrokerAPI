# TKSBrokerAPI compatibility policy

Use the [1.6.287 inventory](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/195) to review the transition to 2.0. Preserve the public `tksbrokerapi.TKSBrokerAPI` and `tksbrokerapi.TradeRoutines` import paths, supported entry points and CLI aliases. Document each deliberate 2.0 break and its replacement in the [migration guide](migration.md) tracked by [issue #197](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/197).

## Public behavior

| Surface | What callers can rely on |
| --- | --- |
| Python | Documented imports, signatures, subclass hooks, return types, errors, units and side effects |
| CLI | Commands, aliases, defaults, exit codes and machine-readable stdout |
| Configuration | Keys, environment variables, precedence, credential scope and account selection |
| Serialized data | Schema version, field meaning, types, units, precision, timestamps and missing values |

Apply the same rules to documented provider capabilities and extensions. Internal helpers, raw broker payloads and visual layout are outside this contract. A provider change that affects public behavior still needs a migration note.

## Release decisions

Use semantic versioning for the public 2.x contract. Apply the highest required increment across all changes. Use these labels in both the [release notes](../CHANGELOG.md) and migration guidance.

| Label | Release | Example |
| --- | --- | --- |
| Compatible | Patch for a fix that restores documented behavior | Correct a rendering error while preserving exported amounts. |
| Compatible | Minor for an optional addition | Add an opt-in report format and keep the existing default. |
| Deprecated | Minor for the first notice | Keep an old spelling working while recommending its replacement. |
| Breaking | Major for any incompatible change | Change a quantity from lots to units, remove an alias or change the default account. |

The 2.0 packaging workflow numbers builds using its run number plus 200. With that number as `N`, a stable build is `2.0.N` and a development build is `2.0.devN`. Use the version from the verified artifact in the published notes.

Version serialized schemas independently. Give incompatible data a new schema version. An opt-in schema can ship in a minor release while the existing default and readers remain supported. Changing the default incompatibly or dropping a supported reader requires a major release.

## Deprecation and migration

1. Introduce and test the replacement. Announce the affected contract, first deprecated version and earliest removal version. Warn on use through Python `DeprecationWarning` or CLI stderr. Keep machine output clean.
2. Keep the old behavior working throughout the current major series. For example, an option deprecated in 2.1.0 remains usable through all later 2.x releases. The earliest removal is 3.0.0.
3. Keep a compatibility shim only when it preserves meaning, precision and side effects. If translation would guess an account, unit or trading intent, require an explicit choice in the new major version.
4. Before release, record the old and new behavior, affected versions, replacement, runnable before-and-after example and expected result for each breaking change. Link the matching migration entry from the release notes. Check both versions against the same controlled inputs.

For an offline alias check, compare `python -m tksbrokerapi.TKSBrokerAPI -h` and `python -m tksbrokerapi.TKSBrokerAPI --help` in the same installation. Both must show the same help and exit successfully without credentials.

## Legacy guide inventory

The 2.0 guide uses the [reviewed topic map](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/198#issuecomment-7682080646). Each row links to the original sections in both editions. The original guides remain available for 1.x.

| 2.0 guide topic | Original English sections | Исходные разделы на русском |
| --- | --- | --- |
| [Getting started](guide.md#getting-started) · [Начало работы](ru/guide.md#начало-работы) | [Introduction](1.x/README.md#introduction) · [Key features](1.x/README.md#key-features) · [Setup](1.x/README.md#setup) | [Введение](1.x/README_RU.md#введение) · [Основные возможности](1.x/README_RU.md#основные-возможности) · [Как установить](1.x/README_RU.md#как-установить) |
| [First sandbox session](guide.md#first-sandbox-session) · [Первая сессия в песочнице](ru/guide.md#первая-сессия-в-песочнице) | [Auth](1.x/README.md#auth) · [Token](1.x/README.md#token) · [Sandbox](1.x/README.md#sandbox) · [User account ID](1.x/README.md#user-account-id) | [Аутентификация](1.x/README_RU.md#аутентификация) · [Токен](1.x/README_RU.md#токен) · [Песочница](1.x/README_RU.md#песочница) · [Идентификатор счёта пользователя](1.x/README_RU.md#идентификатор-счёта-пользователя) |
| [CLI reference](guide.md#cli-reference) · [Справка по CLI](ru/guide.md#справка-по-cli) | [Reference](1.x/README.md#reference) · [🚀 How to launch](1.x/README.md#-how-to-launch) · [💡 Platform Overview](1.x/README.md#-platform-overview) · [⚙️ Options](1.x/README.md#%EF%B8%8F-options) · [🛠 Commands](1.x/README.md#-commands) · [🔍 Market Data](1.x/README.md#-market-data) · [📊 Reports and History](1.x/README.md#-reports-and-history) · [📈 Historical Data](1.x/README.md#-historical-data) · [📤 Trading Operations](1.x/README.md#-trading-operations) · [Usage examples](1.x/README.md#usage-examples) · [Command line](1.x/README.md#command-line) | [Справка по ключам](1.x/README_RU.md#справка-по-ключам) · [🚀 Как запустить](1.x/README_RU.md#-как-запустить) · [💡 Обзор платформы](1.x/README_RU.md#-обзор-платформы) · [⚙️ Опции](1.x/README_RU.md#%EF%B8%8F-опции) · [🛠 Команды](1.x/README_RU.md#-команды) · [🔍 Рыночные данные](1.x/README_RU.md#-рыночные-данные) · [📊 Отчёты и история](1.x/README_RU.md#-отчёты-и-история) · [📈 Исторические данные](1.x/README_RU.md#-исторические-данные) · [📤 Торговые операции](1.x/README_RU.md#-торговые-операции) · [Примеры использования](1.x/README_RU.md#примеры-использования) · [Из командной строки](1.x/README_RU.md#из-командной-строки) |
| [Instruments and quotes](guide.md#instruments-and-quotes) · [Инструменты и котировки](ru/guide.md#инструменты-и-котировки) | [Local cache](1.x/README.md#local-cache) · [Get a list of all instruments available for trading](1.x/README.md#get-a-list-of-all-instruments-available-for-trading) · [Find an instrument](1.x/README.md#find-an-instrument) · [Get information about an instrument](1.x/README.md#get-information-about-an-instrument) · [Request Depth of Market with a specified depth](1.x/README.md#request-depth-of-market-with-a-specified-depth) · [Request a table of the latest up-to-date prices for a list of instruments](1.x/README.md#request-a-table-of-the-latest-up-to-date-prices-for-a-list-of-instruments) | [Локальный кэш данных](1.x/README_RU.md#локальный-кэш-данных) · [Получить список всех доступных для торговли инструментов](1.x/README_RU.md#получить-список-всех-доступных-для-торговли-инструментов) · [Найти инструмент](1.x/README_RU.md#найти-инструмент) · [Получить информацию по инструменту](1.x/README_RU.md#получить-информацию-по-инструменту) · [Запросить стакан цен с заданной глубиной](1.x/README_RU.md#запросить-стакан-цен-с-заданной-глубиной) · [Запросить таблицу последних актуальных цен для списка инструментов](1.x/README_RU.md#запросить-таблицу-последних-актуальных-цен-для-списка-инструментов) |
| [Portfolio and exports](guide.md#portfolio-and-exports) · [Портфель и экспорт](ru/guide.md#портфель-и-экспорт) | [Get the current portfolio and asset allocation statistics](1.x/README.md#get-the-current-portfolio-and-asset-allocation-statistics) | [Получить текущий портфель пользователя и статистику распределения активов](1.x/README_RU.md#получить-текущий-портфель-пользователя-и-статистику-распределения-активов) |
| [Account reports](guide.md#account-reports) · [Отчёты по счёту](ru/guide.md#отчёты-по-счёту) | [Get a report on operations with a portfolio for a specified period](1.x/README.md#get-a-report-on-operations-with-a-portfolio-for-a-specified-period) · [Find out the balance of funds available for withdrawal](1.x/README.md#find-out-the-balance-of-funds-available-for-withdrawal) · [Get user and account information](1.x/README.md#get-user-and-account-information) | [Получить отчёт по операциям с портфелем за указанный период](1.x/README_RU.md#получить-отчёт-по-операциям-с-портфелем-за-указанный-период) · [Узнать доступный для вывода остаток средств в различных валютах](1.x/README_RU.md#узнать-доступный-для-вывода-остаток-средств-в-различных-валютах) · [Получить информацию о пользователе и счетах](1.x/README_RU.md#получить-информацию-о-пользователе-и-счетах) |
| [Trading](guide.md#trading) · [Торговля](ru/guide.md#торговля) | [Make a deal on the market](1.x/README.md#make-a-deal-on-the-market) · [Open a pending limit or stop order](1.x/README.md#open-a-pending-limit-or-stop-order) · [Cancel orders and close positions](1.x/README.md#cancel-orders-and-close-positions) | [Совершить сделку по рынку](1.x/README_RU.md#совершить-сделку-по-рынку) · [Открыть отложенный лимитный или стоп-ордер](1.x/README_RU.md#открыть-отложенный-лимитный-или-стоп-ордер) · [Отменить ордера и закрыть позиции](1.x/README_RU.md#отменить-ордера-и-закрыть-позиции) |
| [History and bonds](guide.md#history-and-bonds) · [История и облигации](ru/guide.md#история-и-облигации) | [Download historical data in OHLCV-candles format](1.x/README.md#download-historical-data-in-ohlcv-candles-format) · [Get extended bonds data](1.x/README.md#get-extended-bonds-data) · [Build a bond payment calendar](1.x/README.md#build-a-bond-payment-calendar) | [Скачать исторические данные в формате OHLCV-свечей](1.x/README_RU.md#скачать-исторические-данные-в-формате-ohlcv-свечей) · [Получить обогащённые данные по облигациям](1.x/README_RU.md#получить-обогащённые-данные-по-облигациям) · [Построить календарь выплат по облигациям](1.x/README_RU.md#построить-календарь-выплат-по-облигациям) |
| [Python walkthroughs](guide.md#python-walkthroughs) · [Практические примеры на Python](ru/guide.md#практические-примеры-на-python) | [Module import](1.x/README.md#module-import) · [Abstract scenario implementation example](1.x/README.md#abstract-scenario-implementation-example) · [Using in Jupyter Notebook](1.x/README.md#using-in-jupyter-notebook) · [Anomaly Volumes Detector](1.x/README.md#anomaly-volumes-detector) | [Как Python API через импорт модуля TKSBrokerAPI](1.x/README_RU.md#как-python-api-через-импорт-модуля-tksbrokerapi) · [Пример реализации абстрактного сценария](1.x/README_RU.md#пример-реализации-абстрактного-сценария) · [Использование в Jupyter Notebook](1.x/README_RU.md#использование-в-jupyter-notebook) · [Детектор аномальных объёмов](1.x/README_RU.md#детектор-аномальных-объёмов) |
