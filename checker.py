import requests
import time
import os
import random
from concurrent.futures import ThreadPoolExecutor, as_completed
from threading import Lock
from datetime import datetime

# Настройки
API_URL = "https://checker.youmio.ai/.netlify/functions/check-access"
WALLETS_FILE = "wallets.txt"
PROXIES_FILE = "proxies.txt"
ELIGIBLE_FILE = "eligible.txt"
NOT_ELIGIBLE_FILE = "not_eligible.txt"
ERRORS_FILE = "errors.txt"

# Настройки многопоточности
THREADS = 10  # Количество потоков
TIMEOUT = 30  # Таймаут запроса в секундах

# Заголовки для имитации браузера
# НЕ указываем accept-encoding - requests сам добавит поддерживаемые кодировки
HEADERS = {
    "accept": "*/*",
    "accept-language": "ru-RU,ru;q=0.9,en-US;q=0.8,en;q=0.7",
    "priority": "u=1, i",
    "referer": "https://checker.youmio.ai/",
    "sec-ch-ua": '"Google Chrome";v="143", "Chromium";v="143", "Not A(Brand";v="24"',
    "sec-ch-ua-mobile": "?0",
    "sec-ch-ua-platform": '"Windows"',
    "sec-fetch-dest": "empty",
    "sec-fetch-mode": "cors",
    "sec-fetch-site": "same-origin",
    "user-agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/143.0.0.0 Safari/537.36"
}

# Глобальные переменные для статистики
stats_lock = Lock()
file_lock = Lock()
stats = {
    "eligible": 0,
    "not_eligible": 0,
    "errors": 0,
    "processed": 0
}

# Список прокси
proxies_list = []


def load_proxies() -> list:
    """Загружает список прокси из файла"""
    if not os.path.exists(PROXIES_FILE):
        print(f"[!] Файл {PROXIES_FILE} не найден - работаю без прокси")
        return []
    
    with open(PROXIES_FILE, "r", encoding="utf-8") as f:
        proxies = [line.strip() for line in f.readlines() if line.strip()]
    
    return proxies


def parse_proxy(proxy_str: str) -> dict:
    """
    Парсит строку прокси в словарь для requests
    Поддерживает форматы:
    - ip:port
    - ip:port:user:pass
    - user:pass@ip:port
    - http://ip:port
    - http://user:pass@ip:port
    - socks5://ip:port
    """
    proxy_str = proxy_str.strip()
    
    # Определяем протокол
    if proxy_str.startswith("socks5://"):
        protocol = "socks5"
        proxy_str = proxy_str[9:]
    elif proxy_str.startswith("socks4://"):
        protocol = "socks4"
        proxy_str = proxy_str[9:]
    elif proxy_str.startswith("http://"):
        protocol = "http"
        proxy_str = proxy_str[7:]
    elif proxy_str.startswith("https://"):
        protocol = "http"
        proxy_str = proxy_str[8:]
    else:
        protocol = "http"
    
    # Парсим user:pass@ip:port
    if "@" in proxy_str:
        auth, host = proxy_str.rsplit("@", 1)
        user, password = auth.split(":", 1)
        ip, port = host.split(":", 1)
        proxy_url = f"{protocol}://{user}:{password}@{ip}:{port}"
    else:
        parts = proxy_str.split(":")
        if len(parts) == 2:
            # ip:port
            ip, port = parts
            proxy_url = f"{protocol}://{ip}:{port}"
        elif len(parts) == 4:
            # ip:port:user:pass
            ip, port, user, password = parts
            proxy_url = f"{protocol}://{user}:{password}@{ip}:{port}"
        else:
            proxy_url = f"{protocol}://{proxy_str}"
    
    return {
        "http": proxy_url,
        "https": proxy_url
    }


def get_random_proxy() -> dict:
    """Возвращает случайный прокси или None если прокси нет"""
    if not proxies_list:
        return None
    return parse_proxy(random.choice(proxies_list))


def check_wallet(wallet: str) -> dict:
    """Проверяет доступ кошелька к Youmio Season 1"""
    proxy = get_random_proxy()
    
    try:
        response = requests.get(
            API_URL,
            params={"wallet": wallet},
            headers=HEADERS,
            proxies=proxy,
            timeout=TIMEOUT
        )
        
        # Пытаемся распарсить JSON даже при ошибках сервера
        try:
            data = response.json()
            # Если есть поле hasAccess - это успешный ответ
            if "hasAccess" in data:
                return {
                    "status": "success",
                    "eligible": data.get("hasAccess", False),
                    "data": data
                }
        except:
            pass
        
        if response.status_code == 200:
            return {
                "status": "success",
                "eligible": False,
                "data": {}
            }
        else:
            return {
                "status": "error",
                "eligible": None,
                "error": f"HTTP {response.status_code}: {response.text[:100]}"
            }
            
    except requests.exceptions.RequestException as e:
        return {
            "status": "error",
            "eligible": None,
            "error": str(e)[:100]
        }


def save_result(wallet: str, filename: str):
    """Сохраняет кошелек в файл (потокобезопасно)"""
    with file_lock:
        with open(filename, "a", encoding="utf-8") as f:
            f.write(f"{wallet}\n")


def update_stats(result_type: str):
    """Обновляет статистику (потокобезопасно)"""
    with stats_lock:
        stats[result_type] += 1
        stats["processed"] += 1


def process_wallet(wallet: str, total: int) -> tuple:
    """Обрабатывает один кошелек"""
    result = check_wallet(wallet)
    
    with stats_lock:
        current = stats["processed"] + 1
    
    short_wallet = f"{wallet[:10]}...{wallet[-6:]}"
    
    if result["status"] == "success":
        if result["eligible"]:
            save_result(wallet, ELIGIBLE_FILE)
            update_stats("eligible")
            status_str = "✅ ELIGIBLE"
        else:
            save_result(wallet, NOT_ELIGIBLE_FILE)
            update_stats("not_eligible")
            status_str = "❌ NOT ELIGIBLE"
    else:
        save_result(f"{wallet} | {result['error']}", ERRORS_FILE)
        update_stats("errors")
        status_str = f"⚠️ ERROR"
    
    print(f"[{current}/{total}] {short_wallet} {status_str}")
    
    return wallet, result


def load_wallets() -> list:
    """Загружает список кошельков из файла"""
    if not os.path.exists(WALLETS_FILE):
        print(f"[!] Файл {WALLETS_FILE} не найден!")
        print(f"[!] Создайте файл {WALLETS_FILE} и добавьте адреса кошельков (по одному на строку)")
        return []
    
    with open(WALLETS_FILE, "r", encoding="utf-8") as f:
        wallets = [line.strip() for line in f.readlines() if line.strip()]
    
    return wallets


def main():
    global proxies_list
    
    print("=" * 60)
    print("   Youmio Season 1 - Checker (Multi-threaded)")
    print("   https://checker.youmio.ai/")
    print("=" * 60)
    print()
    
    wallets = load_wallets()
    
    if not wallets:
        return
    
    proxies_list = load_proxies()
    
    print(f"[*] Загружено кошельков: {len(wallets)}")
    print(f"[*] Загружено прокси: {len(proxies_list)}")
    print(f"[*] Потоков: {THREADS}")
    print(f"[*] Начинаю проверку...")
    print()
    
    # Очистка файлов результатов
    for filename in [ELIGIBLE_FILE, NOT_ELIGIBLE_FILE, ERRORS_FILE]:
        if os.path.exists(filename):
            os.remove(filename)
    
    start_time = time.time()
    
    # Многопоточная обработка
    with ThreadPoolExecutor(max_workers=THREADS) as executor:
        futures = {
            executor.submit(process_wallet, wallet, len(wallets)): wallet 
            for wallet in wallets
        }
        
        for future in as_completed(futures):
            try:
                future.result()
            except Exception as e:
                wallet = futures[future]
                print(f"[!] Ошибка при обработке {wallet}: {e}")
    
    elapsed_time = time.time() - start_time
    
    print()
    print("=" * 60)
    print("   РЕЗУЛЬТАТЫ")
    print("=" * 60)
    print(f"   ✅ Eligible:     {stats['eligible']}")
    print(f"   ❌ Not Eligible: {stats['not_eligible']}")
    print(f"   ⚠️  Errors:       {stats['errors']}")
    print(f"   ⏱️  Время:        {elapsed_time:.2f} сек")
    print("=" * 60)
    print()
    print(f"   Результаты сохранены в:")
    print(f"   - {ELIGIBLE_FILE}")
    print(f"   - {NOT_ELIGIBLE_FILE}")
    if stats['errors'] > 0:
        print(f"   - {ERRORS_FILE}")
    print()


if __name__ == "__main__":
    main()
