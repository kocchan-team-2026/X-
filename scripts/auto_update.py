#!/usr/bin/env python3
"""ミニPC用: GitHub の main に更新があれば取り込み、ボードを再起動する(Windows / macOS / Linux 共通)。

定期実行(5分おき)で呼ばれる想定。何もなければ数秒で終わる。標準ライブラリだけで動く。

安全のための決まり:
  - 取り込みは `git merge --ff-only` だけ。追跡ファイルを手元で変えていたり、履歴が食い違っていたら何もしない
    (.env と data/ は .gitignore 済みで Git の管理外なので、pull では絶対に上書きされない)
  - 予約投稿を送信中(status=running)の間は止めない。終わるのを待つ(最大 WAIT_IDLE_MIN 分。超えたら次回に回す)
  - 止める → 起動 は「ポートが空いていること」を確かめてから。同じボードを2つ起動しない
    (Discord Bot や予約の実行が二重にならない)
  - 画面・ドキュメントだけの変更(xdeck/ requirements.txt 以外)では再起動しない
  - 新しい版が起動しなかったら、元の版に戻して起動し直す(その版は以降スキップ)
  - 同時に2つ動かない(ロック)
"""
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
IS_WIN = sys.platform.startswith("win")
BRANCH = "main"
WAIT_IDLE_MIN = 10        # 予約投稿の送信中は、最大これだけ待つ
DUE_SOON_SEC = 90         # 予約時刻が、これ以内に迫っているときは再起動を後回しにする
START_TIMEOUT_SEC = 90    # 再起動後、ポートが開くまで待つ時間
RESTART_PATHS = ("xdeck/", "requirements.txt")  # これらが変わったら再起動する

GIT_DIR = ROOT / ".git"
LOCK = GIT_DIR / "xboard-update.lock"
BAD = GIT_DIR / "xboard-bad-commit"   # 起動に失敗した版(再試行しない)
LOGDIR = ROOT / "logs"
LOGFILE = LOGDIR / "auto_update.log"
NOWIN = {"creationflags": 0x08000000} if IS_WIN else {}  # Windows: 黒い窓を出さない


def log(msg: str) -> None:
    LOGDIR.mkdir(exist_ok=True)
    if LOGFILE.exists() and LOGFILE.stat().st_size > 512_000:  # 肥大化したら1世代だけ残して回す
        LOGFILE.replace(LOGDIR / "auto_update.old.log")
    line = f"{datetime.now():%Y-%m-%d %H:%M:%S} {msg}"
    with open(LOGFILE, "a", encoding="utf-8") as f:
        f.write(line + "\n")
    print(line)


def run(args: list[str], check: bool = True, timeout: int = 180) -> str:
    r = subprocess.run(args, cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace",
                       timeout=timeout, stdin=subprocess.DEVNULL, **NOWIN)
    if check and r.returncode != 0:
        raise RuntimeError(f"{' '.join(args)} → {r.returncode}: {(r.stderr or r.stdout).strip()[:300]}")
    return (r.stdout or "").strip()


def git(*a: str, check: bool = True) -> str:
    return run(["git", *a], check=check)


# ---------- ロック ----------
def acquire_lock() -> bool:
    for _ in range(2):
        try:
            fd = os.open(LOCK, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.write(fd, str(os.getpid()).encode())
            os.close(fd)
            return True
        except FileExistsError:
            if time.time() - LOCK.stat().st_mtime > 30 * 60:  # 30分以上前のロックは、異常終了の残りとみなす
                LOCK.unlink(missing_ok=True)
                continue
            return False
    return False


# ---------- .env(ポートと、使うボードの判定。xdeck/config.py と start.sh と同じ見方) ----------
def env_values() -> dict[str, str]:
    out: dict[str, str] = {}
    f = ROOT / ".env"
    if f.exists():
        for line in f.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and re.match(r"^[A-Z_][A-Z0-9_]*=", line):
                k, v = line.split("=", 1)
                out[k] = v.strip().strip("\"'")
    return out


def boards() -> list[tuple[int, list[str]]]:
    e = env_values()
    b = [(int(e.get("GALLERY_PORT") or 8765), [])]
    if e.get("CHANNEL_IDS_ENT"):
        b.append((int(e.get("GALLERY_PORT_ENT") or 8766), ["ent"]))
    if e.get("CHANNEL_IDS_URANAI"):
        b.append((int(e.get("GALLERY_PORT_URANAI") or 8767), ["uranai"]))
    return b


def data_root() -> Path:
    d = env_values().get("DATA_DIR")
    return Path(d) if d else ROOT / "data"


# ---------- ポート / プロセス ----------
def listening_pids(port: int) -> set[int]:
    pids: set[int] = set()
    if IS_WIN:
        out = run(["netstat", "-ano", "-p", "tcp"], check=False)
        for ln in out.splitlines():
            p = ln.split()
            if len(p) >= 5 and p[3] == "LISTENING" and p[1].rsplit(":", 1)[-1] == str(port):
                pids.add(int(p[4]))
    else:
        out = run(["lsof", "-t", f"-iTCP:{port}", "-sTCP:LISTEN"], check=False)
        pids = {int(x) for x in out.split() if x.isdigit()}
    return pids


def stop_board(port: int) -> bool:
    for _ in range(2):
        for pid in listening_pids(port):
            if IS_WIN:
                run(["taskkill", "/PID", str(pid), "/F"], check=False)
            else:
                run(["kill", str(pid)], check=False)   # SIGTERM。ファイルは原子的に書いているので中断しても壊れない
        for _ in range(15):
            if not listening_pids(port):
                return True
            time.sleep(1)
        if not IS_WIN:
            for pid in listening_pids(port):
                run(["kill", "-9", str(pid)], check=False)
    return not listening_pids(port)


def python_exe() -> str:
    p = ROOT / ".venv" / ("Scripts/python.exe" if IS_WIN else "bin/python3")
    return str(p) if p.exists() else sys.executable


def start_board(port: int, args: list[str]) -> None:
    if listening_pids(port):  # 動いているなら二重起動しない
        return
    LOGDIR.mkdir(exist_ok=True)
    out = open(LOGDIR / f"board_{port}.log", "ab")
    kw: dict = {}
    if IS_WIN:  # 親(タスク)が終わっても、ボードが道連れにならないよう切り離す
        kw["creationflags"] = 0x00000008 | 0x00000200 | 0x01000000 | 0x08000000  # DETACHED | NEW_GROUP | BREAKAWAY | NO_WINDOW
    else:
        kw["start_new_session"] = True
    env = dict(os.environ)
    if not IS_WIN:  # cron は PATH が短いので、ffmpeg などのある場所を足す
        env["PATH"] = os.pathsep.join(["/usr/local/bin", "/opt/homebrew/bin", env.get("PATH", "")])
    cmd = [python_exe(), "-m", "xdeck", *args]
    try:
        subprocess.Popen(cmd, cwd=ROOT, stdin=subprocess.DEVNULL, stdout=out, stderr=out, env=env, **kw)
    except OSError:
        if not IS_WIN:
            raise
        # タスクスケジューラのジョブが BREAKAWAY を許さないと起動できない → それなしで起動し直す
        kw["creationflags"] &= ~0x01000000
        subprocess.Popen(cmd, cwd=ROOT, stdin=subprocess.DEVNULL, stdout=out, stderr=out, env=env, **kw)


# ---------- 予約投稿の送信中チェック ----------
def busy_reason() -> str:
    """予約を送信中(running)、またはまもなく送信される予約があれば、その説明を返す。なければ空"""
    now = datetime.now()
    for f in data_root().glob("*/state/_schedule.json"):
        try:
            items = json.loads(f.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001  書き込み中などで読めない → 安全側(待つ)
            return f"{f} を読めない"
        for x in items:
            if x.get("status") == "running":
                return f"送信中の予約あり({x.get('profile_name', '')} {x.get('at', '')})"
            if x.get("status") == "pending":
                try:
                    if datetime.fromisoformat(x["at"]) <= now + timedelta(seconds=DUE_SOON_SEC):
                        return f"まもなく送信の予約あり({x.get('profile_name', '')} {x.get('at', '')})"
                except Exception:  # noqa: BLE001
                    pass
    return ""


def wait_idle() -> bool:
    deadline = time.time() + WAIT_IDLE_MIN * 60
    last = ""
    while True:
        why = busy_reason()
        if not why:
            return True
        if why != last:
            log(f"待機: {why}")
            last = why
        if time.time() > deadline:
            return False
        time.sleep(10)


# ---------- 本体 ----------
def restart_boards() -> bool:
    bs = boards()
    for port, _ in bs:
        if not stop_board(port):
            log(f"ポート {port} を解放できませんでした")
            return False
    for port, args in bs:
        start_board(port, args)
    for port, _ in bs:
        for _ in range(START_TIMEOUT_SEC):
            if listening_pids(port):
                break
            time.sleep(1)
        else:
            log(f"ポート {port} が開きませんでした(logs/board_{port}.log を確認)")
            return False
    return True


def main() -> int:
    if not GIT_DIR.exists():
        log("Git のフォルダではありません")
        return 1
    if not acquire_lock():
        return 0  # 別の更新が動いている
    try:
        if git("rev-parse", "--abbrev-ref", "HEAD") != BRANCH:
            log(f"{BRANCH} ブランチではないため何もしません")
            return 0
        if git("status", "--porcelain", "--untracked-files=no"):
            log("手元で変更されたファイルがあるため、更新しません(git status を確認してください)")
            return 0
        git("fetch", "--quiet", "origin", BRANCH)
        old, new = git("rev-parse", "HEAD"), git("rev-parse", f"origin/{BRANCH}")
        if old == new:
            return 0
        if BAD.exists() and BAD.read_text().strip() == new:
            return 0  # 起動に失敗した版。新しい版が出るまで待つ
        if subprocess.run(["git", "merge-base", "--is-ancestor", old, new], cwd=ROOT, stdin=subprocess.DEVNULL,
                          **NOWIN).returncode != 0:
            log("手元の履歴が GitHub と食い違っているため、更新しません(手動で確認してください)")
            return 0

        changed = git("diff", "--name-only", old, new).splitlines()
        need_restart = any(c.startswith(RESTART_PATHS) for c in changed)
        need_pip = "requirements.txt" in changed
        log(f"更新あり {old[:7]} → {new[:7]}({len(changed)}ファイル / 再起動{'あり' if need_restart else 'なし'})")

        if need_restart and not wait_idle():
            log("予約の送信が終わらないため、次回に回します")
            return 0
        git("merge", "--ff-only", new)
        if need_pip:
            log("依存パッケージを更新")
            run([python_exe(), "-m", "pip", "install", "-q", "-r", "requirements.txt"], timeout=600)
        if not need_restart:
            return 0

        if restart_boards():
            log("再起動しました")
            return 0
        # 新しい版が起動しない → 元に戻す
        log(f"新しい版が起動しないため {old[:7]} に戻します")
        BAD.write_text(new)
        git("reset", "--hard", old)   # 追跡ファイルだけ。.env / data/ は対象外。事前に変更なしを確認済み
        if need_pip:
            run([python_exe(), "-m", "pip", "install", "-q", "-r", "requirements.txt"], timeout=600)
        log("元の版で再起動しました" if restart_boards() else "元の版でも起動しません。手動で確認してください")
        return 1
    except Exception as e:  # noqa: BLE001
        log(f"エラー: {e}")
        return 1
    finally:
        LOCK.unlink(missing_ok=True)


if __name__ == "__main__":
    sys.exit(main())
