#!/usr/bin/env python3
"""Publish new events from Google Sheets to one Telegram supergroup."""

import argparse
from collections import Counter
from contextlib import contextmanager
import csv
import fcntl
from io import StringIO
import json
import logging
import os
from pathlib import Path
import re
import signal
from tempfile import NamedTemporaryFile
from threading import Event
from time import monotonic

import requests
from dotenv import load_dotenv
from google.auth.exceptions import GoogleAuthError
from google.auth.transport.requests import AuthorizedSession
from google.oauth2.service_account import Credentials


LOG = logging.getLogger("tg-event-bot")
SHEETS_SCOPE = "https://www.googleapis.com/auth/spreadsheets.readonly"
LABELS = ("Отдел", "Дата и время", "Место", "Название мероприятия", "Кто нужен")
REQUEST_TIMEOUT = 15
TELEGRAM_TEXT_LIMIT = 4096


class ServiceError(Exception):
    def __init__(self, message, retry_after=0):
        super().__init__(message)
        self.retry_after = retry_after


def required_env(name, pattern=None):
    value = os.environ.get(name, "").strip()
    if not value or (pattern and not re.fullmatch(pattern, value)):
        raise ValueError(f"Проверьте значение {name}.")
    return value


class GoogleSheets:
    def __init__(self, config_directory):
        self.spreadsheet_id = required_env("GOOGLE_SPREADSHEET_ID", r"[A-Za-z0-9_-]+")
        self.gid = int(required_env("GOOGLE_SHEET_GID", r"[0-9]+"))
        self.credentials = None
        credentials_file = os.environ.get("GOOGLE_APPLICATION_CREDENTIALS", "").strip()
        if not credentials_file:
            return

        credentials_path = config_directory / Path(credentials_file).expanduser()
        try:
            self.credentials = Credentials.from_service_account_file(
                credentials_path, scopes=[SHEETS_SCOPE]
            )
        except FileNotFoundError:
            raise ValueError(f"JSON-ключ Google не найден: {credentials_path}") from None
        except (OSError, ValueError, GoogleAuthError):
            raise ValueError(f"Не удалось прочитать JSON-ключ Google: {credentials_path}") from None

    def session(self):
        if self.credentials is None:
            return requests.Session()
        return AuthorizedSession(self.credentials, refresh_timeout=REQUEST_TIMEOUT)

    def rows(self, session):
        if self.credentials is None:
            return self.public_rows(session)

        url = (
            f"https://sheets.googleapis.com/v4/spreadsheets/{self.spreadsheet_id}"
            "/values:batchGetByDataFilter"
        )
        grid_range = {
            "sheetId": self.gid,
            "startRowIndex": 1,
            "startColumnIndex": 0,
            "endColumnIndex": 5,
        }
        try:
            response = session.post(
                url,
                json={
                    "dataFilters": [{"gridRange": grid_range}],
                    "majorDimension": "ROWS",
                    "valueRenderOption": "FORMATTED_VALUE",
                },
                timeout=REQUEST_TIMEOUT,
            )
        except (requests.RequestException, GoogleAuthError) as error:
            raise ServiceError(f"Google Sheets: {type(error).__name__}.") from None

        if not response.ok:
            raise ServiceError(f"Google Sheets: HTTP {response.status_code}.")
        try:
            value_range, = response.json()["valueRanges"]
            rows = value_range["valueRange"].get("values", [])
            if not isinstance(rows, list) or not all(isinstance(row, list) for row in rows):
                raise ValueError
            return rows
        except (KeyError, TypeError, ValueError, AttributeError):
            raise ServiceError("Google Sheets: неожиданный ответ при чтении листа.") from None

    def public_rows(self, session):
        url = f"https://docs.google.com/spreadsheets/d/{self.spreadsheet_id}/export"
        try:
            response = session.get(
                url, params={"format": "csv", "gid": self.gid}, timeout=REQUEST_TIMEOUT
            )
        except requests.RequestException as error:
            raise ServiceError(f"Google Sheets: {type(error).__name__}.") from None

        content_type = response.headers.get("Content-Type", "").partition(";")[0].lower()
        if response.status_code in {401, 403} or (response.ok and content_type == "text/html"):
            raise ServiceError("Google Sheets: CSV недоступен без входа. Проверьте доступ по ссылке.")
        if not response.ok:
            raise ServiceError(f"Google Sheets: HTTP {response.status_code}.")
        if content_type != "text/csv":
            raise ServiceError("Google Sheets: вместо CSV вернулся неожиданный ответ.")
        try:
            csv_text = response.content.decode("utf-8-sig")
            rows = list(csv.reader(StringIO(csv_text, newline=""), strict=True))
            return rows[1:]
        except (UnicodeError, csv.Error):
            raise ServiceError("Google Sheets: CSV не удалось прочитать.") from None


class Telegram:
    def __init__(self, session):
        self.session = session
        self.token = required_env("TELEGRAM_BOT_TOKEN", r"[0-9]+:[A-Za-z0-9_-]+")

    def call(self, method, **payload):
        url = f"https://api.telegram.org/bot{self.token}/{method}"
        try:
            response = self.session.post(url, json=payload, timeout=REQUEST_TIMEOUT)
        except requests.RequestException as error:
            raise ServiceError(f"Telegram {method}: {type(error).__name__}.") from None
        try:
            data = response.json()
        except ValueError:
            raise ServiceError(f"Telegram {method}: HTTP {response.status_code}.") from None

        if response.ok and data.get("ok") and "result" in data:
            return data["result"]
        detail = data.get("description", "").replace(self.token, "[скрыто]")
        retry_after = data.get("parameters", {}).get("retry_after", 0)
        raise ServiceError(f"Telegram {method}: HTTP {response.status_code}. {detail}", retry_after)

    def send(self, destination, text):
        return self.call(
            "sendMessage", **destination, text=text, link_preview_options={"is_disabled": True}
        )["message_id"]

    def find_chats(self):
        updates = self.call("getUpdates", allowed_updates=["message", "my_chat_member"])
        destinations = {}
        for update in updates:
            message = update.get("message", {})
            if message.get("text", "").startswith("/chatid"):
                chat = message["chat"]
                topic = message.get("message_thread_id") if message.get("is_topic_message") else None
            elif "my_chat_member" in update:
                membership = update["my_chat_member"]
                if membership["new_chat_member"]["status"] not in ("member", "administrator"):
                    continue
                chat = membership["chat"]
                topic = None
            else:
                continue
            if chat["type"] == "supergroup":
                destinations[chat["id"], topic] = chat["title"]
        return destinations


def telegram_destination():
    chat_id = int(required_env("TELEGRAM_CHAT_ID", r"-100[0-9]+"))
    destination = {"chat_id": chat_id}
    if os.environ.get("TELEGRAM_TOPIC_ID", "").strip():
        destination["message_thread_id"] = int(required_env("TELEGRAM_TOPIC_ID", r"[1-9][0-9]*"))
    return destination


def event_records(rows):
    occurrences = Counter()
    for row in rows:
        values = tuple(str(value).strip() if value is not None else "" for value in row[:5])
        if len(values) != len(LABELS) or not all(values):
            continue
        identity = (values[0], values[1], values[3])
        occurrences[identity] += 1
        key = json.dumps((*identity, occurrences[identity]), ensure_ascii=False)
        yield key, values


def format_message(values):
    requested_roles = values[-1].casefold()
    recipients = []
    if "фото" in requested_roles:
        recipients.extend(os.environ.get("TELEGRAM_PHOTO_MENTIONS", "").split())
    if "видео" in requested_roles:
        recipients.extend(os.environ.get("TELEGRAM_VIDEO_MENTIONS", "").split())
    footer = "\n\n" + ", ".join(dict.fromkeys(recipients)) if recipients else ""

    def render(fields):
        details = "\n\n".join(f"{label}: {value}" for label, value in zip(LABELS, fields))
        return f"Добавлено новое мероприятие!\n\n{details}{footer}"

    message = render(values)
    if len(message) <= TELEGRAM_TEXT_LIMIT:
        return message

    budget = TELEGRAM_TEXT_LIMIT - len(render([""] * len(LABELS)))
    shortened = list(values)
    for remaining, index in enumerate(sorted(range(len(values)), key=lambda i: len(values[i])), 1):
        share = budget // (len(values) - remaining + 1)
        if len(values[index]) > share:
            shortened[index] = values[index][:share - 1] + "…"
        budget -= len(shortened[index])
    return render(shortened)


@contextmanager
def locked_state(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_name(path.name + ".lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("Бот с этим файлом состояния уже запущен.") from None

        try:
            state = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            state = {}
        except (json.JSONDecodeError, UnicodeError):
            raise ValueError(f"Файл состояния повреждён: {path}") from None
        if not isinstance(state, dict) or any(
            not isinstance(events, dict)
            or any(text is not None and not isinstance(text, str) for text in events.values())
            for events in state.values()
        ):
            raise ValueError(f"Некорректный формат файла состояния: {path}")
        yield state


def save_state(path, state):
    temporary = NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=path.parent, prefix=f".{path.name}.", delete=False
    )
    temporary_path = Path(temporary.name)
    try:
        with temporary:
            json.dump(state, temporary, ensure_ascii=False)
            temporary.flush()
            os.fsync(temporary.fileno())
        temporary_path.replace(path)
    finally:
        temporary_path.unlink(missing_ok=True)


def remember_events(state, stream, rows):
    initial = stream not in state
    events = state.setdefault(stream, {})
    changed = initial
    for key, values in event_records(rows):
        if key in events and events[key] is None:
            continue
        message = None if initial else format_message(values)
        if key not in events or events[key] != message:
            events[key] = message
            changed = True
    return initial, changed


def publish_pending(state, path, stream, send, stop):
    events = state.get(stream, {})
    for key, text in events.items():
        if stop.is_set():
            return
        if text is None:
            continue
        message_id = send(text)
        events[key] = None
        save_state(path, state)
        LOG.info("Анонс опубликован. Telegram message_id=%s", message_id)


def run(state, path, stream, sheets, send, interval, stop):
    telegram_retry_at = 0
    while not stop.is_set():
        started = monotonic()
        try:
            initial, changed = remember_events(state, stream, sheets())
            if changed:
                save_state(path, state)
            if initial:
                LOG.info("Первое чтение завершено. Имеющиеся мероприятия учтены.")
        except ServiceError as error:
            LOG.warning("%s", error)

        if monotonic() >= telegram_retry_at:
            try:
                publish_pending(state, path, stream, send, stop)
            except ServiceError as error:
                telegram_retry_at = monotonic() + max(interval, error.retry_after)
                LOG.warning("%s Неотправленные анонсы остались в очереди.", error)

        stop.wait(max(0, interval - (monotonic() - started)))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env-file", type=Path, help="файл настроек (по умолчанию .env рядом с bot.py)")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="проверить чтение таблицы и доступ к чату")
    mode.add_argument("--find-chat", action="store_true", help="показать ID супергрупп из обновлений")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")

    try:
        if args.env_file is not None:
            env_file = args.env_file.expanduser().absolute()
            if not env_file.is_file():
                raise ValueError(f"Файл настроек не найден: {env_file}")
        else:
            env_file = Path(__file__).resolve().with_name(".env")
        load_dotenv(env_file, interpolate=False, encoding="utf-8-sig")
        config_directory = env_file.parent

        with requests.Session() as telegram_session:
            telegram = Telegram(telegram_session)
            if args.find_chat:
                chats = telegram.find_chats()
                for (chat_id, topic), title in chats.items():
                    print(f"{title}  TELEGRAM_CHAT_ID={chat_id}", end="")
                    print(f"  TELEGRAM_TOPIC_ID={topic}" if topic is not None else "")
                if not chats:
                    print("Добавьте бота в супергруппу или отправьте /chatid@имя_бота и повторите.")
                return 0 if chats else 1

            destination = telegram_destination()
            sheets = GoogleSheets(config_directory)
            with sheets.session() as session:
                if args.check:
                    events = sum(1 for _ in event_records(sheets.rows(session)))
                    chat = telegram.call("getChat", chat_id=destination["chat_id"])
                    if chat["type"] != "supergroup":
                        raise ValueError("Указанный чат должен быть супергруппой.")
                    print(f"Google Sheets: заполненных строк: {events}.")
                    print(f"Telegram: супергруппа «{chat['title']}» доступна.")
                    return 0

                interval = int(os.environ.get("POLL_INTERVAL_SECONDS", "10"))
                if interval <= 0:
                    raise ValueError("POLL_INTERVAL_SECONDS должен быть положительным числом.")
                state_directory = Path(os.environ.get("STATE_DIRECTORY") or config_directory)
                state_file = os.environ.get("STATE_FILE", "").strip()
                state_path = (
                    config_directory / Path(state_file).expanduser()
                    if state_file else state_directory / "events.json"
                )
                stream = json.dumps([sheets.spreadsheet_id, sheets.gid, destination], sort_keys=True)
                stop = Event()

                def stop_running(_signum, _frame):
                    stop.set()

                signal.signal(signal.SIGTERM, stop_running)
                signal.signal(signal.SIGINT, stop_running)
                with locked_state(state_path) as state:
                    LOG.info("Бот запущен. Интервал проверки %s с.", interval)
                    run(
                        state, state_path, stream, lambda: sheets.rows(session),
                        lambda text: telegram.send(destination, text), interval, stop,
                    )
        return 0
    except (ValueError, ServiceError, OSError) as error:
        LOG.error("%s", error)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
