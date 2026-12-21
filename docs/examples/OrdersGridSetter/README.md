# Orders Grid Setter

[Документация на русском](#установщик-сетки-ордеров)

<a href="../../1.x/README.md" target="_blank"><img src="../../media/TKSBrokerAPI-Logo-neon.png" alt="TKSBrokerAPI-Logo" width="780" /></a>

**T**echnologies · **K**nowledge · **S**cience

[![task](https://badgen.net/badge/issue/14/red)](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/14)
[![gift](https://badgen.net/badge/gift/donate/green)](https://yoomoney.ru/fundraise/4WOyAgNgb7M.230111)

- [Description](#description)
  - [Concept](#concept)
  - [Launch](#launch)
  - [Auth](#auth)
  - [Methods](#methods)
  - [Run examples](#run-examples)


## Description

**[Orders Grid Setter](./TKSOrdersGridSetter.py)** calculates limit or stop grids with a configured step and lot count. It prepares dry runs and submits SELL grids in parallel across tickers. With order submission enabled, the example attempts at most one BUY for the selected account per run.

The speed of placing orders is limited by the [broker's limits](https://tinkoff.github.io/investAPI/limits/) for working via the API. In fact, in this scenario it takes ~0.25 ± 0.05 seconds to open one order on average, excluding timeouts for connecting to the broker’s server.

### Concept

It will be easier to understand how the scenario works in the illustration below.

<a href="../../1.x/README.md" target="_blank"><img src="../../media/OrdersGridSetter.png" alt="OrdersGridSetter" width="1200" /></a>

The example uses the order book and configured percentage offset to calculate the first grid price. A 0% offset starts at the current price. The grid step sets the distance to subsequent orders.

After the first BUY attempt, check the original order, current positions, and available and blocked cash with the broker in the same environment and account before another BUY. A full or partial fill changes buying power. A pending order can still fill, and an ambiguous acknowledgement requires checking order state. Futures BUY is paused because the example has no independent source of current collateral.

This behavior applies to Orders Grid Setter. The historical [`scenario1.py`](../scenario1.py) and [`scenario1a.py`](../scenario1a.py) teaching scripts read portfolio snapshots and lack reconciliation of buying power against fills.

### Launch

Create the local file from [the empty credential template](./secrets.example.yaml) before the first run. The command below uses exclusive creation, so it leaves an existing local file intact. Keep the template free of credentials. The example reads `secrets.yaml` even if you supply credentials through environment variables.

All parameters for order grid are configured in two configuration files: [`config.yaml`](./config.yaml) and `secrets.yaml`, which must be present next to the script [`TKSOrdersGridSetter.py`](./TKSOrdersGridSetter.py). All configuration parameters are commented in detail. In fact, the parameters are the same as the command parameters for opening orders using the TKSBrokerAPI platform, only they are applied at once to many specified instruments. See also: "[How to parametrize and open a pending limit or stop order using the TKSBrokerAPI platform](../../1.x/README.md#open-a-pending-limit-or-stop-order)".

Use a fresh Python 3.14 or 3.15 environment for 2.0. The default `sandbox: true` in `config.yaml` sends all requests to the sandbox. Keep `testMode: True` for a dry run.

For 2.0, set `TKS_SANDBOX_TOKEN` and `TKS_ACCOUNT_ID` before launch. In an existing `secrets.yaml`, change `userToken: ""` to `userToken: null`.

Install the stable wheel and check its version.

```sh
python3 -m pip install --only-binary=tksbrokerapi "tksbrokerapi>=2.0,<2.1"
python3 -c "from importlib.metadata import version; print(version('tksbrokerapi'))"
```

Find the [release with the same tag](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/releases), unpack **Source code (zip)** and start in the extracted project root.

```commandline
cd docs/examples/OrdersGridSetter
python3 -m pip install -r requirements.txt
python3 -c "from pathlib import Path; p = Path('secrets.yaml'); p.exists() or p.open('xb').write(Path('secrets.example.yaml').read_bytes())"
python3 TKSOrdersGridSetter.py config.yaml secrets.yaml
```

If you're using default names `config.yaml` and `secrets.yaml`, then they can be omitted in `python3 TKSOrdersGridSetter.py` command.

### Auth

Use environment variables or the ignored local `secrets.yaml` file. The following settings are available.

* `userToken` — use unquoted `null` to read `TKS_SANDBOX_TOKEN` for `sandbox: true` or `TKS_API_TOKEN` for live access. An explicit token takes precedence. An empty string is invalid in 2.0.
* `userAccount` — use a virtual account ID for the default sandbox mode or leave `""` to read `TKS_ACCOUNT_ID`.

[Create a sandbox token](https://developer.tbank.ru/invest/intro/intro/token) and set `TKS_SANDBOX_TOKEN` in your 2.0 environment. Run `tksbrokerapi --sandbox --accounts` to find the virtual account ID. The CLI does not read `secrets.yaml`.

### Methods

* The `ConfigDecorator()` method is a wrapper (decorator) for loading configuration files and secrets and for parameterizing the Trade Manager.
    - Decorator `ConfigDecorator()`:
      - loads settings from configuration files,
      - checks the number of CPU available for parallelization,
      - launches the Trade Manager with defined settings.

* The `TradeManager()` method is a manager for initializing, launching and managing parallel pipelines, on which will be trade for a specific set of tickers.
    - Manager `TradeManager()`:
      - initializes the reporter (an instance of the `TinkoffBrokerServer()` class for generating reports),
      - updates the cache for instruments once and gets the user's portfolio so that they are not updated on each pipeline once again,
      - sends dry runs and SELL grids to parallel pipelines,
      - routes BUY submissions through one pipeline across all configured tickers.

* The `TradeScenario()` class contains methods for implementing the trading scenario logic. It has two important methods: `Run()` and `Steps()`.
    - `Run()` is a runner of trade steps for all given instruments tickers.
    - `Steps()` is a section for implementing the steps of the trading scenario for one current instrument.

### Run examples

```commandline
test@srv:/projects/TKSBrokerAPI/docs/examples/OrdersGridSetter$ python3 TKSOrdersGridSetter.py

TKSOrdersGridSetter.pyL:355  INFO    [2023-09-20 17:11:45,596] >>> Scenario runs: [John Doe] [**********] [Test account] [TKSOrdersGridSetter] 
TKSOrdersGridSetter.pyL:388  INFO    [2023-09-20 17:11:45,754] [John Doe] [Test account] [TKSOrdersGridSetter] All pipelines initialized, count: [2], tickers for trading:
[1]: ['YNDX']
[2]: ['SBER']
TKSOrdersGridSetter.pyL:190  INFO    [2023-09-20 17:11:45,890] [Test mode] [SBER] Prepared tasks for opening orders grid:
| No. | Operation | orderType | lots   | targetPrice  | limitPrice | stopType | expDate             |
|-----|-----------|-----------|--------|--------------|------------|----------|---------------------|
| 1   | Sell      | Stop      | 1      | 259.24       | 0          | TP       | Undefined           |
| 2   | Sell      | Stop      | 1      | 259.49       | 0          | TP       | Undefined           |
| 3   | Sell      | Stop      | 1      | 259.75       | 0          | TP       | Undefined           |
| 4   | Sell      | Stop      | 1      | 260.0        | 0          | TP       | Undefined           |
| 5   | Sell      | Stop      | 1      | 260.26       | 0          | TP       | Undefined           |
TKSOrdersGridSetter.pyL:259  INFO    [2023-09-20 17:11:45,890] [2] [John Doe] [**********] [Test account] [TKSOrdersGridSetter] [SBER] [success] [Test mode] Only orders parameters were calculated. Real orders do not opening!
TKSOrdersGridSetter.pyL:190  INFO    [2023-09-20 17:11:45,899] [Test mode] [YNDX] Prepared tasks for opening orders grid:
| No. | Operation | orderType | lots   | targetPrice  | limitPrice | stopType | expDate             |
|-----|-----------|-----------|--------|--------------|------------|----------|---------------------|
| 1   | Sell      | Stop      | 1      | 2483.8       | 0          | TP       | Undefined           |
| 2   | Sell      | Stop      | 1      | 2486.2       | 0          | TP       | Undefined           |
| 3   | Sell      | Stop      | 1      | 2488.8       | 0          | TP       | Undefined           |
| 4   | Sell      | Stop      | 1      | 2491.2       | 0          | TP       | Undefined           |
| 5   | Sell      | Stop      | 1      | 2493.6       | 0          | TP       | Undefined           |
TKSOrdersGridSetter.pyL:259  INFO    [2023-09-20 17:11:45,899] [1] [John Doe] [**********] [Test account] [TKSOrdersGridSetter] [YNDX] [success] [Test mode] Only orders parameters were calculated. Real orders do not opening!
TKSOrdersGridSetter.pyL:404  INFO    [2023-09-20 17:11:45,901] >>> Scenario operations completed for all instruments: [John Doe] [Test account] [TKSOrdersGridSetter] 
```

🚀 Good luck for you in trade automation! And profit!

If the scenario was useful to you, you can donate authors using the link: https://yoomoney.ru/fundraise/4WOyAgNgb7M.230111

[![gift](https://badgen.net/badge/gift/donate/green)](https://yoomoney.ru/fundraise/4WOyAgNgb7M.230111)


---


# Установщик сетки ордеров

[See doc in English](#orders-grid-setter)

<a href="../../1.x/README_RU.md" target="_blank"><img src="../../media/TKSBrokerAPI-Logo-neon.png" alt="TKSBrokerAPI-Logo" width="780" /></a>

**T**echnologies · **K**nowledge · **S**cience

[![task](https://badgen.net/badge/issue/119/red)](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/119)
[![gift](https://badgen.net/badge/gift/donate/green)](https://yoomoney.ru/fundraise/4WOyAgNgb7M.230111)

- [Описание](#описание)
  - [Концепция](#концепция)
  - [Запуск](#запуск)
  - [Авторизация](#авторизация)
  - [Основные методы](#основные-методы)
  - [Примеры запуска](#примеры-запуска)


## Описание

**[Установщик сетки ордеров](./TKSOrdersGridSetter.py)** рассчитывает сетку лимитных или стоп-ордеров с заданным шагом и количеством лотов. Тестовые расчёты и отправка сеток SELL выполняются параллельно по тикерам. При включённой отправке ордеров сценарий делает максимум одну попытку BUY на выбранном счёте за запуск.

Скорость выставления ордеров ограничена [лимитами брокера](https://tinkoff.github.io/investAPI/limits/) на работу через API. По факту, в данном сценарии в среднем получается ~0.25 ± 0.05 секунды на открытие одного ордера (без учёта таймаутов на подключения к серверу брокера).

### Концепция

Понять, как работает сценарий, будет легче на иллюстрации ниже.

<a href="../../1.x/README_RU.md" target="_blank"><img src="../../media/OrdersGridSetter.png" alt="OrdersGridSetter" width="1200" /></a>

Сценарий рассчитывает цену первого ордера по стакану и заданному процентному отклонению. При отклонении 0% сетка начинается с текущей цены. Шаг сетки задаёт расстояние до следующих ордеров.

После первой попытки BUY сверьте у брокера исходную заявку, текущие позиции, доступные и заблокированные средства в той же среде и на том же счёте перед следующей покупкой. Полное или частичное исполнение меняет доступные средства. Отложенная заявка ещё может исполниться, а неоднозначный ответ требует сверки статуса. BUY фьючерса приостановлен, поскольку сценарий не получает независимое подтверждение актуального гарантийного обеспечения.

Это поведение относится к Orders Grid Setter. Учебные скрипты [`scenario1.py`](../scenario1.py) и [`scenario1a.py`](../scenario1a.py) читают снимки портфеля без сверки доступных средств с исполненными сделками.

### Запуск

Перед первым запуском создай локальный файл из [шаблона без ключей](./secrets.example.yaml). Команда ниже сохраняет существующий локальный файл. Оставь шаблон пустым. Пример читает `secrets.yaml`, даже если токен и идентификатор счёта заданы через переменные окружения.

Все параметры для сетки ордеров настраиваются в двух конфигурационных файлах: [`config.yaml`](./config.yaml) и `secrets.yaml`, которые должны присутствовать рядом со скриптом [`TKSOrdersGridSetter.py`](./TKSOrdersGridSetter.py). Все параметры конфигурации подробно прокомментированы. По сути, параметры такие же, как и параметры команды для открытия ордеров с помощью платформы TKSBrokerAPI, только они применяются сразу для множества заданных инструментов. Смотрите также: "[Как параметризовать и открыть отложенный лимит или стоп-ордер с помощью платформы TKSBrokerAPI](../../1.x/README_RU.md#открыть-отложенный-лимитный-или-стоп-ордер)".

Для пробного запуска оставьте `testMode: True`. Для 2.0 создайте отдельное окружение с Python 3.14 или 3.15. По умолчанию параметр `sandbox: true` в `config.yaml` направляет все запросы на сервер песочницы.

Для запуска в 2.0 задайте `TKS_SANDBOX_TOKEN` и `TKS_ACCOUNT_ID`. Если уже есть файл `secrets.yaml`, замените в нём `userToken: ""` на `userToken: null`.

Установите стабильный wheel и проверьте его версию.

```sh
python3 -m pip install --only-binary=tksbrokerapi "tksbrokerapi>=2.0,<2.1"
python3 -c "from importlib.metadata import version; print(version('tksbrokerapi'))"
```

Откройте [релиз с тем же тегом](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/releases), распакуйте **Source code (zip)** и перейдите в корень архива.

```commandline
cd docs/examples/OrdersGridSetter
python3 -m pip install -r requirements.txt
python3 -c "from pathlib import Path; p = Path('secrets.yaml'); p.exists() or p.open('xb').write(Path('secrets.example.yaml').read_bytes())"
python3 TKSOrdersGridSetter.py config.yaml secrets.yaml
```

Если используются дефолтные файлы конфигурации `config.yaml` и `secrets.yaml`, то в команде `python3 TKSOrdersGridSetter.py` их можно не указывать.

### Авторизация

Используй переменные окружения или локальный файл `secrets.yaml`, который Git игнорирует. Доступны следующие параметры.

* `userToken` — оставьте `null` без кавычек, чтобы при `sandbox: true` клиент читал `TKS_SANDBOX_TOKEN`, а для реального счёта — `TKS_API_TOKEN`. Токен из файла имеет приоритет. Пустая строка в 2.0 вызовет ошибку.
* `userAccount` — для песочницы укажите идентификатор виртуального счёта или оставьте `""`, чтобы клиент прочитал `TKS_ACCOUNT_ID`.

[Выпустите токен песочницы](https://developer.tbank.ru/invest/intro/intro/token) и задайте его в `TKS_SANDBOX_TOKEN` в окружении 2.0. Чтобы узнать идентификатор виртуального счёта, выполните `tksbrokerapi --sandbox --accounts`. CLI не читает `secrets.yaml`.

### Основные методы

* Метод `ConfigDecorator()` — это обёртка (декоратор) для загрузки файлов конфигурации и секретов, а также для параметризации Торгового Менеджера.
    - Декоратор `ConfigDecorator()`:
      - загружает настройки из файлов конфигурации,
      - проверяет количество доступных для распараллеливания запросов CPU,
      - запускает Торгового Менеджера с загруженными настройками.

* Метод `TradeManager()` — это менеджер для инициализации, запуска и управления параллельными конвейерами, на которых будет идти торговля по заданному набору тикеров.
    - Менеджер `TradeManager()`:
      - инициализирует репортер (экземпляр класса `TinkoffBrokerServer()` для генерации отчётов),
      - однократно обновляет кеш по инструментам и получает портфель пользователя, чтобы они не обновлялись на каждом конвейере лишний раз,
      - отправляет тестовые расчёты и сетки SELL в параллельные конвейеры,
      - выполняет отправку BUY через один конвейер для всех настроенных тикеров.

* Класс `TradeScenario()` содержит методы для реализации логики торгового сценария. Он содержит два основных метода: `Run()` и `Steps()`.
    - `Run()` — это метод для запуска сценария итеративно по всем указанным тикерам инструментов.
    - `Steps()` — это раздел с описанием, реализацией и запуском отдельных шагов торгового сценария для одного инструмента.

### Примеры запуска

```commandline
test@srv:/projects/TKSBrokerAPI/docs/examples/OrdersGridSetter$ python3 TKSOrdersGridSetter.py

TKSOrdersGridSetter.pyL:355  INFO    [2023-09-20 17:11:45,596] >>> Scenario runs: [John Doe] [**********] [Test account] [TKSOrdersGridSetter] 
TKSOrdersGridSetter.pyL:388  INFO    [2023-09-20 17:11:45,754] [John Doe] [Test account] [TKSOrdersGridSetter] All pipelines initialized, count: [2], tickers for trading:
[1]: ['YNDX']
[2]: ['SBER']
TKSOrdersGridSetter.pyL:190  INFO    [2023-09-20 17:11:45,890] [Test mode] [SBER] Prepared tasks for opening orders grid:
| No. | Operation | orderType | lots   | targetPrice  | limitPrice | stopType | expDate             |
|-----|-----------|-----------|--------|--------------|------------|----------|---------------------|
| 1   | Sell      | Stop      | 1      | 259.24       | 0          | TP       | Undefined           |
| 2   | Sell      | Stop      | 1      | 259.49       | 0          | TP       | Undefined           |
| 3   | Sell      | Stop      | 1      | 259.75       | 0          | TP       | Undefined           |
| 4   | Sell      | Stop      | 1      | 260.0        | 0          | TP       | Undefined           |
| 5   | Sell      | Stop      | 1      | 260.26       | 0          | TP       | Undefined           |
TKSOrdersGridSetter.pyL:259  INFO    [2023-09-20 17:11:45,890] [2] [John Doe] [**********] [Test account] [TKSOrdersGridSetter] [SBER] [success] [Test mode] Only orders parameters were calculated. Real orders do not opening!
TKSOrdersGridSetter.pyL:190  INFO    [2023-09-20 17:11:45,899] [Test mode] [YNDX] Prepared tasks for opening orders grid:
| No. | Operation | orderType | lots   | targetPrice  | limitPrice | stopType | expDate             |
|-----|-----------|-----------|--------|--------------|------------|----------|---------------------|
| 1   | Sell      | Stop      | 1      | 2483.8       | 0          | TP       | Undefined           |
| 2   | Sell      | Stop      | 1      | 2486.2       | 0          | TP       | Undefined           |
| 3   | Sell      | Stop      | 1      | 2488.8       | 0          | TP       | Undefined           |
| 4   | Sell      | Stop      | 1      | 2491.2       | 0          | TP       | Undefined           |
| 5   | Sell      | Stop      | 1      | 2493.6       | 0          | TP       | Undefined           |
TKSOrdersGridSetter.pyL:259  INFO    [2023-09-20 17:11:45,899] [1] [John Doe] [**********] [Test account] [TKSOrdersGridSetter] [YNDX] [success] [Test mode] Only orders parameters were calculated. Real orders do not opening!
TKSOrdersGridSetter.pyL:404  INFO    [2023-09-20 17:11:45,901] >>> Scenario operations completed for all instruments: [John Doe] [Test account] [TKSOrdersGridSetter] 
```

🚀 Успехов вам в автоматизации биржевой торговли! И профита!

Если сценарий был вам полезен, вы можете поддержать авторов по ссылке: https://yoomoney.ru/fundraise/4WOyAgNgb7M.230111

[![gift](https://badgen.net/badge/gift/donate/green)](https://yoomoney.ru/fundraise/4WOyAgNgb7M.230111)
