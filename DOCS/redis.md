# REDIS useful tips
##  войти в контейнер
    docker-compose exec redis redis-cli
    docker-compose exec redis redis-cli --user default --pass strong_search_password_2026    
## Просмотреть все ключи: 
    KEY *
## Посмотреть значение ключей
    GET 
