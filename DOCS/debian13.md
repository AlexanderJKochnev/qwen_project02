## настройка debian 13
0. настройка логов
    sudo mkdir -p /var/log/journal
    sudo systemctl restart systemd-journald
1. удаление графических оболочек (из под su)
    apt purge -y gnome* x11-common xserver-xorg* desktop-base task-gnome-desktop tasksel
    apt purge -y kde* plasma* xfce4* lxde*
    apt autoremove --purge -y
    apt clean
    apt purge -y gdm3 lightdm sddm slim
    apt purge -y libreoffice* thunderbird* gimp* inkscape* vlc*
    apt purge -y fonts-* sound-theme-freedesktop alsa-utils pulseaudio pipewire
    apt autoremove --purge -y
    apt clean
    apt purge -y cups* avahi-daemon modemmanager bluetooth*
    apt autoremove --purge

2. установка htop
    apt install htop
    htop
3. список процессов:
    ps aux --sort=-%mem | head -n 15
4. список сервисов
   systemctl list-units --type=service --state=running
5. установка docker
   apt install -y docker.io docker-compose
   systemctl enable --now docker
   usermod -aG docker alexander
6. просмотр оборудования 
   apt update && sudo apt install inxi
   inxi -Fxz
7. контроль температуры
   apt install lm-sensors
   sensors-quiet
   sensors
8. отключение управлния питанием (для сервера)
   apt install ethtool (не работает)
9. установка git
   apt install git -y
   git config --global user.name "Alexander"
   git config --global user.email "akochnev66@gmail.com"
   ls -l ~/.ssh/id_rsa.pub # проверка ключа
   wssh-keygen -t ed25519 -C "akochnev66@gmail.com"
10. подключение ghcr -> см. ghcr.md
11. подключение HDD ->  скрипт scripts/mounting.sh
12. mkdir wine && cd wine (скопировать .env)
13. git init
14. git remote add qwen git@github.com:AlexanderJKochnev/qwen_project02.git
15. git pull qwen main
16. sh volume_bind.sh*  НА HDD только volume! остальное даст тормоза
    1. косячит с присоединеним директории для именнованных дисков - проверь и сделай в ручную:
       1. sudo systemctl stop docker
       2. sudo rsync -aHSX /var/lib/docker/volumes/ /mnt/hdd_data/volumes/
       3. sudo mv /var/lib/docker/volumes /var/lib/docker/volumes.old
       4. sudo mkdir -p /var/lib/docker/volumes
       5. sudo mount --bind /mnt/hdd_data/volumes /var/lib/docker/volumes
       6. sudo nano /etc/fstab
       7. /mnt/hdd_data/volumes /var/lib/docker/volumes none bind 0 0 # add to the end
       8. Сохраните файл (Ctrl+O, Enter в nano) и выйдите (Ctrl+X).
       9. sudo systemctl start docker
       10. проверка
           1. docker volume create test_volume
           2. docker volume inspect test_volume
17. скачиваем и устанавливаем backup
18. открывем порты:
    1. ufw allow 80/tcp 
    2. ufw allow 443/tcp
19. ## для выполнения устновки ДРАЙВЕРОВ НА nvidia rtx3060 Включите non-free репозитории
    # Скачиваем и устанавливаем пакет с ключом репозитория
    wget https://developer.download.nvidia.com/compute/cuda/repos/debian12/x86_64/cuda-keyring_1.1-1_all.deb
    sudo dpkg -i cuda-keyring_1.1-1_all.deb
20. УСТАНОВКА ДРАЙВЕРОВ НА nvidia rtx3060
    1. cat /etc/apt/sources.list | grep -E "deb.*trixie"
    2. uname -r  # 6.12.73+deb13-amd64
    3. sudo apt install linux-headers-$(uname -r) build-essential
    4. sudo apt install --reinstall nvidia-driver nvidia-kernel-dkms
    5. sudo modprobe nvidia
    6. lsmod | grep nvidia
    7. nvidia-smi
21. ПРЕДОСТАЛВЕНИЕ ПРАВ НА ЗАПИСЬ / ЧТЕНИЕ ДИРЕКТОРИИ
22. commands информация о железе
    1. sudo dmidecode -s baseboard-product-name
    2. sudo dmidecode -t baseboard
    3. sudo inxi -M
## логи
1. sudo nano /etc/systemd/journald.conf
2. [Journal]
    # Включает постоянное хранение на диске
    Storage=persistent
    # Ограничение по времени (удалять логи старше 7 дней)
    MaxRetentionSec=1week
    # Ограничение по объему (например, не более 500 МБ)
    SystemMaxUse=500M
    # Как часто проверять ограничения
    MaxFileSec=1day
3. sudo systemctl restart systemd-journald
4. вывод ошибок:
   1. journalctl -b -1 -u NetworkManager -u networking -u wpa_supplicant -p err..notice --no-pager 
   2. journalctl -b -1 -i | grep -Ei 'eth0|wlan0|link down|reason|failed|disconnected'
5. посмотреть монтирования findmnt | grep test
6. ## ВХОД БЕЗ ПАРОЛЯ 
    ssh-copy-id mydebby

## включение в ядре Linux сбора статистики о задержках задач (Task Delay Accounting)
echo "kernel.task_delayacct = 1" | sudo tee /etc/sysctl.d/99-clickhouse-delays.conf
sudo systemctl restart systemd-sysctl


## Transparent Hugepages - перевод в режим madvise (повышение стаильности системы, предупреждение зависаний при работе с базами данных)

sudo systemctl edit --force --full clickhouse-thp-disable.service
[Unit]
Description=Disable Transparent Hugepages for ClickHouse
DefaultDependencies=no
After=sysfsutils.service
Before=docker.service

[Service]
Type=oneshot
ExecStart=/bin/sh -c 'echo madvise > /sys/kernel/mm/transparent_hugepage/enabled'
RemainingAfterExit=yes

[Install]
WantedBy=multi-user.target

sudo systemctl daemon-reload
sudo systemctl enable --now clickhouse-thp-disable.service
