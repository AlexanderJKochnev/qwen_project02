#!/bin/bash
# Имя сервиса из docker-compose
# SERVICE_NAME="wine_host"
SERVICE_NAME="prod-wine_host-1"
# Имя пользователя БД (замените, если отличается)
DB_USER="wine"
# Имя файла бэкапа
# BACKUP_NAME="pg_backup_$(date +%Y%m%d_%H%M%S).sql"
BACKUP_NAME="pg_backup.sql.gz"

echo "--- очистка базы данных переде восстановленим из дампа ---"
# docker exec -i $SERVICE_NAME psql -U $DB_USER -d postgres -c "DROP DATABASE IF EXISTS prod; CREATE DATABASE prod;"



echo "--- Начинаю восстановление базы данных из контейнера $SERVICE_NAME  ---"
echo " если будут ошибки - наверное забыл остановить app pgbouncer clickhouse. останови "

# gunzip -c backup/$BACKUP_NAME | docker exec -i $SERVICE_NAME psql -U $DB_USER -d postgres
gunzip -c backup/$BACKUP_NAME | \
  docker exec -i $SERVICE_NAME psql -U $DB_USER -d wine_db \
  -v ON_ERROR_STOP=0

if [ $? -eq 0 ]; then
    echo "--- база данных POSTGRESQL успешно восстановлена из $BACKUP_NAME ---"
else
    echo "Ошибка при восстановления бэкапа POSTGRESQL из $BACKUP_NAME"
    exit 1
fi
