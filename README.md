# Custom GitHub MCP Server

MCP-сервер (Model Context Protocol) для работы с GitHub через стандартный протокол MCP.  
Предоставляет набор инструментов: список репозиториев, веток, дерево файлов, чтение/запись/удаление файлов, создание веток и Pull Request'ов, а также запуски и задачи GitHub Actions.

## Возможности

| Инструмент | Описание |
|---|---|
| `list_repositories` | Список репозиториев текущего пользователя или указанного владельца |
| `list_branches` | Все ветки репозитория с отметкой ветки по умолчанию |
| `get_repo_tree` | Полное рекурсивное дерево файлов и папок репозитория |
| `list_files` | Файлы и папки в указанной директории репозитория |
| `read_file` | Содержимое текстового файла репозитория |
| `write_file` | Создание или обновление файла в репозитории |
| `create_branch` | Создание новой ветки от исходной |
| `create_pull_request` | Создание Pull Request из одной ветки в другую |
| `delete_file` | Удаление файла из репозитория |
| `list_workflow_runs` | Запуски GitHub Actions для репозитория |
| `list_workflow_jobs` | Задачи (jobs) запусков workflows |
| `get_workflow_job_logs` | Логи задачи workflow |

Также доступен HTTP-эндпоинт `GET /health` (без авторизации) для проверки состояния сервера и токена GitHub.

## Стек технологий

- [MCP SDK (Python)](https://github.com/modelcontextprotocol/python-sdk) — `mcp==2.3.0`
- [PyGithub](https://github.com/PyGithub/PyGithub) — `PyGithub==2.11.0`
- `python-dotenv`, `pydantic`, `uvicorn`

## Требования

- Python 3.10+
- GitHub Personal Access Token (PAT) с правами `repo` и `read:user`
- [Tailscale](https://tailscale.com/) (Windows) — публичный доступ через **Tailscale Funnel** (постоянный HTTPS-адрес `https://<устройство>.<tailnet>.ts.net`). Без туннеля сервер работает локально на `127.0.0.1:8000`.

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
PUBLIC_BASE_URL=https://legion-e.tail2b7f8c.ts.net
```

> ⚠️ `.env` и `oauth_state.json` уже добавлены в `.gitignore` и не попадают в git.

### 3. Запуск через start.bat (Windows)

```bash
.\start.bat
```

Скрипт (`start_server.ps1`):
1. Остановит предыдущий экземпляр сервера (если был запущен)
2. Возьмёт постоянный публичный URL из Tailscale (`tailscale status --json`) и включит Funnel на порт 8000 (`tailscale funnel --bg --yes 8000`)
3. Обновит `PUBLIC_BASE_URL` в `.env` этим URL
4. Запустит `mcp_server.py` на `127.0.0.1:8000`

### 4. Ручной запуск

```powershell
# Один раз: авторизация в Tailscale
tailscale up
# Публичный туннель на 127.0.0.1:8000 (постоянный URL)
tailscale funnel --bg 8000
```

Укажите публичный URL в `.env` (`PUBLIC_BASE_URL=https://<устройство>.<tailnet>.ts.net`).

Сервер будет доступен по адресу `http://127.0.0.1:8000/mcp` (streamable-http).

### 5. Остановка

```bash
.\stop.bat
```

Останавливает MCP-сервер и выключает Funnel.

## Проверка работоспособности

После запуска сервера выполните health check:

```bash
python -c "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=5).read().decode())"
```

Или в браузере/терминале:
- `http://127.0.0.1:8000/health`
- `https://legion-e.tail2b7f8c.ts.net/health`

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
├── start.bat          # Запуск (Windows): вызывает start_server.ps1
├── start_server.ps1  # Запуск Tailscale Funnel и MCP-сервера
├── stop.bat           # Остановка MCP-сервера и Funnel
├── requirements.txt   # Зависимости Python
├── .env.example       # Шаблон переменных окружения
├── .env               # Переменные окружения (секреты — не в git)
├── oauth_state.json   # Состояние OAuth-клиентов и токенов (секрет — не в git)
├── venv/              # Виртуальное окружение
└── README.md          # Этот файл
```

## Переменные окружения

| Переменная | Описание | Пример |
|---|---|---|
| `GITHUB_TOKEN` | GitHub Personal Access Token | `github_pat_11BC...` |
| `PUBLIC_BASE_URL` | Публичный базовый URL сервера (для OAuth и transport security) | `https://xxx.trycloudflare.com` |

## Безопасность

- Никогда не коммитьте `.env` и `oauth_state.json` — они содержат секреты и уже добавлены в `.gitignore`.
- Используйте GitHub PAT с минимально необходимыми правами (`repo` и `read:user`).
- Токены OAuth хранятся в `oauth_state.json` — ограничьте доступ к файлу.

## Лицензия

MIT
