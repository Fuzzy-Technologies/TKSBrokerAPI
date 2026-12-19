![TKSBrokerAPI Logo](https://raw.githubusercontent.com/Fuzzy-Technologies/TKSBrokerAPI/@SOURCE_REVISION@/docs/media/TKSBrokerAPI-Logo-neon.png)

*By [Fuzzy Technologies](https://fuzzy-technologies.com/)*

**English documentation**

TKSBrokerAPI is a Python trading platform with a command-line interface. The 2.0 preview reads a T-Invest portfolio through a provider-neutral interface. Use one snapshot to build several reports without querying the broker again.

Explore the installed API offline with `tksbrokerapi guide --provider t-invest --sandbox portfolio --text`. The guide needs no token and never submits an order.

For `tksbrokerapi --sandbox --accounts` on 2.0, set `TKS_SANDBOX_TOKEN`. Keep `TKS_API_TOKEN` for live access. The CLI defaults to live even if only a sandbox token is set.

- [2.0 user guide for Python 3.14 and 3.15](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/blob/@SOURCE_REVISION@/docs/guide.md)
- [Moving from 1.6 to 2.0 with offline examples](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/blob/@SOURCE_REVISION@/docs/migration.md)
- [Project overview and 1.6 quick start](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/blob/@SOURCE_REVISION@/README.md)
- [Published 1.x API reference](https://fuzzy-technologies.com/TKSBrokerAPI/docs/tksbrokerapi/TKSBrokerAPI.html)
- [Release notes](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/blob/@SOURCE_REVISION@/CHANGELOG.md)

**Документация на русском**

TKSBrokerAPI — торговая платформа на Python с интерфейсом командной строки. В предварительной версии 2.0 можно получить портфель Т-Инвестиций через единый интерфейс, который не зависит от брокера. По одному снимку портфеля можно построить несколько отчётов без повторного запроса.

Команда `tksbrokerapi guide --provider t-invest --sandbox portfolio --text` покажет справку для установленной версии без сети и токена. Заявки она не отправляет.

Для команды `tksbrokerapi --sandbox --accounts` в 2.0 задайте `TKS_SANDBOX_TOKEN`. Оставьте `TKS_API_TOKEN` для реального счёта. Без ключа `--sandbox` CLI выбирает боевой режим, даже если задан только токен песочницы.

- [Руководство по версии 2.0 для Python 3.14 и 3.15](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/blob/@SOURCE_REVISION@/docs/ru/guide.md)
- [Переход с 1.6 на 2.0 с примерами без подключения к брокеру](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/blob/@SOURCE_REVISION@/docs/ru/migration.md)
- [Руководство и примеры для 1.x](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/blob/@SOURCE_REVISION@/docs/1.x/README_RU.md)
- [Справочник API 1.x на английском](https://fuzzy-technologies.com/TKSBrokerAPI/docs/tksbrokerapi/TKSBrokerAPI.html)
- [История изменений](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/blob/@SOURCE_REVISION@/docs/ru/CHANGELOG.md)
