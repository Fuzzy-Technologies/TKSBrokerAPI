# Переход с TKSBrokerAPI 1.6 на 2.0

[English](../migration.md) · [Архивное руководство 1.6](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/blob/02253bda1dd22bcb018b9891181059ade53ebc50/README.md) · [История изменений](CHANGELOG.md)

![Целевая архитектура 2.x. Стратегия запрашивает данные через коннектор. Отчёты строятся по снимку портфеля.](../media/TKSBrokerAPI-architecture.svg)

На схеме показана целевая архитектура платформы. Начните с чтения портфеля. Коннектор преобразует ответ Т-Инвестиций в снимок портфеля. Одни и те же позиции можно использовать в стратегии и отчётах без разбора полей брокера и повторных запросов.

Чтобы открыть справочник для своей версии кода, установите зависимости для разработки и выполните `python tools/PDocBuilder.py` в корне репозитория. После сборки откройте локальный [справочник Python API](../../.artifacts/api-reference/ru/tksbrokerapi.html).

Для новых примеров нужна сборка 2.0, в которую вошли [коннектор портфеля](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/pull/287), [настройки](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/pull/301), [подготовка данных](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/pull/296), [сериализация](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/pull/297) и [форматы вывода](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/pull/300). В пакете 1.6 этих модулей нет.

Сначала прочитайте портфель в отдельном окружении. Перед переводом отчётов сверьте провайдера, среду, счёт, идентификаторы инструментов и количество бумаг. Сохраните окружение 1.6 на время сверки.

## Что меняется

Статусы соответствуют [проекту политики совместимости](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/pull/342). После объединения веток документ будет в `docs/compatibility-policy.md`.

| Статус | Что учесть |
| --- | --- |
| Breaking | Для установки 2.0 нужен Python 3.14 или новее. Текущую версию проверяйте на 3.14 или 3.15. Оставьте 1.6 на 3.12 или 3.13. |
| Breaking | Если пропустить количество в рыночной заявке, по умолчанию останется один лот. Для рыночных, лимитных и стоп-заявок явно заданное количество должно быть целым и положительным. При ошибке клиент выдаёт предупреждение и не отправляет заявку. Методы Python вызывают `ValueError`, CLI возвращает ненулевой код. |
| Breaking | Запись журнала в файл включается явно. Для одной команды используйте `--log-file PATH`. В Python подключите обработчик через `UniLogger.EnableLogger(path)` и закройте его через `UniLogger.DisableLogger(handler)`. |
| Added | Команда `tksbrokerapi overview snapshot.json` читает [сохранённый снимок](../overview.md) без подключения к брокеру. Прежний ключ `--overview` запрашивает данные счёта. |
| Breaking | В CLI аргументы `--buy-limit` и `--sell-limit` принимают целое число лотов и цену в десятичной записи. Вместо `1.0` лота передавайте `1`. Если шаг цены известен, цена вне сетки не пройдёт проверку. |
| Compatible | Сохранились импорт `TinkoffBrokerServer`, словарь из `RequestPortfolio()`, команда `tksbrokerapi` и параметры `--help`, `--version`, `--sandbox`. Команда `tksbrokerapi --help` показывает справку без обращения к брокеру. |

### Как проверить обёртку CLI без сети

Выполните проверку разбора аргументов в каждом окружении. Она не отправляет заявку. В 1.6 получится `[1.0, 12.5]`, в 2.0 получите `['1', '12.50']`. Передавайте аргументы строками, чтобы сохранить точность цены.

```python
from unittest.mock import patch

from tksbrokerapi.TKSBrokerAPI import ParseArgs

with patch("sys.argv", ["tksbrokerapi", "--buy-limit", "1", "12.50"]):
    print(ParseArgs().buy_limit)
```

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

Этот пример экспортирует проекцию `portfolio`. Для автономного обзора нужен отдельный снимок `overview_snapshot` с исходными идентификаторами, данными о резервах, оценками позиций и независимо полученной стоимостью чистых активов (NAV). Одного `PortfolioSnapshot` для этого недостаточно. В версии с функцией `ReadOverview` выполните в пустом каталоге пример из `docs/overview.md`. Ключи для этого не нужны.

## Настройка приложения и планы

- Старый клиент сам читает переменные окружения. Для нового коннектора импортируйте `Authentication` из `tksbrokerapi.configuration`. Передайте словарь окружения явно в `Settings.Resolve` и `Authentication.TInvest(config, environ=env)`. Получайте `TKS_API_TOKEN` внутри доверенной фабрики транспорта. Явно переданный пустой токен вызовет ошибку. Исключите учётные данные из отчётов.
- Для другого провайдера свяжите с его сессией ту же операцию и проверьте её через `Supports`. Адаптер портфеля T-Invest сейчас поддерживает только `READ_PORTFOLIO`. Получение списка счетов и подача заявок в [плане развития коннекторов](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/169) выделены в отдельные возможности.
