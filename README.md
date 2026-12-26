# Hermes Kanban Agents

[![Hermes microVM](https://github.com/stadytady/hermes-kanban-agents/actions/workflows/ci.yml/badge.svg)](https://github.com/stadytady/hermes-kanban-agents/actions/workflows/ci.yml)

Один Docker-контейнер запускает Hermes Gateway и три профиля для общей доски Kanban. Вы назначаете тикет `orchestrator`. Он ставит задачу разработчику, а ревьюер проверяет опубликованный коммит. Слияние в основную ветку остаётся за человеком.

## Передать настройку своему агенту

Откройте репозиторий в Codex, Claude Code или другом агенте с доступом к терминалу. Скопируйте запрос ниже и укажите нужную машину или контекст Docker. Если агент не читает `AGENTS.md` автоматически, ссылка на файл уже есть в запросе.

```text
Прочитай AGENTS.md в корне этого репозитория и настрой Hermes Kanban
через Docker Compose в текущем локальном Docker-контексте.
Проверь, нет ли уже работающего экземпляра. Сохрани существующие данные.
Если настроек нет, спроси адрес API, модели и путь к файлу ключа.
Не проси сам ключ в чате. Проверь Gateway, три профиля и общую доску.
Покажи результат проверок и команду для первого тикета.
Не создавай платных задач и не публикуй код без моего разрешения.
```

**Только проверка без ключа модели?** Откройте [Actions → Hermes microVM](https://github.com/stadytady/hermes-kanban-agents/actions/workflows/ci.yml). Выберите нужный коммит или запустите **Run workflow**. Агенту можно поручить только проверку CI, без подключения к целевой машине.

## Быстрый старт через Docker

Понадобятся Linux x86-64 с Docker Engine и Compose v2, OpenAI-совместимый API с поддержкой инструментов и файл с ключом вне репозитория. Подойдёт одна модель для всех профилей или три разные. Отдельные сети не требуются.

```bash
git clone https://github.com/stadytady/hermes-kanban-agents.git
cd hermes-kanban-agents
test -e .env || cp .env.example .env
```

Заполните [пять параметров](.env.example) в `.env`. В `MODEL_KEY_FILE` укажите абсолютный путь к файлу, доступному пользователю контейнера с UID 10000. Не вставляйте туда сам ключ. Для локального провайдера адрес должен быть доступен **из контейнера**. Внутри него `127.0.0.1` указывает на сам контейнер.

```bash
docker compose config --quiet
docker compose pull
docker compose up -d --wait --wait-timeout 240
docker compose ps
docker compose exec -T hermes hermes profile list
docker compose exec -T hermes hermes kanban list
```

Ожидаемый результат — сервис `hermes` в состоянии `healthy`, три профиля из таблицы ниже и доступная доска. Пустая доска при первом запуске нормальна. Это проверяет инфраструктуру. Доступ к модели подтверждает только реальный запрос.

## Как движется тикет

| Профиль | Работа | Как завершается задача |
| --- | --- | --- |
| [orchestrator](profiles/orchestrator/SOUL.md) | Уточняет требования, задаёт критерии приёмки и создаёт карточку для implementer | Закрывает планирование и освобождает дочернюю карточку |
| [implementer](profiles/implementer/SOUL.md) | Пишет код, запускает проверки, публикует рабочую ветку и сверяет SHA | Вызывает `kanban_request_review` |
| [reviewer](profiles/reviewer/SOUL.md) | Проверяет diff, SHA и тесты через `review_check` | Одобряет через `kanban_complete` или возвращает ту же карточку через `kanban_request_changes` |

**Done у планировщика означает, что ТЗ передано.** За реализацией следите в дочерней карточке. После замечаний ревьюера та же карточка возвращается исполнителю. Если задача заблокирована, читайте причину через `hermes kanban show`.

## Первый тикет

Следующий пример читает инструкции профилей, подключённые в контейнере только для чтения. Он обращается к настоящим моделям и может расходовать токены. Для этой проверки доступ к GitHub не нужен.

```bash
docker compose exec -T hermes hermes kanban create "Проверка ролей" \
  --assignee orchestrator --workspace dir:/opt/bundle/profiles \
  --body "Создай одну дочернюю задачу для implementer. Изучи три SOUL.md в /opt/bundle/profiles и перечисли, кто закрывает каждый тип карточки. Только анализ, без записи. Вставь в дочернюю карточку отдельную строку:
Analysis only. No file changes, commits, push or review."
docker compose exec -T hermes hermes kanban list
```

Замените `TASK_ID` на идентификатор из списка. Диспетчер проверяет очередь раз в минуту. Для отчёта достаточно планировщика и исполнителя.

```bash
docker compose exec -T hermes hermes kanban show TASK_ID
docker compose exec -T hermes hermes kanban watch
```

Для задач с кодом [подключите отдельный рабочий репозиторий](docker/README.md#рабочие-репозитории-и-ci). Укажите путь внутри контейнера, базовую ветку, ожидаемое поведение и проверяемые критерии приёмки. Не добавляйте строку `Analysis only` в такие задачи.

## Что проверяет CI

При каждом push GitHub Actions создаёт отдельную Ubuntu 26.04 microVM. Molecule запускает в ней готовый Docker-образ Hermes 1.1.1, повторяет развёртывание и проверяет, что повторный проход ничего не изменил. Три роли проводят тестовый тикет через настоящий локальный Git с ответами модели из [мока](tests/mock_kanban.py). Ключи моделей и доступ к вашему серверу не используются. Для приватного репозитория расходуются минуты GitHub Actions.

## Документация

- [AGENTS.md](AGENTS.md) — порядок действий для агента, которому поручена настройка.
- [Docker Compose](docker/README.md) — доступ к ключу, том данных, подключение репозитория и остановка.
- [Molecule и GitHub Actions](iac/README.md#github-actions-и-molecule) — устройство CI и диагностика.
- [Ansible и systemd](iac/README.md) и [ручная установка](NATIVE.md) — отдельный вариант без Docker.
- [Ограничения ролей](NATIVE.md#границы-полномочий) — проверки плагина и сетевые ограничения ревьюера.
