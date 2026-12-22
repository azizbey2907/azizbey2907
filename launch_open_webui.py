import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request

CONFIG_PATH = "/content/qwen_config.json"
MODEL_HEALTH_URL = "http://127.0.0.1:8000/health"
WEBUI_VENV = "/content/openwebui-venv"
WEBUI_PYTHON = f"{WEBUI_VENV}/bin/python"
WEBUI_BIN = f"{WEBUI_VENV}/bin/open-webui"
WEBUI_DATA_DIR = "/content/open-webui-data"
WEBUI_LOG_PATH = "/content/openwebui.log"
CLOUDFLARED_PATH = "/usr/local/bin/cloudflared"
CLOUDFLARED_URL = "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-amd64"
CF_WEBUI_LOG_PATH = "/content/cloudflared_webui.log"


def pick_free_port(preferred: int = 3000) -> int:
    for candidate in (preferred, 3001, 7861, 8081, 0):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("127.0.0.1", candidate))
                return s.getsockname()[1]
            except OSError:
                continue
    raise RuntimeError("Boş yerel port bulunamadı.")


def tail_log(path: str, n: int = 60) -> str:
    if not os.path.exists(path):
        return "(log dosyası henüz yok)"
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        return "\n".join(f.read().splitlines()[-n:])


def last_nonempty_line(path: str) -> str:
    if not os.path.exists(path):
        return ""
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        for line in reversed(f.read().splitlines()):
            if line.strip():
                return line.strip()
    return ""


def check_url_ok(url: str, timeout: int = 3) -> bool:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            return resp.status == 200
    except (urllib.error.URLError, TimeoutError, ConnectionError):
        return False


def main() -> None:
    if not os.path.exists(CONFIG_PATH):
        raise RuntimeError(
            "Önce defterin 1. ve 3. hücrelerini çalıştırın (/content/qwen_config.json bulunamadı)."
        )

    if not check_url_ok(MODEL_HEALTH_URL, timeout=5):
        raise RuntimeError(
            "Model sunucusu (port 8000) çalışmıyor (http://127.0.0.1:8000/health yanıt vermedi). "
            "Önce 3. hücreyi çalıştırıp hazır olmasını bekleyin."
        )

    with open(CONFIG_PATH, "r", encoding="utf-8") as f:
        config = json.load(f)

    changed = False
    if not config.get("webui_secret_key"):
        config["webui_secret_key"] = secrets.token_hex(32)
        changed = True
    if config.get("webui_email") != "qwen@local.ai":
        config["webui_email"] = "qwen@local.ai"
        changed = True
    if not config.get("ui_password"):
        config["ui_password"] = secrets.token_urlsafe(12)
        changed = True

    if changed:
        fd = os.open(CONFIG_PATH, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(config, f, indent=2, ensure_ascii=False)
        os.chmod(CONFIG_PATH, 0o600)

    model_id = config["model_id"]
    api_key = config["api_key"]
    ui_password = config["ui_password"]
    webui_email = config["webui_email"]
    webui_secret_key = config["webui_secret_key"]

    if shutil.which("uv") is None:
        print("uv kuruluyor...", flush=True)
        subprocess.run([sys.executable, "-m", "pip", "install", "-q", "uv"], check=True)

    if not os.path.exists(WEBUI_BIN):
        print("Open WebUI için izole Python 3.12 ortamı oluşturuluyor...", flush=True)
        subprocess.run(["uv", "venv", WEBUI_VENV, "--python", "3.12"], check=True)
        print("Open WebUI kuruluyor (CPU-only, A100 VRAM kullanmaz, ~1-2 dk)...", flush=True)
        subprocess.run(
            [
                "uv",
                "pip",
                "install",
                "--python",
                WEBUI_PYTHON,
                "open-webui",
                "--torch-backend",
                "cpu",
            ],
            check=True,
        )

    if not os.path.exists(CLOUDFLARED_PATH):
        print("cloudflared indiriliyor...", flush=True)
        urllib.request.urlretrieve(CLOUDFLARED_URL, CLOUDFLARED_PATH)
        os.chmod(CLOUDFLARED_PATH, 0o755)

    webui_port = pick_free_port(3000)
    webui_health_url = f"http://127.0.0.1:{webui_port}/health"
    webui_root_url = f"http://127.0.0.1:{webui_port}/"

    # Sadece eski Open WebUI ve WebUI tünelini durdur; model sunucusu ve port-8000 API'ye dokunma
    subprocess.run(["pkill", "-f", "open-webui serve"], check=False)
    time.sleep(1)
    subprocess.run(["pkill", "-9", "-f", "open-webui serve"], check=False)
    subprocess.run(["pkill", "-f", "cloudflared tunnel --url http://127.0.0.1:8080"], check=False)
    subprocess.run(["pkill", "-f", f"cloudflared tunnel --url http://127.0.0.1:{webui_port}"], check=False)
    time.sleep(2)

    os.makedirs(WEBUI_DATA_DIR, mode=0o700, exist_ok=True)
    os.chmod(WEBUI_DATA_DIR, 0o700)

    env = os.environ.copy()
    env.update(
        {
            "CUDA_VISIBLE_DEVICES": "",
            "DATA_DIR": WEBUI_DATA_DIR,
            "OPENAI_API_BASE_URL": "http://127.0.0.1:8000/v1",
            "OPENAI_API_BASE_URLS": "http://127.0.0.1:8000/v1",
            "OPENAI_API_KEY": api_key,
            "OPENAI_API_KEYS": api_key,
            "ENABLE_OLLAMA_API": "false",
            "ENABLE_OPENAI_API": "true",
            "WEBUI_AUTH": "true",
            "WEBUI_ADMIN_EMAIL": webui_email,
            "WEBUI_ADMIN_NAME": "Admin",
            "WEBUI_ADMIN_PASSWORD": ui_password,
            "WEBUI_SECRET_KEY": webui_secret_key,
            "AIOHTTP_CLIENT_TIMEOUT_MODEL_LIST": "30",
            "ENABLE_AUTOCOMPLETE_GENERATION": "false",
            "ENABLE_COMMUNITY_SHARING": "false",
            "ENABLE_VERSION_UPDATE_CHECK": "false",
            "DO_NOT_TRACK": "true",
            "SCARF_NO_ANALYTICS": "true",
            "ANONYMIZED_TELEMETRY": "false",
        }
    )

    print(f"Open WebUI sunucusu başlatılıyor (port {webui_port}, CPU-only)...", flush=True)
    log_file = open(WEBUI_LOG_PATH, "w", encoding="utf-8")
    proc = subprocess.Popen(
        [WEBUI_BIN, "serve", "--host", "127.0.0.1", "--port", str(webui_port)],
        cwd=WEBUI_DATA_DIR,
        stdin=subprocess.DEVNULL,
        stdout=log_file,
        stderr=subprocess.STDOUT,
        env=env,
        start_new_session=True,
    )
    log_file.close()

    start_time = time.time()
    last_status_time = 0.0
    ready = False

    while time.time() - start_time < 240:
        if proc.poll() is not None:
            print("=== Open WebUI beklenmeden kapandı (son 60 satır) ===", flush=True)
            print(tail_log(WEBUI_LOG_PATH, 60), flush=True)
            raise RuntimeError(f"Open WebUI çıkış kodu: {proc.returncode}")

        if os.path.exists(WEBUI_LOG_PATH):
            with open(WEBUI_LOG_PATH, "r", encoding="utf-8", errors="replace") as f:
                log_text = f.read()
            if "[Errno 98]" in log_text or "Application startup failed" in log_text:
                proc.kill()
                print("=== Open WebUI başlatma hatası (son 60 satır) ===", flush=True)
                print(tail_log(WEBUI_LOG_PATH, 60), flush=True)
                raise RuntimeError("Open WebUI port/başlatma hatası verdi.")

        if check_url_ok(webui_health_url, timeout=3) or check_url_ok(webui_root_url, timeout=3):
            ready = True
            break

        now = time.time()
        if now - last_status_time >= 15:
            elapsed = int(now - start_time)
            line = last_nonempty_line(WEBUI_LOG_PATH)
            print(f"[{elapsed:>3}s] Open WebUI hazırlanıyor... {line[:140]}", flush=True)
            last_status_time = now

        time.sleep(3)

    if not ready:
        print("=== Open WebUI zaman aşımı (son 60 satır) ===", flush=True)
        print(tail_log(WEBUI_LOG_PATH, 60), flush=True)
        raise RuntimeError("Open WebUI 240 saniye içinde hazır olmadı.")

    print(f"Cloudflare HTTPS tüneli açılıyor (port {webui_port})...", flush=True)
    cf_log = open(CF_WEBUI_LOG_PATH, "w", encoding="utf-8")
    subprocess.Popen(
        [CLOUDFLARED_PATH, "tunnel", "--url", f"http://127.0.0.1:{webui_port}", "--no-autoupdate"],
        stdin=subprocess.DEVNULL,
        stdout=cf_log,
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    cf_log.close()

    tunnel_url = None
    url_pattern = re.compile(r"https://[a-zA-Z0-9-]+\.trycloudflare\.com")
    for _ in range(30):
        time.sleep(1)
        if os.path.exists(CF_WEBUI_LOG_PATH):
            with open(CF_WEBUI_LOG_PATH, "r", encoding="utf-8", errors="replace") as f:
                match = url_pattern.search(f.read())
            if match:
                tunnel_url = match.group(0)
                break

    if not tunnel_url:
        print("=== cloudflared_webui log (son 30 satır) ===", flush=True)
        print(tail_log(CF_WEBUI_LOG_PATH, 30), flush=True)
        raise RuntimeError("Open WebUI tünel linki 30 sn içinde alınamadı.")

    print("\n=== Open WebUI Hazır (open-webui/open-webui) ===", flush=True)
    print(f"Link     : {tunnel_url}", flush=True)
    print(f"E-posta  : {webui_email}", flush=True)
    print(f"Şifre    : {ui_password}", flush=True)
    print(f"Model    : {model_id}", flush=True)
    print(
        "\nİpucu: Sağ üstteki kaydırıcı/ayarlar ikonundan Temperature, Top-P, Top-K, Min-P, "
        "Presence/Frequency Penalty, Max Tokens, Seed, System Prompt ve Türkçe dil ayarını yapabilirsin.",
        flush=True,
    )
    print("=" * 48, flush=True)


if __name__ == "__main__":
    main()
