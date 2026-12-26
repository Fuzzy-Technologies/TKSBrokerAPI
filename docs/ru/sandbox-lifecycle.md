# Счета песочницы в установленной сборке 2.0

[English](../sandbox-lifecycle.md) · [Критерии приёмки](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/480)

Для примеров нужны [команды песочницы](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/pull/491)
и соответствующие методы Python. Работайте только с разрешённой тестовой
песочницей. Передайте `TKS_SANDBOX_TOKEN` через защищённое окружение.
Уберите старое копирование в `TKS_API_TOKEN`. Эта переменная предназначена
только для реального контура. Переменные сами по себе не выбирают режим.
Всегда задавайте `sandbox=True` или `--sandbox`. Не публикуйте отчёты и ID счетов.

## Python

Придумайте уникальное имя и сверьте ответ на открытие с полным списком
счетов. Явно передайте полученный ID следующему процессу. Имя, настройка по
умолчанию или наличие всего одного счёта не дают права на его изменение.

```python
from decimal import Decimal
from uuid import uuid4

from tksbrokerapi.TKSBrokerAPI import TInvest


def CheckCredit(aid: str, verified: bool | None, balance: Decimal, expected: Decimal) -> None:
    """Stop on conflicting or incomplete evidence. Never repeat the credit."""
    if verified is None:
        with TInvest(sandbox=True, accountId=aid) as reader:
            positions = reader.ReadPositions()
        if positions.scope.account.account_id == aid and positions.value is not None:
            rub = [item.amount for item in positions.value.money if item.currency == "RUB"]
            print("Current RUB balance matches the receipt:", rub == [balance])
        raise RuntimeError("Deposit change unverified. Reconcile before continuing.")
    if not verified or balance != expected:
        raise RuntimeError("Unexpected sandbox balance. Do not retry the deposit.")


name = "qa-" + uuid4().hex[:20]
with TInvest(sandbox=True) as sb:
    before = sb.GetAccounts()
    if not before.complete:
        raise RuntimeError("Incomplete inventory")
    existing = {entry.account.account_id for entry in before.entries}
    account = sb.OpenSandboxAccount(name=name)
    aid = account.account_id
    after = sb.GetAccounts()
    matches = [row for row in after.entries if row.account == account]
    if (aid in existing or not after.complete or len(matches) != 1
            or matches[0].name != name or not matches[0].is_open):
        raise RuntimeError("Verify ownership before proceeding")
    first = sb.SandboxPayIn(accountId=aid, amount=Decimal("10000.25"))
    CheckCredit(aid, first.delta_matches, first.balance.amount, Decimal("10000.25"))

with TInvest(sandbox=True) as sb:
    second = sb.SandboxPayIn(accountId=aid, amount=Decimal("10.50"))
    CheckCredit(aid, second.delta_matches, second.balance.amount, Decimal("10010.75"))

with TInvest(sandbox=True, accountId=aid) as sb:
    portfolio = sb.ReadPortfolio()
```

Если начальный остаток равен нулю и других операций нет, брокер должен
вернуть 10 000,25 RUB и 10 010,75 RUB. Перед намеренным закрытием ещё раз
сверьте ID, уникальное имя, отсутствие активности и остальные счета.
В новом блоке `with TInvest(sandbox=True) as sb:` вызовите
`sb.CloseSandboxAccount(accountId=aid)` и проверьте `sb.GetAccounts()`.
Сам по себе выход из блока освобождает клиент и не закрывает счёт.

## Как проверить результат

Открытие счёта подтверждает брокер. Новый ID из квитанции должен появиться
в `GetAccounts` со статусом `OPEN`, полным доступом и указанным при открытии
именем, если вы его задали. Клиент проверяет формат `openedDate` и согласованность
дат у брокера. Если часы компьютера спешат или отстают, корректный ответ
всё равно принимается сразу.

Если список остался прежним и в нём пока нет нового ID, клиент может
запросить список ещё до двух раз по общим правилам повторного чтения.
При противоречии проверка останавливается. Если открытие осталось
неподтверждённым (код CLI `64`), сверьте список через `--sandbox --accounts`.
Не повторяйте команду открытия для проверки результата.

Пустой список `money` сам по себе не доказывает нулевой остаток.
Когда лимиты загружены, а позиций и резервов нет, клиент сверяет остаток
с портфелем того же счёта. Денежная часть и стоимость чистых активов
должны равняться нулю в рублях. Если после подтверждённого пополнения
первый запрос позиций не успел получить ответ или остаток ещё загружается,
клиент может запросить позиции ещё до трёх раз за следующие две секунды.
Само пополнение он не повторяет.

`delta_matches=False` означает расхождение, `None` — нехватку данных.
В примере при `None` выполняется отдельное чтение `ReadPositions()`.
Совпадение текущего остатка с квитанцией не доказывает, на сколько он
изменился. Поэтому пример останавливается до следующего платежа.
В CLI проверьте предупреждение в stderr и запросите `--overview` для
того же счёта. Не повторяйте `--pay-in` для проверки результата.

## CLI

Это отдельный пример. Выполняйте по одной команде. Заранее задайте новое имя
`unique_name`, запишите в `aid` ID из ответа на открытие и сверьте его со
следующим списком. При предупреждении, ошибке, неожиданном изменении или
потере ответа остановитесь. Проверяйте состояние только чтением.
Не повторяйте операцию с неизвестным результатом.

```bash
tksbrokerapi --sandbox --accounts
tksbrokerapi --sandbox --open-account --account-name "$unique_name"
tksbrokerapi --sandbox --accounts
tksbrokerapi --sandbox --account-id "$aid" --pay-in 10000.25
tksbrokerapi --sandbox --account-id "$aid" --pay-in 10.50
tksbrokerapi --sandbox --account-id "$aid" --overview
tksbrokerapi --sandbox --account-id "$aid" --close-account --confirm-close
tksbrokerapi --sandbox --accounts
```

При нулевом начальном остатке команды пополнения выводят `10000.25 RUB`
и `10010.75 RUB`. В отчёте будет `10010.75 RUB`. Из списка активных счетов
должен исчезнуть только выбранный ID. Сумма одного пополнения положительна
и не превышает 30 000 000 RUB. Вывода средств и сброса баланса нет.
После длительного бездействия счёт может закрыться. Перед повторным
использованием обновите список. Исполнение заявок и комиссии в эмуляторе
могут отличаться от реальных.

## Автономная проверка

В чистой рабочей копии поместите в `dist/` по одному wheel и архиву исходников.
Для установки нужны зависимости. Сами проверки используют синтетические данные.

```bash
set -eu
python -B -m pytest -q --disable-socket tests/test_installed_lifecycle.py tests/test_sandbox_contract.py
sha256sum dist/*.whl dist/*.tar.gz
for runtime in python3.14 python3.15; do
    "$runtime" -m venv ".venv-$runtime"
    ".venv-$runtime/bin/python" -I -m pip install dist/*.whl
    ".venv-$runtime/bin/python" -I -B tests/installed_lifecycle.py --offline
done
bash .github/scripts/check_docker_cli.sh --wheel dist/*.whl
docker run --rm --network none --entrypoint python \
    -v "$PWD/tests/installed_lifecycle.py:/tmp/probe.py:ro" \
    tksbrokerapi:candidate -I -B /tmp/probe.py --offline
```

Ожидаются три результата `PASS_OFFLINE_LIFECYCLE`. Установленная команда
запускается в отдельных процессах Python с контролем запросов. Проверяются
оба порядка пополнения, одновременное наличие двух переменных с токенами,
отсутствие нужной переменной и предел суммы. Если методов управления
счётом нет, сборка не проходит проверку даже при пропуске теста в исходниках.

## Отдельная приёмка в песочнице

Только после отдельного разрешения используйте проверенный wheel.
Оставьте в окружении только токен песочницы и исключите `TKS_ACCOUNT_ID`.
Запустите из корня репозитория.

Задайте новый файл квитанции вне репозитория в каталоге, доступном только
оператору. В Windows заранее проверьте наследуемые права доступа. Локальная
проверка резервирует путь до обращения к брокеру и сохраняет подтверждённый
ID счёта, созданное имя и время UTC. Храните квитанцию отдельно от журналов
и исходников. В защищённой задаче CI квитанция остаётся только в памяти.

Перед пополнением [проверьте открытие счёта](#как-проверить-результат).
Остальные счета должны остаться без изменений. При расхождении или
тайм-ауте сверяйте результат только чтением. Не повторяйте открытие,
пополнение или закрытие для проверки результата.

Пустой массив денег допустим только для нового подтверждённого счёта, если
оба метода чтения позиций вернули пустой остаток, а оба метода чтения
портфеля подтвердили нулевую стоимость в RUB. Перед каждым пополнением и
закрытием проверка сверяет точный остаток и стоимость портфеля, реальные и
виртуальные позиции, резервы, заявки и стоп-заявки. Перед отправкой
пополнения проверяется и последний ответ SDK с позициями. Полный ответ о
резервах может содержать пустой список или одну строку с точным значением
0 RUB. Сумма пополнения должна совпасть с квитанцией и двумя свежими
остатками. Одного имени или времени создания недостаточно для закрытия.

```bash
receipt_dir=$(mktemp -d) || exit 1
export SANDBOX_LIFECYCLE_RECEIPT="$receipt_dir/open.json"
SANDBOX_LIFECYCLE=true .venv-python3.14/bin/python -I -B tests/installed_lifecycle.py --authorized-sandbox
```

Возьмите файлы из каталога `tests/` в [архиве релиза](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/releases) с тем же номером, что у установленного wheel.

Проверка `installed_lifecycle.py` требует новый счёт без торговых операций с подтверждённым нулевым остатком RUB и полные списки.
Она сверяет пополнения через Python и CLI, оба представления портфеля
и закрытие с подтверждением через CLI. Заявки не выставляются.
При сбое отчёта закрытие возможно после повторной проверки принадлежности
счёта и отсутствия активности. При `FAIL_LIFECYCLE_UNRESOLVED_CLEANUP`
проверьте состояние только чтением в закрытом контуре. Успех подтверждает
только `PASS_SANDBOX_LIFECYCLE`. Для проверки торговых операций `sandbox_trade_smoke.py`
требуется отдельное разрешение.

При локальном сбое перед итоговым кодом выводится одна строка диагностики.
Например, `LIFECYCLE_STAGE FIRST_PAY_RESPONSE WRITE DISPATCHED_UNACKNOWLEDGED CLEANUP SKIPPED`
означает, что первый сбой произошёл после отправки пополнения, квитанция не
подтверждена, а закрытие пропущено. `WRITE ACKNOWLEDGED` означает, что ответ
соответствует контракту квитанции. Результат закрытия указывается отдельно,
даже если оно прошло успешно. При отсутствии подтверждения сначала сверьте
состояние в режиме чтения. Защищённая задача CI выводит только итоговый код.

Для согласованного запуска в CI владелец релиза выбирает **Python Package CI/CD**
и защищённую ветку `develop`. В поле `sandbox_lifecycle_sha` укажите все 40 символов
проверенного хеша вершины ветки. Остальные поля оставьте пустыми, флаги выключите.
Запустите новую проверку. Перед обращением к песочнице она сверит пакет wheel
и текущую ревизию ветки. Если проверка прервалась после создания счёта, до
следующего запуска сверьте состояние в закрытом контуре.

## Покрытие и результаты

Используйте матрицу 21 метода от 16.12.2026 `tinvest-sandbox-contract.md`.
Четыре операции управления счетами обязательны для релиза. За семь методов
чтения и оценки отвечает [#477](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/477),
за десять операций с заявками отвечает [#478](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/478).
Запланированные и заблокированные операции остаются неподдержанными
до проверки через публичный интерфейс. Совпадение схемы не доказывает поддержку.

Укажите в PR ревизию, хеши дистрибутивов, ID образа, версии Python, обезличенные
результаты, пропуски и незавершённые операции. Отделяйте автоматические проверки
от независимой приёмки тех же сборок. Сверьте матрицу и сгенерированный
справочник в рамках [#198](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/198).
