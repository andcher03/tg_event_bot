# Анонсы мероприятий из Google Таблицы

Бот проверяет одну вкладку Google Таблицы каждые 10 секунд и отправляет новые мероприятия в одну супергруппу Telegram. В сообщении пять полей в порядке столбцов A–E.

> Отдел: Медиа
>
> Дата и время: 02.10.2026 14:00–16:30
>
> Место: конференц-зал
>
> Название мероприятия: Встреча участников проекта
>
> Кто нужен: фото

Заголовки находятся в первой строке. Бот читает данные со второй строки и ждёт, пока заполнены все пять ячеек. Строки с названиями месяцев и пустые строки пропускаются. Дата и время передаются в том виде, в котором отображаются в таблице.

Чтобы отмечать исполнителей, перечислите их Telegram-имена через пробел в переменных `TELEGRAM_PHOTO_MENTIONS` и `TELEGRAM_VIDEO_MENTIONS`. Бот добавляет нужный список в конец анонса по полю «Кто нужен». Если указаны и фото, и видео, он объединяет оба списка.

При первом успешном чтении бот запоминает уже заполненные строки. Дальше он проверяет всю вкладку, поэтому новые строки можно вставлять в любой её части. Мероприятия сопоставляются по отделу, дате и времени, названию и числу строк с таким сочетанием. При сортировке и правках места или исполнителей бот учитывает прежнюю публикацию. Изменение отдела, даты или названия создаёт новый анонс после заполнения всех полей.

Очередь и история хранятся в локальном JSON-файле. При отказе API Telegram сообщение остаётся в очереди. Если Telegram успел принять сообщение, но ответ потерялся или процесс завершился до сохранения результата, при повторной отправке возможен дубль. При смене вкладки, чата или темы бот заново запоминает текущие строки для нового назначения. У очень длинных анонсов бот сокращает значения до лимита Telegram, сохраняя пять подписей.

## Подготовка доступов

1. Создайте бота командой `/newbot` у [BotFather](https://core.telegram.org/bots#how-do-i-create-a-bot) и добавьте его в нужную супергруппу. Боту требуется право отправлять сообщения в этой группе.
2. Бот читает настроенную таблицу через CSV по ссылке. Для этого подходит доступ «Все, у кого есть ссылка» с ролью «Читатель». [Настройки доступа Google](https://support.google.com/drive/answer/7166529)
3. Из ссылки на таблицу скопируйте часть между `/d/` и `/edit` в `GOOGLE_SPREADSHEET_ID`, а число после `gid=` — в `GOOGLE_SHEET_GID`.

## Запуск на Mac или в терминале Ubuntu

Если `.env` ещё нет, скопируйте `.env.example` в `.env` и заполните настройки Telegram и Google Таблицы. Команда `.venv/bin/python bot.py --find-chat` покажет ID супергруппы и темы после команды `/chatid@имя_бота` в нужной теме. Бот ищет `.env` рядом с `bot.py`. Параметр `--env-file` позволяет выбрать другой файл. Относительные пути считаются от каталога выбранного файла настроек.

Выполните из папки проекта следующие команды.

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python bot.py --check
.venv/bin/python bot.py
```

Команда `--check` читает таблицу и проверяет, что Telegram находит супергруппу. Команда без аргументов запускает опрос и отправку анонсов. Остановка в терминале выполняется через Ctrl+C.

## Запуск через systemd на Ubuntu

Скопируйте файлы проекта и заполненный `.env` на сервер через SSH. Выполните команды ниже из папки с файлами проекта.

```bash
sudo apt install python3 python3-venv
sudo useradd --system --user-group --no-create-home --shell /usr/sbin/nologin tg-event-bot
sudo install -d -m 0755 /opt/tg-event-bot
sudo install -m 0644 bot.py requirements.txt /opt/tg-event-bot/
sudo python3 -m venv /opt/tg-event-bot/.venv
sudo /opt/tg-event-bot/.venv/bin/python -m pip install -r /opt/tg-event-bot/requirements.txt

sudo install -d -m 0750 -o root -g tg-event-bot /etc/tg-event-bot
sudo install -m 0640 -o root -g tg-event-bot .env /etc/tg-event-bot/bot.env
```

Чтобы узнать ID супергруппы или темы, отправьте там команду `/chatid@имя_бота` и запустите поиск ID.

```bash
sudo -u tg-event-bot /opt/tg-event-bot/.venv/bin/python /opt/tg-event-bot/bot.py \
  --env-file /etc/tg-event-bot/bot.env --find-chat
```

Перенесите выведенный `TELEGRAM_CHAT_ID` в `bot.env`. Для публикации в конкретную тему перенесите и `TELEGRAM_TOPIC_ID`. Для обычной супергруппы оставьте поле темы пустым.

## Проверка и запуск

Проверьте доступы перед запуском сервиса. Право публикации в конкретной теме проверяется при первой отправке.

```bash
sudo -u tg-event-bot /opt/tg-event-bot/.venv/bin/python /opt/tg-event-bot/bot.py \
  --env-file /etc/tg-event-bot/bot.env --check

sudo install -m 0644 tg-event-bot.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now tg-event-bot
sudo journalctl -u tg-event-bot -f
```

Дождитесь в журнале строки «Первое чтение завершено», затем добавьте новое тестовое мероприятие с пятью заполненными полями и проверьте чат. Перезапустите сервис командой `sudo systemctl restart tg-event-bot` и убедитесь, что в чате по-прежнему один экземпляр тестового анонса.

Если Google сообщает, что CSV недоступен, проверьте доступ к таблице по ссылке. При ошибке Telegram проверьте токен, ID супергруппы и темы, членство бота и право отправлять сообщения. Если меняли настройки в `bot.env`, перезапустите сервис.

По умолчанию файл состояния `events.json` создаётся рядом с `.env` при запуске в терминале и в `/var/lib/tg-event-bot/` при запуске через systemd. В нём хранится история публикаций и очередь. При переносе с Mac на сервер остановите локального бота и перенесите файл состояния в каталог сервиса, чтобы продолжить с той же очередью.

## Чтение закрытой таблицы

Если доступ к таблице ограничен, добавьте `GOOGLE_APPLICATION_CREDENTIALS=service-account.json` в файл настроек и разместите JSON-ключ рядом с ним. В этом режиме бот использует Google Sheets API. В проекте сервисного аккаунта включите API, а самому аккаунту выдайте доступ «Читатель» к таблице. [Настройка сервисного аккаунта](https://developers.google.com/workspace/guides/create-credentials#service-account)

## Перенос истории из предыдущей версии

Если предыдущая версия уже работала с SQLite, остановите сервис, установите новые файлы проекта и зависимости, затем перенесите историю перед первым запуском. В примере используются стандартные пути. При необходимости подставьте свои значения.

```bash
sudo systemctl stop tg-event-bot
sudo -u tg-event-bot /opt/tg-event-bot/.venv/bin/python - <<'PY'
from contextlib import closing
from pathlib import Path
import sqlite3
import sys

sys.path.insert(0, "/opt/tg-event-bot")
from bot import locked_state, save_state

source = Path("/var/lib/tg-event-bot/events.sqlite3")
target = Path("/var/lib/tg-event-bot/events.json")
with locked_state(target) as state:
    if target.exists():
        raise SystemExit(f"Файл уже существует: {target}")
    with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as db:
        state.update((stream, {}) for (stream,) in db.execute("SELECT id FROM streams"))
        for stream, key, message in db.execute(
            "SELECT stream_id, event_key, pending_message FROM announcements ORDER BY rowid"
        ):
            state[stream][key] = message
    save_state(target, state)
PY
```

Удалите прежнюю строку `STATE_DB` из `/etc/tg-event-bot/bot.env` и запустите обновлённый сервис.
