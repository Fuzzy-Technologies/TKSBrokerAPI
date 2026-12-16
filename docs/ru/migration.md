# Переход с TKSBrokerAPI 1.6 на 2.0

[English](../migration.md) · [Архивное руководство 1.6](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/blob/02253bda1dd22bcb018b9891181059ade53ebc50/README.md) · [История изменений](CHANGELOG.md)

![Целевая архитектура 2.x. Стратегия запрашивает данные через коннектор. Отчёты строятся по снимку портфеля.](../media/TKSBrokerAPI-architecture.svg)

На схеме показана целевая архитектура платформы. Начните с чтения портфеля. Коннектор преобразует ответ Т-Инвестиций в снимок портфеля. Одни и те же позиции можно использовать в стратегии и отчётах без разбора полей брокера и повторных запросов.

Изучите [Python API версии 2.0](../../tksbrokerapi). Чтобы собрать справочник для своей версии кода, установите зависимости для разработки и выполните `python tools/PDocBuilder.py` в корне репозитория. Откройте в браузере `.artifacts/api-reference/ru/tksbrokerapi.html`.

Сохраните рабочее окружение 1.6. Для примеров 2.0 установите предварительную сборку в отдельном окружении. В неё входят коннектор портфеля, настройки, средства подготовки и сериализации данных и форматы отчётов. Перед переходом на новые отчёты сверьте провайдера, среду, счёт, идентификаторы инструментов и количество бумаг.

## Что меняется

В таблице и истории изменений используются обозначения из [политики совместимости 2.x](../compatibility-policy.md).

| Статус | Что учесть |
| --- | --- |
| Breaking | Обновите скрипты с учётом [кодов завершения CLI](exit-codes.md). При коде `64` сначала сверьте результат операции. |
| Breaking | Для установки 2.0 нужен Python 3.14 или новее. Текущую версию проверяйте на 3.14 или 3.15. Оставьте 1.6 на 3.12 или 3.13. |
| Breaking | [Задайте токен песочницы](#токен-песочницы) в переменной `TKS_SANDBOX_TOKEN`. Оставьте `TKS_API_TOKEN` для реального счёта. Замените `token=""` на `token=None` или опустите аргумент. |
| Breaking | Клиент подставляет один лот только в рыночную заявку, если количество не указано. Для рыночных, лимитных и стоп-заявок в Python передавайте значение встроенного типа `int` от 1 до `2**63 - 1` включительно. Клиент отклонит `None`, логические значения и числа с плавающей точкой. При ошибке он выдаст предупреждение и не отправит заявку. В Python возникнет исключение `ValueError`, а CLI вернёт ненулевой код. |
| Breaking | В `Overview()` поле `currentPrice` для стоп-заявок по облигациям содержит чистую цену одной бумаги в деньгах. Котировка 97,5 при номинале 800 даёт 780. Перед сравнением проверьте `percentChanges is not None`. Для фьючерсов сохраняется денежный результат `profit`. Без данных о вложенном капитале `percentProfit=None`. |
| Breaking | Запись журнала в файл включается явно. Для одной команды используйте `--log-file PATH`. В Python сохраните обработчик `handler = UniLogger.EnableLogger(path)` и по завершении вызовите `UniLogger.DisableLogger(handler)`. |
| Changed | Планировщик истории выводит результат по каждому тикеру и итоги цикла в консоль и при указании `--log-file` в файл. Статус `completed` означает, что обновлены все CSV. Пустой ответ не изменяет файл. После частичного или полного сбоя расписание продолжает действовать. Ctrl+C штатно останавливает программу. Результат цикла проверяйте по журналу. |
| Breaking | В CLI аргументы `--buy-limit` и `--sell-limit` принимают целое число лотов и цену в десятичной записи. Вместо `1.0` лота передавайте `1`. Если шаг цены известен, цена вне сетки не пройдёт проверку. |
| Breaking | Перед продолжением торговли проверяйте [результат исполнения и защитные заявки](#защитные-заявки-при-отсутствии-детализации). При неполных или противоречивых сведениях клиент приостанавливает исполнение. |
| Breaking | `FastBBands` и `FastPSAR` сохраняют индекс исходного ряда `pandas.Series`. Для обращения по номеру строки используйте `.iloc`. Если у двух рядов различаются метки индекса или их порядок, `FastPSAR(high, low)` вернёт `None`. Перед расчётом проверьте, что `high.index.equals(low.index)` возвращает `True`. |
| Breaking | В 1.6 функция `DetermineDecimalPrecision` оценивала точность по случайной выборке цен. В 2.0 она просматривает ряд блоками по `sampleSize` значений. Даже одна цена с высокой точностью может увеличить число знаков после запятой при выводе. Ограничьте его параметром `maxDigits`. |
| Compatible | Импортируйте `TInvest` из того же модуля, что и `TinkoffBrokerServer`. Вызов `ReadPortfolio()` возвращает снимок портфеля в едином формате. |
| Compatible | Команда `tksbrokerapi overview snapshot.json` читает [сохранённый снимок](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/blob/08e0e0e4dde225e522d33b6734c81bc169fc2fac/docs/overview.md#read-and-export-a-saved-snapshot) без подключения к брокеру. Прежний ключ `--overview` запрашивает данные счёта. |
| Compatible | Сохранились импорт `TinkoffBrokerServer`, словарь из `RequestPortfolio()`, команда `tksbrokerapi` и параметры `--help`, `--version`, `--sandbox`. Команда `tksbrokerapi --help` показывает справку без обращения к брокеру. |

### Защитные заявки при отсутствии детализации

Передайте `fill_protection_policy` по имени в конструктор `TinkoffBrokerServer`
для вызовов `Trade`, `Buy` и `Sell` или в конструктор `ExecutionBatch` для
`Execute`. Допустимы строки из таблицы и значения перечисления
`FillProtectionPolicy` из `tksbrokerapi.execution`.

| Политика | Согласованные итоговые данные об исполнении без детализации |
| --- | --- |
| `protect_then_pause` (по умолчанию) | Разрешает отправить одну запрошенную и предварительно проверенную защитную заявку на подтверждённое число исполненных лотов. Затем клиент приостанавливает исполнение. Если запрошены обе заявки, клиент выбирает тейк-профит. |
| `strict_halt` | Приостанавливает исполнение без отправки защитной заявки. |

Обе политики останавливают исполнение до отправки защитных заявок при
некорректной или противоречивой детализации. Пустая детализация при ненулевом
числе исполненных лотов считается некорректной. При согласованных итоговых
данных число исполненных лотов остаётся подтверждённым. Пауза действует и для
заявок без запрошенной защиты. Если сами итоговые данные некорректны или
противоречат запросу, результат заявки остаётся неподтверждённым, а клиент или
пакет блокирует отправку новых заявок. При корректной детализации действуют
обычные правила защиты.

Проверяйте `Paused` и перед открытием новой сессии сверяйте исходную заявку,
сделки и активные стоп-заявки. Ответ `Trade` описывает исходную заявку. При
неполной детализации предупреждение о паузе указывает число исполненных лотов
и лотов без подтверждённой защиты. В `ExecutionBatch` проверяйте `FilledLots`,
`ExposedLots` и `UnresolvedLots`. Одного обновления баланса для сверки заявки
недостаточно.

### Токен песочницы

В 1.6 для запуска в песочнице использовали `TKS_API_TOKEN`. В окружении **2.0** задайте токен песочницы в `TKS_SANDBOX_TOKEN`. Проверьте настройки терминала, IDE, заданий CI и обновления истории по расписанию. Уберите копирование токена песочницы в `TKS_API_TOKEN`. Токен реального счёта оставьте без изменений. Если вы запускали примеры с YAML, замените в своём файле `secrets.yaml` строку `userToken: ""` на `userToken: null`.

В обеих версиях список учебных счетов можно проверить одной командой. Она обращается к песочнице и не меняет счета.

```sh
tksbrokerapi --sandbox --accounts
```

Пустой список допустим. Если `TKS_SANDBOX_TOKEN` не задана или пуста, CLI версии 2.0 укажет имя переменной и завершится с ненулевым кодом до первого запроса, даже если доступен токен реального счёта. Для проверки без сети и токенов используйте `--help` и `--version`.

CLI и `TinkoffBrokerServer` по умолчанию работают с реальными счетами. Ключ `--sandbox` или вызов `TinkoffBrokerServer(sandbox=True)` выбирает песочницу с первого запроса, включая загрузку каталога. Для `TInvest` режим всегда нужно указывать явно. Сами переменные режим не переключают.

Корректный `--token` или `token=` имеет приоритет только для текущего вызова. Уберите `--token ""` из скриптов запуска. Пустая строка или неверный формат токена прерывают вызов до первого запроса. В Python клиент ищет токен только в переданном словаре `environ`, даже если это `{}`. Если словарь не передан, клиент читает переменную процесса.

### Как проверить обёртку CLI без сети

Выполните проверку разбора аргументов в каждом окружении. Она не отправляет заявку. В 1.6 получится `[1.0, 12.5]`, в 2.0 получите `['1', '12.50']`. Передавайте аргументы строками, чтобы сохранить точность цены.

```python
from unittest.mock import patch

from tksbrokerapi.TKSBrokerAPI import ParseArgs

with patch("sys.argv", ["tksbrokerapi", "--buy-limit", "1", "12.50"]):
    print(ParseArgs().buy_limit)
```

В справочнике 1.6.287 был указан метод `TinkoffBrokerServer.ParseOrderParameters()`, который всегда возвращал `None`. В 2.x эту заглушку удалили. Параметры `--buy-limit-order-grid` и `--sell-limit-order-grid` не поддерживаются в обеих версиях. Для одной лимитной заявки используйте `--buy-limit` или `--sell-limit` по образцу проверки выше.

В 2.1 параметры `--search` и `-s` по-прежнему принимают регулярные выражения без учёта регистра. Для буквального поиска используйте `--search-literal 'A.B'`. В одной команде выбирайте один способ поиска. Если выбрана команда поиска и регулярное выражение некорректно, CLI завершится с кодом `2` до создания клиента. В Python используйте `Main(search_literal="A.B")` или передайте `re.escape(text)` в `SearchInstruments()`. При некорректном выражении `Main(search=...)` вернёт `2`.

## До перехода · Ответ клиента 1.6

Запустите этот блок отдельно. Подставной клиент возвращает ответ брокера без вызова конструктора и обновления справочника инструментов. При импорте старого клиента в рабочем каталоге может появиться журнал.

```python
from unittest.mock import Mock

from tksbrokerapi.TKSBrokerAPI import TinkoffBrokerServer
from tksbrokerapi.TradeRoutines import NanoToFloat

client = Mock(spec=TinkoffBrokerServer)
client.RequestPortfolio.return_value = {"positions": [{
    "instrumentUid": "demo-share", "instrumentType": "share",
    "quantity": {"units": "12", "nano": 500_000_000},
}]}
row, = client.RequestPortfolio()["positions"]
assert NanoToFloat(**row["quantity"]) == 12.5
```

## После перехода · Снимок портфеля 2.0

Если роботу нужны только позиции, используйте `TInvest`. Задайте `TKS_SANDBOX_TOKEN` и присвойте переменной `account` идентификатор доступного учебного счёта. Вызов обращается к песочнице. Для проверки без сети перейдите к следующему разделу.

```python
from tksbrokerapi.TKSBrokerAPI import TInvest

with TInvest(sandbox=True, accountId=account) as trader:
    portfolio = trader.ReadPortfolio()
```

При создании клиента и входе в блок `with` нет обращений к сети и файлам. Первое чтение проверяет счёт через `GetAccounts` и закрепляет его до конца сеанса. Блок `with` закрывает соединение даже при ошибке. После выхода позиции доступны в `portfolio.positions`. Поле `quantity` показывает количество единиц инструмента. У пустого портфеля нет позиций.

Явный `accountId` имеет приоритет перед `TKS_ACCOUNT_ID` из переданного словаря `environ=env`. Самостоятельно фасад не читает идентификатор счёта из переменных процесса. Если указанный счёт недоступен, подмены не будет. Для выбора по токену используйте `TInvest(sandbox=True)`. После первого чтения проверьте `trader.Selection.status` и уведомление `trader.Selection.notice` со скрытой частью номера. При ошибке перехватите `AccountSelectionError` из `tksbrokerapi.account_discovery` и проверьте `error.selection`. Если список счетов нельзя проверить, запроса портфеля не будет. Для повторной попытки откройте новый сеанс.

Классическая командная строка проверяет сначала `--account-id`, затем переменную процесса `TKS_ACCOUNT_ID`, затем доступные по токену счета. Учитываются и полный доступ, и доступ только для чтения. Примеры для `tksbrokerapi --sandbox --overview` на вымышленных данных без указания счёта приведены ниже.

| Доступно открытых счетов | stderr | stdout |
| --- | --- | --- |
| Ни одного | `No accessible open account matches the request.` | Без отчёта |
| Один | `Auto-selected account ***101. Only one open account is accessible with this token.` | Обычный вывод отчёта |
| Несколько | `Multiple accounts are accessible. Run --accounts and specify --account-id or TKS_ACCOUNT_ID.` | Без отчёта |

Ошибка локального выбора даёт код `6`, сбой запроса — [код коннектора](exit-codes.md). Ввода с клавиатуры нет. Правила действуют для всех вариантов классического Overview, `--deals`, `--limits` и `--user-info`. Последняя команда запрашивает маржинальные показатели только для выбранного счёта. Команда `--accounts` только выводит список. Автовыбор не даёт разрешения на торговлю. При работе с сохранённым снимком поиск счёта не нужен.

### Проверка коннектора без сети

Выполните два следующих блока по порядку. Они работают с вымышленным счётом без токена и сети. Коннектор связывает провайдера, среду и исходный идентификатор счёта. Приложение передаёт фабрику транспорта.

```python
from decimal import Decimal
from unittest.mock import Mock

from tksbrokerapi.configuration import Settings
from tksbrokerapi.connectors.contract import READ_PORTFOLIO, AccountRef, Environment, SessionConfig
from tksbrokerapi.connectors.tinvest.portfolio import OpenTInvestPortfolio

settings = Settings.Resolve(environ={"TKS_ACCOUNT_ID": "demo"})
assert settings.account_id is not None
account = AccountRef("t-invest", Environment.SANDBOX, settings.account_id)
config = SessionConfig(account, "https://fixture.invalid")
transport = Mock(spec_set=["Post", "Close"])
transport.Post.return_value = {"accountId": "demo", "positions": [{
    "instrumentUid": "demo-share", "instrumentType": "share",
    "quantity": {"units": "12", "nano": 500_000_000},
}]}
with OpenTInvestPortfolio(config, lambda _: transport) as session:
    assert session.Supports(READ_PORTFOLIO)
    snapshot = session.Invoke(READ_PORTFOLIO, None)

position, = snapshot.positions
assert position.quantity == Decimal("12.5") and position.lots is None
transport.Post.assert_called_once()
transport.Close.assert_called_once()
```

Коннектор возвращает `PortfolioSnapshot` со временем наблюдения в UTC и неизменяемым кортежем позиций. Количество бумаг хранится точно, в единицах инструмента. Если число лотов неизвестно, оно остаётся `None`. Одного снимка портфеля недостаточно для расчёта доступного к продаже количества.

## Экспорт одного снимка

Если приложение разбирало готовый отчёт, перенесите выбор полей в запрос к снимку. После закрытия сессии из одного результата можно получить JSON и текстовую таблицу.

```python
from tksbrokerapi.presentation.renderers import Renderers
from tksbrokerapi.presentation.serialization import DeserializeProjection, SerializeProjection
from tksbrokerapi.projections import QueryRows, View

view = QueryRows(
    View.PORTFOLIO, snapshot.positions,
    lambda p: {"namespace": p.instrument.primary.namespace, "id": p.instrument.primary.value,
               "units": p.quantity, "lots": p.lots},
    context={"provider": account.provider, "environment": account.environment,
             "observed_at": snapshot.observed_at},
)
reports = Renderers(SerializeProjection)
wire = reports.Render(view, "json")
assert DeserializeProjection(wire)["data"]["rows"][0]["units"] == Decimal("12.5")
assert "demo-share" in reports.Render(view, "console")
transport.Post.assert_called_once()
```

У формата JSON отдельная версия схемы. Для точного восстановления десятичных значений используйте декодер. Переводите обработчики исходных словарей 1.x на новую структуру по мере обновления полей.

Этот пример экспортирует проекцию `portfolio`. Для автономного обзора нужен отдельный снимок `overview_snapshot` с исходными идентификаторами, данными о резервах, оценками позиций и независимо полученной стоимостью чистых активов (NAV). Одного `PortfolioSnapshot` для этого недостаточно. Запустите пример с сохранённым снимком из таблицы выше в пустом каталоге. Ключи для этого не нужны.

## Настройка приложения и планы

- Для низкоуровневого коннектора импортируйте `Authentication` из `tksbrokerapi.configuration`. Передайте один словарь окружения в `Settings.Resolve` и `Authentication.TInvest(config, environ=env)`. Режим сессии определяет, из какой переменной взять токен. Получайте заголовки внутри доверенной фабрики транспорта. Исключите учётные данные из отчётов.
- Для другого провайдера свяжите с его сессией ту же операцию и проверьте её через `Supports`. Адаптер портфеля T-Invest сейчас поддерживает только `READ_PORTFOLIO`. Получение списка счетов и подача заявок в [плане развития коннекторов](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/169) выделены в отдельные возможности.
