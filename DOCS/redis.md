# REDIS useful tips
##  войти в контейнер
    docker-compose exec redis redis-cli
    docker-compose exec redis redis-cli --user default --pass strong_search_password_2026    
## Просмотреть все ключи: 
    KEY *
## Посмотреть значение ключей
    GET 
## найти все ключи по маске (SCAN не блокирует базу)
    SCAN 0 MATCH temp_img:* COUNT 100
## Проверить, сколько секунд осталось жить ключу (TTL)
    TTL temp_img:ваш_хэш
## Узнать размер записи в байтах (удобно, чтобы не вываливать мегабайты байтов картинки в консоль)
    STRLEN temp_img:ваш_хэш
## Посмотреть содержимое ключа
    GET temp_img:ваш_хэш

