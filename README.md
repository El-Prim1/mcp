# Custom GitHub MCP Server

MCP-сервер (Model Context Protocol) для работы с GitHub через стандартный протокол MCP.  
Предоставляет набор инструментов: список репозиториев, веток, дерево файлов, чтение/запись/удаление файлов, создание веток и Pull Request'ов.

## Возможности

| Инструмент | Описание |
|---|---|
| `list_repositories` | Список репозиториев текущего пользователя или указанного владельца |
| `list_branches` | Все ветки репозитория с отметкой ветки по умолчанию |
| `get_repo_tree` | Полное рекурсивное дерево файлов и папок репозитория |
| `list_files` | Файлы и папки в указанной директории репозитория |
| `read_file` | Содержимое текстового файла репозитория |
| `write_file` | Создание или обновление файла с коммитом |
| `create_branch` | Создание новой ветки от исходной |
| `create_pull_request` | Создание Pull Request из одной ветки в другую |
| `delete_file` | Удаление файла из репозитория с коммитом |

Также доступен HTTP-эндпоинт `GET /health` для проверки состояния сервера и токена GitHub.

## Стек технологий

- [MCP SDK (Python)](https://github.com/modelcontextprotocol/python-sdk) — `mcp==2.3.0`
- [PyGithub](https://github.com/PyGithub/PyGithub) — `PyGithub==2.11.0`
- `python-dotenv`, `pydantic`, `uvicorn`

## Требования

- Python 3.10+
- GitHub Personal Access Token (PAT) с правами `repo` и `read:user`
- [ngrok](https://ngrok.com/) (опционально, для публичного доступа через туннель)

## Быстрый старт

### 1. Клонирование и виртуальное окружение

```bash
git clone <url-репозитория>
cd mcp
python -m venv venv
.\venv\Scripts\activate
pip install -r requirements.txt
```

### 2. Настройка переменных окружения

Скопируйте `.env` (или создайте новый) и укажите свои значения:

```env
GITHUB_TOKEN=github_pat_ВАШ_ТОКЕН_ЗДЕСЬ
PUBLIC_BASE_URL=https://ВАШ-ДОМЕН.ngrok-free.dev
```

> ⚠️ `.env` и `oauth_state.json` уже добавлены в `.gitignore` и не попадают в git.

### 3. Запуск через start.bat (Windows)

```bash
.\start.bat
```

Скрипт:
1. Остановит предыдущий экземпляр сервера (если был запущен)
2. Перезапустит ngrok-туннель на домен из `start.bat`
3. Запустит `mcp_server.py` на `127.0.0.1:8000`

### 4. Ручной запуск

```bash
set PUBLIC_BASE_URL=https://ВАШ-ДОМЕН.ngrok-free.dev
ngrok http --domain=ВАШ-ДОМЕН.ngrok-free.dev 8000
python mcp_server.py
```

Сервер будет доступен по адресу `http://127.0.0.1:8000/mcp` (streamable-http).

## Проверка работоспособности

После запуска сервера выполните health check:

```bash
python _check_health.py
```

Или в браузере/терминале:
- `http://127.0.0.1:8000/health`
- `https://ВАШ-ДОМЕН.ngrok-free.dev/health`

Ожидаемый ответ:

```json
{
  "status": "ok",
  "server": "Custom GitHub MCP",
  "github_token": "задан"
}
```

## Структура проекта

```
mcp/
├── mcp_server.py      # Основной MCP-сервер с GitHub-инструментами и OAuth-провайдером
├── requirements.txt   # Зависимости Python
├── start.bat          # Скрипт запуска (Windows): ngrok + сервер
├── _check_health.py   # Скрипт проверки здоровья сервера
├── _h.py              # Упрощённый health-check (локальный)
├── .env               # Переменные окружения (секреты — не в git)
├── oauth_state.json   # Состояние OAuth-клиентов и токенов (секрет — не в git)
├── .gitignore         # Исключения из git
└── README.md          # Этот файл
```

## Переменные окружения

| Переменная | Описание | Пример |
|---|---|---|
| `GITHUB_TOKEN` | GitHub Personal Access Token | `github_pat_11BC...` |
| `PUBLIC_BASE_URL` | Публичный базовый URL сервера (для OAuth и transport security) | `https://tracing-employee-fiddle.ngrok-free.dev` |

## Безопасность

- Никогда не коммитьте `.env` и `oauth_state.json` — они содержат секреты и уже добавлены в `.gitignore`.
- Используйте GitHub PAT с минимально необходимыми правами (`repo`, `read:user`).
- Токены OAuth хранятся локально в `oauth_state.json` в зашифрованном/текстовом виде — ограничьте доступ к файлу.

## Лицензия

MIT