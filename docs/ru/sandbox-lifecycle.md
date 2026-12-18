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
    first = sb.SandboxPayIn(accountId=aid, amount=Decimal("100000.00"))
    if first.delta_matches is not True:
        raise RuntimeError("Reconcile the deposit")

with TInvest(sandbox=True) as sb:
    second = sb.SandboxPayIn(accountId=aid, amount=Decimal("2500.50"))
    if (second.delta_matches is not True
            or second.balance.amount - first.balance.amount != Decimal("2500.50")):
        raise RuntimeError("Reconcile the deposit")

with TInvest(sandbox=True, accountId=aid) as sb:
    portfolio = sb.ReadPortfolio()
```

Если начальный остаток равен нулю и других операций нет, брокер должен
вернуть 100000,00 RUB и 102500,50 RUB. Перед намеренным закрытием ещё раз
сверьте ID, уникальное имя, отсутствие активности и остальные счета.
В новом блоке `with TInvest(sandbox=True) as sb:` вызовите
`sb.CloseSandboxAccount(accountId=aid)` и проверьте `sb.GetAccounts()`.
Сам по себе выход из блока освобождает клиент и не закрывает счёт.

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
tksbrokerapi --sandbox --account-id "$aid" --pay-in 100000.00
tksbrokerapi --sandbox --account-id "$aid" --pay-in 2500.50
tksbrokerapi --sandbox --account-id "$aid" --overview
tksbrokerapi --sandbox --account-id "$aid" --close-account --confirm-close
tksbrokerapi --sandbox --accounts
```

При нулевом начальном остатке команды пополнения выводят `100000 RUB`
и `102500.5 RUB`. В отчёте будет `102500.50 RUB`. Из списка активных счетов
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

Пустой массив денег допустим только для нового счёта после двух полных чтений
позиций, отдельного подтверждения нулевой стоимости портфеля и проверки
отсутствия активов, резервов и заявок. Сумму первого пополнения сверяем
с квитанцией и двумя свежими остатками. При ошибке исходной проверки или
закрытия остановитесь и сверьте состояние в режиме чтения. Одного имени
или времени создания недостаточно для закрытия.

```bash
receipt_dir=$(mktemp -d) || exit 1
export SANDBOX_LIFECYCLE_RECEIPT="$receipt_dir/open.json"
SANDBOX_LIFECYCLE=true .venv-python3.14/bin/python -I -B tests/installed_lifecycle.py --authorized-sandbox
```

[Проверка](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/blob/759d3ead9227964a257be89d4dcb6212996acb81/tests/installed_lifecycle.py) требует новый счёт без торговых операций с подтверждённым нулевым остатком RUB и полные списки.
Она сверяет пополнения через Python и CLI, оба представления портфеля
и закрытие с подтверждением через CLI. Заявки не выставляются.
При сбое отчёта закрытие возможно после повторной проверки принадлежности
счёта и отсутствия активности. При `FAIL_LIFECYCLE_UNRESOLVED_CLEANUP`
проверьте состояние только чтением в закрытом контуре. Успех подтверждает
только `PASS_SANDBOX_LIFECYCLE`. Для [проверки торговых операций](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/blob/104f68babdfec9947af32f5657daa1421c1e365c/tests/sandbox_trade_smoke.py)
требуется отдельное разрешение.

Для согласованного запуска в CI владелец релиза выбирает **Python Package CI/CD**
и защищённую ветку `develop`. В поле `sandbox_lifecycle_sha` укажите все 40 символов
проверенного хеша вершины ветки. Остальные поля оставьте пустыми, флаги выключите.
Запустите новую проверку. Перед обращением к песочнице она сверит пакет wheel
и текущую ревизию ветки. Если проверка прервалась после создания счёта, до
следующего запуска сверьте состояние в закрытом контуре.

## Покрытие и результаты

Используйте [матрицу 21 метода от 16.12.2026](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/blob/759d3ead9227964a257be89d4dcb6212996acb81/tests/tinvest-sandbox-contract.md#capability-matrix).
Четыре операции управления счетами обязательны для релиза. За семь методов
чтения и оценки отвечает [#477](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/477),
за десять операций с заявками отвечает [#478](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/478).
Запланированные и заблокированные операции остаются неподдержанными
до проверки через публичный интерфейс. Совпадение схемы не доказывает поддержку.

Укажите в PR ревизию, хеши дистрибутивов, ID образа, версии Python, обезличенные
результаты, пропуски и незавершённые операции. Отделяйте автоматические проверки
от независимой приёмки тех же сборок. Сверьте матрицу и сгенерированный
справочник в рамках [#198](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/198).
