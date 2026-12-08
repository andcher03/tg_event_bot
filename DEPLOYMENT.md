# Развёртывание бота на Ubuntu через GitHub Actions

Workflow `CI/CD` проверяет код при push в `main` и в pull request. Первый деплой запускается вручную из Actions. После проверки можно включить деплой при каждом push в `main`.

GitHub Actions отправляет только `bot.py` и `requirements.txt`. Настройки хранятся на сервере в `/etc/tg-event-bot/bot.env`, история отправок — в `/var/lib/tg-event-bot/events.json`. Каждый релиз получает свой Python-venv. Перед включением новой версии выполняется `--check`, а при сбое запуска восстанавливается предыдущий релиз.

## 1. На Mac — подготовьте SSH-ключ и отправьте файлы

Выполните из папки проекта. Замените адрес, SSH-порт и логин администратора своими значениями. GitHub-hosted runner должен иметь доступ к этому SSH-порту.

```bash
server=bot.example.com
port=22
admin="ubuntu@$server"
key="$HOME/.ssh/tg-event-bot-actions"

ssh-keygen -t ed25519 -C tg-event-bot-actions -f "$key" -N ''
ssh -p "$port" "$admin" 'mkdir -p -m 700 "$HOME/tg-event-install"'
scp -p -P "$port" .env tg-event-bot.service "$key.pub" "${admin}:tg-event-install/"
ssh -t -p "$port" "$admin"
```

Команда передаёт серверу открытый ключ `.pub`. Закрытый ключ понадобится в настройках GitHub Actions.

## 2. На Ubuntu — один раз установите сервис

Выполните необходимые команды из блока ниже. Если бот уже установлен вручную в `/opt/tg-event-bot`, блок переносит текущую версию в `/opt/tg-event-bot-manual` и сохраняет её для отката. Данные и настройки по-прежнему находятся в `/etc/tg-event-bot` и `/var/lib/tg-event-bot`.

```bash
cd ~/tg-event-install

sudo apt install -y python3-venv util-linux

if ! id -u tg-event-bot >/dev/null 2>&1; then
  sudo useradd --system --user-group --no-create-home \
    --home-dir /var/lib/tg-event-bot --shell /bin/bash tg-event-bot
fi

if sudo test -d /opt/tg-event-bot && ! sudo test -L /opt/tg-event-bot; then
  sudo systemctl stop tg-event-bot.service
  sudo test ! -e /opt/tg-event-bot-manual && \
    sudo mv -T /opt/tg-event-bot /opt/tg-event-bot-manual
fi

if [ "$(getent passwd tg-event-bot | cut -d: -f6-7)" != "/var/lib/tg-event-bot:/bin/bash" ]; then
  sudo usermod --home /var/lib/tg-event-bot --shell /bin/bash tg-event-bot
fi
sudo install -d -m 0750 -o tg-event-bot -g tg-event-bot /var/lib/tg-event-bot
sudo install -d -m 0700 -o tg-event-bot -g tg-event-bot /var/lib/tg-event-bot/.ssh
bot_authorized_keys=/var/lib/tg-event-bot/.ssh/authorized_keys
bot_deploy_key="restrict $(cat tg-event-bot-actions.pub)"
sudo -u tg-event-bot touch "$bot_authorized_keys"
sudo chmod 0600 "$bot_authorized_keys"
if ! sudo grep -Fxq -- "$bot_deploy_key" "$bot_authorized_keys"; then
  printf '%s\n' "$bot_deploy_key" | sudo tee -a "$bot_authorized_keys" >/dev/null
fi

sudo install -d -m 0750 -o root -g tg-event-bot /etc/tg-event-bot
if ! sudo test -e /etc/tg-event-bot/bot.env; then
  sudo install -m 0640 -o root -g tg-event-bot .env /etc/tg-event-bot/bot.env
fi

sudo install -d -m 0750 -o tg-event-bot -g tg-event-bot \
  /opt/tg-event-bot-deploy /opt/tg-event-bot-deploy/incoming /opt/tg-event-bot-deploy/releases
if sudo test -d /opt/tg-event-bot-manual && ! sudo test -L /opt/tg-event-bot-deploy/current; then
  sudo -u tg-event-bot ln -sT /opt/tg-event-bot-manual /opt/tg-event-bot-deploy/current
fi
if ! sudo test -L /opt/tg-event-bot; then
  sudo ln -sT /opt/tg-event-bot-deploy/current /opt/tg-event-bot
fi

printf '%s\n' 'tg-event-bot ALL=(root) NOPASSWD: /usr/bin/systemctl restart tg-event-bot.service, /usr/bin/systemctl stop tg-event-bot.service' > tg-event-bot.sudoers
sudo visudo -cf "$PWD/tg-event-bot.sudoers" && \
  sudo install -m 0440 tg-event-bot.sudoers /etc/sudoers.d/tg-event-bot

sudo install -m 0644 tg-event-bot.service /etc/systemd/system/tg-event-bot.service
sudo systemctl daemon-reload
sudo systemctl enable tg-event-bot.service
sudo test -r /etc/tg-event-bot/bot.env && rm -- .env
exit
```

При первой установке сервис запустит GitHub Actions.

Если бот уже отправлял анонсы с Mac, остановите локальный запуск и перенесите `events.json` перед первым деплоем. Так сервер продолжит с прежней очередью. На Mac выполните `scp -p -P "$port" events.json "${admin}:tg-event-install/"`. На сервере выполните `sudo install -m 0600 -o tg-event-bot -g tg-event-bot ~/tg-event-install/events.json /var/lib/tg-event-bot/events.json`.

## 3. На Mac — проверьте SSH и заполните GitHub Secrets

Получите открытый ключ сервера по уже проверенному SSH-соединению администратора. Эти команды рассчитаны на имя хоста или IPv4.

```bash
host_record="$key.known_hosts"
host_name="$server"
if [ "$port" != 22 ]; then host_name="[$server]:$port"; fi
host_key=$(ssh -p "$port" "$admin" 'cut -d " " -f 1,2 /etc/ssh/ssh_host_ed25519_key.pub')
printf '%s %s\n' "$host_name" "$host_key" > "$host_record"

ssh -p "$port" -i "$key" -o IdentitiesOnly=yes \
  -o StrictHostKeyChecking=yes -o "UserKnownHostsFile=$host_record" \
  "tg-event-bot@$server" 'test -r /etc/tg-event-bot/bot.env && test -w /opt/tg-event-bot-deploy/incoming && echo "SSH доступен"'
```

В репозитории откройте **Settings → Environments → New environment** и создайте `production`. Добавьте эти **Environment secrets**. [Инструкция GitHub](https://docs.github.com/en/actions/how-tos/deploy/configure-and-manage-deployments/manage-environments)

| Имя | Значение |
| --- | --- |
| `DEPLOY_HOST` | DNS-имя или IPv4 сервера из переменной `server` |
| `DEPLOY_SSH_KEY` | Содержимое закрытого ключа `$key`. На Mac скопировать в буфер можно командой `pbcopy < "$key"`. |
| `DEPLOY_KNOWN_HOSTS` | Содержимое `$host_record`. На Mac используйте `pbcopy < "$host_record"`. |

Если SSH использует порт, отличный от 22, добавьте его как **Environment variable** `DEPLOY_PORT` в `production`.

## 4. Опубликуйте workflow и запустите деплой

Запустите команды из папки проекта. В публичный репозиторий отправляются файлы проекта и шаблон `.env.example`.

```bash
git add .github/workflows/ci.yml DEPLOYMENT.md bot.py .env.example README.md
git diff --cached --check
git commit -m "Add GitHub Actions CI and Ubuntu deployment"
git push origin main
```

На GitHub откройте **Actions → CI/CD → Run workflow → main**. Сначала выполнятся тесты, затем начнётся деплой. [Ручной запуск workflow](https://docs.github.com/en/actions/how-tos/manage-workflow-runs/manually-run-a-workflow)

На сервере проверьте сервис:

```bash
sudo systemctl status tg-event-bot.service --no-pager
sudo journalctl -u tg-event-bot.service -n 50 --no-pager
```

Чтобы включить автоматический деплой после успешного первого запуска, откройте **Settings → Secrets and variables → Actions → Variables** и создайте **Repository variable** `DEPLOY_ON_PUSH` со значением `true`. GitHub Actions будет обновлять код после успешных тестов в `main`. Если поменяли `bot.env` на сервере, примените настройки командой `sudo systemctl restart tg-event-bot.service`. Если поменяли файл юнита systemd, установите его новой версией через администратора и выполните `sudo systemctl daemon-reload`.
