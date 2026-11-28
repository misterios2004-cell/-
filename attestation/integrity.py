"""Контроль неизменности банка вопросов и подпись записей журнала действий.

Банк вопросов и материалы встроены в программу. Их SHA-256 сверяется с эталоном из
checksums.json (его пишет tools/extract_docx.py). Если файлы изменены — официальная
аттестация блокируется, а отпечаток банка печатается в каждом протоколе.

Записи журнала связаны в цепочку: каждая подписана HMAC от своего содержимого и подписи
предыдущей записи. Изменение, удаление или вставка записи в обход программы обнаруживается
проверкой целостности.
"""
import getpass
import hashlib
import hmac
import json
import platform

from .content import DATA_DIR

# Ключ подписи журнала. Защищает от правки базы сторонними программами (например, DB Browser):
# без ключа нельзя пересчитать подписи. Не защищает от того, кто разберёт саму программу.
_AUDIT_KEY = bytes.fromhex("6d6564726570616972" "2d61747465737461" "74696f6e2d6c6f67" "2d7631")


def file_sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def bank_fingerprint():
    """Отпечаток содержимого: банк вопросов + материалы."""
    h = hashlib.sha256()
    for name in ("bank.json", "materials.json"):
        h.update((DATA_DIR / name).read_bytes())
    return h.hexdigest()


def expected_fingerprint():
    path = DATA_DIR / "checksums.json"
    if not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8")).get("fingerprint")


def bank_intact():
    return expected_fingerprint() == bank_fingerprint()


def short(fingerprint):
    return fingerprint[:12] if fingerprint else "—"


def workstation():
    """Учётная запись Windows и имя компьютера, с которых выполнено действие."""
    try:
        user = getpass.getuser()
    except Exception:  # noqa: BLE001 — на некоторых системах имя пользователя недоступно
        user = "?"
    return user, platform.node() or "?"


def sign(prev_hash, fields):
    payload = json.dumps([prev_hash, *fields], ensure_ascii=False, separators=(",", ":"))
    return hmac.new(_AUDIT_KEY, payload.encode("utf-8"), hashlib.sha256).hexdigest()


def data_hash(data):
    return hashlib.sha256(json.dumps(data, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()
