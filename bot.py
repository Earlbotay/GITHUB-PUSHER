#!/usr/bin/env python3
"""
Telegram Bot — Auto Git Force Push dari ZIP
Untuk GitHub Actions. Owner sahaja boleh guna.

GitHub Secrets yang diperlukan:
  BOT_TOKEN  - Telegram Bot Token
  OWNER_ID   - Telegram user ID owner
  PAT_TOKEN  - GitHub Personal Access Token (repo + workflow scope)
"""

import os
import re
import sys
import time
import shutil
import zipfile
import tempfile
import subprocess
import threading
import requests

# ============== CONFIG (dari GitHub Secrets / environment) ==============
TOKEN = os.environ.get("BOT_TOKEN", "")
OWNER_ID = int(os.environ.get("OWNER_ID", "0"))
PAT_TOKEN = os.environ.get("PAT_TOKEN", "")
REPO_FULL = os.environ.get("GITHUB_REPOSITORY", "")   # auto-set oleh GitHub Actions
BRANCH = os.environ.get("GITHUB_REF_NAME", "main")     # auto-set oleh GitHub Actions
API = f"https://api.telegram.org/bot{TOKEN}"

# Auto-renewal: 4 jam 50 minit (290 minit)
# Workflow timeout: 5 jam 10 minit (310 minit) — ada buffer
MAX_RUNTIME = 4 * 3600 + 50 * 60  # 17400 saat
# ======================================================================

sessions = {}  # chat_id -> {"repo_url": "..."}


def sanitize(text):
    """Buang PAT token dari text supaya tak bocor."""
    if PAT_TOKEN:
        return text.replace(PAT_TOKEN, "***")
    return text


def tg(method, **kwargs):
    """Panggil Telegram API."""
    r = requests.post(f"{API}/{method}", json=kwargs)
    return r.json()


def send(chat_id, text):
    tg("sendMessage", chat_id=chat_id, text=text, parse_mode="Markdown")


def download_file(file_id):
    """Download file dari Telegram."""
    resp = requests.get(f"{API}/getFile", params={"file_id": file_id}).json()
    file_path = resp["result"]["file_path"]
    url = f"https://api.telegram.org/file/bot{TOKEN}/{file_path}"
    return requests.get(url).content


def git_run(args, cwd=None):
    """Jalankan git command, return (success, output)."""
    result = subprocess.run(
        ["git"] + args,
        cwd=cwd,
        capture_output=True,
        text=True,
    )
    output = (result.stdout + "\n" + result.stderr).strip()
    return result.returncode == 0, output


def process_upload(chat_id, repo_url, zip_bytes):
    """Unzip dan force push ke GitHub."""
    work = tempfile.mkdtemp(prefix="gitbot_")
    try:
        # --- Save & extract ZIP ---
        zip_path = os.path.join(work, "upload.zip")
        with open(zip_path, "wb") as f:
            f.write(zip_bytes)

        extract_dir = os.path.join(work, "extracted")
        try:
            with zipfile.ZipFile(zip_path, "r") as zf:
                zf.extractall(extract_dir)
        except zipfile.BadZipFile:
            send(chat_id, "❌ File ZIP rosak. Cuba hantar semula.")
            return

        # Kalau ZIP ada satu folder root je, masuk dalam tu
        items = os.listdir(extract_dir)
        if len(items) == 1 and os.path.isdir(os.path.join(extract_dir, items[0])):
            source = os.path.join(extract_dir, items[0])
        else:
            source = extract_dir

        # --- Clone repo dengan PAT auth ---
        git_url = repo_url.rstrip("/")
        if not git_url.endswith(".git"):
            git_url += ".git"

        # Masukkan PAT dalam URL untuk authentication
        auth_url = git_url.replace("https://", f"https://x-access-token:{PAT_TOKEN}@")

        repo_dir = os.path.join(work, "repo")
        send(chat_id, "⏳ Cloning repo...")

        ok, out = git_run(["clone", "--depth=1", auth_url, repo_dir])
        if not ok:
            send(chat_id, f"❌ Clone gagal:\n`{sanitize(out)}`")
            return

        # --- Detect default branch ---
        ok, branch = git_run(["rev-parse", "--abbrev-ref", "HEAD"], cwd=repo_dir)
        branch = branch.strip() if ok else "main"

        # --- Padam semua file lama (kecuali .git) ---
        for item in os.listdir(repo_dir):
            if item == ".git":
                continue
            path = os.path.join(repo_dir, item)
            if os.path.isdir(path):
                shutil.rmtree(path)
            else:
                os.remove(path)

        # --- Copy file baru dari ZIP ---
        for item in os.listdir(source):
            src = os.path.join(source, item)
            dst = os.path.join(repo_dir, item)
            if os.path.isdir(src):
                shutil.copytree(src, dst)
            else:
                shutil.copy2(src, dst)

        # --- Git add, commit, force push ---
        git_run(["add", "-A"], cwd=repo_dir)
        git_run(["config", "user.email", "bot@telegram"], cwd=repo_dir)
        git_run(["config", "user.name", "TelegramBot"], cwd=repo_dir)

        ok, out = git_run(["commit", "-m", "🚀 Update via Telegram Bot"], cwd=repo_dir)
        if not ok and "nothing to commit" in out:
            send(chat_id, "⚠️ Takde perubahan. File sama je dengan repo.")
            return

        send(chat_id, "⏳ Pushing...")
        ok, out = git_run(["push", "--force", "origin", branch], cwd=repo_dir)

        if ok:
            send(chat_id, f"✅ *Siap!* Dah force push ke:\n`{repo_url}`\nBranch: `{branch}`")
        else:
            send(chat_id, f"❌ Push gagal:\n`{sanitize(out)}`")

    except Exception as e:
        send(chat_id, f"❌ Error: `{sanitize(str(e))}`")
    finally:
        shutil.rmtree(work, ignore_errors=True)


def handle(msg):
    """Handle satu message."""
    chat_id = msg["chat"]["id"]
    user_id = msg.get("from", {}).get("id", 0)
    text = msg.get("text", "")

    # ========== OWNER CHECK ==========
    if user_id != OWNER_ID:
        send(chat_id, "🚫 Maaf, bot ni untuk owner sahaja.")
        return
    # ==================================

    # --- /start ---
    if text.strip().lower() in ["/start", "start"]:
        send(
            chat_id,
            "🤖 *Git Push Bot (Owner Only)*\n\n"
            "1️⃣ Hantar link GitHub repo\n"
            "   Contoh: `https://github.com/user/repo`\n\n"
            "2️⃣ Aku akan minta file ZIP\n\n"
            "3️⃣ Hantar ZIP → Aku unzip & force push 🚀",
        )
        return

    # --- Cancel ---
    if text.strip().lower() in ["/cancel", "cancel", "batal"]:
        sessions.pop(chat_id, None)
        send(chat_id, "🔄 Session cleared. Hantar link baru bila ready.")
        return

    # --- Check for GitHub link ---
    gh_match = re.search(r"https?://github\.com/[\w.\-]+/[\w.\-]+", text)
    if gh_match:
        repo_url = gh_match.group(0)
        repo_url = re.match(r"https?://github\.com/[\w.\-]+/[\w.\-]+", repo_url).group(0)
        sessions[chat_id] = {"repo_url": repo_url}
        send(
            chat_id,
            f"📦 *Repo:* `{repo_url}`\n\n"
            "Hantar file ZIP sekarang.\n"
            "Taip /cancel untuk batal.",
        )
        return

    # --- Check for ZIP document ---
    doc = msg.get("document")
    if doc:
        fname = doc.get("file_name", "")
        if not fname.lower().endswith(".zip"):
            send(chat_id, "❌ Hantar file `.zip` je tau!")
            return

        if chat_id not in sessions:
            send(chat_id, "⚠️ Hantar link GitHub repo dulu, lepas tu baru hantar ZIP.")
            return

        send(chat_id, "📥 Downloading ZIP...")
        zip_bytes = download_file(doc["file_id"])
        repo_url = sessions[chat_id]["repo_url"]
        process_upload(chat_id, repo_url, zip_bytes)
        sessions.pop(chat_id, None)
        return

    # --- Default ---
    if text and not gh_match:
        send(
            chat_id,
            "👋 Hantar link GitHub repo untuk mula.\n"
            "Contoh: `https://github.com/username/repo`",
        )


def trigger_renewal():
    """Trigger workflow baru via GitHub API workflow_dispatch."""
    print("⏰ Masa hampir habis. Triggering workflow baru...")

    if not REPO_FULL:
        print("❌ GITHUB_REPOSITORY tidak ditetapkan. Tak boleh renew.")
        return

    url = f"https://api.github.com/repos/{REPO_FULL}/actions/workflows/bot.yml/dispatches"
    headers = {
        "Authorization": f"token {PAT_TOKEN}",
        "Accept": "application/vnd.github.v3+json",
    }
    data = {"ref": BRANCH}

    try:
        resp = requests.post(url, headers=headers, json=data, timeout=30)
        if resp.status_code == 204:
            print("✅ Workflow dispatch berjaya! Workflow baru akan start.")
        else:
            print(f"❌ Workflow dispatch gagal: {resp.status_code} {sanitize(resp.text)}")
    except Exception as e:
        print(f"❌ Renewal error: {sanitize(str(e))}")


def renewal_timer():
    """Thread timer untuk auto-renewal sebelum habis masa."""
    time.sleep(MAX_RUNTIME)
    print(f"\n⏰ {MAX_RUNTIME // 60} minit telah berlalu. Memulakan renewal...")
    trigger_renewal()
    time.sleep(10)  # Bagi masa workflow baru start
    print("👋 Shutting down current instance...")
    os._exit(0)


def main():
    # --- Validate config ---
    if not TOKEN:
        print("❌ BOT_TOKEN tidak ditetapkan! Set dalam GitHub Secrets.")
        sys.exit(1)
    if not OWNER_ID:
        print("❌ OWNER_ID tidak ditetapkan! Set dalam GitHub Secrets.")
        sys.exit(1)
    if not PAT_TOKEN:
        print("❌ PAT_TOKEN tidak ditetapkan! Set dalam GitHub Secrets.")
        sys.exit(1)

    # --- Verify bot token ---
    me = requests.get(f"{API}/getMe").json()
    if not me.get("ok"):
        print("❌ Token tak valid! Check balik.")
        sys.exit(1)

    bot_name = me["result"]["username"]
    print(f"🤖 Bot @{bot_name} dah online!")
    print(f"👤 Owner ID: {OWNER_ID}")
    print(f"⏱️  Auto-renewal dalam {MAX_RUNTIME // 3600}j {(MAX_RUNTIME % 3600) // 60}m")
    if REPO_FULL:
        print(f"📦 Repo: {REPO_FULL} (branch: {BRANCH})")

    # --- Start renewal timer ---
    timer = threading.Thread(target=renewal_timer, daemon=True)
    timer.start()

    # --- Main polling loop ---
    offset = None
    while True:
        try:
            params = {"timeout": 30}
            if offset:
                params["offset"] = offset
            resp = requests.get(f"{API}/getUpdates", params=params, timeout=60)
            updates = resp.json().get("result", [])

            for u in updates:
                offset = u["update_id"] + 1
                if "message" in u:
                    handle(u["message"])

        except KeyboardInterrupt:
            print("\n👋 Bot stopped.")
            break
        except Exception as e:
            print(f"⚠️ Error: {e}")


if __name__ == "__main__":
    main()
