# Hermes Kanban в Docker

[Compose](../compose.yaml) использует готовый образ [Nous Research](https://hermesagent.com/docs/user-guide/docker). Один контейнер запускает Gateway, который распределяет задачи между тремя профилями. Порты наружу не публикуются. Каталог `/opt/data` хранится в именованном томе. Инструкции, плагин и скрипт запуска подключаются из репозитория только для чтения.

В CI проверен Hermes Agent 1.1.1. Образ закреплён по digest `sha256:ddd4943cdf27b97202d3d045490bc4413cddfffd7d91ba7b04f06964b977ec6f`. Для смены версии обновите ссылки в Compose, workflow, `iac/ci/microvm.sh` и `iac/molecule/default/converge.yml` в одном коммите. Сборка из исходников не требуется.

## Запуск отдельного экземпляра

Из корня репозитория задайте переменные в локальном файле `.env`. Подставьте адрес OpenAI-совместимого API и идентификаторы моделей вашего провайдера.

```dotenv
MODEL_URL=https://api.example.org/v1
MODEL_ORCHESTRATOR=planner-model
MODEL_IMPLEMENTER=coding-model
MODEL_REVIEWER=review-model
MODEL_KEY_FILE=/absolute/path/outside/repository/model-key
```

В файле `MODEL_KEY_FILE` должен быть только ключ. Compose монтирует его как секрет в `/run/secrets/model_key`. Убедитесь, что пользователь контейнера (UID 10000) может прочитать файл. Скрипт запуска сохраняет ключ в конфигурациях с режимом 0600. Защищайте том и его резервные копии. Все профили работают от одного пользователя, поэтому не запускайте недоверенные задания с привилегированными ключами.

```bash
docker compose config --quiet
docker compose pull
docker compose up -d --wait
docker compose exec hermes hermes profile list
docker compose exec hermes hermes kanban list
docker compose logs --tail 60 hermes
```

Для остановки используйте `docker compose down` без удаления томов. При повторном запуске скрипт обновляет инструкции, плагин и управляемые ключи YAML. Используйте отдельный том для этого проекта. Одновременный запуск двух диспетчеров на одной базе недопустим.

## Рабочие репозитории и CI

Для рабочего проекта отдельно подготовьте Git-репозиторий и разрешения внутри контейнера. В тикете укажите путь, доступный внутри контейнера. Docker-сокет хоста и SSH-ключи автоматически не подключаются.

Для отдельного checkout добавьте локальный `compose.override.yaml` в корень проекта. Если файл уже есть, объедините настройки с существующими. Пример даёт исполнителю доступ на запись только в выбранный каталог хоста.

```yaml
services:
  hermes:
    volumes:
      - type: bind
        source: /absolute/path/to/dedicated-checkout
        target: /workspace/project
        bind:
          create_host_path: false
```

Используйте самостоятельный клон с каталогом `.git` внутри него. У связанного worktree файл `.git` может ссылаться на отсутствующий в контейнере путь. Перед запуском убедитесь, что пользователь контейнера имеет доступ к файлам. Не отключайте проверку владельца Git глобально.

```bash
docker compose config --quiet
docker compose up -d --wait --wait-timeout 240
docker compose exec -T hermes git -C /workspace/project status --short --branch
docker compose exec -T hermes git -C /workspace/project remote
```

В карточке укажите `dir:/workspace/project`. Для этого общего каталога выполняйте задачи последовательно. Рабочая ветка и публикация требуют настроенного Git-автора и отдельной авторизации с минимальными правами. Ревьюер не может обращаться к сетевому origin из `review_check`. Для независимой сверки опубликованного SHA подготовьте подтверждение из доверенной CI-системы.

В [GitHub Actions](../.github/workflows/ci.yml) временная Ubuntu microVM запускает Docker с `HERMES_FIXTURE=1`. Ключей моделей в ней нет. Тест использует отдельную доску, локальный HTTP-сервер и локальный Git. В CI проверяются синтаксис Compose и фактический запуск контейнера через Molecule. Продакшен-конфигурация провайдера в этом тесте не используется.
