"""作品(Discordスレッド単位)と、保存した投稿の管理。"""
import json
import re
import shutil
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import urlparse

import requests

from ..config import ANY_URL_RE, ENT, FORTUNE, POSTS_DIR, STATE_DIR, WORK_EXPIRE_DAYS, WORK_SITES, WORKS_DIR
from ..media import download
from ..storage import load_sched, write_json_atomic


def find_work_urls(text: str) -> list[dict]:
    found = []
    for u in ANY_URL_RE.findall(text):
        u = u.rstrip(").,」』>")
        host = (urlparse(u).hostname or "").lower()
        for label, domains in WORK_SITES:
            if any(host == d or host.endswith("." + d) for d in domains):
                found.append({"url": u, "site": label})
                break
    return found


# MyFans のアフィリエイトリンク(MyFans のアフィリエイト管理画面で作る短縮URL)。今までの登録分は全て https://mfco.link/r/<英数字24文字>
MYFANS_AFF_RE = re.compile(r"^https://mfco\.link/r/[A-Za-z0-9]{24}$")
MYFANS_AFF_HOST = "mfco.link"


def find_affiliate_links(text: str) -> tuple[list[str], list[str]]:
    """メッセージ内の MyFans アフィリエイトリンク(mfco.link)を (正しい形式, 形式が合わない) に分けて返す。
    mfco.link 以外のURLは対象外(作品URLなどは find_work_urls が扱う)"""
    ok: list[str] = []
    bad: list[str] = []
    for u in ANY_URL_RE.findall(text):
        u = u.rstrip(").,」』>。、)!?!?/")  # 文末の句読点・閉じ括弧・末尾の / は、URLの一部とみなさない
        host = (urlparse(u).hostname or "").lower()
        if host == MYFANS_AFF_HOST or host.endswith("." + MYFANS_AFF_HOST):
            (ok if MYFANS_AFF_RE.match(u) else bad).append(u)
    return list(dict.fromkeys(ok)), list(dict.fromkeys(bad))


def add_work_urls(work_id: str, urls: list[dict]) -> list[dict]:
    """作品に紐づくURLを保存。すでにあるURLは除き、新規分だけ返す。"""
    WORKS_DIR.mkdir(parents=True, exist_ok=True)
    f = WORKS_DIR / f"{work_id}.json"
    data = json.loads(f.read_text(encoding="utf-8")) if f.exists() else {"urls": []}
    have = {x["url"] for x in data["urls"]}
    new = [x for x in urls if x["url"] not in have]
    for x in new:
        x["added_at"] = datetime.now().isoformat(timespec="seconds")
    data["urls"] += new
    write_json_atomic(f, data)
    return new


def already_saved(work_id: str, tweet_id: str) -> bool:
    for meta in POSTS_DIR.glob("*/meta.json"):
        try:
            m = json.loads(meta.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            continue
        if m.get("work_id") == work_id and m.get("tweet_id") == tweet_id:
            return True
    return False


def _write_tweet(folder: Path, tw: dict, tweet_id: str, work_id: str, src: dict | None) -> list[Path]:
    (folder / "meta.json").write_text(json.dumps({
        "work_id": work_id, "tweet_id": tweet_id,
        "saved_at": datetime.now().isoformat(timespec="seconds"),
        **({"discord": src} if src else {}),  # どのDiscordメッセージ/スレッドから来たか(確認用)
    }), encoding="utf-8")
    (folder / "tweet.json").write_text(json.dumps(tw, ensure_ascii=False, indent=2), encoding="utf-8")
    (folder / "text.md").write_text(
        f"# {tw['author']['name']} (@{tw['author']['screen_name']})\n\n"
        f"{tw['text']}\n\n{tw['url']}\n",
        encoding="utf-8",
    )

    videos: list[Path] = []
    media = tw.get("media") or {}
    for i, p in enumerate(media.get("photos", []), 1):
        ext = Path(p["url"].split("?")[0]).suffix or ".jpg"
        download(p["url"], folder / f"image_{i}{ext}")
    for i, v in enumerate(media.get("videos", []), 1):
        dest = folder / f"video_{i}.mp4"
        download(v["url"], dest)
        videos.append(dest)
    return videos


def save_tweet(user: str, tweet_id: str, work_id: str, src: dict | None = None) -> tuple[Path, list[Path], dict]:
    res = requests.get(f"https://api.fxtwitter.com/{user}/status/{tweet_id}", timeout=30)
    res.raise_for_status()
    tw = res.json()["tweet"]

    folder = POSTS_DIR / f"{datetime.now():%Y%m%d_%H%M%S}_{tw['author']['screen_name']}_{tweet_id}"
    folder.mkdir(parents=True, exist_ok=True)
    try:
        videos = _write_tweet(folder, tw, tweet_id, work_id, src)
    except BaseException:
        shutil.rmtree(folder, ignore_errors=True)  # 途中までのフォルダを残さない(「保存済み」と誤判定されて拾い直せなくなるため)
        raise
    return folder, videos, tw


_DECAY_START: datetime | None = None


def decay_start() -> datetime:
    """「古い作品ほど選ばれにくくする」機能を使い始めた日時。最初に呼ばれた時に記録する。
    すでにある古い作品がいきなり全部0%にならないよう、減り始めの基準を、これより前にはさかのぼらせない"""
    global _DECAY_START
    if _DECAY_START is None:
        f = STATE_DIR / "_decay_start.json"
        try:
            _DECAY_START = datetime.fromisoformat(json.loads(f.read_text(encoding="utf-8"))["at"])
        except Exception:  # noqa: BLE001
            _DECAY_START = datetime.now().replace(microsecond=0)
            STATE_DIR.mkdir(parents=True, exist_ok=True)
            write_json_atomic(f, {"at": _DECAY_START.isoformat()})
    return _DECAY_START


def decay_info(created_at: str, extended_at: str = "", now: datetime | None = None) -> dict:
    """作品の、登録日(または「延長」した日)からの経過に応じた選ばれやすさの係数。
    基準日 = 登録日・延長日・機能の開始日のうち一番新しいもの。そこから WORK_EXPIRE_DAYS 日かけて 1 → 0 に直線で下がる。
    返り値: {"decay_factor": 0〜1, "days_left": 残り日数(小数), "expire_days": 日数}。無効(0日)なら係数は常に1"""
    if WORK_EXPIRE_DAYS <= 0:
        return {"decay_factor": 1.0, "days_left": None, "expire_days": 0}
    now = now or datetime.now()
    bases = [decay_start()]
    for s in (created_at, extended_at):
        try:
            if s:
                bases.append(datetime.fromisoformat(s))
        except ValueError:
            pass
    age_days = max(0.0, (now - max(bases)).total_seconds() / 86400)
    left = max(0.0, WORK_EXPIRE_DAYS - age_days)
    return {"decay_factor": round(left / WORK_EXPIRE_DAYS, 4), "days_left": round(left, 1), "expire_days": WORK_EXPIRE_DAYS}


def list_items():
    """保存済みの投稿を、Discord スレッド(作品)ごとにまとめて返す。新しい作品が先頭。"""
    works: dict[str, dict] = {}
    for d in sorted((p for p in POSTS_DIR.glob("*") if p.is_dir())):
        try:
            tw = json.loads((d / "tweet.json").read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            continue
        try:
            meta = json.loads((d / "meta.json").read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            meta = {}
        wid = meta.get("work_id") or d.name
        files = sorted(f.name for f in d.iterdir())
        saved_at = meta.get("saved_at")
        if not saved_at:
            try:
                saved_at = datetime.strptime(d.name[:15], "%Y%m%d_%H%M%S").isoformat(timespec="seconds")
            except ValueError:
                saved_at = datetime.fromtimestamp(d.stat().st_mtime).isoformat(timespec="seconds")
        post = {
            "saved_at": saved_at,
            "discord": meta.get("discord"),
            "id": d.name,
            "author": f"{tw['author']['name']} (@{tw['author']['screen_name']})",
            "text": tw.get("text", ""),
            "url": tw.get("url", ""),
            "videos": [f for f in files if f.endswith(".mp4")],
            "images": [f for f in files if f.startswith("image_")],
        }
        works.setdefault(wid, {"work_id": wid, "latest": d.name, "posts": []})
        works[wid]["posts"].append(post)
        works[wid]["latest"] = d.name
    for f in WORKS_DIR.glob("*.json") if WORKS_DIR.exists() else []:
        try:
            urls = json.loads(f.read_text(encoding="utf-8"))["urls"]
        except Exception:  # noqa: BLE001
            continue
        w = works.setdefault(f.stem, {"work_id": f.stem, "latest": "", "posts": []})
        w["urls"] = urls
        try:
            meta_w = json.loads(f.read_text(encoding="utf-8"))
            w["affiliate"] = meta_w.get("affiliate", "")
            w["weight"] = meta_w.get("weight", 1)
            if meta_w.get("extended_at"):
                w["extended_at"] = meta_w["extended_at"]  # 「延長」を押した日時(ここから数え直す)
            if meta_w.get("followup_text"):
                w["followup_text"] = meta_w["followup_text"]
            if meta_w.get("thread"):
                w["thread"] = meta_w["thread"]  # 占い用: 本文が長いとき、続きを自分への返信で出す
            if meta_w.get("planned_at"):
                w["planned_at"] = meta_w["planned_at"]  # 占い用: 投稿予定の日時(予約前の計画)
        except Exception:  # noqa: BLE001
            pass
        w["latest"] = max(w["latest"], datetime.fromtimestamp(f.stat().st_mtime).strftime("%Y%m%d_%H%M%S"))
    for w in works.values():
        w.setdefault("urls", [])
        w.setdefault("affiliate", "")
        w.setdefault("weight", 1)
        times = [p["saved_at"] for p in w["posts"]] + [u.get("added_at", "") for u in w["urls"]]
        times = [t for t in times if t]
        w["created_at"], w["updated_at"] = (min(times), max(times)) if times else ("", "")
        if not ENT and not FORTUNE:  # アダルト用: 古い作品ほど一括予約で選ばれにくい
            w.update(decay_info(w["created_at"], w.get("extended_at", "")))
    if FORTUNE:  # 占い用: 予約・投稿の状況(予約済み/投稿済み/失敗)を作品ごとに付ける
        by_work: dict[str, list[dict]] = {}
        for x in load_sched():
            by_work.setdefault(x["work_id"], []).append(x)
        for w in works.values():
            items = sorted(by_work.get(w["work_id"], []), key=lambda x: x["at"])
            live = [x for x in items if x["status"] in ("pending", "running")]
            pick = live[0] if live else (items[-1] if items else None)
            if pick:
                w["sched"] = {"status": pick["status"], "at": pick["at"], "id": pick["id"], "link": pick.get("link", "")}
        return sorted(works.values(), key=lambda w: (w.get("sched") or {}).get("at") or w.get("planned_at") or "9")
    return sorted(works.values(), key=lambda w: w["updated_at"] or w["latest"], reverse=True)


def work_affiliate(wid: str) -> str:
    f = WORKS_DIR / f"{wid}.json"
    if not wid or "/" in wid or not f.exists():
        return ""
    try:
        return json.loads(f.read_text(encoding="utf-8")).get("affiliate", "") or ""
    except Exception:  # noqa: BLE001
        return ""


def set_affiliate(wid: str, url: str) -> None:
    """作品のアフィリエイトリンクを保存する(作品の設定ファイルがなければ作る)"""
    WORKS_DIR.mkdir(parents=True, exist_ok=True)
    f = WORKS_DIR / f"{wid}.json"
    data = json.loads(f.read_text(encoding="utf-8")) if f.exists() else {"urls": []}
    data.update(affiliate=url, affiliate_at=datetime.now().isoformat(timespec="seconds"))
    write_json_atomic(f, data)


def work_thread(wid: str) -> list[str]:
    """投稿の続き(自分のツイートへの返信として順に出す文章)。なければ空"""
    f = WORKS_DIR / f"{wid}.json"
    if not wid or "/" in wid or not f.exists():
        return []
    try:
        return [t for t in json.loads(f.read_text(encoding="utf-8")).get("thread", []) if t]
    except Exception:  # noqa: BLE001
        return []


def work_followup_text(wid: str) -> str:
    """作品(占いでは、紹介する先生)ごとに決めた、1つ目のリプの本文。なければ空"""
    f = WORKS_DIR / f"{wid}.json"
    if not wid or "/" in wid or not f.exists():
        return ""
    try:
        return json.loads(f.read_text(encoding="utf-8")).get("followup_text", "") or ""
    except Exception:  # noqa: BLE001
        return ""
