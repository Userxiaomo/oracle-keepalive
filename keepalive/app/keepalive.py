import hashlib
import logging
import os
import random
import signal
import sys
import threading
import time
import urllib.error
import urllib.request


MB = 1024 * 1024
PAGE_SIZE = 4096
STOP = threading.Event()


def setup_logging() -> None:
    logging.basicConfig(
        level=os.getenv("LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)s %(threadName)s %(message)s",
        stream=sys.stdout,
    )


def read_float(name: str, default: float, minimum: float, maximum: float) -> float:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default

    try:
        value = float(raw)
    except ValueError:
        logging.warning("%s=%r is invalid, using %s", name, raw, default)
        return default

    if value < minimum:
        logging.warning("%s=%s is below %s, using %s", name, value, minimum, minimum)
        return minimum
    if value > maximum:
        logging.warning("%s=%s is above %s, using %s", name, value, maximum, maximum)
        return maximum
    return value


def read_int(name: str, default: int, minimum: int, maximum: int) -> int:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default

    try:
        value = int(raw)
    except ValueError:
        logging.warning("%s=%r is invalid, using %s", name, raw, default)
        return default

    if value < minimum:
        logging.warning("%s=%s is below %s, using %s", name, value, minimum, minimum)
        return minimum
    if value > maximum:
        logging.warning("%s=%s is above %s, using %s", name, value, maximum, maximum)
        return maximum
    return value


def read_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default

    value = raw.strip().lower()
    if value in {"1", "true", "yes", "on"}:
        return True
    if value in {"0", "false", "no", "off"}:
        return False

    logging.warning("%s=%r is invalid, using %s", name, raw, default)
    return default


def read_urls() -> list[str]:
    raw = os.getenv(
        "NETWORK_URLS",
        "https://www.cloudflare.com/cdn-cgi/trace,https://www.gstatic.com/generate_204",
    )
    urls = [item.strip() for item in raw.split(",") if item.strip()]
    if not urls:
        logging.warning("NETWORK_URLS is empty, network worker will be disabled")
    return urls


def read_download_urls() -> list[str]:
    raw = os.getenv("DOWNLOAD_URLS", "")
    urls = [item.strip() for item in raw.split(",") if item.strip()]
    return urls


def cgroup_memory_limit_bytes(fallback_mb: int) -> tuple[int, str]:
    candidates = (
        "/sys/fs/cgroup/memory.max",
        "/sys/fs/cgroup/memory/memory.limit_in_bytes",
    )

    for path in candidates:
        try:
            raw = open(path, encoding="utf-8").read().strip()
        except OSError:
            continue

        if raw == "max":
            continue

        try:
            value = int(raw)
        except ValueError:
            continue

        if 0 < value < 1_000_000_000_000_000:
            return value, path

    return fallback_mb * MB, "MEMORY_FALLBACK_LIMIT_MB"


class Config:
    def __init__(self) -> None:
        self.cpu_target_percent = read_float("CPU_TARGET_PERCENT", 20.0, 0.0, 100.0)
        self.cpu_period_seconds = read_float("CPU_PERIOD_SECONDS", 1.0, 0.1, 60.0)

        self.memory_target_percent = read_float("MEMORY_TARGET_PERCENT", 20.0, 0.0, 100.0)
        self.memory_target_mb = read_int("MEMORY_TARGET_MB", 0, 0, 1_048_576)
        self.memory_fallback_limit_mb = read_int("MEMORY_FALLBACK_LIMIT_MB", 256, 16, 1_048_576)
        self.memory_refresh_seconds = read_float("MEMORY_REFRESH_SECONDS", 30.0, 1.0, 3600.0)

        self.network_interval_seconds = read_float(
            "NETWORK_INTERVAL_SECONDS", 7200.0, 1.0, 604800.0
        )
        self.network_jitter_seconds = read_float("NETWORK_JITTER_SECONDS", 300.0, 0.0, 86400.0)
        self.network_timeout_seconds = read_float("NETWORK_TIMEOUT_SECONDS", 15.0, 1.0, 300.0)
        self.network_method = os.getenv("NETWORK_METHOD", "GET").upper()
        if self.network_method not in {"GET", "HEAD"}:
            logging.warning("NETWORK_METHOD=%r is invalid, using GET", self.network_method)
            self.network_method = "GET"
        self.network_urls = read_urls()

        self.download_enabled = read_bool("DOWNLOAD_ENABLED", False)
        self.download_urls = read_download_urls()
        self.download_interval_seconds = read_float(
            "DOWNLOAD_INTERVAL_SECONDS", 7200.0, 1.0, 604800.0
        )
        self.download_jitter_seconds = read_float(
            "DOWNLOAD_JITTER_SECONDS", 300.0, 0.0, 86400.0
        )
        self.download_bytes_mb = read_int("DOWNLOAD_BYTES_MB", 0, 0, 1_048_576)
        self.download_rate_limit_mbps = read_float(
            "DOWNLOAD_RATE_LIMIT_MBPS", 0.0, 0.0, 100_000.0
        )
        self.download_timeout_seconds = read_float(
            "DOWNLOAD_TIMEOUT_SECONDS", 300.0, 1.0, 86400.0
        )

        self.log_interval_seconds = read_float("LOG_INTERVAL_SECONDS", 60.0, 5.0, 3600.0)

    def memory_target_bytes(self) -> tuple[int, int, str]:
        limit_bytes, source = cgroup_memory_limit_bytes(self.memory_fallback_limit_mb)
        if self.memory_target_mb > 0:
            target = self.memory_target_mb * MB
        else:
            target = int(limit_bytes * self.memory_target_percent / 100)

        max_target = int(limit_bytes * 0.9)
        if target > max_target:
            logging.warning(
                "memory target %.2f MiB is too close to limit %.2f MiB, capping to %.2f MiB",
                target / MB,
                limit_bytes / MB,
                max_target / MB,
            )
            target = max_target

        return target, limit_bytes, source


def cpu_worker(config: Config) -> None:
    logging.info(
        "CPU worker started: target=%.2f%% period=%.2fs",
        config.cpu_target_percent,
        config.cpu_period_seconds,
    )

    if config.cpu_target_percent <= 0:
        logging.info("CPU worker disabled")
        while not STOP.wait(3600):
            pass
        return

    busy_seconds = config.cpu_period_seconds * config.cpu_target_percent / 100
    idle_seconds = max(0.0, config.cpu_period_seconds - busy_seconds)
    payload = os.urandom(4096)
    digest = os.urandom(16)

    while not STOP.is_set():
        deadline = time.monotonic() + busy_seconds
        while time.monotonic() < deadline and not STOP.is_set():
            hasher = hashlib.md5()
            hasher.update(digest)
            hasher.update(payload)
            digest = hasher.digest()

        if idle_seconds > 0 and STOP.wait(idle_seconds):
            break

    logging.info("CPU worker stopped")


def memory_worker(config: Config) -> None:
    target_bytes, limit_bytes, source = config.memory_target_bytes()
    logging.info(
        "Memory worker started: target=%.2f MiB limit=%.2f MiB source=%s",
        target_bytes / MB,
        limit_bytes / MB,
        source,
    )

    if target_bytes <= 0:
        logging.info("Memory worker disabled")
        while not STOP.wait(3600):
            pass
        return

    try:
        buffer = bytearray(target_bytes)
    except MemoryError:
        logging.exception("failed to allocate target memory")
        STOP.set()
        return

    for offset in range(0, len(buffer), PAGE_SIZE):
        buffer[offset] = 1

    logging.info("Memory worker touched %.2f MiB", len(buffer) / MB)

    while not STOP.wait(config.memory_refresh_seconds):
        for offset in range(0, len(buffer), PAGE_SIZE * 128):
            buffer[offset] = (buffer[offset] + 1) % 256

    logging.info("Memory worker stopped")


def network_worker(config: Config) -> None:
    logging.info(
        "Network worker started: urls=%d method=%s interval=%.2fs jitter=%.2fs timeout=%.2fs",
        len(config.network_urls),
        config.network_method,
        config.network_interval_seconds,
        config.network_jitter_seconds,
        config.network_timeout_seconds,
    )

    if not config.network_urls:
        while not STOP.wait(3600):
            pass
        return

    while not STOP.is_set():
        jitter = random.uniform(-config.network_jitter_seconds, config.network_jitter_seconds)
        wait_seconds = max(1.0, config.network_interval_seconds + jitter)
        logging.info("Network worker next request in %.2fs", wait_seconds)

        if STOP.wait(wait_seconds):
            break

        url = random.choice(config.network_urls)
        request = urllib.request.Request(
            url,
            method=config.network_method,
            headers={
                "User-Agent": "oracle-keepalive/1.0",
                "Accept": "*/*",
                "Cache-Control": "no-cache",
            },
        )

        try:
            started = time.monotonic()
            with urllib.request.urlopen(request, timeout=config.network_timeout_seconds) as response:
                response.read(1024)
                elapsed = time.monotonic() - started
                logging.info(
                    "Network request ok: status=%s url=%s elapsed=%.2fs",
                    response.status,
                    url,
                    elapsed,
                )
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            logging.warning("Network request failed: url=%s error=%s", url, exc)

    logging.info("Network worker stopped")


def download_worker(config: Config) -> None:
    logging.info(
        "Download worker started: enabled=%s urls=%d interval=%.2fs jitter=%.2fs "
        "bytes=%s MiB rate_limit=%.2f Mbps timeout=%.2fs",
        config.download_enabled,
        len(config.download_urls),
        config.download_interval_seconds,
        config.download_jitter_seconds,
        config.download_bytes_mb,
        config.download_rate_limit_mbps,
        config.download_timeout_seconds,
    )

    if not config.download_enabled:
        logging.info("Download worker disabled")
        while not STOP.wait(3600):
            pass
        return

    if not config.download_urls:
        logging.warning("DOWNLOAD_ENABLED=true but DOWNLOAD_URLS is empty, download disabled")
        while not STOP.wait(3600):
            pass
        return

    if config.download_bytes_mb <= 0:
        logging.warning("DOWNLOAD_ENABLED=true but DOWNLOAD_BYTES_MB is 0, download disabled")
        while not STOP.wait(3600):
            pass
        return

    target_bytes = config.download_bytes_mb * MB
    rate_limit_bytes_per_second = 0.0
    if config.download_rate_limit_mbps > 0:
        rate_limit_bytes_per_second = config.download_rate_limit_mbps * 1_000_000 / 8

    while not STOP.is_set():
        jitter = random.uniform(-config.download_jitter_seconds, config.download_jitter_seconds)
        wait_seconds = max(1.0, config.download_interval_seconds + jitter)
        logging.info("Download worker next run in %.2fs", wait_seconds)

        if STOP.wait(wait_seconds):
            break

        url = random.choice(config.download_urls)
        request = urllib.request.Request(
            url,
            method="GET",
            headers={
                "User-Agent": "oracle-keepalive/1.0",
                "Accept": "*/*",
                "Cache-Control": "no-cache",
            },
        )

        downloaded = 0
        started = time.monotonic()
        try:
            with urllib.request.urlopen(request, timeout=config.download_timeout_seconds) as response:
                while downloaded < target_bytes and not STOP.is_set():
                    chunk = response.read(min(64 * 1024, target_bytes - downloaded))
                    if not chunk:
                        break

                    downloaded += len(chunk)

                    if rate_limit_bytes_per_second > 0:
                        expected_elapsed = downloaded / rate_limit_bytes_per_second
                        actual_elapsed = time.monotonic() - started
                        sleep_seconds = expected_elapsed - actual_elapsed
                        if sleep_seconds > 0 and STOP.wait(sleep_seconds):
                            break

            elapsed = max(time.monotonic() - started, 0.001)
            actual_mbps = downloaded * 8 / elapsed / 1_000_000
            logging.info(
                "Download run complete: status=%s url=%s downloaded=%.2f MiB elapsed=%.2fs "
                "rate=%.2f Mbps",
                getattr(response, "status", "unknown"),
                url,
                downloaded / MB,
                elapsed,
                actual_mbps,
            )
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            elapsed = max(time.monotonic() - started, 0.001)
            logging.warning(
                "Download run failed: url=%s downloaded=%.2f MiB elapsed=%.2fs error=%s",
                url,
                downloaded / MB,
                elapsed,
                exc,
            )

    logging.info("Download worker stopped")


def status_worker(config: Config) -> None:
    logging.info("Status worker started")
    while not STOP.wait(config.log_interval_seconds):
        logging.info(
            "Status: cpu_target=%.2f%% memory_target=%.2f%% network_interval=%.2fs "
            "download_enabled=%s",
            config.cpu_target_percent,
            config.memory_target_percent,
            config.network_interval_seconds,
            config.download_enabled,
        )
    logging.info("Status worker stopped")


def handle_signal(signum: int, _frame: object) -> None:
    logging.info("received signal %s, shutting down", signum)
    STOP.set()


def main() -> int:
    setup_logging()
    signal.signal(signal.SIGINT, handle_signal)
    signal.signal(signal.SIGTERM, handle_signal)

    config = Config()
    logging.info(
        "Starting keepalive: cpu_target=%.2f%% memory_target=%.2f%% memory_target_mb=%s "
        "network_interval=%.2fs urls=%s download_enabled=%s download_bytes_mb=%s",
        config.cpu_target_percent,
        config.memory_target_percent,
        config.memory_target_mb,
        config.network_interval_seconds,
        ",".join(config.network_urls),
        config.download_enabled,
        config.download_bytes_mb,
    )

    threads = [
        threading.Thread(target=cpu_worker, name="cpu", args=(config,)),
        threading.Thread(target=memory_worker, name="memory", args=(config,)),
        threading.Thread(target=network_worker, name="network", args=(config,)),
        threading.Thread(target=download_worker, name="download", args=(config,)),
        threading.Thread(target=status_worker, name="status", args=(config,)),
    ]

    for thread in threads:
        thread.start()

    try:
        while not STOP.wait(1):
            pass
    except KeyboardInterrupt:
        STOP.set()

    for thread in threads:
        thread.join(timeout=10)

    logging.info("Keepalive stopped")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
