"""Synchronous Telegram Bot API client."""

import math
import re
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import quote, urlsplit

import requests
from urllib3.exceptions import MaxRetryError, NewConnectionError, ProxyError

ALLOWED_UPDATES = ("message", "edited_message", "callback_query", "my_chat_member")
API_URL = "https://api.telegram.org"
MAX_DOWNLOAD_BYTES = 20 * 1024 * 1024
MAX_DOWNLOAD_SECONDS = 60


class TelegramAPIError(RuntimeError):
    """Keep only the operation and numeric code, never the request or the response."""

    def __init__(self, path: str, error_code: int | None = None):
        self.path = path
        self.error_code = error_code
        super().__init__(path, error_code)


class TelegramRateLimited(TelegramAPIError):
    def __init__(self, path: str, retry_after: int = 5):
        self.retry_after = retry_after
        super().__init__(path, 429)


class TelegramTransientError(TelegramAPIError):
    """A temporary failure for which the caller can schedule a retry."""


class TelegramDeliveryUncertain(TelegramAPIError):
    """Telegram might have accepted the message. Do not retry automatically."""


class TelegramInvalidResponse(TelegramAPIError):
    """Unexpected response to an operation other than sending a message."""


class TelegramReplyNotFound(TelegramAPIError):
    """The original message is unavailable. Do not send a standalone reply."""


class TelegramBotBlocked(TelegramAPIError):
    """The recipient explicitly blocked the bot."""


class TelegramFileTooLarge(TelegramAPIError):
    """The hosted Bot API cannot download this file."""


class TelegramFileTruncated(TelegramTransientError):
    """The download was empty or shorter than advertised."""


def _connection_failed(error: requests.RequestException) -> bool:
    """Only retry sends when the transport failed to establish a connection."""
    if isinstance(error, requests.ConnectTimeout):
        return True
    if not isinstance(error, requests.ConnectionError):
        return False
    reason = error.__cause__ or (error.args[0] if error.args else None)
    if isinstance(reason, MaxRetryError):
        reason = reason.reason
    if isinstance(reason, ProxyError):
        reason = reason.original_error
    # NameResolutionError is a subclass of NewConnectionError.
    return isinstance(reason, NewConnectionError)


def _retry_after(response: requests.Response, payload: dict) -> int:
    parameters = payload.get("parameters")
    if isinstance(parameters, dict):
        seconds = parameters.get("retry_after")
        if type(seconds) is int and seconds > 0:
            return seconds
    header = response.headers.get("Retry-After", "")
    if header.isdecimal() and len(header) <= 10:
        return int(header) or 5
    return 5


def _check_response(path: str, response: requests.Response, payload: dict | None = None) -> None:
    status = response.status_code
    if status == 429:
        raise TelegramRateLimited(path, _retry_after(response, payload or {}))
    if status == 200 and (payload is None or payload.get("ok") is True):
        return
    if payload is not None and payload.get("ok") is False:
        code = payload.get("error_code")
        if type(code) is int and 400 <= code < 600:
            if code == 429:
                raise TelegramRateLimited(path, _retry_after(response, payload))
            _raise_rejection(path, code, payload)
    if 400 <= status < 500:
        raise TelegramAPIError(path, status)
    if path == "sendMessage":
        raise TelegramDeliveryUncertain(path, status)
    if status >= 500:
        raise TelegramTransientError(path, status)
    raise TelegramInvalidResponse(path, status)


def _raise_rejection(path: str, code: int, payload: dict) -> None:
    description = payload.get("description")
    description = description.lower() if isinstance(description, str) else ""
    if code >= 500:
        raise TelegramTransientError(path, code)
    if path == "sendMessage":
        if code == 400 and (
            "replied message not found" in description or "message to be replied not found" in description
        ):
            raise TelegramReplyNotFound(path, code)
        if code == 403 and "bot was blocked by the user" in description:
            raise TelegramBotBlocked(path, code)
    if path == "getFile" and code == 400 and "file is too big" in description:
        raise TelegramFileTooLarge(path, code)
    raise TelegramAPIError(path, code)


class TelegramBot:
    def __init__(self, token: str, timeout: float = 5):
        if not isinstance(token, str) or not re.fullmatch(r"[A-Za-z0-9_:-]+", token):
            raise ValueError("Invalid Telegram bot token")
        if not isinstance(timeout, (int, float)) or not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("Timeout must be finite and positive")
        self.timeout = timeout
        self._token = token
        self.session = requests.Session()

    def _request(self, path: str, *, params: dict | None = None, data: dict | None = None) -> dict:
        url = f"{API_URL}/bot{self._token}/{path}"
        try:
            response = self.session.request(
                "GET" if data is None else "POST",
                url,
                params=params,
                json=data,
                timeout=self.timeout,
                allow_redirects=False,
            )
        except requests.RequestException as exc:
            if path == "sendMessage" and not _connection_failed(exc):
                error = TelegramDeliveryUncertain
            else:
                error = TelegramTransientError
        else:
            with response:
                try:
                    payload = response.json()
                except (ValueError, RecursionError):
                    payload = {}
                if not isinstance(payload, dict):
                    payload = {}
                _check_response(path, response, payload)
                return payload
        # Raising outside the handler keeps token-bearing URLs out of __context__.
        raise error(path)

    def _get(self, path: str, params: dict | None = None) -> dict:
        result = self._request(path, params=params).get("result")
        if not isinstance(result, dict):
            raise TelegramInvalidResponse(path)
        return result

    def _confirm(self, path: str, data: dict) -> bool:
        if self._request(path, data=data).get("result") is not True:
            raise TelegramInvalidResponse(path)
        return True

    @property
    def me(self) -> dict:
        profile = self._get("getMe")
        if not isinstance(profile.get("username"), str) or not profile["username"]:
            raise TelegramInvalidResponse("getMe")
        return profile

    def send_message(
        self, chat_id: int | str, text: str, reply_to: int | None = None, reply_markup: dict | None = None
    ) -> dict:
        data = {"chat_id": chat_id, "text": text}
        if reply_to is not None:
            data["reply_parameters"] = {"message_id": reply_to, "allow_sending_without_reply": False}
        if reply_markup is not None:
            data["reply_markup"] = reply_markup
        message = self._request("sendMessage", data=data).get("result")
        if not isinstance(message, dict) or type(message.get("message_id")) is not int:
            raise TelegramDeliveryUncertain("sendMessage")
        return message

    def setup_webhook(self, url: str, secret_token: str) -> bool:
        try:
            parsed = urlsplit(url)
        except ValueError:
            parsed = None
        if not parsed or parsed.scheme != "https" or not parsed.hostname:
            raise ValueError("Expected an HTTPS webhook URL")
        if not isinstance(secret_token, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,256}", secret_token):
            raise ValueError("Invalid Telegram webhook secret token")
        return self._confirm(
            "setWebhook", {"url": url, "secret_token": secret_token, "allowed_updates": ALLOWED_UPDATES}
        )

    def webhook_info(self) -> dict:
        return self._get("getWebhookInfo")

    def commands(self) -> list[dict]:
        result = self._request("getMyCommands").get("result")
        if not isinstance(result, list) or not all(isinstance(command, dict) for command in result):
            raise TelegramInvalidResponse("getMyCommands")
        return result

    def set_commands(self, commands: list[dict]) -> bool:
        return self._confirm("setMyCommands", {"commands": commands})

    def answer_callback_query(self, callback_query_id: str, *, text: str | None = None) -> bool:
        payload = {"callback_query_id": callback_query_id}
        if text:
            payload["text"] = text
        return self._confirm("answerCallbackQuery", payload)

    def download_file(self, file_id: str, destination: Path) -> Path:
        """Replace the destination atomically only after checking the entire download."""
        deadline = time.perf_counter() + MAX_DOWNLOAD_SECONDS
        info = self._get("getFile", {"file_id": file_id})
        size = info.get("file_size")
        if size is not None:
            if type(size) is not int or size < 0:
                raise TelegramInvalidResponse("getFile")
            if size > MAX_DOWNLOAD_BYTES:
                raise TelegramFileTooLarge("getFile")
        path = info.get("file_path")
        if not isinstance(path, str) or any(part in ("", ".", "..") for part in path.split("/")):
            raise TelegramInvalidResponse("getFile")
        if time.perf_counter() >= deadline:
            raise TelegramTransientError("getFile")
        url = f"{API_URL}/file/bot{self._token}/{quote(path)}"
        try:
            with self.session.get(
                url, timeout=self.timeout, stream=True, allow_redirects=False, headers={"Accept-Encoding": "identity"}
            ) as response:
                _check_response("downloadFile", response)
                with TemporaryDirectory(dir=destination.parent) as directory:
                    temporary = Path(directory) / "download"
                    self._write_file(response, temporary, size, deadline)
                    temporary.replace(destination)
            return destination
        except requests.exceptions.ChunkedEncodingError:
            error = TelegramFileTruncated
        except requests.RequestException:
            error = TelegramTransientError
        raise error("downloadFile")

    @staticmethod
    def _write_file(response: requests.Response, temporary: Path, size: int | None, deadline: float) -> None:
        expected = [] if size is None else [size]
        length = response.headers.get("Content-Length")
        if length is not None:
            if not length.isdecimal() or len(length) > 20:
                raise TelegramInvalidResponse("downloadFile")
            expected.append(int(length))
            if int(length) > MAX_DOWNLOAD_BYTES:
                raise TelegramFileTooLarge("downloadFile")
        total = 0
        with temporary.open("wb") as output:
            for chunk in response.iter_content(chunk_size=64 * 1024):
                if time.perf_counter() >= deadline:
                    raise TelegramTransientError("downloadFile")
                total += len(chunk)
                if total > MAX_DOWNLOAD_BYTES:
                    raise TelegramFileTooLarge("downloadFile")
                output.write(chunk)
        if time.perf_counter() >= deadline:
            raise TelegramTransientError("downloadFile")
        if not total or any(total < declared for declared in expected):
            raise TelegramFileTruncated("downloadFile")
        if any(total != declared for declared in expected):
            raise TelegramInvalidResponse("downloadFile")
