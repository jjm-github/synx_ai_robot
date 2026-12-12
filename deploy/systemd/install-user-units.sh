#!/usr/bin/env bash
# Установка пользовательских systemd-юнитов бот-воркеров на muzzy.
#
#   ./deploy/systemd/install-user-units.sh              туннели + все воркеры
#   ./deploy/systemd/install-user-units.sh --no-worker  только туннели
#   ./deploy/systemd/install-user-units.sh --remove     удалить
#
# Требуется: systemd --user, linger (loginctl enable-linger $USER),
# ключ ~/.ssh/id_ed25519 пускает на root@synks.ru.
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
UNIT_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
DATA_ROOT="/home/jaroslav/Dev/synx_ai_robot/data-bots"
TEMPLATE="iirobot-bot@.service"
TUNNELS=(iirobot-bot-tunnel.service iirobot-bot-bbm-tunnel.service)
INSTANCES=(synks.ru bbm.synks.ru synks.pro)

WITH_WORKER=1
if [[ "${1:-}" == "--no-worker" ]]; then
    WITH_WORKER=0
fi

if [[ "${1:-}" == "--remove" ]]; then
    for inst in "${INSTANCES[@]}"; do
        systemctl --user disable --now "iirobot-bot@${inst}.service" 2>/dev/null || true
    done
    systemctl --user disable --now "${TUNNELS[@]}" 2>/dev/null || true
    rm -f "$UNIT_DIR/$TEMPLATE" "$UNIT_DIR/iirobot-bot.service" \
          "$UNIT_DIR/iirobot-bot-tunnel.service" "$UNIT_DIR/iirobot-bot-bbm-tunnel.service"
    systemctl --user daemon-reload
    echo "удалено"
    exit 0
fi

mkdir -p "$UNIT_DIR"
ln -sf "$HERE/$TEMPLATE" "$UNIT_DIR/$TEMPLATE"
for u in "${TUNNELS[@]}"; do
    ln -sf "$HERE/$u" "$UNIT_DIR/$u"
done
# старый одиночный юнит больше не нужен
rm -f "$UNIT_DIR/iirobot-bot.service"

systemctl --user daemon-reload
systemctl --user enable --now "${TUNNELS[@]}"

if [[ "$WITH_WORKER" == "1" ]]; then
    for inst in "${INSTANCES[@]}"; do
        [[ -f "$DATA_ROOT/$inst/bot_worker.json" ]] || {
            echo "нет $DATA_ROOT/$inst/bot_worker.json — пропускаю $inst" >&2
            continue
        }
        systemctl --user enable --now "iirobot-bot@${inst}.service"
    done
else
    echo "воркеры не включены. Когда появятся конфиги:"
    echo "  systemctl --user enable --now iirobot-bot@{synks.ru,bbm.synks.ru,synks.pro}.service"
fi

echo
echo "== статус =="
systemctl --user --no-pager --lines=0 status "${TUNNELS[@]}" || true
for inst in "${INSTANCES[@]}"; do
    systemctl --user --no-pager --lines=0 status "iirobot-bot@${inst}.service" 2>/dev/null || true
done
echo
echo "== проверка =="
ssh -o BatchMode=yes -o ConnectTimeout=8 -i "$HOME/.ssh/id_ed25519" \
    root@synks.ru "ss -ltn | grep -E ':877[01]' || echo 'NOT FORWARDED'"
for port in 8770 8771 8772; do
    printf ':%s ' "$port"
    curl -s --max-time 3 "http://127.0.0.1:$port/health" || echo "нет ответа"
    echo
done
