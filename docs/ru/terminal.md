# Как попробовать терминал без подключения к брокеру

[English](../terminal.md) · [План 2.3](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/milestone/12)

Нужна общая сборка разработки, в которую вошли [команда](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/pull/503), [рабочее окно](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/pull/501) и панели из таблицы ниже. Счёт, токен и дополнительные библиотеки интерфейса не понадобятся. В версии 1.x и ранних пакетах 2.x такого демо ещё нет.

## Первый запуск

Установите wheel этой сборки в чистое окружение Python 3.14 или 3.15. Откройте терминал размером хотя бы 80 столбцов на 24 строки.

```console
tksbrokerapi shell --help
tksbrokerapi shell --demo
```

В шапке появятся `DEMO | SANDBOX`, маска учебного счёта и `READ ONLY`. Даже полные права условного токена не разрешают сделки. Связи с брокером нет. Выбор счёта по псевдониму и работа с реальным портфелем здесь недоступны. У каждой панели свой учебный пример, поэтому сверять их как выписку по одному счёту нельзя.

Вводите команды по одной и нажимайте Enter. Экран обновляется после каждой строки. Фоновой подписки на биржевые данные нет.

| Что набрать по порядку | Что увидите |
| --- | --- |
| `help`, `overview`, `depth`, `orders`, `history`, `back` | Две бумаги AAA на 200 RUB, лучшие цены в стакане, пустой список заявок, пример сделки и возврат назад. Сокращения — `?`, `1`, `2`, `3`, `4` и `esc`. |
| `tab`, `:`, `down`, `enter` | Перевести фокус, открыть список команд и скопировать выбранную строку в черновик без запуска. В этом режиме слова вводятся целиком. |
| [`chart`](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/pull/504), `home`, `l`, `+`, `i`, `r` | Посмотреть свечу, сдвинуться вправо, увеличить масштаб, переключить индикатор и сбросить масштаб. B и S отмечают сделки, ? показывает разрыв. Для SMA2 нужны две последовательные свечи. |
| [`monitor`](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/pull/508), `pause`, `refresh`, `resume`, `refresh`, `refresh` | Сначала лучшая цена покупки равна 99 RUB. После паузы видны 100, затем метка STALE у прежней цены и свежая котировка 102. Режим POLL имитируется. Нулевая блокировка отличается от отсутствующих данных (n/a). |
| [`reports`](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/pull/506), `show calendar`, `show operations`, `show positions` | Купон BBB, операция с неизвестной комиссией и заблокированное количество. Ещё доступны `show orders`, `show allocation` и `show report`. |
| `exit` | Завершить сеанс. Конец ввода тоже завершает работу. Ctrl+C возвращает код 130. |

В `history` показаны учебные сделки. Демо не сохраняет историю команд, но сам терминал может запомнить ввод. Не вставляйте секреты. Чтобы начать заново, перезапустите демо. [Восстановление состояния заявок](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/pull/510) проверяется отдельно на заглушках. Торговые команды отключены. Для [боевого режима](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/pull/511) действует NO_GO.

## Выгрузка из Python

Запустите пример один раз в пустом каталоге с правом записи. Файловая система должна поддерживать жёсткие ссылки. Существующие файлы сохранятся. Отчёт строится из того же снимка. Можно указать имя формата в нижнем регистре — console, Markdown, HTML, JSON, YAML, XML, CSV или XLSX. [Фрагмент графика](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/pull/509) сохраняется в CSV или статический HTML. Границы задаются индексами исходных свечей включительно и не зависят от масштаба. Прибыль относится ко всему снимку графика.

```python
from pathlib import Path

from tksbrokerapi.chart_export import ExportChart
from tksbrokerapi.terminal_chart import DemoChart
from tksbrokerapi.terminal_reports import DemoReports

reports = DemoReports()
reports.Select("calendar")
reports.Export("json", Path("calendar.json"))
ExportChart(DemoChart(), Path("range.csv"), first=14, last=28)
```

## Где проверено и что делать при ошибке

| Локальная сборка | Что проверили |
| --- | --- |
| Windows 11 ConPTY и Ubuntu 24.04 WSL2 PTY | [Построчный режим и панели](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/pull/512) на Python 3.14 и 3.15 |
| Linux Docker | [Базовое демо в PTY](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/pull/507) только в локальном образе |
| macOS, физические терминалы, буфер обмена и программы экранного доступа | Пока не проверяли |

Для локального образа Docker с точкой входа CLI запустите `docker run --rm --pull=never --network=none -it IMAGE shell --demo`. Вместо IMAGE укажите имя или ID образа. Публичный образ в эту проверку не входит.

При перенаправлении ввода или вывода демо завершается с кодом 2. В скриптах используйте `shell --help` или [пакетные команды](migration.md). Если управление заблокировано, увеличьте окно. Если в справке нет нужной панели, проверьте состав сборки. [Выбор полноэкранного интерфейса](../adr/0013-terminal-prototypes.md) пока открыт. [Замеры производительности](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/pull/493) не гарантируют такую же задержку на вашей машине.
