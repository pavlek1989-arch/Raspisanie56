"""Модуль получения актировок для школ Тюмени.

Источник: раздел «Актировка» портала МегаТюмень (https://megatyumen.ru/aktirovka/).
Там ежедневно публикуются заметки вида:
  «Актировка для школьников 1 смены в Тюмени: идти в школу 3 декабря 2026 или нет»
  «Актировка для школьников 2 смены в Тюмени: идти в школу 3 декабря 2026 или нет»

Это СМИ (неофициальный источник), данные копируются с публикаций администрации
города. Поэтому результат предназначен только для информационной справки, а в
тексте для пользователя добавляется дисклеймер с контактами ЕЦОР.

Модуль написан на чистом `requests` + stdlib (regex), без сторонних HTML-парсеров.
"""

from __future__ import annotations

import html
import logging
import re
from datetime import datetime, date
from typing import Optional

import requests

log = logging.getLogger("schedule-bot.actirovka")

# Раздел с заметками об актировках.
AKTIROVKA_LIST_URL = "https://megatyumen.ru/aktirovka/"
# Таймаут сети.
_TIMEOUT = 15
# Headers: сайт не отдаёт контент без нормального User-Agent.
_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
}

# Месяцы в родительном падеже, как они фигурируют в заголовках новостей.
_MONTHS = {
    "января": 1, "февраля": 2, "марта": 3, "апреля": 4, "мая": 5, "июня": 6,
    "июля": 7, "августа": 8, "сентября": 9, "октября": 10, "ноября": 11, "декабря": 12,
}


class ActirovkaError(Exception):
    """Ошибка получения/разбора данных об актировке."""


def _get_text(url: str) -> str:
    """Скачивает страницу и возвращает её HTML как текст."""
    try:
        resp = requests.get(url, headers=_HEADERS, timeout=_TIMEOUT)
    except requests.RequestException as exc:
        raise ActirovkaError(f"Не удалось загрузить страницу актировок: {exc}") from exc
    if resp.status_code != 200:
        raise ActirovkaError(f"Страница актировок вернула код {resp.status_code}")
    # Указанная кодировка обычно не задана — декодируем через apparent (utf-8).
    if not resp.encoding or resp.encoding.lower() == "iso-8859-1":
        resp.encoding = resp.apparent_encoding or "utf-8"
    return resp.text


def _strip_html(src: str) -> str:
    """Убирает из фрагмента HTML теги и сущности, схлопывает пробелы."""
    text = re.sub(r"<[^>]+>", " ", src)
    text = html.unescape(text)
    text = re.sub(r"\s+", " ", text)
    return text.strip()


def _month_to_num(word: str) -> Optional[int]:
    """Название месяца в родительном падеже -> номер (1-12)."""
    return _MONTHS.get(word.lower())

def _title_date(title: str, *, now: Optional[date] = None) -> Optional[date]:
    """Достаёт дату из заголовка «... идти в школу 3 декабря 2026 года ...».

    Распознаёт два формата:
      - «3 декабря 2026 года»  (с годом)
      - «3 декабря»            (смена 2 иногда без года и без слова «года»)
    Если год опущен, подбираем год так, чтобы дата была ближайшей, не позже now.
    Заголовки общих обзоров («на неделе с 1 по 5 декабря», «в 2026–2027»)
    отбрасываем, т.к. это не конкретный день.
    """
    ref = now or date.today()
    title_l = title.lower()
    # Пропускаем общие обзоры/недельные анонсы — это не конкретный день.
    if "на неделе" in title_l or "2026–2027" in title_l or "при какой" in title_l:
        return None
    # Вариант с годом: «3 декабря 2026».
    m = re.search(r"(\d{1,2})\s+([а-яё]+)\s+(\d{4})\s*года?", title_l)
    if m:
        day = int(m.group(1))
        month = _month_to_num(m.group(2))
        if month is None:
            return None
        try:
            return date(int(m.group(3)), month, day)
        except ValueError:
            return None
    # Без года. Ищем «число + месяц» (только настоящий месяц), с границей слова
    # после месяца, чтобы «1 по 5 декабря» не дал «5 декабря» как день.
    month_names = "|".join(sorted(_MONTHS, key=len, reverse=True))
    m = re.search(
        r"(\d{1,2})\s+(" + month_names + r")(?!\s*(?:по\s+)?\d|\s+года)",
        title_l,
    )
    if not m:
        return None
    day = int(m.group(1))
    month = _month_to_num(m.group(2))
    if month is None:
        return None
    for y in (ref.year, ref.year - 1):
        try:
            d = date(y, month, day)
        except ValueError:
            continue
        if d <= ref:
            return d
    return None


def _published_date(entry_text: str) -> Optional[date]:
    """Дата из строки «3 декабря 2026 г. 6:02» рядом с новостью на ленте."""
    m = re.search(r"(\d{1,2})\s+([а-яё]+)\s+(\d{4})\s*г", entry_text.lower())
    if not m:
        return None
    day, month_word, year = int(m.group(1)), m.group(2), int(m.group(3))
    month = _MONTHS.get(month_word)
    if month is None:
        return None
    try:
        return date(year, month, day)
    except ValueError:
        return None


def _shift_match_positive(title: str, want_shift: int) -> bool:
    """Проверяет, упоминает ли заголовок нужную смену позитивно."""
    if want_shift == 1:
        # Присутствует «1 смена» и НЕ «2 смена».
        return bool(re.search(r"\b1\s+смен", title.lower())) and not re.search(
            r"\b2\s+смен", title.lower()
        )
    # Смена 2.
    return bool(re.search(r"\b2\s+смен", title.lower()))


def get_actirovka(target_date: date, shift: int) -> dict:
    """Возвращает данные об актировке на дату target_date для смены shift.

    shift: 1 — первая смена (примерно 1-4 кл.), 2 — вторая смена (5-11 кл.).

    Возвращает dict:
      {
        "date": date,
        "shift": int,
        "active": bool | None,   # True — отменяются, False — нет, None — нет данных
        "summary": str,          # краткий текст вердикта
        "weather": str,          # строка о температуре/ветре (если найдена)
        "source_url": str,       # ссылка на заметку
        "published": date|None,  # дата публикации заметки
      }

    Поднимает ActirovkaError, если данные получить нельзя.
    """
    html_page = _get_text(AKTIROVKA_LIST_URL)

    # На ленте каждая заметка — блок <a href="/aktirovka/...">ТИТУЛ</a> ...
    # Ключевая идея: найти заголовок, соответствующий дате И смене, и взять его href.
    # Разбиваем html на якорные ссылки на внутренние статьи актировок.
    ## Сначала вытащим все ссылки на статьи раздела актировки вместе с контекстом.
    items: list[dict] = []
    # Паттерн: <a href="/aktirovka/<slug>/">TITLE</a>
    # После ссылки idёт блок с датой публикации «3 декабря 2026 г. 6:02».
    link_re = re.compile(
        r'<a[^>]+href="(?P<href>/aktirovka/[^"#]+?)"[^>]*>(?P<title>.*?)</a>',
        re.IGNORECASE | re.DOTALL,
    )
    matches = list(link_re.finditer(html_page))
    for i, m in enumerate(matches):
        href = m.group("href")
        title = _strip_html(m.group("title"))
        if not title:
            continue
        # Дата из заголовка («3 декабря 2026»). Год выводим из целевой даты,
        # чтобы заголовки без года («3 декабря») надежно сопоставлялись с ней.
        tdate = _title_date(title, now=target_date)
        if tdate is None:
            continue
        # Соответствие нужной смене.
        if not _shift_match_positive(f"{title} {m.group(0)}", shift):
            continue
        items.append(
            {
                "title": title,
                "href": href,
                "date": tdate,
                "published": None,
            }
        )

    if not items:
        raise ActirovkaError("Не удалось найти заметку об актировке на нужную дату.")

    # Предпочитаем заметку с точным совпадением даты. Если точной нет и запрос
    # был на «сегодня», берём последнюю по дате из найденных (например лента чуть
    # запаздывает и публикация была накануне).
    best = None
    for it in items:
        if it["date"] == target_date:
            best = it
            break
    if best is None:
        # самая свежая (не позже целевой даты)
        candidates = [it for it in items if it["date"] <= target_date]
        if not candidates:
            raise ActirovkaError("Заметки об актировке на нужную дату ещё нет.")
        best = max(candidates, key=lambda x: x["date"])

    # Открываем саму заметку и берём текст вердикта.
    return _parse_article(best, target_date, shift)


def _parse_article(item: dict, target_date: date, shift: int) -> dict:
    url = item["href"]
    if not url.startswith("http"):
        url = "https://megatyumen.ru" + url
    page = _get_text(url)

    # Вытаскиваем основной текст статьи. Проще всего — взять видимый текст
    # страницы и найти абзац с вердиктом.
    body = _strip_html(page)

    # Вердикт ищем по типовым фразам.
    active = None
    summary = ""
    if re.search(r"не\s+отменя", body.lower()) or re.search(
        r"актировк[иае]\s+(нет|не\s+объявлен)", body.lower()
    ):
        active = False
        summary = "занятия не отменяются"
    elif re.search(r"отменя", body.lower()) or re.search(
        r"актировк[иае][а-я]*\s+объявлен", body.lower()
    ):
        active = True
        summary = "занятия отменяются (актированный день)"

    # Температура / ветер: типичная строка «В настоящее время на улице минус 17
    # градусов. Ветра нет.»
    weather = ""
    weather_re = re.search(
        r"(минус\s*\d+\s*градус[а-я]*|[-+]?\d+\s*°?\s*[СC].{0,60}ветр[а-я]*)",
        body,
        re.IGNORECASE,
    )
    if weather_re:
        weather = weather_re.group(1)
    # Ветер-состояние отдельно.
    wind_re = re.search(
        r"(ветр[а-я]*\s+(нет|не\s+наблюдается|2\s*м/с[а-я]*|\d+\s*м/с))",
        body,
        re.IGNORECASE,
    )
    if wind_re:
        weather = f"{weather} · {wind_re.group(1)}".strip(" ·") if weather else wind_re.group(1)

    return {
        "date": item.get("date") or target_date,
        "shift": shift,
        "active": active,
        "summary": summary,
        "weather": weather,
        "source_url": url,
        "published": item.get("published"),
    }


def shift_for_parallel(par: str | int) -> int:
    """Определяет смену по номеру параллели.

    Условно: параллели 1-4 — первая смена, 5-11 — вторая. Настраивается ниже.
    """
    try:
        n = int(str(par).strip())
    except (TypeError, ValueError):
        return 2
    # Граница смен (по умолчанию 4 класс заканчивает первую смену).
    boundary = 4
    return 1 if n <= boundary else 2


def shift_for_class(class_name: str) -> int:
    """Определяет смену по названию класса (первая цифра параллели)."""
    m = re.match(r"\s*(\d{1,2})", str(class_name or ""))
    if not m:
        return 2
    return shift_for_parallel(m.group(1))