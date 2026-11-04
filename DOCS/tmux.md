# восстановление окон tmux после перезагрузки

## 1. записываем конфигурацию

sudo nano ~/.tmux.conf
# Прямое подключение исполняемых файлов плагинов
run-shell ~/.tmux/plugins/tmux-resurrect/resurrect.tmux
run-shell ~/.tmux/plugins/tmux-continuum/continuum.tmux

# Включение автоматического восстановления сессий при старте tmux
set -g @continuum-restore 'on'

# Интервал автоматического сохранения сессий в минутах
set -g @continuum-save-interval '15'

# 2. Скачиваем напрямую только два нужных плагина (без менеджера TPM):
mkdir -p ~/.tmux/plugins
git clone https://github.com/tmux-plugins/tmux-resurrect.git ~/.tmux/plugins/tmux-resurrect
git clone https://github.com/tmux-plugins/tmux-continuum.git ~/.tmux/plugins/tmux-continuum

# 3. применяем конфигурацию
tmux source-file ~/.tmux.conf

