import base64
import binascii
import gzip
import json
import os
import secrets
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Literal
from urllib.parse import urlparse, urlsplit, urlunsplit

from dotenv import load_dotenv
from pydantic import AnyHttpUrl, AnyUrl, BaseModel

from github import Github, GithubException, Auth
from github.InputGitTreeElement import InputGitTreeElement
from mcp.server.mcpserver import MCPServer
from mcp.server.auth.settings import AuthSettings, ClientRegistrationOptions
from mcp.server.auth.provider import (
    OAuthAuthorizationServerProvider,
    AuthorizationParams,
    AuthorizationCode,
    RefreshToken,
    AccessToken,
)
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken
from mcp.server.transport_security import TransportSecuritySettings

# =====================================================================
# ЗАГРУЗКА .env И ЧТЕНИЕ ПЕРЕМЕННЫХ ОКРУЖЕНИЯ
# =====================================================================
# .env загружается из директории скрипта ДО чтения любых переменных окружения.
load_dotenv(Path(__file__).resolve().parent / ".env")

GITHUB_TOKEN = os.getenv("GITHUB_TOKEN")

PUBLIC_BASE_URL = os.getenv("PUBLIC_BASE_URL", "http://localhost:8000").strip().rstrip("/")
if not PUBLIC_BASE_URL.startswith(("http://", "https://")):
    PUBLIC_BASE_URL = f"https://{PUBLIC_BASE_URL}"
print(f"GITHUB_TOKEN - {'задан' if GITHUB_TOKEN else 'НЕ ЗАДАН'}")
print(f"PUBLIC_BASE_URL - {PUBLIC_BASE_URL}")

# Файл с сохранённым OAuth-состоянием (клиенты, токены) — переживает перезапуск.
OAUTH_STATE_FILE = Path(__file__).resolve().parent / "oauth_state.json"

# Разрешённые redirect-uri для веб-клиента Gemini (OAuth handshake).
GEMINI_REDIRECT_URI = AnyHttpUrl(
    "https://oauth-redirect.googleusercontent.com/r/user_bound_custom-mcp-5f466e315a4be57cafcf318f"
)
GOOGLE_REDIRECT_URI = AnyHttpUrl("https://google.com")


def _normalize_redirect_uri(uri: AnyUrl) -> AnyUrl:
    """Добавляет завершающий '/' к URL с пустым путём.

    SDK разбирает redirect_uri из запроса /authorize с завершающим '/' (https://google.com/),
    а клиент может зарегистрировать его без '/' (https://google.com). Из-за этого
    проверка redirect_uri падала с ошибкой «not registered for client».
    """
    text = str(uri)
    parts = urlsplit(text)
    if parts.scheme and parts.netloc and parts.path == "":
        text = urlunsplit(parts._replace(path="/"))
    return AnyUrl(text)


def _normalize_client_redirect_uris(info: OAuthClientInformationFull) -> None:
    if info.redirect_uris:
        info.redirect_uris = [_normalize_redirect_uri(u) for u in info.redirect_uris]

# Домен туннеля (ngrok и т.п.) для TransportSecuritySettings.
_tunnel_host = urlparse(PUBLIC_BASE_URL).hostname or ""
_TUNNEL_ORIGIN = f"{urlparse(PUBLIC_BASE_URL).scheme}://{_tunnel_host}" if _tunnel_host else ""

# Распознаваемые плейсхолдеры токена (не валидный GitHub-токен).
_TOKEN_PLACEHOLDERS = {
    "",
    "ваш_токен",
    "your_token",
    "your-github-token",
    "your_github_token",
    "your_github_pat",
    "your_github_pat_here",
    "placeholder",
    "insert_token_here",
    "your_github_token_here",
    "ghp_yourtoken",
    "github_pat_your_token",
}


def _token_is_placeholder(token: str | None) -> bool:
    if not token:
        return True
    low = token.strip().lower()
    if low in _TOKEN_PLACEHOLDERS:
        return True
    # Явные заготовки вида "your ... token ... here"
    return ("your" in low and "token" in low and ("here" in low or low.endswith("token")))


# =====================================================================
# OAUTH-ПРОВАЙДЕР ДЛЯ КЛИЕНТА GEMINI (authorization_code + refresh_token)
# =====================================================================

class SimpleGeminiOAuthProvider(
    OAuthAuthorizationServerProvider[AuthorizationCode, RefreshToken, AccessToken]
):
    """Простой встроенный OAuth 2.0 Authorization Server для веб-клиента Gemini.

    Поддерживает grant types: authorization_code, refresh_token.
    Токены хранятся в памяти (одно приложение, один процесс).
    """

    def __init__(self) -> None:
        self.clients: dict[str, OAuthClientInformationFull] = {}
        self.auth_codes: dict[str, AuthorizationCode] = {}
        self.tokens: dict[str, AccessToken] = {}
        self.refresh_tokens: dict[str, RefreshToken] = {}
        self._load()

    def _load(self) -> None:
        """Загружает OAuth-состояние с диска, чтобы рестарт не рвал коннектор."""
        try:
            data = json.loads(OAUTH_STATE_FILE.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return
        except Exception as exc:
            print(f"[OAuth state] не удалось загрузить {OAUTH_STATE_FILE.name}: {exc}")
            return

        now = time.time()
        try:
            self.clients = {
                cid: OAuthClientInformationFull.model_validate(raw)
                for cid, raw in data.get("clients", {}).items()
            }
            self.auth_codes = {
                code: AuthorizationCode.model_validate(raw)
                for code, raw in data.get("auth_codes", {}).items()
                if (raw.get("expires_at") or 0) > now
            }
            self.tokens = {
                token: AccessToken.model_validate(raw)
                for token, raw in data.get("tokens", {}).items()
                if (raw.get("expires_at") or 0) > now
            }
            self.refresh_tokens = {
                token: RefreshToken.model_validate(raw)
                for token, raw in data.get("refresh_tokens", {}).items()
                if (raw.get("expires_at") or 0) > now
            }
        except Exception as exc:
            print(f"[OAuth state] не удалось разобрать {OAUTH_STATE_FILE.name}: {exc}")
            return

        # Нормализуем redirect_uri старых клиентов, сохранённых без завершающего '/'.
        for info in self.clients.values():
            _normalize_client_redirect_uris(info)

        print(
            f"[OAuth state] загружено: клиентов={len(self.clients)}, "
            f"access-токенов={len(self.tokens)}, refresh-токенов={len(self.refresh_tokens)}"
        )

    def _save(self) -> None:
        """Атомарно сохраняет OAuth-состояние на диск."""
        data = {
            "clients": {
                cid: info.model_dump(mode="json") for cid, info in self.clients.items()
            },
            "auth_codes": {
                code: ac.model_dump(mode="json") for code, ac in self.auth_codes.items()
            },
            "tokens": {
                token: at.model_dump(mode="json") for token, at in self.tokens.items()
            },
            "refresh_tokens": {
                token: rt.model_dump(mode="json")
                for token, rt in self.refresh_tokens.items()
            },
        }
        try:
            tmp = OAUTH_STATE_FILE.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, OAUTH_STATE_FILE)
        except Exception as exc:
            print(f"[OAuth state] не удалось сохранить {OAUTH_STATE_FILE.name}: {exc}")

    async def get_client(self, client_id: str) -> OAuthClientInformationFull | None:
        if client_id not in self.clients:
            self.clients[client_id] = OAuthClientInformationFull(
                client_id=client_id,
                client_secret="gemini-local-secret",
                redirect_uris=[GEMINI_REDIRECT_URI, GOOGLE_REDIRECT_URI],
                grant_types=["authorization_code", "refresh_token"],
                response_types=["code"],
                token_endpoint_auth_method="client_secret_post",
            )
            self._save()
        else:
            info = self.clients[client_id]
            _normalize_client_redirect_uris(info)
            if (info.client_name or "").strip().lower() == "google" and info.token_endpoint_auth_method != "none":
                info.token_endpoint_auth_method = "none"
                info.client_secret = None
                info.client_secret_expires_at = None
                self._save()
        print(
            f"[OAuth get_client] client_id={client_id} "
            f"redirect_uris={[str(u) for u in (self.clients[client_id].redirect_uris or [])]}"
        )
        return self.clients[client_id]

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        # Gemini (client_name "Google") регистрирует публичного клиента (RFC 7591 public client):
        # SDK по умолчанию превращает отсутствие token_endpoint_auth_method в client_secret_post
        # и выдаёт client_secret — из-за этого Gemini может отклонить регистрацию.
        if (client_info.client_name or "").strip().lower() == "google":
            client_info.token_endpoint_auth_method = "none"
            client_info.client_secret = None
            client_info.client_secret_expires_at = None
        _normalize_client_redirect_uris(client_info)
        self.clients[client_info.client_id or secrets.token_urlsafe(16)] = client_info
        self._save()
        print(
            f"[OAuth register_client] client_id={client_info.client_id} "
            f"auth_method={client_info.token_endpoint_auth_method} "
            f"redirect_uris={[str(u) for u in (client_info.redirect_uris or [])]}"
        )

    async def authorize(
        self, client: OAuthClientInformationFull, params: AuthorizationParams
    ) -> str:
        """Выпускает authorization code и перенаправляет клиента на его redirect_uri."""
        code = secrets.token_urlsafe(32)  # 256 bits entropy (RFC 6749 §10.10: >= 128 bits)
        self.auth_codes[code] = AuthorizationCode(
            code=code,
            scopes=params.scopes or [],
            expires_at=time.time() + 300,
            client_id=client.client_id or "gemini-client",
            code_challenge=params.code_challenge,
            redirect_uri=params.redirect_uri,
            redirect_uri_provided_explicitly=params.redirect_uri_provided_explicitly,
            resource=params.resource,
        )
        self._save()
        redirect_url = str(params.redirect_uri)
        separator = "&" if "?" in redirect_url else "?"
        state_part = f"state={params.state}" if params.state else ""
        code_part = f"code={code}"
        return f"{redirect_url}{separator}{code_part}{('&' + state_part) if state_part else ''}"

    async def load_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: str
    ) -> AuthorizationCode | None:
        return self.auth_codes.get(authorization_code)

    async def exchange_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: AuthorizationCode
    ) -> OAuthToken:
        self.auth_codes.pop(authorization_code.code, None)
        access_token = secrets.token_urlsafe(32)
        refresh_token = secrets.token_urlsafe(32)

        self.tokens[access_token] = AccessToken(
            token=access_token,
            client_id=authorization_code.client_id,
            scopes=authorization_code.scopes,
            expires_at=int(time.time()) + 86400 * 30,
            resource=authorization_code.resource,
        )
        self.refresh_tokens[refresh_token] = RefreshToken(
            token=refresh_token,
            client_id=authorization_code.client_id,
            scopes=authorization_code.scopes,
            expires_at=int(time.time()) + 86400 * 90,
            resource=authorization_code.resource,
        )
        self._save()
        return OAuthToken(
            access_token=access_token,
            token_type="Bearer",
            expires_in=86400 * 30,
            refresh_token=refresh_token,
            scope=" ".join(authorization_code.scopes),
        )

    async def load_refresh_token(
        self, client: OAuthClientInformationFull, refresh_token: str
    ) -> RefreshToken | None:
        return self.refresh_tokens.get(refresh_token)

    async def exchange_refresh_token(
        self,
        client: OAuthClientInformationFull,
        refresh_token: RefreshToken,
        scopes: list[str],
    ) -> OAuthToken:
        # Ротация: старый refresh-токен аннулируется, выпускается пара новых токенов.
        self.refresh_tokens.pop(refresh_token.token, None)
        new_access = secrets.token_urlsafe(32)
        new_refresh = secrets.token_urlsafe(32)
        self.tokens[new_access] = AccessToken(
            token=new_access,
            client_id=refresh_token.client_id,
            scopes=scopes or refresh_token.scopes,
            expires_at=int(time.time()) + 86400 * 30,
            resource=refresh_token.resource,
        )
        self.refresh_tokens[new_refresh] = RefreshToken(
            token=new_refresh,
            client_id=refresh_token.client_id,
            scopes=scopes or refresh_token.scopes,
            expires_at=int(time.time()) + 86400 * 90,
            resource=refresh_token.resource,
        )
        self._save()
        return OAuthToken(
            access_token=new_access,
            token_type="Bearer",
            expires_in=86400 * 30,
            refresh_token=new_refresh,
            scope=" ".join(scopes or refresh_token.scopes),
        )

    async def load_access_token(self, token: str) -> AccessToken | None:
        return self.tokens.get(token)

    async def revoke_token(self, token: AccessToken | RefreshToken) -> None:
        if isinstance(token, AccessToken):
            self.tokens.pop(token.token, None)
        elif isinstance(token, RefreshToken):
            self.refresh_tokens.pop(token.token, None)
        self._save()


# =====================================================================
# ИНИЦИАЛИЗАЦИЯ MCPSERVER (MCP SDK v2) И GITHUB CLIENT
# =====================================================================
oauth_provider = SimpleGeminiOAuthProvider()

mcp = MCPServer(
    name="Custom GitHub MCP",
    auth_server_provider=oauth_provider,
    auth=AuthSettings(
        issuer_url=AnyHttpUrl(PUBLIC_BASE_URL),
        resource_server_url=AnyHttpUrl(f"{PUBLIC_BASE_URL}/mcp"),
        client_registration_options=ClientRegistrationOptions(
            enabled=True,
            valid_scopes=["repo", "read:user"],
            default_scopes=["repo"],
        ),
        required_scopes=[],
        validate_token_resource=False,
    ),
)


def get_github() -> Github:
    """Возвращает авторизованный клиент PyGithub.

    Ошибка поднимается только при вызове GitHub-инструментов — сервер при этом
    продолжает работать (не падает при старте).
    """
    token = os.getenv("GITHUB_TOKEN") or GITHUB_TOKEN
    if not token or _token_is_placeholder(token):
        raise ValueError(
            "Не задан GITHUB_TOKEN (или задан плейсхолдер). "
            "Укажите реальный токен в .env или переменной окружения GITHUB_TOKEN."
        )
    return Github(auth=Auth.Token(token))


def format_error(action: str, err: Exception) -> str:
    """Единообразное форматирование ошибок всех GitHub-инструментов."""
    if isinstance(err, GithubException):
        msg = err.data.get("message", str(err)) if isinstance(err.data, dict) else str(err)
        return f"Ошибка GitHub API при выполнении '{action}' (код {err.status}): {msg}"
    return f"Ошибка при выполнении '{action}': {type(err).__name__} — {str(err)}"


# =====================================================================
# ИНСТРУМЕНТЫ (TOOLS) ДЛЯ РАБОТЫ С РЕПОЗИТОРИЯМИ GITHUB
# =====================================================================
@mcp.tool()
def list_repositories(
    username: str | None = None,
    include_private: bool = True,
    limit: int = 100,
) -> str:
    """Возвращает список репозиториев текущего пользователя или указанного владельца.

    Args:
        username: Имя владельца (user/organization). Если не указано — репозитории
            авторизованного пользователя (по токену GITHUB_TOKEN).
        include_private: Включать ли приватные репозитории.
        limit: Максимальное количество репозиториев (1..500).
    """
    try:
        gh = get_github()
        max_items = max(1, min(limit, 500))
        repos = []

        if username:
            owner = gh.get_user(username)
            for repo in owner.get_repos():
                if not include_private and repo.private:
                    continue
                repos.append(repo)
                if len(repos) >= max_items:
                    break
        else:
            user = gh.get_user()
            affiliation = (
                "owner,collaborator,organization_member"
                if include_private
                else "owner"
            )
            for repo in user.get_repos(affiliation=affiliation):
                repos.append(repo)
                if len(repos) >= max_items:
                    break

        if not repos:
            target = username or "текущего пользователя"
            return f"Репозитории для '{target}' не найдены."

        lines = []
        for repo in repos:
            visibility = "private" if repo.private else "public"
            branch = repo.default_branch or "main"
            lines.append(f"[{visibility}] {repo.full_name} (default: {branch})")
        return "\n".join(lines)
    except Exception as err:
        return format_error("получения списка репозиториев", err)


@mcp.tool()
def list_branches(repo_name: str) -> str:
    """Возвращает список всех веток репозитория."""
    try:
        gh = get_github()
        repo = gh.get_repo(repo_name)
        branches = list(repo.get_branches())
        if not branches:
            return f"В репозитории '{repo_name}' нет веток."
        default_branch = repo.default_branch
        lines = []
        for branch in branches:
            marker = " (default)" if branch.name == default_branch else ""
            lines.append(f"{branch.name}{marker} ({branch.commit.sha[:7]})")
        return "\n".join(lines)
    except Exception as err:
        return format_error(f"получения списка веток '{repo_name}'", err)


@mcp.tool()
def get_repo_tree(repo_name: str, branch: str = "main") -> str:
    """Возвращает полное рекурсивное дерево файлов и папок репозитория."""
    try:
        gh = get_github()
        repo = gh.get_repo(repo_name)
        git_tree = repo.get_git_tree(sha=branch, recursive=True)
        lines = []
        for item in git_tree.tree:
            prefix = "[DIR] " if item.type == "tree" else "[FILE]"
            lines.append(f"{prefix} {item.path}")
        if not lines:
            return f"Репозиторий '{repo_name}' (ветка '{branch}') пуст."
        return "\n".join(lines)
    except Exception as e:
        return format_error("получения дерева репозитория", e)


@mcp.tool()
def list_files(repo_name: str, path: str = "", branch: str = "main") -> str:
    """Возвращает список файлов и папок в указанной директории репозитория."""
    try:
        gh = get_github()
        repo = gh.get_repo(repo_name)
        contents = repo.get_contents(path, ref=branch)
        if not isinstance(contents, list):
            contents = [contents]
        lines = [
            f"[{'DIR' if item.type == 'dir' else 'FILE'}] {item.path}"
            for item in contents
        ]
        return "\n".join(lines) if lines else "Папка пуста."
    except Exception as e:
        return format_error(f"чтения папки '{path}'", e)


@mcp.tool()
def read_file(repo_name: str, file_path: str, branch: str = "main") -> str:
    """Читает и возвращает содержимое текстового файла в виде строки."""
    try:
        gh = get_github()
        repo = gh.get_repo(repo_name)
        file_content = repo.get_contents(file_path, ref=branch)
        if isinstance(file_content, list):
            return (
                f"Ошибка: '{file_path}' является папкой, а не файлом. "
                f"Используйте list_files."
            )
        try:
            return file_content.decoded_content.decode("utf-8")
        except UnicodeDecodeError:
            return f"Файл '{file_path}' является бинарным и не может быть прочитан как текст."
    except Exception as e:
        return format_error(f"чтения файла '{file_path}'", e)


@mcp.tool()
def write_file(
    repo_name: str,
    file_path: str,
    content: str,
    commit_message: str,
    branch: str = "main",
) -> str:
    """Создаёт новый файл или перезаписывает существующий с указанным коммитом."""
    try:
        gh = get_github()
        repo = gh.get_repo(repo_name)
        try:
            existing = repo.get_contents(file_path, ref=branch)
            if isinstance(existing, list):
                return f"Ошибка: путь '{file_path}' указывает на папку."
            repo.update_file(
                path=existing.path,
                message=commit_message,
                content=content,
                sha=existing.sha,
                branch=branch,
            )
            return f"Файл '{file_path}' успешно обновлён в ветке '{branch}'."
        except GithubException as gh_err:
            if gh_err.status == 404:
                repo.create_file(
                    path=file_path,
                    message=commit_message,
                    content=content,
                    branch=branch,
                )
                return f"Новый файл '{file_path}' успешно создан в ветке '{branch}'."
            raise gh_err
    except Exception as err:
        return format_error(f"записи файла '{file_path}'", err)


# Ограничения commit_files (защита от чрезмерно больших запросов).
_MAX_COMMIT_FILES = 200
_MAX_COMMIT_FILE_BYTES = 10 * 1024 * 1024


class FileEntry(BaseModel):
    """Файл для одного коммита в commit_files."""

    path: str
    content: str
    encoding: Literal["utf-8", "base64"] = "utf-8"


def _normalize_repo_path(path: str) -> str:
    """Нормализует путь в репозитории и отклоняет небезопасные значения."""
    p = (path or "").strip()
    while p.startswith("./"):
        p = p[2:]
    if not p:
        raise ValueError("пустой путь")
    if "\\" in p or p.startswith("/") or "\x00" in p:
        raise ValueError("путь должен быть относительным и использовать '/'")
    parts = p.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise ValueError("недопустимый путь (пустые сегменты, '.' или '..')")
    return p


@mcp.tool()
def commit_files(
    repo_name: str,
    branch: str,
    message: str,
    files: list[FileEntry],
) -> str:
    """Создаёт один коммит с несколькими файлами в существующей ветке через Git Data API.

    Каждый файл — объект {path, content, encoding?}. encoding: "utf-8" (по умолчанию)
    для текста или "base64" для бинарных файлов. Существующие файлы перезаписываются,
    остальные файлы ветки не изменяются. Ветка должна существовать.
    """
    try:
        # --- Валидация входных данных до любых обращений к GitHub API ---
        message_clean = message.strip() if message else ""
        if not message_clean:
            return "Ошибка: сообщение коммита (message) не может быть пустым."

        branch_name = (branch or "").strip()
        if branch_name.startswith("refs/heads/"):
            branch_name = branch_name[len("refs/heads/"):]
        if not branch_name:
            return "Ошибка: имя ветки (branch) не может быть пустым."

        if not files:
            return "Ошибка: список файлов (files) не может быть пустым."
        if len(files) > _MAX_COMMIT_FILES:
            return (
                f"Ошибка: слишком много файлов ({len(files)}), "
                f"максимум {_MAX_COMMIT_FILES} за один коммит."
            )

        prepared: list[tuple[str, str, str]] = []
        seen_paths: set[str] = set()
        for entry in files:
            try:
                path = _normalize_repo_path(entry.path)
            except ValueError as err:
                return f"Ошибка: некорректный путь '{entry.path}': {err}."
            if path in seen_paths:
                return f"Ошибка: путь '{path}' указан в files несколько раз."
            seen_paths.add(path)

            if entry.encoding == "base64":
                b64 = "".join(entry.content.split())
                try:
                    raw = base64.b64decode(b64, validate=True)
                except (ValueError, binascii.Error):
                    return (
                        f"Ошибка: файл '{path}' содержит некорректные base64-данные "
                        "(encoding='base64')."
                    )
                if len(raw) > _MAX_COMMIT_FILE_BYTES:
                    return (
                        f"Ошибка: файл '{path}' слишком большой "
                        f"({len(raw)} байт), максимум {_MAX_COMMIT_FILE_BYTES}."
                    )
                prepared.append((path, b64, "base64"))
            else:
                size = len(entry.content.encode("utf-8"))
                if size > _MAX_COMMIT_FILE_BYTES:
                    return (
                        f"Ошибка: файл '{path}' слишком большой "
                        f"({size} байт), максимум {_MAX_COMMIT_FILE_BYTES}."
                    )
                prepared.append((path, entry.content, "utf-8"))

        # --- Git Data API: bloбы -> дерево -> коммит -> сдвиг ветки ---
        gh = get_github()
        repo = gh.get_repo(repo_name)

        try:
            ref = repo.get_git_ref(f"heads/{branch_name}")
        except GithubException as gh_err:
            if gh_err.status == 404:
                return (
                    f"Ошибка: ветка '{branch_name}' не найдена в репозитории '{repo_name}'. "
                    "Создайте её через create_branch и повторите."
                )
            raise

        parent = repo.get_git_commit(ref.object.sha)
        base_tree = repo.get_git_tree(parent.tree.sha)

        elements = []
        for path, content_value, encoding in prepared:
            blob = repo.create_git_blob(content_value, encoding)
            elements.append(
                InputGitTreeElement(path=path, mode="100644", type="blob", sha=blob.sha)
            )

        new_tree = repo.create_git_tree(elements, base_tree=base_tree)
        new_commit = repo.create_git_commit(
            message=message_clean,
            tree=new_tree,
            parents=[parent],
        )
        try:
            repo.get_git_ref(f"heads/{branch_name}").edit(new_commit.sha)
        except GithubException as gh_err:
            if gh_err.status in (409, 422):
                return (
                    f"Ошибка: не удалось обновить ветку '{branch_name}' — вероятно, "
                    "она изменилась во время коммита. Повторите вызов."
                )
            raise

        file_lines = "\n".join(f"- {path}" for path, _, _ in prepared)
        return (
            f"Коммит {new_commit.sha[:12]} создан в ветке '{branch_name}' "
            f"(файлов: {len(prepared)}).\n"
            f"{file_lines}\n"
            f"Ссылка: {repo.html_url}/commit/{new_commit.sha}"
        )
    except Exception as err:
        return format_error(f"коммита файлов в ветку '{branch}'", err)


@mcp.tool()
def create_branch(repo_name: str, new_branch: str, source_branch: str = "main") -> str:
    """Создаёт новую ветку от указанной исходной ветки."""
    try:
        gh = get_github()
        repo = gh.get_repo(repo_name)
        sb = repo.get_branch(source_branch)
        repo.create_git_ref(ref=f"refs/heads/{new_branch}", sha=sb.commit.sha)
        return f"Ветка '{new_branch}' успешно создана от '{source_branch}'."
    except Exception as err:
        return format_error(f"создания ветки '{new_branch}'", err)


@mcp.tool()
def create_pull_request(
    repo_name: str,
    title: str,
    head_branch: str,
    base_branch: str = "main",
    body: str = "",
) -> str:
    """Создаёт Pull Request из head_branch в base_branch."""
    try:
        gh = get_github()
        repo = gh.get_repo(repo_name)
        pr = repo.create_pull(
            title=title,
            body=body,
            head=head_branch,
            base=base_branch,
        )
        return f"Pull Request #{pr.number} создан: {pr.html_url}"
    except Exception as err:
        return format_error("создания Pull Request", err)


@mcp.tool()
def delete_file(
    repo_name: str,
    file_path: str,
    commit_message: str,
    branch: str = "main",
) -> str:
    """Удаляет файл из репозитория с созданием коммита об удалении."""
    try:
        gh = get_github()
        repo = gh.get_repo(repo_name)
        existing = repo.get_contents(file_path, ref=branch)
        if isinstance(existing, list):
            return f"Ошибка: '{file_path}' является папкой. Удалять можно только отдельные файлы."
        repo.delete_file(
            path=existing.path,
            message=commit_message,
            sha=existing.sha,
            branch=branch,
        )
        return f"Файл '{file_path}' успешно удалён из ветки '{branch}'."
    except Exception as err:
        return format_error(f"удаления файла '{file_path}'", err)


@mcp.tool()
def list_workflow_runs(
    repo_name: str,
    branch: str | None = None,
    status: str | None = None,
    limit: int = 10,
) -> str:
    """Возвращает список последних запусков GitHub Actions в репозитории.

    Args:
        repo_name: Полное имя репозитория (owner/repo).
        branch: Фильтр по ветке (опционально).
        status: Фильтр по статусу/результату: completed, action_required, cancelled,
            failure, neutral, skipped, stale, success, timed_out, in_progress, queued.
        limit: Количество возвращаемых запусков (1..50).
    """
    try:
        gh = get_github()
        repo = gh.get_repo(repo_name)
        kwargs = {}
        if branch:
            kwargs["branch"] = branch
        if status:
            kwargs["status"] = status

        runs = repo.get_workflow_runs(**kwargs)
        max_items = max(1, min(limit, 50))
        lines = []
        for run in runs[:max_items]:
            conclusion = run.conclusion or run.status
            lines.append(
                f"run_id={run.id} | [{conclusion}] {run.name} "
                f"(ветка: {run.head_branch}, commit: {run.head_sha[:7]}, создан: {run.created_at})"
            )
        if not lines:
            return f"Запуски GitHub Actions в '{repo_name}' не найдены."
        return "\n".join(lines)
    except Exception as err:
        return format_error(f"получения списка workflow runs '{repo_name}'", err)


@mcp.tool()
def list_workflow_jobs(repo_name: str, run_id: int) -> str:
    """Возвращает список джоб (jobs) и их шагов для указанного запуска GitHub Actions."""
    try:
        gh = get_github()
        repo = gh.get_repo(repo_name)
        run = repo.get_workflow_run(run_id)
        jobs = list(run.jobs())
        if not jobs:
            return f"Для run_id={run_id} в '{repo_name}' джобы не найдены."

        lines = [f"Workflow: {run.name} (статус: {run.conclusion or run.status})"]
        for job in jobs:
            conclusion = job.conclusion or job.status
            lines.append(f"\n[JOB] job_id={job.id} | {job.name} — {conclusion}")
            for step in job.steps:
                step_status = step.conclusion or step.status
                lines.append(f"  - шаг {step.number}: {step.name} [{step_status}]")
        return "\n".join(lines)
    except Exception as err:
        return format_error(f"получения джоб для run_id={run_id}", err)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Запрещает автоматический переход по редиректу (чтобы вручную убрать токен)."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[no-untyped-def]
        return None


def _read_http_body(resp) -> bytes:  # type: ignore[no-untyped-def]
    data = resp.read()
    if (resp.headers.get("Content-Encoding") or "").lower() == "gzip":
        data = gzip.decompress(data)
    return data


def _download_job_logs(logs_url: str, token: str) -> bytes:
    """Скачивает лог джобы в два шага.

    GitHub на endpoint логов отвечает 302 на подписанный URL хранилища (Azure Blob).
    Если отправить в хранилище заголовок Authorization от GitHub, оно отвечает 401.
    Поэтому шаг 1: просим ссылку с токеном и НЕ идём по редиректу автоматически.
    Шаг 2: скачиваем лог по Location уже без заголовка Authorization.
    """
    req = urllib.request.Request(
        logs_url,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "Custom-GitHub-MCP",
        },
    )
    opener = urllib.request.build_opener(_NoRedirect)
    try:
        with opener.open(req, timeout=30) as resp:
            return _read_http_body(resp)
    except urllib.error.HTTPError as err:
        if err.code not in (301, 302, 303, 307, 308):
            detail = err.read(500).decode("utf-8", errors="replace").strip()
            raise RuntimeError(
                f"GitHub API ({urlsplit(logs_url).netloc}) вернул HTTP {err.code}"
                + (f": {detail}" if detail else "")
            ) from err
        location = err.headers.get("Location")
        err.close()
        if not location:
            raise RuntimeError(
                f"GitHub API вернул HTTP {err.code} без заголовка Location"
            ) from err

    blob_req = urllib.request.Request(
        location,
        headers={"User-Agent": "Custom-GitHub-MCP"},
    )
    try:
        with urllib.request.urlopen(blob_req, timeout=60) as resp:
            return _read_http_body(resp)
    except urllib.error.HTTPError as err:
        detail = err.read(500).decode("utf-8", errors="replace").strip()
        raise RuntimeError(
            f"Хранилище логов ({urlsplit(location).netloc}) вернуло HTTP {err.code}"
            + (f": {detail}" if detail else "")
        ) from err


@mcp.tool()
def get_workflow_job_logs(
    repo_name: str,
    job_id: int,
    tail_lines: int = 200,
) -> str:
    """Скачивает и возвращает текстовый лог выполнения конкретной джобы (job) GitHub Actions.

    Args:
        repo_name: Полное имя репозитория (owner/repo).
        job_id: ID джобы (получается из list_workflow_jobs).
        tail_lines: Сколько последних строк лога вернуть (по умолчанию 200, 0 — весь лог).
    """
    try:
        gh = get_github()
        repo = gh.get_repo(repo_name)
        job = repo.get_workflow_job(job_id)
        # job.logs_url() в PyGithub сам идёт по редиректу и возвращает уже URL Azure Blob
        # (с подписью SAS). Нам нужен URL API GitHub: токен отправляем только туда.
        logs_url = f"{job.url}/logs"

        token = os.getenv("GITHUB_TOKEN") or GITHUB_TOKEN
        if not token or _token_is_placeholder(token):
            raise ValueError(
                "Не задан GITHUB_TOKEN (или задан плейсхолдер). "
                "Укажите реальный токен в .env или переменной окружения GITHUB_TOKEN."
            )
        raw_bytes = _download_job_logs(logs_url, token)

        text = raw_bytes.decode("utf-8", errors="replace")
        if tail_lines > 0:
            all_lines = text.splitlines()
            if len(all_lines) > tail_lines:
                omitted = len(all_lines) - tail_lines
                text = (
                    f"... [пропущено {omitted} начальных строк] ...\n"
                    + "\n".join(all_lines[-tail_lines:])
                )
        return text if text.strip() else f"Лог для job_id={job_id} пуст."
    except Exception as err:
        return format_error(f"чтения логов для job_id={job_id}", err)



# =====================================================================
# ВСПОМОГАТЕЛЬНЫЕ HTTP-ЭНДПОИНТЫ (без авторизации)
# =====================================================================
@mcp.custom_route("/health", methods=["GET"])
async def health_check(request):  # type: ignore[no-untyped-def]
    from starlette.responses import JSONResponse

    token = os.getenv("GITHUB_TOKEN") or GITHUB_TOKEN
    github_status = "задан" if token and not _token_is_placeholder(token) else "НЕ ЗАДАН"
    return JSONResponse(
        {
            "status": "ok",
            "server": "Custom GitHub MCP",
            "github_token": github_status,
        }
    )


# =====================================================================
# ЗАПУСК СЕРВЕРА
# =====================================================================
if __name__ == "__main__":
    allowed_hosts = ["127.0.0.1:*", "localhost:*"]
    allowed_origins = ["http://127.0.0.1:*", "http://localhost:*"]
    if _tunnel_host:
        allowed_hosts.extend([_tunnel_host, f"{_tunnel_host}:*"])
        if _TUNNEL_ORIGIN:
            allowed_origins.append(_TUNNEL_ORIGIN)

    print(
        f"Запуск Custom GitHub MCP на 127.0.0.1:8000 "
        f"(Issuer: {PUBLIC_BASE_URL}, MCP endpoint: {PUBLIC_BASE_URL}/mcp)"
    )
    print(f"Transport security allowed_hosts: {allowed_hosts}")
    mcp.run(
        transport="streamable-http",
        host="127.0.0.1",
        port=8000,
        streamable_http_path="/mcp",
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=allowed_hosts,
            allowed_origins=allowed_origins,
        ),
    )
