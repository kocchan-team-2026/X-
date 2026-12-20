"""アカウントの調子: 予約投稿の連続失敗を数え、直りそうにないアカウントを定常予約から自動で外す。

- 凍結・ロックなど、アカウント自体の問題 → すぐ外す(自動では戻さない。ボードの「戻す」で戻す)
- 通信エラー・原因不明の失敗が FAIL_LIMIT 回続いた → 外す。RETRY_HOURS 時間たったら、定常予約で1回だけ試し、
  成功すれば戻す(失敗すればまた外れる)
- 投稿に1回でも成功したら、連続失敗の数を0に戻し、外していたら戻す
外した・戻したときは Discord に通知する。記録は state/_account_health.json。
"""
from datetime import datetime, timedelta

from ..config import STATE_DIR
from ..storage import write_json_atomic

FAIL_LIMIT = 3       # 通信エラー・原因不明の失敗がこの回数続いたら外す(各回は自動再実行のあとの最終結果)
RETRY_HOURS = 24     # 外してからこの時間たったら、定常予約で1回だけ試す
COUNTED = ("network", "hang", "other", "session")  # 連続失敗に数える種類(時間切れ・Xdeck停止・内容の問題は数えない)
ACCOUNT_DEAD = ("suspend", "code\":64", "凍結", "ロック", "locked", "account/access")  # アカウント自体の問題


def _file():
    return STATE_DIR / "_account_health.json"


def load() -> dict:
    import json
    f = _file()
    try:
        return json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}
    except Exception:  # noqa: BLE001
        return {}


def _save(d: dict) -> None:
    write_json_atomic(_file(), d, indent=1)


def is_dead(err: str) -> bool:
    e = err.lower()
    return any(k.lower() in e for k in ACCOUNT_DEAD)


def record(pid: str, name: str, ok: bool, kind: str = "", err: str = "") -> str | None:
    """予約投稿の最終結果を記録する。外した/戻したときは、Discord に送る文を返す"""
    d = load()
    h = d.get(pid, {"fails": 0})
    h["name"] = name
    msg = None
    if ok:
        if h.get("excluded"):
            msg = f"✅ {name} の投稿が成功したので、定常予約に戻しました"
        h = {"name": name, "fails": 0, "last_ok": datetime.now().isoformat(timespec="seconds")}
    else:
        dead = kind == "permanent" and is_dead(err)
        if not (dead or kind in COUNTED):
            return None  # 投稿内容の問題・時間切れなどは、アカウントの調子とは関係ない
        h["fails"] = h.get("fails", 0) + 1
        h["last_error"] = err[:300]
        h["last_fail"] = datetime.now().isoformat(timespec="seconds")
        if dead or h["fails"] >= FAIL_LIMIT:
            first = not h.get("excluded")
            h["excluded"] = h["last_fail"]
            h["permanent"] = dead
            h.pop("trial", None)
            if first or dead:
                how = ("凍結・ロックのため" if dead else f"{h['fails']}回続けて失敗したため")
                back = ("確認してからボードの「定常予約」画面で戻してください" if dead
                        else f"{RETRY_HOURS}時間後に1回だけ試し、成功すれば戻します")
                msg = f"🚫 {name} を定常予約から外しました({how})。\n原因: {err[:200]}\n{back}"
    d[pid] = h
    _save(d)
    return msg


def excluded_ids(take_trial: bool = False) -> set[str]:
    """定常予約から外すアカウント。take_trial=True なら、試す時期が来たものを1回だけ通し(外さない)、試したことを記録する"""
    d = load()
    now = datetime.now()
    out, changed = set(), False
    for pid, h in d.items():
        if not h.get("excluded"):
            continue
        due = (not h.get("permanent")
               and now - datetime.fromisoformat(h.get("trial") or h["excluded"]) >= timedelta(hours=RETRY_HOURS))
        if take_trial and due:
            h["trial"] = now.isoformat(timespec="seconds")
            changed = True
            continue
        out.add(pid)
    if changed:
        _save(d)
    return out


def skip_reason(pid: str, created: str) -> str | None:
    """外したアカウントの、外す前に作られた予約なら、見送る理由を返す(外したあとに作られた「試しの1回」は通す)"""
    h = load().get(pid) or {}
    ex = h.get("excluded")
    if not ex or (created or "") >= ex:
        return None
    return f"失敗が続いているため定常予約から外したアカウントです(見送り)。最後の失敗: {h.get('last_error', '')[:150]}"


def summary() -> list[dict]:
    """画面用: 外しているアカウントと、失敗が続いているアカウント"""
    return sorted(({"id": pid, **h} for pid, h in load().items() if h.get("excluded") or h.get("fails")),
                  key=lambda x: (not x.get("excluded"), x.get("name") or ""))


def restore(pid: str) -> bool:
    """手動で戻す(連続失敗の数も0にする)"""
    d = load()
    if pid not in d:
        return False
    d[pid] = {"name": d[pid].get("name", ""), "fails": 0}
    _save(d)
    return True
