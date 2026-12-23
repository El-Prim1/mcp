# Custom GitHub MCP Server

MCP-сервер (Model Context Protocol) для работы с GitHub через стандартный протокол MCP.  
Предоставляет набор инструментов: список репозиториев, веток, дерево файлов, чтение/запись/удаление файлов, коммит нескольких файлов одним коммитом, создание веток и Pull Request'ов, а также запуски и задачи GitHub Actions.

## Возможности

| Инструмент | Описание |
|---|---|
| `list_repositories` | Список репозиториев текущего пользователя или указанного владельца |
| `list_branches` | Все ветки репозитория с отметкой ветки по умолчанию |
| `get_repo_tree` | Полное рекурсивное дерево файлов и папок репозитория |
| `list_files` | Файлы и папки в указанной директории репозитория |
| `read_file` | Содержимое текстового файла репозитория |
| `write_file` | Создание или обновление файла в репозитории |
| `commit_files` | Один коммит с несколькими файлами в существующей ветке (Git Data API; текст `utf-8` или `base64`) |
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
- [ngrok](https://ngrok.com/) (Windows) — публичный доступ через туннель с постоянным HTTPS-адресом `https://<ваш-домен>.ngrok-free.app`. Без туннеля сервер работает локально на `127.0.0.1:8000`.

## Быстрый старт

### 1. Клонирование и виртуальное окружение

```bash
git clone <url-репозитория>
cd mcp
python -m venv venv
.\venv\Scripts\activate
pip install -r requirements.txt
```

### 2. Настройка ngrok

Установите ngrok (из Microsoft Store или с https://ngrok.com/download), затем один раз привяжите аккаунт:

```powershell
ngrok config add-authtoken <ВАШ_AUTHTOKEN>
```

Получите бесплатный постоянный домен в панели ngrok: https://dashboard.ngrok.com/domains  
Пример домена: `your-name.ngrok-free.app`.

### 3. Настройка переменных окружения

Скопируйте `.env.example` в `.env` и укажите свои значения:

```env
GITHUB_TOKEN=github_pat_ВАШ_ТОКЕН_ЗДЕСЬ
PUBLIC_BASE_URL=https://your-name.ngrok-free.app
```

> ⚠️ `.env` и `oauth_state.json` уже добавлены в `.gitignore` и не попадают в git.

### 4. Запуск через start.bat (Windows)

```bash
.\start.bat
```

Скрипт (`start_server.ps1`):
1. Найдёт `ngrok.exe` (в PATH, в папке проекта, в `tools\`, в `%LOCALAPPDATA%\ngrok\` или в `C:\Program Files\ngrok\`)
2. Возьмёт постоянный домен из `PUBLIC_BASE_URL` в `.env` (или из параметра `-Domain`)
3. Остановит предыдущий экземпляр сервера и ngrok (если были запущены)
4. Запустит ngrok на порт 8000 с постоянным доменом (`ngrok http 8000 --url=<домен>`)
5. Получит публичный URL из локального API ngrok (`http://127.0.0.1:4040/api/tunnels`) и проверит, что он совпадает с доменом из `PUBLIC_BASE_URL`
6. Обновит `PUBLIC_BASE_URL` в `.env` этим URL
7. Запустит `mcp_server.py` на `127.0.0.1:8000` и дождётся ответа `/health`

### 5. Ручной запуск

```powershell
# Один раз: привязка аккаунта ngrok
ngrok config add-authtoken <ВАШ_AUTHTOKEN>
# Публичный туннель на 127.0.0.1:8000 с постоянным доменом
ngrok http 8000 --url=your-name.ngrok-free.app
# Во втором окне — сервер
python mcp_server.py
```

Укажите публичный URL в `.env` (`PUBLIC_BASE_URL=https://your-name.ngrok-free.app`).

Сервер будет доступен по адресу `http://127.0.0.1:8000/mcp` (streamable-http).

### 6. Остановка

```bash
.\stop.bat
```

Останавливает MCP-сервер и ngrok.

## Проверка работоспособности

После запуска сервера выполните health check:

```bash
python -c "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=5).read().decode())"
```

Или в браузере/терминале:
- `http://127.0.0.1:8000/health`
- `https://your-name.ngrok-free.app/health` (ваш домен из `PUBLIC_BASE_URL`)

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
├── start_server.ps1   # Запуск ngrok и MCP-сервера
├── stop.bat           # Остановка MCP-сервера и ngrok
├── requirements.txt   # Зависимости Python
├── .env.example       # Шаблон переменных окружения
├── .env               # Переменные окружения (секреты — не в git)
├── oauth_state.json   # Состояние OAuth-клиентов и токенов (секрет — не в git)
├── tools/             # Логи ngrok и сервера (создаётся при запуске)
├── venv/              # Виртуальное окружение
└── README.md          # Этот файл
```

## Переменные окружения

| Переменная | Описание | Пример |
|---|---|---|
| `GITHUB_TOKEN` | GitHub Personal Access Token | `github_pat_11BC...` |
| `PUBLIC_BASE_URL` | Публичный базовый URL сервера (домен ngrok, OAuth и transport security). Из него скрипт берёт домен для ngrok и обновляет его автоматически | `https://your-name.ngrok-free.app` |

## Безопасность

- Никогда не коммитьте `.env` и `oauth_state.json` — они содержат секреты и уже добавлены в `.gitignore`.
- Используйте GitHub PAT с минимально необходимыми правами (`repo` и `read:user`).
- Токены OAuth хранятся в `oauth_state.json` — ограничьте доступ к файлу.

## Лицензия

MIT
